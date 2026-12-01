"""Study assistant MCP server.

Exposes tools to the Claude app (the "control center"):
  - Scout:   get_upcoming_work  - upcoming deadlines from bCourses (Canvas) and the class websites
  - Advisor: get_day_workload   - the same work grouped by day with an hours estimate, for planning
  - Health:  ping_canvas        - checks the Canvas token

Config (environment variables):
  CANVAS_BASE_URL    default https://bcourses.berkeley.edu
  CANVAS_TOKEN       personal access token from bCourses account settings (optional; sites still work without it)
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

from scout_sites import KEY_RE, PARSER_BY_HOST, _item_key

CANVAS_BASE_URL = os.environ.get("CANVAS_BASE_URL", "https://bcourses.berkeley.edu").rstrip("/")
CANVAS_TOKEN = os.environ.get("CANVAS_TOKEN", "")
LOCAL_TZ = ZoneInfo(os.environ.get("SCOUT_TZ", "America/Los_Angeles"))
ROOT = Path(__file__).parent
COURSES_FILE = Path(os.environ.get("COURSES_FILE", ROOT / "courses.txt"))
CACHE_DIR = Path(os.environ.get("SCOUT_CACHE_DIR", ROOT / ".cache"))
SITE_CACHE_HOURS = float(os.environ.get("SITE_CACHE_HOURS", "3"))
FIXTURE_DIR = os.environ.get("SCOUT_FIXTURE_DIR", "")
FIXTURE_BY_HOST = {"data8.org": "data8.html", "cs61a.org": "cs61a.html", "fa26.datastructur.es": "cs61b.html"}

mcp = FastMCP(
    "study-assistant",
    host=os.environ.get("HOST", "0.0.0.0"),
    port=int(os.environ.get("PORT", "8000")),
)

# Rough per-item effort guesses (hours) for the advisor's workload view. Heuristics, not measurements.
EFFORT_HOURS = {
    # Canvas plannable types
    "assignment": 2.0, "quiz": 1.0, "discussion_topic": 0.5, "planner_note": 0.25,
    # Course-site kinds, guessed from the title
    "project": 4.0, "homework": 2.0, "lab": 1.5, "checkpoint": 2.0, "survey": 0.25, "other": 1.0,
}


# ---------- dates and names ----------

def _today() -> date:
    pinned = os.environ.get("SCOUT_TODAY")
    return date.fromisoformat(pinned) if pinned else datetime.now(LOCAL_TZ).date()


def _parse_due(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _due_day(item: dict) -> date | None:
    value = item.get("due")
    if not value:
        return None
    if len(value) == 10:  # course-site items are plain dates
        return date.fromisoformat(value)
    return _parse_due(value).astimezone(LOCAL_TZ).date()


def _course_key(name: str) -> str:
    """'COMPSCI 61A - LEC 001' -> '61a', 'Data 8' -> '8', so Canvas and site names line up."""
    m = re.search(r"(\d+)([a-z]?)\b", name.lower())
    return (m.group(1) + m.group(2)) if m else name.lower()


# ---------- Canvas (bCourses) ----------

def _canvas_client() -> httpx.Client:
    if not CANVAS_TOKEN:
        raise RuntimeError("CANVAS_TOKEN is not set")
    return httpx.Client(
        base_url=f"{CANVAS_BASE_URL}/api/v1",
        headers={"Authorization": f"Bearer {CANVAS_TOKEN}"},
        timeout=20.0,
    )


def _fetch_planner_items(start: date, end: date) -> list[dict]:
    """Fetch planner items between two dates, following Canvas pagination."""
    items: list[dict] = []
    with _canvas_client() as client:
        url = "/planner/items"
        params: dict | None = {"start_date": start.isoformat(), "end_date": end.isoformat(), "per_page": 100}
        while url:
            resp = client.get(url, params=params)
            resp.raise_for_status()
            items.extend(resp.json())
            params = None  # the next link already carries the query string
            url = resp.links.get("next", {}).get("url")
            if url:
                url = url.replace(f"{CANVAS_BASE_URL}/api/v1", "")
    return items


def _trim(item: dict) -> dict | None:
    """Keep only the fields the assistant needs. Returns None for completed work."""
    subs = item.get("submissions") or {}
    if subs.get("submitted") or subs.get("graded") or subs.get("excused"):
        return None
    plannable = item.get("plannable") or {}
    html_url = item.get("html_url", "")
    return {
        "course": item.get("context_name", ""),
        "title": plannable.get("title", ""),
        "type": item.get("plannable_type", ""),
        "due": plannable.get("due_at") or item.get("plannable_date"),
        "points": plannable.get("points_possible"),
        "missing": bool(subs.get("missing")),
        "late": bool(subs.get("late")),
        "url": CANVAS_BASE_URL + html_url if html_url.startswith("/") else html_url,
        "source": "bCourses",
    }


def _canvas_items(start: date, end: date) -> tuple[list[dict], list[str]]:
    try:
        raw = _fetch_planner_items(start, end)
    except Exception as exc:  # bCourses down, bad token, or no token: keep going with the sites
        return [], [f"bCourses unavailable ({exc.__class__.__name__}: {str(exc)[:120]})"]
    items = [t for t in (_trim(i) for i in raw) if t is not None]
    return [{k: v for k, v in t.items() if v not in (None, False, "")} for t in items], []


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


# ---------- merge ----------

def _merge(canvas: list[dict], sites: list[dict]) -> list[dict]:
    """Drop course-site items that bCourses already lists (same course, assignment, and day)."""
    seen = set()
    for c in canvas:
        day = _due_day(c)
        if day and KEY_RE.search(c["title"]):
            seen.add((_course_key(c["course"]), _item_key(c["title"]), day))
    merged = list(canvas)
    for s_item in sites:
        if (_course_key(s_item["course"]), _item_key(s_item["title"]), _due_day(s_item)) not in seen:
            merged.append(s_item)
    return merged


def _collect(start: date, end: date, sources: str) -> tuple[list[dict], list[str]]:
    canvas, sites, warnings = [], [], []
    if sources in ("all", "canvas"):
        canvas, w = _canvas_items(start, end)
        warnings += w
    if sources in ("all", "sites"):
        # Class sites list the whole term with no submission status, so only today onward is used.
        sites, w = _site_items(max(start, _today()), end)
        warnings += w
    return _merge(canvas, sites), warnings


# ---------- tools ----------

@mcp.tool()
def get_upcoming_work(days: int = 14, course_filter: str = "", sources: str = "all") -> dict:
    """Scout: unsubmitted work due in the next N days, from bCourses and the class websites.

    Args:
        days: How many days ahead to look (1-60).
        course_filter: Optional case-insensitive substring of a course name, e.g. "61A".
        sources: "all" (default), "canvas", or "sites".

    Returns items sorted by due date. bCourses items include recently overdue work; class-site
    items start today because the sites don't show what was submitted. `warnings` lists any
    source that failed or was served from an old copy.
    """
    days = max(1, min(days, 60))
    today = _today()
    items, warnings = _collect(today - timedelta(days=7), today + timedelta(days=days), sources)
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

    Returns one entry per day with item count, estimated hours, and the items due, plus overdue
    bCourses items. Use this when the user asks what their day or week should look like.
    """
    days = max(1, min(days, 21))
    today = _today()
    end = today + timedelta(days=days - 1)
    items, warnings = _collect(today - timedelta(days=7), end, "all")

    by_day: dict[str, list[dict]] = defaultdict(list)
    overdue: list[dict] = []
    for t in items:
        day = _due_day(t)
        if day is None:
            continue
        if day < today:
            overdue.append(t)
        elif day <= end:
            by_day[day.isoformat()].append(t)

    plan = []
    for offset in range(days):
        d = (today + timedelta(days=offset)).isoformat()
        day_items = by_day.get(d, [])
        hours = sum(EFFORT_HOURS.get(i["type"], 1.0) for i in day_items)
        plan.append({"date": d, "count": len(day_items), "est_hours": hours, "items": day_items})

    return {
        "today": today.isoformat(),
        "overdue": overdue,
        "days": plan,
        "warnings": warnings,
        "note": "est_hours is a heuristic from item type, not a measured estimate.",
    }


@mcp.tool()
def ping_canvas() -> dict:
    """Check that the Canvas token and base URL work. Returns the signed-in user's name."""
    with _canvas_client() as client:
        resp = client.get("/users/self")
        resp.raise_for_status()
        me = resp.json()
    return {"ok": True, "name": me.get("name"), "base_url": CANVAS_BASE_URL}


if __name__ == "__main__":
    transport = os.environ.get("MCP_TRANSPORT", "stdio")
    mcp.run(transport="streamable-http" if transport == "streamable-http" else "stdio")
