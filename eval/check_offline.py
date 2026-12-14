"""No live endpoints: exercise the real request handlers with temporary synthetic responses."""
import csv
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError

from backend import MAPPING, Web
from dataset import prepare
from ledger import Ledger, MODEL, StopRun, TooLong
from run import baseline, export, jobs, run_one


def deny_network(event, args):
    if event in {"socket.getaddrinfo", "socket.connect"}:
        raise RuntimeError("Unexpected network call")


class Fixture:
    def search_companies(self, cik):
        return [{"cik": cik, "name": "Test Issuer", "ticker": "TEST"}]

    def annual_reports(self, cik, year, window):
        return [{"company": "Test Issuer", "id": "0000000001-23-000001", "form": "10-K",
                 "filing_date": "2023-02-23", "report_period_end": self.period,
                 "source_url": "https://www.sec.gov/Archives/edgar/data/1/000000000123000001/test.htm"}]

    def report_html(self, url):
        return "<html><body><p>Revenue for the fiscal year was published.</p></body></html>"


def fake(payload, key):
    assert key == "offline-placeholder" and payload["model"] == MODEL
    assert "temperature" not in payload and "tools" not in payload
    text = "revenue" if payload["max_output_tokens"] == 60 else "Fixture only\n出处：p00001"
    return {"model": MODEL, "status": "completed",
            "output": [{"type": "message", "content": [{"type": "output_text", "text": text}]}],
            "usage": {"input_tokens": 51, "output_tokens": 9, "total_tokens": 60,
                      "output_tokens_details": {"reasoning_tokens": 2}}}


def exercise(folder):
    rows = prepare()
    pilot = rows[:5]
    fixture = Fixture()
    web = Web(fixture, os.environ["OPENAI_API_KEY"])
    path = folder / "requests.jsonl"
    book = Ledger(path, "offline", 2500000)
    assert len(list(jobs(rows, set()))) == 750
    for row, key in jobs(pilot, set()):
        fixture.period = MAPPING.get(row["doc_name"], {}).get("period_end")
        run_one(book, web, row, key)
    assert len(book.completed) == 25
    assert sum(e["status"] == "coverage_gap" for e in book.completed.values()) == 3
    assert len(book.requests) == 34 and sum(book.used.values()) == 34 * 60
    for (key, stage), event in book.requests.items():
        if key[1] == "E" and stage == "answer":
            assert event["snippets"][0]["file"] == "test.htm"
            assert event["payload"]["instructions"] and "片段" in event["payload"]["input"]
    for row in rows:
        closed = "Answer this question: " + row["question"]
        assert baseline(row, "A")[0]["input"] == closed
        b, blocks = baseline(row, "B")
        assert b["input"].endswith(closed)
        assert all(e["evidence_text_full_page"] in b["input"] for e in row["evidence"])
    with patch("run.read_pdf", return_value=["start", "end"]):
        c, _ = baseline(rows[0], "C")
        assert c["input"] == "start\n\nend\n\nAnswer this question: " + rows[0]["question"]
    with path.open("ab") as f:
        f.write(b'{"partial"')
    resume = Ledger(path, "offline", 2500000)
    assert set(resume.completed) == set(book.completed)
    assert resume.used == book.used
    # Simulate interruption after keyword generation but before the final answer.
    job = {"id": "test", "arm": "E", "repeat": 1}
    params = {"input": "question", "max_output_tokens": 60}
    resume.call(job, "keywords", params, [], fake)
    again = Ledger(path, "offline", 2500000)
    again.call(job, "keywords", params, [], lambda *_: sys.exit("duplicate request"))
    with patch("ledger.time.sleep") as sleep:
        attempts = iter([429, 503, 200])
        def flaky(p, key):
            code = next(attempts)
            if code == 200:
                return fake(p, key)
            raise HTTPError("fixture", code, "test", {}, None)
        again.call(job, "answer", params, [], flaky)
        assert [x.args[0] for x in sleep.call_args_list] == [1, 2]
    try:
        again.check(again.limit)
        raise AssertionError("quota did not stop")
    except StopRun as exc:
        assert "UTC 0 点" in str(exc)
    with patch("ledger.utc", return_value="2099-01-01T00:00:00+00:00"):
        again.check(again.limit)
    with patch("ledger.estimate", return_value=(400001, 400001)):
        try:
            again.call(job, "long", params, [], fake)
            raise AssertionError("context guard did not stop")
        except TooLong:
            pass
    export(rows, book, folder, set())
    sheet = folder / "A-1.csv"
    with sheet.open(encoding="utf-8-sig", newline="") as f:
        content = list(csv.reader(f))
    assert len(content) == 151 and all(len(item) == 9 for item in content)
    content[1][-1] = "人工备注"
    with sheet.open("w", encoding="utf-8-sig", newline="") as f:
        csv.writer(f).writerows(content)
    export(rows, book, folder, set())
    assert "人工备注" in sheet.read_text(encoding="utf-8-sig")
    print("OFFLINE FIXTURES ONLY: routing, prompts, usage, retries, resume, quota, CSV passed")


if __name__ == "__main__":
    sys.addaudithook(deny_network)
    with TemporaryDirectory() as temp, patch.dict(os.environ, OPENAI_API_KEY="offline-placeholder"), \
            patch("backend.SEND", fake), patch("run.SEND", fake):
        exercise(Path(temp))
