"""A transparent keyword-retrieval baseline, not an AI answer generator.

Run after extraction: python3 search_passages.py "What does the report say about risks?"
"""

import csv
import json
import math
import re
import sys
from collections import Counter
from functools import lru_cache
from pathlib import Path

from extract_passages import OUTPUT_FILE


STOPWORDS = {
    "a", "about", "an", "and", "are", "as", "at", "be", "by", "does", "for",
    "from", "how", "in", "is", "it", "of", "on", "or", "report", "say", "the",
    "their", "this", "to", "was", "were", "what", "when", "where", "which", "who",
    "with",
}


def terms(text):
    """Keep English words and numbers; this baseline is not multilingual."""
    return [
        word for word in re.findall(r"[a-z0-9]+", text.lower())
        if len(word) > 1 and word not in STOPWORDS
    ]



WORD_FORMS = {
    "accrued": "accrue", "accruing": "accrue",
    "amortized": "amortize", "amortizing": "amortize",
    "capitalized": "capitalize", "capitalizing": "capitalize",
    "cyclical": "cyclic", "cyclicality": "cyclic", "cyclically": "cyclic",
    "depreciated": "depreciate", "depreciating": "depreciate",
    "earned": "earn", "earning": "earnings",
    "financed": "finance", "funded": "fund", "funding": "fund",
    "increased": "increase", "increasing": "increase",
    "decreased": "decrease", "decreasing": "decrease",
    "invested": "invest", "investing": "invest",
    "operated": "operate", "operating": "operate",
    "percent": "percentage",
    "provided": "provide", "providing": "provide",
    "purchased": "purchase", "purchasing": "purchase",
    "spent": "spend", "spending": "spend",
    "used": "use", "using": "use",
}
SINGULAR_EXCEPTIONS = {"earnings", "news", "sales", "series", "species", "yes"}


@lru_cache(maxsize=16384)
def word_form(word):
    if word in WORD_FORMS:
        return WORD_FORMS[word]
    if len(word) <= 3 or not word.isalpha() or word in SINGULAR_EXCEPTIONS:
        return word
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith(("ches", "shes", "sses", "xes", "zes")):
        return word[:-2]
    if word.endswith("s") and not word.endswith(("ss", "us", "is", "ics", "ous", "as")):
        return word[:-1]
    return word


def phrase_words(text):
    # Keep abbreviated phrases intact until they can be recognized as a group.
    text = text.lower().replace("&", " and ").replace("%", " percent ")
    return tuple(word_form(word) for word in re.findall(r"[a-z0-9]+|[;|\n]", text))


@lru_cache(maxsize=1)
def synonym_index():
    groups = {}
    path = Path(__file__).with_name("v2-同义词表.csv")
    with path.open(encoding="utf-8-sig", newline="") as file:
        for row in csv.DictReader(file):
            group = row["标准写法"]
            for text in (group, row["等价写法"]):
                variant = phrase_words(text)
                old_group = groups.setdefault(variant, group)
                if old_group != group:
                    raise ValueError(f"Synonym phrase appears in multiple groups: {text}")
    return groups, max(map(len, groups))


def _percent_margin(words_after):
    # A bare gross margin label is ambiguous when a directly attached value is a rate.
    value = []
    for token in words_after[:8]:
        if token in {";", "\n"}:
            break
        if token != "|":
            value.append(token)
    if value[:1] == ["was"]:
        value.pop(0)
    index = 0
    while index < len(value) and value[index].isdigit():
        index += 1
    return index > 0 and value[index:index + 1] == ["percentage"]


def retrieval_counts(text):
    """Count ordinary words and each spelling of a matched synonym group."""
    phrases, max_width = synonym_index()
    words = phrase_words(text)
    counts = Counter()
    offset = 0
    while offset < len(words):
        for width in range(min(max_width, len(words) - offset), 0, -1):
            variant = words[offset:offset + width]
            group = phrases.get(variant)
            if group is None:
                continue
            if variant == ("gross", "margin") and _percent_margin(words[offset + width:]):
                group = "gross margin percentage"
                variant += ("percentage",)
            counts[(group, variant)] += 1
            offset += width
            break
        else:
            word = words[offset]
            if word not in STOPWORDS and len(word) > 1:
                counts[(word, None)] += 1
            offset += 1
    return counts


def retrieval_keys(text):
    return {key for key, _ in retrieval_counts(text)}


def search(question, passages, limit=3):
    """Rank with BM25, keeping only the best score per synonym group."""
    query = retrieval_keys(question)
    if not query:
        return []

    token_counts = [retrieval_counts(passage["text"]) for passage in passages]
    document_frequency = Counter(
        feature for counts in token_counts for feature in counts if feature[0] in query
    )
    if not document_frequency:
        return []

    k1, b = 1.2, 0.75
    total = len(token_counts)
    lengths = [sum(counts.values()) for counts in token_counts]
    average_length = sum(lengths) / total
    weights = {
        feature: math.log1p((total - frequency + 0.5) / (frequency + 0.5))
        for feature, frequency in document_frequency.items()
    }
    ranked = []
    for passage, counts, length in zip(passages, token_counts, lengths):
        norm = k1 * (1 - b + b * length / average_length)
        best_scores = {}
        for feature, frequency in counts.items():
            group, _ = feature
            if feature in weights:
                score = weights[feature] * frequency * (k1 + 1) / (frequency + norm)
                best_scores[group] = max(score, best_scores.get(group, 0))
        score = math.fsum(best_scores.values())
        if score > 0:
            ranked.append((score, passage))
    ranked.sort(key=lambda item: item[0], reverse=True)
    return [passage for _, passage in ranked[:limit]]


def main():
    if len(sys.argv) != 2 or not sys.argv[1].strip():
        print('Usage: python3 search_passages.py "English question or keywords"', file=sys.stderr)
        return 2
    question = sys.argv[1]
    if not terms(question):
        print("This baseline needs English keywords; it cannot retrieve from a Chinese question yet.")
        return 0
    try:
        data = json.loads(OUTPUT_FILE.read_text(encoding="utf-8"))
        matches = search(question, data["passages"])
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"Could not search passages: {error}", file=sys.stderr)
        return 1

    if not matches:
        print("No keyword match found. This does not prove the report lacks an answer.")
        return 0
    print("Candidate evidence only. Check the original report before making a claim.\n")
    for passage in matches:
        preview = passage["text"][:300]
        if len(passage["text"]) > 300:
            preview += "…"
        print(f"{passage['id']}: {preview}\nSource: {passage['source_url']}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
