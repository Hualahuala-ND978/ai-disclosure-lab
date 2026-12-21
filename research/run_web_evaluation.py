"""Send selected evaluation questions to the configured webpage and save the results."""

import argparse
import json
from base64 import b64encode
from datetime import datetime, timezone
from os import environ
from pathlib import Path
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


FOLDER = Path(__file__).resolve().parent
ORIGIN = "http://127.0.0.1:8000"
CASE_IDS = {"E001", "E002"}


def request_origin(value):
    try:
        parsed = urlsplit(value)
        valid = (
            parsed.scheme in ("http", "https")
            and parsed.hostname
            and parsed.username is None
            and parsed.path in ("", "/")
            and not parsed.query
            and not parsed.fragment
            and not any(character.isspace() for character in value)
            and parsed.port != 0
        )
    except ValueError:
        valid = False
    if not valid:
        raise argparse.ArgumentTypeError("请输入 HTTP 或 HTTPS 服务地址，例如 https://example.onrender.com。")
    return f"{parsed.scheme}://{parsed.netloc}"


def ask_page(question, filing=None, *, origin=ORIGIN, basic_auth=None):
    payload = {"question": question}
    if filing is not None:
        payload["filing"] = filing
    request = Request(
        origin + "/ask",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Origin": origin, "Content-Type": "application/json"},
        method="POST",
    )
    if basic_auth is not None:
        if urlsplit(origin).scheme != "https":
            raise ValueError("Basic Auth 凭据只能通过 HTTPS 提交。")
        username, password = basic_auth
        credentials = b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
        request.add_unredirected_header("Authorization", f"Basic {credentials}")
    with urlopen(request, timeout=130) as response:
        return json.load(response)


def main():
    cases = json.loads((FOLDER / "evaluation-cases.json").read_text(encoding="utf-8"))
    parser = argparse.ArgumentParser(description=__doc__)
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--case", choices=sorted({case["id"] for case in cases}), help="只运行指定题目")
    selection.add_argument("--all", action="store_true", help="运行测评记录中的全部题目")
    parser.add_argument("--origin", type=request_origin, default=ORIGIN, help="选择本地或 Render 服务地址")
    args = parser.parse_args()
    target = urlsplit(args.origin)
    username = environ.get("BASIC_AUTH_USERNAME")
    password = environ.get("BASIC_AUTH_PASSWORD")
    basic_auth = None
    if target.hostname in {"localhost", "127.0.0.1", "::1"}:
        print("本机评测不使用 Basic Auth。远程评测请设置 BASIC_AUTH_USERNAME 和 BASIC_AUTH_PASSWORD。",
              file=sys.stderr)
    else:
        if not (username and username.strip() and password and password.strip()):
            parser.error("远程评测需要同时设置 BASIC_AUTH_USERNAME 和 BASIC_AUTH_PASSWORD。")
        if ":" in username:
            parser.error("BASIC_AUTH_USERNAME 不能包含冒号。")
        if target.scheme != "https":
            parser.error("Basic Auth 凭据只能通过 HTTPS 提交。")
        basic_auth = (username, password)
    case_ids = {case["id"] for case in cases} if args.all else ({args.case} if args.case else CASE_IDS)
    selected = [case for case in cases if case["id"] in case_ids]
    if {case["id"] for case in selected} != case_ids or len(selected) != len(case_ids):
        print("评测题文件缺少指定题目，或有重复编号。")
        return 2
    timestamp = datetime.now(timezone.utc)
    destination = FOLDER / f"web-evaluation-{timestamp:%Y%m%dT%H%M%S%fZ}.json"
    run = {"recorded_at_utc": timestamp.isoformat(), "results": []}
    for case in selected:
        print(f"\n{case['id']} · {case['question']}", flush=True)
        result = {"id": case["id"], "question": case["question"], "review": "pending"}
        try:
            result["response"] = ask_page(
                case["question"], case.get("filing"), origin=args.origin, basic_auth=basic_auth,
            )
        except HTTPError as error:
            try:
                detail = json.loads(error.read(8192)).get("error")
            except (ValueError, AttributeError):
                detail = None
            result["error"] = f"网页返回 HTTP {error.code}。" + (detail if isinstance(detail, str) else "")
        except (URLError, TimeoutError, ValueError):
            result["error"] = f"未取得网页结果。请检查服务是否可访问（{args.origin}）。"
        run["results"].append(result)
        destination.write_text(json.dumps(run, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if "error" in result:
            print(result["error"])
            if args.all:
                continue
            break
        response = result["response"]
        if response.get("keywords"):
            print("检索词", response["keywords"])
        print(response["answer"])
        print("原文出处")
        for citation in response.get("citations", []):
            page = citation.get("printed_page")
            label = citation.get("label") or (f"第 {page} 页" if page else citation["passage_id"])
            print(f"  {label}  {citation['url']}")
    print(f"\n已保存 {destination}")
    return 1 if any("error" in result for result in run["results"]) else 0


if __name__ == "__main__":
    raise SystemExit(main())
