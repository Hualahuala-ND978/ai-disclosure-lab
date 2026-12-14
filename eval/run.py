"""FinanceBench CLI. Dry run is offline. Only pilot and explicitly confirmed full call the API."""
import argparse
import collections
import csv
import fcntl
import io
import json
import math
import os
import sys
import time
from pathlib import Path

from backend import MAPPING, RetryingEdgar, SEND, Web, ai
from dataset import BASE, COMMIT, DATA, ROOT, SEED, page_blocks, prepare, read_pdf, verified_file, write_file
from ledger import MODEL, RUNS, Ledger, StopRun, TooLong, digest, estimate, utc

HEADERS = ["题号", "题型", "文档类型", "问题", "标准答案", "模型回答",
           "我的判定（正确/错误/拒答/存疑）", "错误类型", "备注"]
ARMS = {"E": 3, "B": 1, "A": 1, "C": 1}


def manifest():
    paths = [ROOT / n for n in ("run.py", "backend.py", "ledger.py", "dataset.py", "filings.json", "requirements.txt")]
    paths += [
             ROOT.parent / "local-app/serve.py", ROOT.parent / "local-app/dist/index.html"]
    for name in ("research/first_ai_call", "prototype/edgar", "prototype/download_report",
                 "prototype/extract_passages", "prototype/search_passages"):
        paths.append(ROOT.parent / (name + ".py"))
    return {"data": COMMIT, "seed": SEED, "model": MODEL,
            "source_hashes": {str(p.relative_to(ROOT.parent)): digest(p.read_text()) for p in sorted(paths)}}


def pilot_rows(rows):
    sample = [r for r in rows if r["doc_type"] == "10k"][:5]
    if len(sample) != 5 or len({r["question_type"] for r in sample}) != 3:
        raise StopRun("试跑须有五道 10-K 且覆盖三种题型")
    return sample


def jobs(rows, subset):
    for arm, repeats in ARMS.items():
        for row in rows:
            if arm == "C" and row["financebench_id"] not in subset:
                continue
            for n in range(1, repeats + 1):
                yield row, (row["financebench_id"], arm, n)


def metadata(row, key):
    return {"id": key[0], "arm": key[1], "repeat": key[2], "batch": row["batch"],
            "question": row["question"], "question_type": row["question_type"],
            "dataset_commit": COMMIT, "doc_name": row["doc_name"], "company": row["company"],
            "doc_type": row["doc_type"], "fiscal_year": row["fiscal_year"],
            "pdf_blob": row["pdf_blob"], "financebench_format": "PDF",
            "financebench_url": BASE + "pdfs/" + row["doc_name"] + ".pdf"}


def baseline(row, arm):
    blocks = []
    if arm == "B":
        blocks = page_blocks(row)
    elif arm == "C":
        pages = read_pdf(row)
        blocks = [{"file": row["doc_name"] + ".pdf", "page": i, "text": text}
                  for i, text in enumerate(pages, 1)]
        missing = [b["page"] for b in blocks if not b["text"].strip()]
        if missing:
            raise TooLong(f"下列 PDF 页未提取到文本，暂停该文档以免遗漏内容：{missing}")
    prompt = "\n\n".join([b["text"] for b in blocks] + ["Answer this question: " + row["question"]])
    return {"input": prompt, "max_output_tokens": 400}, blocks


def run_one(ledger, web, row, key):
    start = time.monotonic()
    job = metadata(row, key)
    arm = key[1]
    selection = None
    response = {}
    snippets = []
    status = "completed"
    if arm == "E":
        found = ledger.selection.get(key)
        if not found:
            selected, reason = web.match(row)
            found = ledger.append({**job, "event": "selection", "selected": selected, "reason": reason,
                                   "target": MAPPING.get(row["doc_name"])})
        selection = found["selected"]
        if selection is None:
            status = "coverage_gap"
            response = {"reason": found["reason"]}
        else:
            response, snippets = web.ask(row["question"], selection, ledger, {**job, "selected": selection})
            if "error" in response:
                status = "backend_error"
    else:
        try:
            params, snippets = baseline(row, arm)
            raw = ledger.call(job, "answer", params, snippets, SEND)
            response = {"answer": ai.answer_text(raw), "response_status": raw["status"]}
            if raw["status"] != "completed":
                status = "incomplete"
        except TooLong as exc:
            status = "skipped"
            response = {"reason": str(exc)}
    calls = [v for (k, stage), v in ledger.requests.items() if k == key]
    if any(call["raw"]["status"] != "completed" for call in calls):
        if arm != "E" or not response.get("answer", "").strip():
            status = "incomplete"
    event = {**job, "event": "result", "status": status, "selected": selection,
             "response": response, "request_ids": [c["request_id"] for c in calls],
             "total_tokens": sum(c["usage"]["total_tokens"] for c in calls),
             "elapsed_s": time.monotonic() - start}
    if not calls:
        event.update(snippets=snippets, hosted_tools=[])
    ledger.append(event)
    print(*key, status, event["total_tokens"], response.get("reason", ""), flush=True)


def write_csv(path, headers, rows):
    buf = io.StringIO(newline="")
    writer = csv.writer(buf)
    writer.writerow(headers)
    writer.writerows(rows)
    write_file(path, buf.getvalue().encode("utf-8-sig"))


def export(rows, ledger, folder, subset):
    """Separate sheets retain the requested nine columns and protect existing human judgments."""
    folder.mkdir(exist_ok=True, parents=True)
    grouped = collections.defaultdict(list)
    audit = []
    for row, key in jobs(rows, subset):
        qid, arm, repeat = key
        record = ledger.completed.get(key, {})
        answer = record.get("response", {}).get("answer", "")
        grouped[(arm, repeat)].append([qid, row["question_type"], row["doc_type"],
                                        row["question"], row["answer"], answer])
        if arm == "E":
            selected = record.get("selected") or {}
            target = MAPPING.get(row["doc_name"], {})
            reason = record.get("response", {}).get("reason", record.get("response", {}).get("error", ""))
            status = record.get("status", "pending")
            if row["doc_type"] != "10k":
                status, reason = "coverage_gap", "工具不支持 " + row["doc_type"]
            audit.append([qid, repeat, row["company"], row["doc_name"], row["doc_type"], row["fiscal_year"],
                          target.get("cik"), target.get("period_end"), status, reason,
                          selected.get("company"), selected.get("cik"), selected.get("form"),
                          selected.get("report_period_end"), selected.get("id"), selected.get("source_url"),
                          "PDF", selected.get("format"), selected.get("same_format"),
                          BASE + "pdfs/" + row["doc_name"] + ".pdf"])
    for (arm, repeat), data in grouped.items():
        path = folder / f"{arm}-{repeat}.csv"
        prior = {}
        if path.exists():
            with path.open(encoding="utf-8-sig", newline="") as f:
                reader = csv.reader(f)
                if next(reader) != HEADERS:
                    raise StopRun(f"评分表列名已变更，请备份后再导出：{path}")
                for old in reader:
                    if len(old) != 9 or old[0] in prior:
                        raise StopRun(f"评分表缺列或题号重复：{path}")
                    prior[old[0]] = old
        if set(prior) - {r[0] for r in data}:
            raise StopRun(f"评分表存在额外题号，停止覆盖：{path}")
        for item in data:
            old = prior.get(item[0])
            if old and any(old[-3:]) and old[:6] != list(map(str, item)):
                raise StopRun(f"已评分内容有变化，停止覆盖：{path} {item[0]}")
            item.extend(old[-3:] if old else ["", "", ""])
        write_csv(path, HEADERS, data)
    headers = ["题号","轮次","数据公司","数据文档","数据类型","数据财年","目标CIK","目标期末","状态","原因",
               "实际公司","实际CIK","实际表单","实际期末","文件编号","SEC链接","数据格式","工具格式","格式一致","原始PDF"]
    write_csv(folder / "selection.csv", headers, audit)
    gaps = {r[0]: r for r in audit if r[8] == "coverage_gap"}
    print(f"覆盖缺口（按题去重）{len(gaps)}，待核对 {len({r[0] for r in audit if r[8]=='pending'})}。")
    write_csv(folder / "gaps.csv", headers[:1] + headers[2:10], [[r[0], *r[2:10]] for r in gaps.values()])


def summary(ledger, rows, subset):
    pilot_ids = {r["financebench_id"] for r in pilot_rows(rows)}
    cap = ledger.limit
    for arm in ARMS:
        pilot = [v for (qid, a, _), v in ledger.completed.items()
                 if a == arm and qid in pilot_ids and v["status"] == "completed"]
        if arm == "C":
            print("C 按指定子集运行，不从其他组外推。")
            continue
        tokens = sum(v["total_tokens"] for v in pilot)
        requests = sum(len(v["request_ids"]) for v in pilot)
        if not requests:
            print(arm, "暂无实测 usage")
            continue
        total = sum(1 for r in rows if arm != "E" or r["doc_type"] == "10k") * ARMS[arm]
        projected = math.ceil(tokens / len(pilot) * total)
        print(f"{arm} 试跑 {len(pilot)} 次、{requests} 个请求，平均 {tokens/requests:.1f} tokens/请求，"
              f"外推 {projected:,} tokens，约 {math.ceil(projected / cap)} 个额度日（按组独立估算）")
    print("UTC 当天已消耗", ledger.used.get(utc()[:10], 0), "上限", cap)


def check_offline(rows):
    assert len(rows) == 150
    assert all(len({r["question_type"] for r in rows[i:i+5]}) == 3 for i in range(0, 150, 5))
    assert set(MAPPING) == {r["doc_name"] for r in rows if r["doc_type"] == "10k"}
    for row in rows:
        if row["doc_type"] == "10k":
            assert MAPPING[row["doc_name"]]["company"] == row["company"]
        page_blocks(row)
    for row in pilot_rows(rows):
        print(row["financebench_id"], row["doc_name"], row["question_type"],
              "E", MAPPING.get(row["doc_name"], "覆盖缺口"),
              "B/A 预计输入及最大输出", *(estimate(baseline(row, arm)[0])[0] for arm in ("B","A")))
    print("仅本地检查。没有实测 usage，不据此推算天数。")


def load_api_key():
    """Use the process environment first. Never execute the contents of .env."""
    key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not key:
        try:
            lines = (ROOT / ".env").read_text(encoding="utf-8-sig").splitlines()
        except FileNotFoundError:
            lines = []
        except (OSError, UnicodeError):
            raise StopRun("无法读取 eval/.env，请检查文件权限和 UTF-8 编码。") from None
        for line in lines:
            name, sep, value = line.partition("=")
            if sep and name.strip() == "OPENAI_API_KEY":
                key = value.strip()
                if len(key) >= 2 and key[0] in ("'", '"') and key[-1] == key[0]:
                    key = key[1:-1].strip()
                break
    if not key or not key.isascii() or not key.isprintable() or " " in key:
        raise StopRun("请在 eval/.env 或环境变量中填写有效的 OPENAI_API_KEY。")
    os.environ["OPENAI_API_KEY"] = key
    if not os.environ.get("SEC_USER_AGENT", "").strip():
        path = ROOT / ".env"
        for line in path.read_text(encoding="utf-8-sig").splitlines() if path.exists() else []:
            name, sep, value = line.partition("=")
            if sep and name.strip() == "SEC_USER_AGENT":
                value = value.strip().strip("'\"")
                if value.isascii() and value.isprintable() and "@" in value and key not in value:
                    os.environ["SEC_USER_AGENT"] = value
                break


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["prepare", "dry-run", "pilot", "full", "report"])
    parser.add_argument("--confirm-full", action="store_true")
    parser.add_argument("--pdfs", action="store_true", help="prepare 时缓存题库全部 PDF")
    parser.add_argument("--c-ids", type=Path)
    args = parser.parse_args()
    if args.action in ("dry-run", "report"):
        def no_network(event, details):
            if event in {"socket.connect", "socket.getaddrinfo"}:
                raise StopRun("离线模式禁止联网。请先运行 prepare。")
        sys.addaudithook(no_network)
    quota = int(os.environ.get("DAILY_TOKEN_QUOTA", "2500000"))
    if quota < 2:
        parser.error("DAILY_TOKEN_QUOTA 必须大于 1")
    if args.action == "full" and not args.confirm_full:
        parser.error("全量运行前须人工确认并显式传入 --confirm-full")
    RUNS.mkdir(exist_ok=True)
    with (RUNS / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.action == "prepare":
            rows = prepare()
            estimate({"input": "", "max_output_tokens": 400})
            if args.pdfs:
                for row in {r["doc_name"]: r for r in rows}.values():
                    path = "pdfs/" + row["doc_name"] + ".pdf"
                    verified_file(path, {path: row["pdf_blob"]})
            print("FinanceBench", COMMIT, len(rows), "题")
            return
        if not (DATA / "schedule.jsonl").exists():
            parser.error("请先运行 prepare")
        rows = prepare()
        config = manifest()
        run = digest(config)[:20]
        folder = RUNS / run
        write_file(folder / "manifest.json", json.dumps(config, indent=2).encode())
        ledger = Ledger(RUNS / "requests.jsonl", run, quota)
        subset = set()
        if args.c_ids:
            if args.action not in ("full", "report"):
                parser.error("C 组仅可用于已确认的全量阶段")
            ids = [s.strip() for s in args.c_ids.read_text().splitlines() if s.strip()]
            subset = set(ids)
            if not 30 <= len(ids) <= 50 or len(ids) != len(subset) or subset - {r["financebench_id"] for r in rows}:
                parser.error("C 组必须提供 30 至 50 个不同的已有题号")
        print("运行版本", run, "输出目录", folder)
        if args.action == "dry-run":
            check_offline(rows)
        if args.action in ("pilot", "full"):
            load_api_key()
            if not os.environ.get("SEC_USER_AGENT", "").strip():
                parser.error("请设置 SEC_USER_AGENT")
            pilot_keys = {key for row, key in jobs(pilot_rows(rows), set())}
            if args.action == "full":
                if not pilot_keys.issubset(ledger.completed):
                    parser.error("请先完成同版本五题 pilot 并检查 usage")
                for arm in ("E", "B", "A"):
                    if not any(k[1] == arm and ledger.completed[k]["total_tokens"] > 0 for k in pilot_keys):
                        parser.error(f"{arm} 组没有试跑用量，无法开始全量")
            web = Web(RetryingEdgar(os.environ["SEC_USER_AGENT"]), os.environ["OPENAI_API_KEY"])
            try:
                for row, key in jobs(pilot_rows(rows) if args.action == "pilot" else rows, subset):
                    if key not in ledger.completed:
                        run_one(ledger, web, row, key)
            finally:
                export(rows, ledger, folder, subset)
                summary(ledger, rows, subset)
        else:
            export(rows, ledger, folder, subset)
            summary(ledger, rows, subset)


if __name__ == "__main__":
    try:
        main()
    except (StopRun, KeyboardInterrupt, BlockingIOError) as exc:
        sys.exit(str(exc) or "已中断，进度已保存")
