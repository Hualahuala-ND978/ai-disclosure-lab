"""Classify low-information filing fragments before retrieval ranking."""

import re


_EXHIBIT_NUMBER = re.compile(
    r"^(?:exhibit\s+)?[*#]?\s*\d{1,2}\s*(?:\|\s*)?\.\s*\d{1,3}[*#†‡]*(?=\s|\|)",
    re.IGNORECASE,
)
_EXHIBIT_REFERENCE = re.compile(
    r"\b(?:incorporated(?:\s+herein)?\s+by\s+reference|(?:filed|furnished)\s+herewith)\b",
    re.IGNORECASE,
)
_FORM = re.compile(r"\b(?:(?:form )?10 k|annual report)\b")
_NAVIGATION = re.compile(r"\b(?:table of contents|continued)\b")
_YEAR = re.compile(r"\b(?:19|20)\d{2}\b")
_MONTH = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_PERIOD_VALUE = re.compile(
    rf"(?:(?:{_MONTH})\.?\s+\d{{1,2}},?\s+)?(?:19|20)\d{{2}}", re.IGNORECASE,
)
_PERIOD_LABEL = re.compile(
    rf"(?:(?:fiscal\s+)?years?(?:\s+ended)?|(?:three|six|nine|twelve)\s+months\s+ended|as\s+of)"
    rf"(?:\s+{_MONTH}\.?\s+\d{{1,2}},?(?:\s+(?:19|20)\d{{2}})?)?",
    re.IGNORECASE,
)
_UNIT_LABEL = re.compile(
    r"(?:amounts?\s+)?(?:dollars?\s+)?in\s+(?:(?:u\.?s\.?\s+)?dollars?\s+|usd\s+)?"
    r"(?:thousands|millions|billions)(?:\s*,?\s*except\s+(?:for\s+)?(?:per[- ]share(?:\s+(?:data|amounts))?|percentages))?",
    re.IGNORECASE,
)
_GENERIC_COLUMN = re.compile(
    r"(?:item|description|amounts?|units?|periods?|page|notes?|reference|percentage(?:\s+change)?)(?:\s+no\.?)?",
    re.IGNORECASE,
)
_NUMBER_FRAGMENT = re.compile(r"[\d\s.,%$€£¥+\-−–—():*†‡]+")
_AMOUNT = re.compile(r"[$€£¥]?\s*[\(−\-+]?\s*\d[\d,]*(?:\.\d+)?\s*[%\)]?")
_COMPANY_SUFFIX = re.compile(
    r"(?:\s+(?:and|co|company|corp|corporation|inc|incorporated|limited|ltd|llc|plc|group))+$"
)
_INVISIBLE = str.maketrans("", "", "\u200b\u200c\u200d\ufeff")


def _words(text):
    return " ".join(re.findall(r"[a-z0-9]+", text.lower().replace("&", " and ")))


def _is_page_furniture(text, company, has_data_row):
    words = _words(text)
    name = _COMPANY_SUFFIX.sub("", _words(company))
    report_marker = bool(_FORM.search(words))
    if has_data_row and not report_marker and "page" not in words.split():
        return False
    if re.search(r"\d[.,]\d|[%$€£¥]", text):
        return False
    matched_company = False
    if name:
        suffix = r"(?: (?:and|co|company|corp|corporation|inc|incorporated|limited|ltd|llc|plc|group|subsidiaries))*"
        words, matches = re.subn(rf"\b{re.escape(name)}\b{suffix}", "", words, count=1)
        matched_company = bool(matches)
    if not matched_company and not report_marker:
        return False
    words = _FORM.sub("", words)
    words = _YEAR.sub("", words)
    words = " ".join(_NAVIGATION.sub("", words).split())
    return re.fullmatch(r"(?:(?:page )?(?:\d{1,3}|[ivx]{1,6}))?", words) is not None


def _is_header_cell(cell):
    cell = cell.strip(" ()[]:")
    return any(pattern.fullmatch(cell) for pattern in (
        _PERIOD_VALUE, _PERIOD_LABEL, _UNIT_LABEL, _GENERIC_COLUMN
    ))


def passage_exclusion_reason(passage, company=""):
    """Return the first matching rule number, or None for a ranking candidate."""
    text = passage["text"].translate(_INVISIBLE).strip()
    cells = [cell.strip() for cell in text.split("|") if cell.strip()]
    later_values = [cell for cell in cells[1:] if _AMOUNT.fullmatch(cell) and not _PERIOD_VALUE.fullmatch(cell)]
    has_data_row = bool(
        len(cells) > 1
        and later_values
        and (
            _PERIOD_VALUE.fullmatch(cells[0])
            or (re.search(r"[A-Za-z]", cells[0]) and not _is_header_cell(cells[0]))
        )
    )
    if _is_page_furniture(text, company, has_data_row):
        return 1
    if _EXHIBIT_NUMBER.match(text) and _EXHIBIT_REFERENCE.search(text):
        return 2
    if has_data_row:
        return None
    if cells and all(_is_header_cell(cell) for cell in cells):
        return 3
    if not cells or all(_NUMBER_FRAGMENT.fullmatch(cell) for cell in cells):
        in_data_table = passage.get("table_id") and (
            passage.get("table_heading") or (passage.get("table_periods") and passage.get("table_units"))
        )
        # Multiple amount cells may be unlabeled subtotals even without parser metadata.
        if not in_data_table and sum(bool(_AMOUNT.fullmatch(cell)) for cell in cells) < 2:
            return 3
    return None
