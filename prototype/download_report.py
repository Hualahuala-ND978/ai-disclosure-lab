"""Download one selected SEC filing once and keep its source metadata.

Run: SEC_USER_AGENT='Your Name your@email.com' python3 download_report.py
Repeat without another request: python3 download_report.py
Force a new request: SEC_USER_AGENT='Your Name your@email.com' python3 download_report.py --refresh
"""

import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from edgar import load_sample, recent_reports


CACHE_DIR = Path(__file__).with_name("cache")
REPORT_FILE = CACHE_DIR / "report.html"
METADATA_FILE = CACHE_DIR / "report.json"
MAX_BYTES = 15_000_000


def selected_report():
    """Choose the first 10-K in our fixed teaching sample."""
    reports = recent_reports(load_sample(), limit=1)
    if not reports:
        raise ValueError("The teaching sample does not contain a 10-K.")
    report = reports[0]
    parsed = urlparse(report["source_url"])
    if parsed.scheme != "https" or parsed.hostname != "www.sec.gov":
        raise ValueError("The report URL must point to https://www.sec.gov/.")
    return report


def download(report, user_agent):
    """Make one request and reject an unexpectedly large or non-HTML response."""
    request = Request(
        report["source_url"],
        headers={"User-Agent": user_agent, "Accept": "text/html"},
    )
    with urlopen(request, timeout=30) as response:
        content_type = response.headers.get_content_type()
        if content_type not in ("text/html", "application/xhtml+xml"):
            raise ValueError(f"Expected an HTML filing, got {content_type}.")
        body = response.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise ValueError("The report exceeds the 15 MB teaching limit.")
    return body


def main():
    if sys.argv[1:] not in ([], ["--refresh"]):
        print("Usage: python3 download_report.py [--refresh]", file=sys.stderr)
        return 2

    if REPORT_FILE.exists() and METADATA_FILE.exists() and not sys.argv[1:]:
        metadata = json.loads(METADATA_FILE.read_text(encoding="utf-8"))
        print(f"Already saved locally: {REPORT_FILE}")
        print(f"Original source: {metadata['source_url']}")
        return 0

    user_agent = os.environ.get("SEC_USER_AGENT", "").strip()
    if not user_agent:
        print(
            "Set SEC_USER_AGENT to your name and contact email before downloading.",
            file=sys.stderr,
        )
        return 2

    try:
        report = selected_report()
        body = download(report, user_agent)
        metadata = {
            **report,
            "downloaded_at_utc": datetime.now(timezone.utc).isoformat(),
            "sha256": hashlib.sha256(body).hexdigest(),
            "byte_count": len(body),
        }
        CACHE_DIR.mkdir(exist_ok=True)
        REPORT_FILE.write_bytes(body)
        METADATA_FILE.write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"Could not save report: {error}", file=sys.stderr)
        return 1

    print(f"Saved {len(body):,} bytes: {REPORT_FILE}")
    print(f"Original source: {report['source_url']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
