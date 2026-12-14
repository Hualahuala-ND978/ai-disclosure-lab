"""Local, single-writer JSONL. Reservations survive interrupts and ambiguous network errors."""
import hashlib
import json
import os
import time
import uuid
from datetime import datetime, timezone
from urllib.error import HTTPError

import tiktoken

from dataset import DATA, ROOT

MODEL = "gpt-5.4-mini-2026-03-17"
RUNS = ROOT / "runs"
os.environ.setdefault("TIKTOKEN_CACHE_DIR", str(DATA / "tokens"))


def utc():
    return datetime.now(timezone.utc).isoformat()


def estimate(payload):
    text = payload.get("instructions", "") + "\n" + payload["input"]
    output = payload["max_output_tokens"]
    tokens = len(tiktoken.get_encoding("o200k_base").encode_ordinary(text))
    # Only plain text is sent. Reserve the UTF-8 byte ceiling, framing and maximum output.
    return tokens + 128 + output, len(text.encode()) + 512 + output


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


class StopRun(RuntimeError):
    pass


class TooLong(RuntimeError):
    pass


class Ledger:
    def __init__(self, path, version, quota):
        self.path = path
        self.version = version
        self.limit = quota * 4 // 5
        self.completed = {}
        self.requests = {}
        self.holds = {}
        self.used = {}
        self.selection = {}
        if path.exists():
            with path.open("rb+") as stream:
                while line := stream.readline():
                    if not line.endswith(b"\n"):
                        stream.truncate(stream.tell() - len(line))
                        break
                    self.index(json.loads(line))

    def index(self, event):
        kind = event["event"]
        day = event["timestamp"][:10]
        rid = event.get("request_id")
        if kind == "reserve":
            self.holds[rid] = (day, event["reserved"])
        if kind == "response":
            start, reserved = self.holds.pop(rid)
            total = event["usage"]["total_tokens"]
            for when in {start, day}:
                self.used[when] = self.used.get(when, 0) + total
        if event["version"] != self.version:
            return
        key = (event["id"], event["arm"], event["repeat"])
        if kind == "result":
            self.completed[key] = event
        elif kind == "response":
            self.requests[(key, event["stage"])] = event
        elif kind == "selection":
            self.selection[key] = event

    def append(self, event):
        record = {**event, "timestamp": utc(), "version": self.version}
        encoded = json.dumps(record, ensure_ascii=False, allow_nan=False)
        key = os.environ.get("OPENAI_API_KEY")
        if key and key in encoded:
            # A provider or fixture could echo credentials inside a response.
            def redact(value):
                if isinstance(value, str):
                    return value.replace(key, "[REDACTED]")
                if isinstance(value, list):
                    return [redact(item) for item in value]
                if isinstance(value, dict):
                    return {name: redact(item) for name, item in value.items()}
                return value
            record = redact(record)
            encoded = json.dumps(record, ensure_ascii=False, allow_nan=False)
        with self.path.open("ab") as f:
            f.write(encoded.encode() + b"\n")
            f.flush()
            os.fsync(f.fileno())
        self.index(record)
        return record

    def check(self, reserved):
        day = utc()[:10]
        held = sum(amount for when, amount in self.holds.values() if when == day)
        if reserved > self.limit:
            raise StopRun("单次请求的安全预留超过整日可用额度，未发送。")
        if self.used.get(day, 0) + held + reserved > self.limit:
            raise StopRun("已保存进度，请在 UTC 0 点后继续")

    def call(self, job, stage, params, snippets, send):
        payload = {**params, "model": MODEL, "reasoning": {"effort": "none"},
                   "store": False, "truncation": "disabled"}
        allowed = {"model", "input", "instructions", "max_output_tokens", "reasoning", "store", "truncation"}
        if set(payload) - allowed or not isinstance(payload["input"], str):
            raise StopRun("未批准的工具或模型参数，已停止。")
        meta = {**job, "stage": stage, "payload": payload, "snippets": snippets,
                "endpoint": "/v1/responses", "hosted_tools": []}
        key = (job["id"], job["arm"], job["repeat"])
        prior = self.requests.get((key, stage))
        if prior:
            if (prior["payload"] != payload or prior["raw"].get("model") != MODEL
                    or prior["raw"].get("tools")):
                raise StopRun("续跑请求内容发生变化，已停止。")
            return prior["raw"]
        predicted, reserved = estimate(payload)
        if predicted > 400_000:
            raise TooLong(f"预估 {predicted} tokens 超出 400000 上下文，未截断，未发送。")
        for attempt in range(6):
            self.check(reserved)
            rid = uuid.uuid4().hex
            attempt_meta = {**meta, "attempt": attempt + 1, "request_id": rid}
            self.append({**job, "stage": stage, "event": "reserve", "request_id": rid,
                         "reserved": reserved, "estimate": predicted, "payload_hash": digest(payload)})
            start = time.monotonic()
            try:
                reply = send(payload, os.environ["OPENAI_API_KEY"])
            except (OSError, ValueError) as exc:
                code = exc.code if isinstance(exc, HTTPError) else 0
                self.append({**attempt_meta, "event": "error", "http_status": code,
                             "error": type(exc).__name__, "elapsed_s": time.monotonic() - start})
                if attempt < 5 and (code == 429 or 500 <= code < 600):
                    time.sleep(2 ** attempt)
                    continue
                if code == 400:
                    try:
                        if json.loads(exc.read())["error"]["code"] == "context_length_exceeded":
                            raise TooLong("API 报告上下文过长，未截断。")
                    except (KeyError, ValueError, TypeError):
                        pass
                raise StopRun(f"{job['id']} {stage} HTTP {code}，进度已保存。") from None
            elapsed = time.monotonic() - start
            attempt_meta["hosted_tools"] = reply.get("tools") or []
            usage = reply.get("usage") or {}
            if not all(isinstance(usage.get(k), int) for k in ("total_tokens", "input_tokens", "output_tokens")):
                self.append({**attempt_meta, "event": "missing_usage", "raw": reply, "elapsed_s": elapsed})
                raise StopRun("未返回完整 usage，保留安全预留并停止。")
            record = self.append({**attempt_meta, "event": "response", "raw": reply,
                                  "usage": usage, "elapsed_s": elapsed})
            if reply.get("model") != MODEL or reply.get("tools"):
                raise StopRun("模型快照或工具配置与预期不一致。")
            if usage["total_tokens"] > reserved or usage["total_tokens"] != usage["input_tokens"] + usage["output_tokens"]:
                raise StopRun("API 用量异常，请检查账本。")
            return record["raw"]
