"""Turn SEC submission metadata into inspectable filing links.

Run without network: python3 edgar.py
Run against SEC: SEC_USER_AGENT='Your Name your@email.com' python3 edgar.py --live
"""

import json
import logging
import os
import re
import ssl
import sys
from email.utils import parsedate_to_datetime
from functools import lru_cache
from http.client import IncompleteRead
from pathlib import Path
from threading import Lock
from time import monotonic, sleep, time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


LOGGER = logging.getLogger(__name__)
MAX_RETRIES = 3
REQUEST_INTERVAL = 0.21
RETRYABLE_HTTP = {429, 500, 502, 503, 504}
_request_gate = Lock()
_last_request = 0.0


def retry_after_seconds(error):
    value = error.headers.get("Retry-After") if isinstance(error, HTTPError) and error.headers else None
    if not value:
        return 0.0
    try:
        return max(0.0, float(value)) if value.isdigit() else max(0.0, parsedate_to_datetime(value).timestamp() - time())
    except (ValueError, TypeError, OverflowError):
        return 0.0


CIK = "0000320193"  # Apple, used only as an initial test company.
SAMPLE_FILE = Path(__file__).with_name("sample_submissions.json")
TICKER_INDEX = "https://www.sec.gov/files/company_tickers.json"
ANNUAL_FORMS = {"10-K", "20-F", "40-F"}
COMPANY_SUFFIXES = {"inc", "incorporated", "corp", "corporation", "ltd", "limited", "plc", "llc"}
# Known SEC IDs for the demo and its first cross-company check. The SEC
# submissions API still supplies the issuer name, ticker, and filing history.
KNOWN_COMPANIES = {"aapl": CIK, "apple": CIK, "msft": "0000789019", "microsoft": "0000789019"}


class EdgarResponseError(ValueError):
    """The SEC responded but did not return usable data for the request."""


def company_words(name):
    return [word for word in re.findall(r"\w+", name.casefold()) if word not in COMPANY_SUFFIXES]


class EdgarClient:
    def __init__(self, user_agent, company_index=None):
        self.user_agent = user_agent
        self.company_index = company_index

    def wait_for_request_slot(self):
        global _last_request
        with _request_gate:
            sleep(max(0, _last_request + REQUEST_INTERVAL - monotonic()))
            _last_request = monotonic()

    def fetch(self, url, accept, limit):
        request = Request(url, headers={"User-Agent": self.user_agent, "Accept": accept})
        for retries in range(MAX_RETRIES + 1):
            try:
                body = self.fetch_once(request, accept, limit)
            except (OSError, ValueError, IncompleteRead) as error:
                status = getattr(error, "code", getattr(error, "http_status", None))
                underlying = error.reason if isinstance(error, URLError) and not isinstance(error, HTTPError) else error
                if isinstance(error, HTTPError):
                    retryable = status in RETRYABLE_HTTP
                else:
                    retryable = isinstance(underlying, (OSError, IncompleteRead)) and not isinstance(
                        underlying, (ssl.SSLCertVerificationError, FileNotFoundError, PermissionError)
                    )
                delay = max(2 ** retries, retry_after_seconds(error))
                retrying = retryable and retries < MAX_RETRIES and delay <= 60
                LOGGER.warning(
                    "SEC read %s error=%s: %s http_status=%s retries=%d retry_delay_s=%s",
                    url, type(underlying).__name__, underlying, status if status is not None else "unavailable",
                    retries, delay if retrying else "none",
                )
                if not retrying:
                    if isinstance(error, IncompleteRead):
                        raise EdgarResponseError("SEC 文件下载不完整。") from error
                    raise
                if isinstance(error, HTTPError):
                    error.close()
                sleep(delay)
            else:
                if retries:
                    LOGGER.info("SEC read recovered %s retries=%d", url, retries)
                return body

    def fetch_once(self, request, accept, limit):
        self.wait_for_request_slot()
        with urlopen(request, timeout=20) as response:
            try:
                if accept == "application/json":
                    content_type = response.headers.get_content_type()
                    if content_type != "application/json" and not content_type.endswith("+json"):
                        raise EdgarResponseError("SEC 应返回 JSON，但返回了网页或其他格式。")
                body = response.read(limit + 1)
                if len(body) > limit:
                    raise EdgarResponseError("SEC 文件超过此版本的大小限制。")
            except (OSError, ValueError, IncompleteRead) as error:
                error.http_status = getattr(response, "status", None)
                raise
        return body

    @lru_cache(maxsize=32)
    def read_json(self, url, refresh_window):
        try:
            data = json.loads(self.fetch(url, "application/json", 20_000_000))
        except (json.JSONDecodeError, UnicodeDecodeError) as error:
            raise EdgarResponseError("SEC 返回的 JSON 无法读取。") from error
        if not isinstance(data, dict):
            raise EdgarResponseError("SEC 返回的数据结构与请求不符。")
        return data

    def submissions(self, cik):
        return self.read_json(f"https://data.sec.gov/submissions/CIK{cik}.json", int(time() // 900))

    def search_companies(self, query):
        query = query.strip().casefold()
        words = company_words(query)
        cik = query.zfill(10) if re.fullmatch(r"[0-9]{1,10}", query) else KNOWN_COMPANIES.get(" ".join(words))
        if cik:
            data = self.submissions(cik)
            tickers = data.get("tickers", [])
            return [{"cik": cik, "name": data["name"], "ticker": tickers[0] if tickers else ""}]
        if not words:
            return []
        index = (
            json.loads(self.company_index.read_text(encoding="utf-8-sig"))
            if self.company_index
            else self.read_json(TICKER_INDEX, int(time() // 43200))
        )
        ranked = []
        for item in index.values():
            ticker, name = item["ticker"], item["title"]
            name_words = company_words(name)
            if ticker.casefold() == query:
                score = 0
            elif " ".join(name_words).startswith(" ".join(words)):
                score = 1
            elif all(word in name_words for word in words):
                score = 2
            elif ticker.casefold().startswith(query):
                score = 3
            else:
                continue
            ranked.append((score, ticker, name, str(int(item["cik_str"])).zfill(10)))
        return [
            {"cik": cik, "name": name, "ticker": ticker}
            for _, ticker, name, cik in sorted(ranked)[:12]
        ]

    @lru_cache(maxsize=64)
    def annual_reports(self, cik, year, refresh_window):
        data = self.submissions(cik)
        filings = data["filings"]
        reports = annual_filings(filings["recent"], cik, data["name"], year)
        if year:
            for entry in filings.get("files", []):
                name = entry["name"]
                if (
                    re.fullmatch(r"CIK\d{10}-submissions-\d+\.json", name)
                    and entry["filingTo"] >= f"{year}-01-01"
                    and entry["filingFrom"] <= f"{int(year) + 1}-12-31"
                ):
                    older = self.read_json(f"https://data.sec.gov/submissions/{name}", refresh_window)
                    reports.extend(annual_filings(older, cik, data["name"], year))
        unique = {report["id"]: report for report in reports}
        return sorted(unique.values(), key=lambda report: report["filing_date"], reverse=True)

    @lru_cache(maxsize=4)
    def report_html(self, source_url):
        body = self.fetch(source_url, "text/html", 20_000_000)
        return body.decode("utf-8-sig", errors="replace")


def annual_filings(rows, cik, company, year):
    reports = []
    for accession, filed, period, form, document in zip(
        rows["accessionNumber"], rows["filingDate"], rows["reportDate"], rows["form"], rows["primaryDocument"], strict=True
    ):
        if (
            form not in ANNUAL_FORMS
            or (year and not period.startswith(year + "-"))
            or not re.fullmatch(r"\d{10}-\d{2}-\d{6}", accession)
            or not re.fullmatch(r"[\w.-]+\.html?", document, re.I | re.ASCII)
        ):
            continue
        reports.append({
            "id": accession,
            "company": company,
            "form": form,
            "report_period_end": period,
            "filing_date": filed,
            "source_url": f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/{document}",
        })
    return reports


def load_sample():
    """Read the small local sample so the first run needs no internet."""
    with SAMPLE_FILE.open(encoding="utf-8") as file:
        return json.load(file)


def load_live():
    """Read the current SEC submissions JSON only when explicitly requested."""
    user_agent = os.environ.get("SEC_USER_AGENT", "").strip()
    if not user_agent:
        raise ValueError("Set SEC_USER_AGENT to your name and contact email before --live.")

    url = f"https://data.sec.gov/submissions/CIK{CIK}.json"
    request = Request(url, headers={"User-Agent": user_agent, "Accept": "application/json"})
    with urlopen(request, timeout=20) as response:
        return json.load(response)


def recent_reports(data, form="10-K", limit=3):
    """Match the SEC's parallel arrays by index and build source URLs."""
    recent = data["filings"]["recent"]
    fields = ("accessionNumber", "filingDate", "reportDate", "form", "primaryDocument")
    lengths = {len(recent[field]) for field in fields}
    if len(lengths) != 1:
        raise ValueError("SEC filing fields have different lengths; cannot safely match rows.")

    cik = str(data["cik"])
    cik_without_zeroes = str(int(cik))
    reports = []
    for index, filing_form in enumerate(recent["form"]):
        if filing_form != form:
            continue

        accession = recent["accessionNumber"][index]
        document = recent["primaryDocument"][index]
        if not accession or not document:
            continue
        source_url = (
            f"https://www.sec.gov/Archives/edgar/data/{cik_without_zeroes}/"
            f"{accession.replace('-', '')}/{document}"
        )
        reports.append(
            {
                "company": data["name"],
                "form": filing_form,
                "report_period_end": recent["reportDate"][index],
                "filing_date": recent["filingDate"][index],
                "source_url": source_url,
            }
        )
        if len(reports) >= limit:
            break
    return reports


def main():
    if sys.argv[1:] not in ([], ["--live"]):
        print("Usage: python3 edgar.py [--live]", file=sys.stderr)
        return 2
    try:
        data = load_live() if sys.argv[1:] == ["--live"] else load_sample()
        reports = recent_reports(data)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"Could not list reports: {error}", file=sys.stderr)
        return 1

    print(json.dumps(reports, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
