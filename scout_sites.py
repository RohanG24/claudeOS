"""Parse Fall 2026 course websites into normalized deadline items.

Each parser takes raw HTML and returns a list of dicts:
    {"course": str, "title": str, "due": "YYYY-MM-DD", "source": str}

Two kinds of deadline text are read:
  - schedule tables/lists with "(due 12/4)" style markers
  - announcement sentences like "Lab 10 ... is due on Friday, December 4 @ 5 PM"

Dates on these sites omit the year, so the Fall 2026 term is assumed. Times are not captured.
"""

from __future__ import annotations

import re
from datetime import datetime

from bs4 import BeautifulSoup

YEAR = 2026
WEEKDAY = r"(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)[a-z]*"
MONTHS = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*"
DATE_PATTERN = (
    rf"(?:{WEEKDAY},?\s+)?"
    rf"(?:(?P<m_num>\d{{1,2}})/(?P<d_num>\d{{1,2}})(?!\d)|(?P<m_name>{MONTHS})\.?\s+(?P<d_name>\d{{1,2}})(?!\d))"
)
DATE_RE = re.compile(DATE_PATTERN)

# Words that start an assignment title. Order matters: longer phrases first.
TYPE_WORDS = (
    r"Signups|Design Project|Mini Project|Coding HW|Theory HW|Homework|HW|Project|Proj|Lab|Quiz|"
    r"Checkpoint|Survey|Final Exam|Midterm|Exam|Ants|Cats|Hog|Animator|Scheme|Finale"
)
TYPE_START_RE = re.compile(rf"\b(?:{TYPE_WORDS})\b", re.IGNORECASE)
KEY_RE = re.compile(r"\b(lab|homework|hw|project|proj|quiz|survey|checkpoint)\s*0*(\d+[a-z]?)\b", re.IGNORECASE)


def parse_date(text: str) -> str | None:
    """Turn a due-date fragment into YYYY-MM-DD, or None if it doesn't parse."""
    m = DATE_RE.search(text)
    if not m:
        return None
    if m.group("m_num"):
        month, day = int(m.group("m_num")), int(m.group("d_num"))
    else:
        month = datetime.strptime(m.group("m_name")[:3], "%b").month
        day = int(m.group("d_name"))
    try:
        return datetime(YEAR, month, day).date().isoformat()
    except ValueError:
        return None


def _soup(html: str) -> BeautifulSoup:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "nav", "header", "footer"]):
        tag.decompose()
    return soup


def _clean_title(segment: str) -> str:
    """Start the title at the right assignment keyword and drop filler words.

    Table cells often hold several entries ("Lecture 38 ... QUIZ 8 SQL Lab 11 SQL Aggregation"),
    so the last *numbered* keyword wins. Without a number, the first keyword is used, so
    "Project 4 Animator" isn't cut down to "Animator".
    """
    numbered = [m for m in TYPE_START_RE.finditer(segment) if re.match(r"\s*[:#]?\s*\d", segment[m.end():])]
    week = list(re.finditer(r"\bWeek\s+\d+\s+Survey\b", segment, re.IGNORECASE))
    if week:
        segment = segment[week[-1].start():]
    elif numbered:
        segment = segment[numbered[-1].start():]
    else:
        first = TYPE_START_RE.search(segment)
        if first:
            # Keep one word of context before an unnumbered keyword ("The Animator project" -> "Animator project").
            before = segment[:first.start()].split()
            prefix = before[-1] if before and before[-1][0].isupper() and before[-1].lower() not in {"the", "a", "an"} else ""
            segment = (prefix + " " + segment[first.start():]).strip()
    segment = re.split(r"\s+(?:is|are|will|must|has been|have been)\b", segment, maxsplit=1)[0]
    segment = re.sub(r"\((?:Slides|Examples|\d+ points?)\)", "", segment, flags=re.IGNORECASE)
    segment = re.sub(r"\s+", " ", segment).strip(" ,:-!")
    return segment[:80].strip()


def _item_key(title: str) -> str:
    m = KEY_RE.search(title)
    if not m:
        return title.lower()
    kind = m.group(1).lower()
    kind = {"hw": "homework", "proj": "project"}.get(kind, kind)
    return f"{kind} {m.group(2).lower()}"


def _blocks(soup: BeautifulSoup, needle: str) -> list[str]:
    """Text of the innermost table cells / list items / paragraphs that contain `needle`."""
    out = []
    for el in soup.find_all(["td", "li", "p"]):
        text = el.get_text(" ", strip=True)
        if needle.lower() not in text.lower():
            continue
        if any(needle.lower() in c.get_text(" ", strip=True).lower() for c in el.find_all(["td", "li", "p"])):
            continue
        out.append(text)
    return out


PAREN_DUE_RE = re.compile(r"\((?:[^()]*?\b)?due\s+([^),]+)[^)]*\)", re.IGNORECASE)
SENTENCE_DUE_RE = re.compile(
    rf"(?P<title>[^.!?]*?)\b(?:is|are)?\s*due\s+(?:on\s+|by\s+)?(?:next\s+)?(?P<date>{DATE_PATTERN})",
    re.IGNORECASE,
)


INNER_DUE_RE = re.compile(rf"(?P<label>[A-Za-z][A-Za-z ]*?)?\s*\bdue\s+(?P<date>{DATE_PATTERN})", re.IGNORECASE)


def _schedule_items(soup: BeautifulSoup, course: str, source: str) -> list[dict]:
    items = []
    for text in _blocks(soup, "due"):
        prev_end = 0
        for paren in re.finditer(r"\(([^()]*\bdue\b[^()]*)\)", text, re.IGNORECASE):
            base = _clean_title(text[prev_end:paren.start()]) or "Untitled deadline (see course site)"
            for m in INNER_DUE_RE.finditer(paren.group(1)):
                due = parse_date(m.group("date"))
                label = (m.group("label") or "").strip()
                title = base
                if label and label.lower() not in {"entire project", "project"}:
                    title = f"{base} {label.lower()}"
                if due:
                    items.append({"course": course, "title": title, "due": due, "source": source})
            prev_end = paren.end()
    return items


def _announcement_items(soup: BeautifulSoup, course: str, source: str) -> list[dict]:
    items = []
    for text in _blocks(soup, "due"):
        if re.search(r"\([^()]*\bdue\b[^()]*\)", text, re.IGNORECASE):
            continue  # schedule cells with "(... due ...)" are handled separately
        for m in SENTENCE_DUE_RE.finditer(text):
            due = parse_date(m.group("date"))
            title = _clean_title(m.group("title"))
            if due and title and TYPE_START_RE.search(title):
                items.append({"course": course, "title": title, "due": due, "source": source})
    return items


GENERIC_WORDS = {"project", "homework", "lab", "quiz", "survey", "the", "and", "for", "due", "week"}


def _words(title: str) -> set[str]:
    return {w for w in re.findall(r"[a-z]{4,}", title.lower()) if w not in GENERIC_WORDS} | (
        {"checkpoint"} if "checkpoint" in title.lower() else set()
    )


def _dedupe(items: list[dict]) -> list[dict]:
    """One item per assignment and due date, keeping the most descriptive title."""
    kept: list[dict] = []
    for item in items:
        key = _item_key(item["title"])
        match = None
        for other in kept:
            if other["due"] != item["due"]:
                continue
            other_key = _item_key(other["title"])
            same_numbered = key == other_key
            unnumbered = not KEY_RE.search(item["title"]) or not KEY_RE.search(other["title"])
            survey_pair = "survey" in key and "survey" in other_key
            if same_numbered or survey_pair or (unnumbered and _words(item["title"]) & _words(other["title"])):
                match = other
                break
        if match is None:
            kept.append(dict(item))
        elif re.search(r"\d", item["title"]) and (
            len(item["title"]) > len(match["title"]) or not re.search(r"\d", match["title"])
        ):
            match["title"] = item["title"]
    return kept


def _parse(html: str, course: str, source: str) -> list[dict]:
    soup = _soup(html)
    return _dedupe(_schedule_items(soup, course, source) + _announcement_items(soup, course, source))


def parse_data8(html: str, source: str = "https://data8.org/fa26/") -> list[dict]:
    return _parse(html, "Data 8", source)


def parse_cs61a(html: str, source: str = "https://cs61a.org/fa26/") -> list[dict]:
    return _parse(html, "CS 61A", source)


def parse_cs61b(html: str, source: str = "https://fa26.datastructur.es/") -> list[dict]:
    return _parse(html, "CS 61B", source)


PARSERS = {"data8": parse_data8, "cs61a": parse_cs61a, "cs61b": parse_cs61b}

# Map course-site hostnames to parsers, so courses.txt can drive which parser runs.
PARSER_BY_HOST = {
    "data8.org": parse_data8,
    "cs61a.org": parse_cs61a,
    "fa26.datastructur.es": parse_cs61b,
}
