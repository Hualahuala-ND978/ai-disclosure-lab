"""Turn a cached SEC HTML filing into source-linked text passages.

Run after download_report.py: python3 extract_passages.py
"""

import hashlib
import json
import re
import sys
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote

from download_report import METADATA_FILE, REPORT_FILE


OUTPUT_FILE = REPORT_FILE.with_name("passages.json")
BLOCK_TAGS = {"p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section"}
SKIP_TAGS = {"script", "style", "noscript", "ix:header"}
VOID_TAGS = {"br", "hr", "img", "meta", "link", "input", "wbr", "area", "base", "source"}
TABLE_UNITS = re.compile(r"\bin\s+(?:(?:usd|u\.s\. dollars)\s+)?(?:millions|billions|thousands)\b", re.I)
TABLE_DATE = re.compile(r"(?:[A-Za-z]{3,9}\.?\s+[0-9]{1,2},?\s*)?(?:19|20)[0-9]{2}")


class FilingParser(HTMLParser):
    """Collect visible text and the nearest available HTML anchor."""

    def __init__(self, structured_tables=False):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.words = []
        self.anchor = None
        self.passages = []
        self.page_start = 0
        self.structured_tables = structured_tables
        self.in_row = False
        self.tables = []
        self.table_number = 0
        self.last_block = ""

    def handle_starttag(self, tag, attrs):
        if tag == "hr" and re.search(r"page-break-after\s*:\s*always", dict(attrs).get("style", ""), re.I):
            self.flush()
            self.page_start = len(self.passages)
        if self.in_row and tag in {"td", "th", "br"}:
            self.words.append(" | " if tag != "br" else " ")
        elif not self.in_row and (tag in BLOCK_TAGS or tag == "br"):
            self.flush()
        if self.structured_tables and tag == "table":
            self.flush()
            self.table_number += 1
            self.tables.append({"id": self.table_number, "periods": "", "units": "", "intro": self.last_block[:180]})
            self.last_block = ""
        if self.structured_tables and tag == "tr":
            self.in_row = True
        if tag not in VOID_TAGS:
            self.stack.append((tag, dict(attrs).get("id")))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID_TAGS:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if tag in BLOCK_TAGS and (not self.in_row or tag == "tr"):
            self.flush()
        if tag == "tr":
            self.in_row = False
        if self.structured_tables and tag == "table" and self.tables:
            self.tables.pop()
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                break

    def handle_data(self, data):
        if any(tag in SKIP_TAGS for tag, _ in self.stack):
            return
        if not data.strip():
            if self.words:
                self.words.append(" ")
            return
        if self.anchor is None:
            self.anchor = next((anchor for _, anchor in reversed(self.stack) if anchor), None)
        self.words.append(data)

    def flush(self):
        text = re.sub(r"\s+", " ", "".join(self.words)).strip()
        if self.in_row:
            cells = [cell.strip() for cell in text.split("|") if cell.strip()]
            text = " | ".join(cells)
        elif self.structured_tables and not self.tables and text:
            self.last_block = text
        footer = re.fullmatch(r"Apple Inc\.\s*\|\s*2025 Form 10-K\s*\|\s*(\d+)", text)
        if footer:
            for passage in self.passages[self.page_start:]:
                passage["printed_page"] = int(footer[1])
            self.page_start = len(self.passages)
        if len(text) >= 40 or (self.in_row and text):
            passage = {"text": text, "html_anchor": self.anchor}
            if self.in_row and self.tables:
                passage["in_table"] = True
                table = self.tables[-1]
                period_cells = [cell for cell in cells if TABLE_DATE.fullmatch(cell)]
                period_header = period_cells and (
                    len(period_cells) == len(cells)
                    or TABLE_DATE.fullmatch(cells[0])
                    or re.search(r"years? ended|fiscal years?|as of", cells[0], re.I)
                )
                if period_header:
                    table["periods"] = text
                if TABLE_UNITS.search(text):
                    table["units"] = text
                if not period_header and len(cells) > 1 and re.search(r"\d", " ".join(cells[1:])):
                    passage["table_label"] = cells[0]
                    passage["table_context"] = [table[key] for key in ("intro", "periods", "units") if table[key] and table[key] != text]
                    passage["table_id"] = table["id"]
                    passage["table_heading"] = table["intro"]
                    passage["table_periods"] = table["periods"]
                    passage["table_units"] = table["units"]
            self.passages.append(passage)
        self.words = []
        self.anchor = None


def extract(html, source_url, *, structured_tables=False):
    parser = FilingParser(structured_tables)
    parser.feed(html)
    parser.flush()
    passages = []
    for index, passage in enumerate(parser.passages, start=1):
        anchor = passage["html_anchor"]
        source_link = source_url + ("#" + quote(anchor, safe="") if anchor else "")
        passages.append({
            "id": f"p{index:05d}",
            "text": passage["text"],
            "source_url": source_link,
            "html_anchor": anchor,
            "printed_page": passage.get("printed_page"),
            **{
                key: passage[key]
                for key in ("table_label", "table_context", "table_id", "table_heading", "table_periods", "table_units")
                if key in passage
            },
        })
    return passages


def main():
    if sys.argv[1:]:
        print("Usage: python3 extract_passages.py", file=sys.stderr)
        return 2
    try:
        body = REPORT_FILE.read_bytes()
        metadata = json.loads(METADATA_FILE.read_text(encoding="utf-8"))
        actual_hash = hashlib.sha256(body).hexdigest()
        if actual_hash != metadata["sha256"]:
            raise ValueError("The saved HTML has changed since its metadata was recorded.")
        html = body.decode("utf-8", errors="replace")
        passages = extract(html, metadata["source_url"])
        if not passages:
            raise ValueError("No text passages found in the HTML filing.")
        result = {
            "report": metadata,
            "passage_count": len(passages),
            "passages": passages,
        }
        OUTPUT_FILE.write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"Could not extract passages: {error}", file=sys.stderr)
        return 1
    print(f"Saved {len(passages):,} passages: {OUTPUT_FILE}")
    print("Each passage has its original report URL and, where possible, an HTML anchor.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
