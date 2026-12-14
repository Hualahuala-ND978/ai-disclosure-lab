"""E uses the local web app's actual /companies, /filings and /ask handlers."""
import io
import json
import re
import sys
import time
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlencode

from dataset import ROOT
from ledger import StopRun

for folder in ("prototype", "research", "local-app"):
    sys.path.insert(0, str(ROOT.parent / folder))
import serve
import first_ai_call as ai
from edgar import EdgarClient

SEND = ai.send_payload
EXTRACT = ai.filed_passages
RETRIEVE = ai.filing_evidence
MAPPING = json.loads((ROOT / "filings.json").read_text())


class RetryingEdgar(EdgarClient):
    def fetch(self, url, accept, limit):
        for attempt in range(6):
            try:
                return super().fetch(url, accept, limit)
            except HTTPError as exc:
                if attempt == 5 or not (exc.code == 429 or 500 <= exc.code < 600):
                    raise
                time.sleep(2 ** attempt)


class Web:
    def __init__(self, edgar, key):
        self.handler = serve.handler_for(None, key, 8000, edgar)

    def request(self, path, params):
        # No listener, browser or HTTP authentication. Retain the route's own validation.
        handler = self.handler.__new__(self.handler)
        result = []
        handler.respond_json = lambda code, data: result.append((code, data))
        handler.headers = {"Origin": "http://127.0.0.1:8000"}
        if path == "/ask":
            body = json.dumps(params, ensure_ascii=False).encode()
            handler.path = path
            handler.headers["Content-Length"] = str(len(body))
            handler.rfile = io.BytesIO(body)
            handler.do_POST()
        else:
            handler.path = path + "?" + urlencode(params)
            handler.do_GET()
        status, response = result[0]
        if status != 200 and path == "/ask" and status in (400, 502):
            if status == 400 or response.get("error", "").startswith(("生成英文检索词失败", "根据年报证据生成回答失败", "模型未返回完整回答")):
                return {**response, "backend_status": status}
        if status != 200:
            raise StopRun(f"{path} HTTP {status}: {response.get('error', '')}")
        return response

    def match(self, row):
        if row["doc_type"] != "10k":
            return None, "工具不支持 " + row["doc_type"]
        # Fixed hand-reviewed identity only. Never guess from the question, title or ranking.
        target = MAPPING[row["doc_name"]]
        cik = target["cik"]
        year = target["period_end"][:4]
        companies = self.request("/companies", {"q": cik})["companies"]
        if not any(company["cik"] == cik for company in companies):
            return None, "公司列表中没有对应 CIK"
        reports = self.request("/filings", {"cik": cik, "year": year})["reports"]
        exact = [r for r in reports if r["form"] == "10-K"
                 and r["report_period_end"] == target["period_end"]
                 and (not target.get("accession") or target["accession"] == r["id"])]
        if len(exact) != 1:
            return None, f"列表中符合公司、表单及报告期的文件数为 {len(exact)}，无法唯一核对"
        return {**exact[0], "cik": cik, "year": year, "fiscal_year": row["fiscal_year"],
                "format": "HTML", "financebench_format": "PDF", "same_format": False}, None

    def ask(self, question, selected, ledger, job):
        snippets = []
        extracted = {}
        filename = selected["source_url"].rsplit("/", 1)[-1]

        def extract(html, report):
            passages = EXTRACT(html, report)
            extracted.update({p["id"]: p for p in passages})
            return passages

        def evidence(*args, **kwargs):
            text = RETRIEVE(*args, **kwargs)
            for block in text.split("\n\n"):
                match = re.match(r"^[^\n]+｜片段 (p\d+)\n出处：([^\n]+)\n(.*)", block, re.S)
                if match:
                    pid, url, snippet = match.groups()
                    snippets.append({"file": filename, "page": extracted[pid]["printed_page"],
                                     "passage_id": pid, "url": url, "text": snippet})
            return text

        def transport(payload, key):
            stage = "keywords" if payload["input"] == question.strip() else "answer"
            if stage == "answer" and payload["max_output_tokens"] == ai.ANSWER_RETRY_MAX_OUTPUT_TOKENS:
                stage = "answer_retry"
            return ledger.call(job, stage, payload, list(snippets), SEND)

        filing = {k: selected[k] for k in ("cik", "id", "year")}
        with patch.object(ai, "send_payload", transport), patch.object(ai, "filed_passages", extract), \
                patch.object(serve, "filed_passages", extract), patch.object(serve, "filing_evidence", evidence):
            result = self.request("/ask", {"question": question, "keywords": "", "filing": filing})
        if not snippets:
            for cite in result.get("citations", []):
                source = extracted.get(cite["passage_id"], {})
                snippets.append({"file": filename, "page": cite.get("printed_page", source.get("printed_page")),
                                 "text": source.get("text"), **cite})
        return result, snippets
