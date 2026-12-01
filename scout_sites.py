"""Parse Fall 2026 course websites into normalized deadline items.

Each parser takes raw HTML and returns a list of dicts:
    {"course": str, "title": str, "due": "YYYY-MM-DD", "source": str}

Dates on these sites omit the year, so we assume the Fall 2026 term (Aug-Dec 2026).
Times are not captured yet; only the due date is.
"""

from __future__ import annotations

import re
from datetime import datetime

from bs4 import BeautifulSoup

YEAR = 2026
WEEKDAY = r"(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)[a-z]*"
MONTHS = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*"

# "8/28", "12/4", "Wed 9/2", "Fri Dec 11", "Tue Sep 01", "Thu Aug 27"
DATE_RE = re.compile(
    rf"(?:{WEEKDAY},?\s+)?"
    rf"(?:(?P<m_num>\d{{1,2}})/(?P<d_num>\d{{1,2}})|(?P<m_name>{MONTHS})\s+(?P<d_name>\d{{1,2}}))"
)


def parse_date(text: str) -> str | None:
    """Turn a due-date fragment into YYYY-MM-DD, or None if it doesn't parse."""
    m = DATE_RE.search(text)
    if not m:
        return None
    if m.group("m_num"):
        month, day = int(m.group("m_num")), int(m.group("d_num"))
    else:
        month_str = m.group("m_name")[:3]
        month = datetime.strptime(month_str, "%b").month
        day = int(m.group("d_name"))
    try:
        return datetime(YEAR, month, day).date().isoformat()
    except ValueError:
        return None


def _flat_text(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style"]):
        tag.decompose()
    return soup.get_text(" ", strip=True)


# Matches "(due ...)" markers. Group 1 is the date fragment.
DUE_RE = re.compile(r"\(due\s+([^)]+?)\)")


def _items_from_due_markers(text: str, course: str, source: str) -> list[dict]:
    """Shared logic: every '(due X)' marker becomes an item.

    The title is the text between the previous marker or weekday cell and this marker.
    Titles are approximate because the page text is flattened from tables.
    """
    items = []
    prev_end = 0
    for m in DUE_RE.finditer(text):
        due = parse_date(m.group(1))
        segment = text[prev_end:m.start()]
        # Start the title after the last weekday-date cell, if one appears in the segment.
        cell_starts = list(re.finditer(rf"{WEEKDAY},?\s+(?:\d{{1,2}}/\d{{1,2}}|{MONTHS}\s+\d{{1,2}})", segment))
        if cell_starts:
            segment = segment[cell_starts[-1].end():]
        title = re.sub(r"\s+", " ", segment).strip(" ,:-")
        title = title[-80:].strip() or m.group(0)
        if due:
            items.append({"course": course, "title": title, "due": due, "source": source})
        prev_end = m.end()
    return items


def _items_from_cells(html: str, course: str, source: str) -> list[dict]:
    """Parse '(due X)' markers one element at a time, so table cells don't bleed into each other.

    Only the innermost element containing a marker is used, so nested <li>/<td> aren't double counted.
    """
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style"]):
        tag.decompose()
    candidates = []
    for el in soup.find_all(True):
        text = el.get_text(" ", strip=True)
        if "(due" not in text:
            continue
        has_child_marker = any("(due" in c.get_text(" ", strip=True) for c in el.find_all(True, recursive=False))
        if not has_child_marker:
            candidates.append(text)
    items = []
    for text in candidates:
        items.extend(_items_from_due_markers(text, course, source))
    # Remove duplicates that appear in more than one element.
    unique, seen = [], set()
    for item in items:
        key = (item["title"].lower(), item["due"])
        if key not in seen:
            seen.add(key)
            unique.append(item)
    return unique


def parse_data8(html: str, source: str = "https://data8.org/fa26/") -> list[dict]:
    return _items_from_cells(html, "Data 8", source)


def parse_cs61b(html: str, source: str = "https://fa26.datastructur.es/") -> list[dict]:
    return _items_from_cells(html, "CS 61B", source)


def parse_cs61a(html: str, source: str = "https://cs61a.org/fa26/") -> list[dict]:
    """CS 61A has an 'Upcoming' box plus the same '(due ...)' markers in the table.

    The 'Upcoming' box uses 'Due <date> <Type> <title>' and is the most reliable source for
    near-term work, so it's parsed first. Duplicates from the table are removed afterwards.
    """
    text = _flat_text(html)
    items = []
    upcoming = re.finditer(
        rf"Due\s+({WEEKDAY}\s+\d{{1,2}}/\d{{1,2}})\s+(Lab|Project|Homework|HW|Quiz|Exam)\s+([^()]+?)(?=\s+Due\s|\s*\(|$)",
        text,
    )
    for m in upcoming:
        due = parse_date(m.group(1))
        title = f"{m.group(2)} {m.group(3).strip()}"
        if due:
            items.append({"course": "CS 61A", "title": title, "due": due, "source": source})

    table_items = _items_from_due_markers(text, "CS 61A", source)
    seen = {(i["title"].lower(), i["due"]) for i in items}
    for item in table_items:
        key = (item["title"].lower(), item["due"])
        if key not in seen:
            items.append(item)
            seen.add(key)
    return items


PARSERS = {"data8": parse_data8, "cs61a": parse_cs61a, "cs61b": parse_cs61b}
