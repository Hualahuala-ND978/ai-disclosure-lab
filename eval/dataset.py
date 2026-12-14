"""Pinned FinanceBench inputs, stratified schedule and PDF text cache."""
import collections
import hashlib
import json
import os
import random
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
COMMIT = "cc39aeb4afdf33909ee1412188bf89035950c2eb"
BASE = f"https://raw.githubusercontent.com/patronus-ai/financebench/{COMMIT}/"
TREE = f"https://api.github.com/repos/patronus-ai/financebench/git/trees/{COMMIT}?recursive=1"
SEED = 20260317


def write_file(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_bytes(data)
    os.replace(temp, path)


def fetch(url):
    for attempt in range(6):
        try:
            with urlopen(url, timeout=100) as response:
                return response.read()
        except HTTPError as exc:
            if attempt == 5 or not (exc.code == 429 or 500 <= exc.code < 600):
                raise
            time.sleep(2 ** attempt)


def verified_file(name, tree):
    path = ROOT / name
    data = path.read_bytes() if path.exists() else fetch(BASE + quote(name))
    digest = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
    if digest != tree[name]:
        raise ValueError(f"Git blob mismatch: {name}")
    if not path.exists():
        write_file(path, data)
    return path


def prepare():
    index = DATA / "tree.json"
    if not index.exists():
        write_file(index, fetch(TREE))
    snapshot = json.loads(index.read_bytes())
    if snapshot["sha"] != COMMIT or snapshot.get("truncated"):
        raise ValueError("Wrong or incomplete FinanceBench tree")
    tree = {e["path"]: e["sha"] for e in snapshot["tree"]}
    def rows(part):
        path = verified_file(f"data/financebench_{part}.jsonl", tree)
        return [json.loads(s) for s in path.read_bytes().splitlines() if s.strip()]

    docs = {d["doc_name"]: d for d in rows("document_information")}
    groups = collections.defaultdict(list)
    for q in rows("open_source"):
        doc = docs[q["doc_name"]]
        if not q["evidence"] or not all(e["evidence_text_full_page"] and e["evidence_text"]
                                         and e["evidence_page_num"] is not None for e in q["evidence"]):
            raise ValueError("Missing evidence")
        q.update(doc_type=doc["doc_type"], fiscal_year=doc["doc_period"],
                 pdf_blob=tree["pdfs/" + q["doc_name"] + ".pdf"])
        groups[q["question_type"]].append(q)
    if sorted(map(len, groups.values())) != [50, 50, 50]:
        raise ValueError("Unexpected strata")
    rng = random.Random(SEED)
    bins = [groups[k] for k in sorted(groups)]
    for group in bins:
        rng.shuffle(group)
    order = []
    for offset in range(30):
        batch = [bins[(5 * offset + j) % 3].pop() for j in range(5)]
        rng.shuffle(batch)
        for row in batch:
            row["batch"] = offset + 1
            order.append(row)
    if len({r["financebench_id"] for r in order}) != 150:
        raise ValueError("Duplicate question IDs")
    write_file(DATA / "schedule.jsonl", "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in order).encode())
    return order


def read_pdf(row):
    from pypdf import PdfReader
    name = row["doc_name"] + ".pdf"
    if Path(name).name != name:
        raise ValueError("Invalid PDF name")
    cache = DATA / "pages" / (row["pdf_blob"] + ".json")
    if cache.exists():
        return json.loads(cache.read_bytes())
    rel = "pdfs/" + name
    path = verified_file(rel, {rel: row["pdf_blob"]})
    pdf = PdfReader(path)
    pages = [(page.extract_text() or "").strip() for page in pdf.pages]
    if not any(pages):
        raise ValueError(f"No PDF text: {name}")
    write_file(cache, json.dumps(pages, ensure_ascii=False).encode())
    return pages


def page_blocks(row):
    pages = {}
    for e in row["evidence"]:
        key = (e["doc_name"], e["evidence_page_num"])
        text = e["evidence_text_full_page"]
        if key in pages and pages[key] != text:
            raise ValueError(f"Conflicting full-page texts: {key}")
        pages[key] = text
    return [{"file": name + ".pdf", "page": number, "text": text}
            for (name, number), text in pages.items()]
