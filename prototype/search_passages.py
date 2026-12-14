"""A transparent keyword-retrieval baseline, not an AI answer generator.

Run after extraction: python3 search_passages.py "What does the report say about risks?"
"""

import json
import math
import re
import sys
from collections import Counter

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


def search(question, passages, limit=3):
    """Rank passages by shared terms, reducing the weight of very common words."""
    query = set(terms(question))
    if not query:
        return []

    token_counts = [Counter(terms(passage["text"])) for passage in passages]
    document_frequency = {
        word: sum(word in counts for counts in token_counts) for word in query
    }
    ranked = []
    total = len(passages)
    for passage, counts in zip(passages, token_counts):
        score = sum(
            (1 + math.log(counts[word]))
            * (1 + math.log((total + 1) / (document_frequency[word] + 1)))
            for word in query if counts[word]
        )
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
