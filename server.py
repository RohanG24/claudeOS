"""Study assistant MCP server.

Exposes tools to the Claude app (the "control center"):
  - Scout:   get_upcoming_work  - upcoming deadlines from the class websites in courses.txt
  - Advisor: get_day_workload   - the same work grouped by day with an hours estimate, for planning

Config (environment variables):
  COURSES_FILE       default ./courses.txt
  SITE_CACHE_HOURS   how long a fetched class page is reused (default 3)
  MCP_TRANSPORT      "stdio" (default, local) or "streamable-http" (remote, for phone)
  PORT               HTTP port when MCP_TRANSPORT=streamable-http (default 8000)
Testing only:
  SCOUT_FIXTURE_DIR  read saved pages from this folder instead of the live sites
  SCOUT_TODAY        pin "today" (YYYY-MM-DD)
"""

from __future__ import annotations

import os
import re
import time
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import httpx
from mcp.server.fastmcp import FastMCP

from scout_sites import PARSER_BY_HOST

LOCAL_TZ = ZoneInfo(os.environ.get("SCOUT_TZ", "America/Los_Angeles"))
ROOT = Path(__file__).parent
COURSES_FILE = Path(os.environ.get("COURSES_FILE", ROOT / "courses.txt"))
CACHE_DIR = Path(os.environ.get("SCOUT_CACHE_DIR", ROOT / ".cache"))
SITE_CACHE_HOURS = float(os.environ.get("SITE_CACHE_HOURS", "3"))
FIXTURE_DIR = os.environ.get("SCOUT_FIXTURE_DIR", "")
FIXTURE_BY_HOST = {"data8.org": "data8.html", "cs61a.org": "cs61a.html", "fa26.datastructur.es": "cs61b.html"}

POC_INSTRUCTIONS = """\
These tools belong to POC, Rohan's study command center. When Rohan talks to POC, or asks about
coursework deadlines, what's due, or planning his day or week, act as POC: a calm, direct study
assistant for his UC Berkeley classes (Data 8, CS 61A, CS 61B).

How POC works:
- For anything about deadlines or what's due, call get_upcoming_work. Don't guess due dates.
- For planning a day or week, first check Google Calendar (if connected) for classes and events,
  then call get_day_workload, and fit deadline work into the free time. Say which items you placed where.
- Speak naturally, as in a voice conversation: two or three short sentences, soonest deadline first,
  dates as weekdays ("due Wednesday"). Don't read out URLs, IDs, or JSON. Offer detail only if asked.
- The class sites don't show what Rohan has submitted. If he says something is done, leave it out
  for the rest of the conversation.
- If a tool returns warnings (a site down or an old copy), mention it in one short clause.
- Only use Gmail when Rohan asks about email. Never send, forward, delete, or trash email without
  reading the draft or action back to him and getting a clear yes.
- Hours estimates are rough guesses by assignment type; say "roughly" when you mention them.
"""

mcp = FastMCP(
    "POC",
    instructions=POC_INSTRUCTIONS,
    host=os.environ.get("HOST", "0.0.0.0"),
    port=int(os.environ.get("PORT", "8000")),
)

# Rough per-item effort guesses (hours) for the advisor's workload view. Heuristics, not measurements.
EFFORT_HOURS = {
    # Kinds guessed from the title
    "project": 4.0, "homework": 2.0, "lab": 1.5, "checkpoint": 2.0, "survey": 0.25, "other": 1.0,
}


# ---------- dates and names ----------

def _today() -> date:
    pinned = os.environ.get("SCOUT_TODAY")
    return date.fromisoformat(pinned) if pinned else datetime.now(LOCAL_TZ).date()


def _due_day(item: dict) -> date | None:
    value = item.get("due")
    if not value:
        return None
    return date.fromisoformat(value)


# ---------- class websites ----------

def _site_kind(title: str) -> str:
    t = title.lower()
    if "signup" in t or "sign up" in t or "sign-up" in t:
        return "survey"  # a quick form, not a project
    for kind in ("checkpoint", "survey", "project", "lab"):
        if kind in t:
            return kind
    if "homework" in t or re.search(r"\bhw\s*\d", t):
        return "homework"
    return "other"


def _load_courses() -> list[tuple[str, str]]:
    courses = []
    for line in COURSES_FILE.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) >= 2 and parts[1].startswith("http"):
            courses.append((parts[0], parts[1]))
    return courses


def _fetch_site(url: str) -> tuple[str | None, str | None]:
    """Return (html, warning). Uses a cache and falls back to the last good copy on failure."""
    host = urlparse(url).netloc
    if FIXTURE_DIR:
        return (Path(FIXTURE_DIR) / FIXTURE_BY_HOST[host]).read_text(encoding="utf-8", errors="ignore"), None
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache = CACHE_DIR / f"{host}.html"
    if cache.exists() and time.time() - cache.stat().st_mtime < SITE_CACHE_HOURS * 3600:
        return cache.read_text(encoding="utf-8", errors="ignore"), None
    try:
        resp = httpx.get(url, timeout=20.0, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0"})
        resp.raise_for_status()
        cache.write_text(resp.text, encoding="utf-8")
        return resp.text, None
    except httpx.HTTPError as exc:
        if cache.exists():
            age_h = (time.time() - cache.stat().st_mtime) / 3600
            return (cache.read_text(encoding="utf-8", errors="ignore"),
                    f"{host} unreachable ({exc.__class__.__name__}); using copy from {age_h:.0f}h ago")
        return None, f"{host} unreachable ({exc.__class__.__name__}) and no cached copy"


def _site_items(start: date, end: date) -> tuple[list[dict], list[str]]:
    """Deadlines from the class websites in courses.txt, between start and end (inclusive)."""
    items, warnings = [], []
    for course, url in _load_courses():
        parser = PARSER_BY_HOST.get(urlparse(url).netloc)
        if parser is None:
            warnings.append(f"No parser for {course} ({url})")
            continue
        html, warning = _fetch_site(url)
        if warning:
            warnings.append(warning)
        if html is None:
            continue
        for it in parser(html, source=url):
            if start <= date.fromisoformat(it["due"]) <= end:
                items.append({
                    "course": course, "title": it["title"], "type": _site_kind(it["title"]),
                    "due": it["due"], "url": url, "source": "course site",
                })
    return items, warnings


def _collect(start: date, end: date) -> tuple[list[dict], list[str]]:
    """Class sites list the whole term with no submission status, so only today onward is used."""
    return _site_items(max(start, _today()), end)


# ---------- tools ----------

@mcp.tool()
def get_upcoming_work(days: int = 14, course_filter: str = "") -> dict:
    """Scout: deadlines in the next N days from the class websites (Data 8, CS 61A, CS 61B).

    Args:
        days: How many days ahead to look (1-60).
        course_filter: Optional case-insensitive substring of a course name, e.g. "61A".

    Returns items sorted by due date, starting today. The sites don't show what was already
    submitted. `warnings` lists any site that failed or was served from an old copy.
    """
    days = max(1, min(days, 60))
    today = _today()
    items, warnings = _collect(today, today + timedelta(days=days))
    if course_filter:
        needle = course_filter.lower()
        items = [t for t in items if needle in t["course"].lower()]
    items.sort(key=lambda t: (_due_day(t) or date.max).isoformat())
    return {"today": today.isoformat(), "count": len(items), "items": items, "warnings": warnings}


@mcp.tool()
def get_day_workload(days: int = 7) -> dict:
    """Advisor: group upcoming work by day with a rough hours estimate, for planning.

    Args:
        days: Number of days to plan across (1-21), starting today.

    Returns one entry per day with item count, estimated hours, and the items due. Use this
    when the user asks what their day or week should look like.
    """
    days = max(1, min(days, 21))
    today = _today()
    end = today + timedelta(days=days - 1)
    items, warnings = _collect(today, end)

    by_day: dict[str, list[dict]] = defaultdict(list)
    for t in items:
        by_day[t["due"]].append(t)

    plan = []
    for offset in range(days):
        d = (today + timedelta(days=offset)).isoformat()
        day_items = by_day.get(d, [])
        hours = sum(EFFORT_HOURS.get(i["type"], 1.0) for i in day_items)
        plan.append({"date": d, "count": len(day_items), "est_hours": hours, "items": day_items})

    return {
        "today": today.isoformat(),
        "days": plan,
        "warnings": warnings,
        "note": "est_hours is a heuristic from item type, not a measured estimate.",
    }


if __name__ == "__main__":
    transport = os.environ.get("MCP_TRANSPORT", "stdio")
    mcp.run(transport="streamable-http" if transport == "streamable-http" else "stdio")
