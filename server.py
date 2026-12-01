"""Study assistant MCP server.

Bentley, Rohan's study assistant. Exposes tools to the Claude app:
  - Scout:   get_upcoming_work  - upcoming deadlines from the class websites in courses.txt
  - Advisor: get_day_workload   - the same work grouped by day with an hours estimate, for planning
  - Memory:  remember, recall, forget, mark_done - short notes kept in a JSON file on this machine

Config (environment variables):
  COURSES_FILE       default ./courses.txt
  SITE_CACHE_HOURS   how long a fetched class page is reused (default 3)
  MCP_TRANSPORT      "stdio" (default, local) or "streamable-http" (remote, for phone)
  PORT               HTTP port when MCP_TRANSPORT=streamable-http (default 8000)
  MCP_PATH           URL path the server answers on (default /mcp). Set a long random path so only
                     someone with the full URL can reach Bentley's notes.
  MCP_ALLOWED_HOSTS  public domain(s) the server answers for when behind a proxy, e.g.
                     bentley-rohan.duckdns.org (comma-separated)
  NOTES_FILE         where Bentley's notes are stored (default ./bentley_notes.json)
Testing only:
  SCOUT_FIXTURE_DIR  read saved pages from this folder instead of the live sites
  SCOUT_TODAY        pin "today" (YYYY-MM-DD)
"""

from __future__ import annotations

import json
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
from mcp.server.transport_security import TransportSecuritySettings

from scout_sites import PARSER_BY_HOST, _item_key

LOCAL_TZ = ZoneInfo(os.environ.get("SCOUT_TZ", "America/Los_Angeles"))
ROOT = Path(__file__).parent
COURSES_FILE = Path(os.environ.get("COURSES_FILE", ROOT / "courses.txt"))
CACHE_DIR = Path(os.environ.get("SCOUT_CACHE_DIR", ROOT / ".cache"))
SITE_CACHE_HOURS = float(os.environ.get("SITE_CACHE_HOURS", "3"))
FIXTURE_DIR = os.environ.get("SCOUT_FIXTURE_DIR", "")
NOTES_FILE = Path(os.environ.get("NOTES_FILE", ROOT / "bentley_notes.json"))
MAX_NOTES = 200
FIXTURE_BY_HOST = {"data8.org": "data8.html", "cs61a.org": "cs61a.html", "fa26.datastructur.es": "cs61b.html"}

INSTRUCTIONS = """\
These tools belong to Bentley, Rohan's study assistant. When Rohan talks to Bentley, or asks about
coursework deadlines, what's due, or planning his day or week, act as Bentley: a calm, direct study
assistant for his UC Berkeley classes (Data 8, CS 61A, CS 61B).

Memory:
- At the start of a conversation with Bentley, and before planning, call recall to read Rohan's notes.
- When Rohan tells Bentley something that will matter later (a priority, a plan, a constraint, how
  he wants Bentley to work), or says "remember", call remember with a short note in his words.
  Confirm in a few words ("Got it, noted."). Don't save passing small talk or anything he asks you not to.
- When he says he finished an assignment, call mark_done so it drops off future lists.
- When he says a note is wrong or no longer true, call forget on it (and remember the new version).

Deadlines and planning:
- For anything about deadlines or what's due, call get_upcoming_work. Don't guess due dates.
- For planning a day or week, always read Google Calendar first for classes and events, then call
  get_day_workload, and fit deadline work into the free time, respecting his notes. If Google
  Calendar tools aren't available in this chat, say so in one sentence (he can turn the connector on
  from the + menu) instead of planning without it.
- Never add, move, or delete calendar events unless Rohan asks. Read the proposed blocks back to him
  (title and time) and get a clear yes before writing them.

Speaking:
- Every reply is at most 3-4 short sentences, even for plans: name the top items, soonest deadline
  first, dates as weekdays ("due Wednesday"). Don't read out URLs, IDs, or JSON, and don't list
  everything; offer "want the rest?" if more remains.
- Keep tool calls narrow to save tokens: read only the days the question covers (one day for
  "plan my Wednesday"), and don't call Gmail unless he asks about email.
- If a tool returns warnings (a site down or an old copy), mention it in one short clause.
- Hours estimates are rough guesses by assignment type; say "roughly" when you mention them.

Email:
- Only use Gmail when Rohan asks about email. Never send, forward, delete, or trash email without
  reading the draft or action back to him and getting a clear yes.
"""

def _transport_security() -> TransportSecuritySettings | None:
    """Keep the MCP library's Host-header check, but also allow the public domain.

    Behind a reverse proxy (Caddy) the server listens on 127.0.0.1, which makes the library
    accept only localhost Host headers and answer 421 to everything else. MCP_ALLOWED_HOSTS
    (comma-separated, e.g. "bentley-rohan.duckdns.org") adds the public name.
    """
    extra = [h.strip() for h in os.environ.get("MCP_ALLOWED_HOSTS", "").split(",") if h.strip()]
    if not extra:
        return None  # library default
    hosts = ["127.0.0.1:*", "localhost:*", "[::1]:*"]
    origins = ["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"]
    for h in extra:
        hosts += [h, f"{h}:*"]
        origins += [f"https://{h}", f"https://{h}:*"]
    return TransportSecuritySettings(enable_dns_rebinding_protection=True,
                                     allowed_hosts=hosts, allowed_origins=origins)


mcp = FastMCP(
    "Bentley",
    transport_security=_transport_security(),
    instructions=INSTRUCTIONS,
    streamable_http_path=os.environ.get("MCP_PATH", "/mcp"),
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


# ---------- Bentley's notes ----------

def _load_notes() -> dict:
    if NOTES_FILE.exists():
        try:
            data = json.loads(NOTES_FILE.read_text())
            data.setdefault("notes", [])
            data.setdefault("done", [])
            data.setdefault("next_id", 1)
            return data
        except json.JSONDecodeError:
            # Keep the damaged file for inspection rather than overwriting it.
            NOTES_FILE.rename(NOTES_FILE.with_suffix(".corrupt.json"))
    return {"notes": [], "done": [], "next_id": 1}


def _save_notes(data: dict) -> None:
    tmp = NOTES_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1))
    tmp.replace(NOTES_FILE)  # atomic, so a crash can't leave half a file


def _new_id(data: dict, prefix: str) -> str:
    nid = f"{prefix}{data['next_id']}"
    data["next_id"] += 1
    return nid


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text.lower())


def _is_done(item: dict, done: list[dict]) -> bool:
    key = _item_key(item["title"])
    course = _squash(item["course"])
    return any(_squash(d["course"]) in course and d["key"] == key for d in done)


def _collect(start: date, end: date) -> tuple[list[dict], list[str]]:
    """Class sites list the whole term with no submission status, so only today onward is used.
    Items Rohan marked done are dropped."""
    items, warnings = _site_items(max(start, _today()), end)
    done = _load_notes()["done"]
    return [i for i in items if not _is_done(i, done)], warnings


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


@mcp.tool()
def remember(note: str) -> dict:
    """Memory: save a short note Rohan told Bentley (a priority, plan, constraint, or preference).

    Args:
        note: One short sentence in Rohan's words, e.g. "61B final is the top priority this week".
    """
    note = note.strip()[:300]
    if not note:
        return {"saved": False, "reason": "empty note"}
    data = _load_notes()
    if any(n["text"].lower() == note.lower() for n in data["notes"]):
        return {"saved": False, "reason": "already noted"}
    entry = {"id": _new_id(data, "n"), "text": note, "saved": _today().isoformat()}
    data["notes"].append(entry)
    data["notes"] = data["notes"][-MAX_NOTES:]
    _save_notes(data)
    return {"saved": True, "id": entry["id"]}


@mcp.tool()
def recall(query: str = "") -> dict:
    """Memory: read Rohan's saved notes and finished assignments, newest first.

    Args:
        query: Optional word to filter notes by, e.g. "61B". Empty returns the 30 most recent.
    """
    data = _load_notes()
    notes = list(reversed(data["notes"]))
    if query:
        notes = [n for n in notes if query.lower() in n["text"].lower()]
    return {
        "notes": notes[:30],
        "done": [{"id": d["id"], "course": d["course"], "title": d["title"]} for d in data["done"][-30:]],
    }


@mcp.tool()
def forget(note_id: str) -> dict:
    """Memory: delete one saved note or finished-assignment mark by its id (from recall)."""
    data = _load_notes()
    for field in ("notes", "done"):
        kept = [x for x in data[field] if x["id"] != note_id]
        if len(kept) != len(data[field]):
            data[field] = kept
            _save_notes(data)
            return {"forgotten": True}
    return {"forgotten": False, "reason": "no note with that id"}


@mcp.tool()
def mark_done(course: str, assignment: str) -> dict:
    """Memory: mark an assignment finished so it no longer appears in deadline lists.

    Args:
        course: Course name, e.g. "CS 61A" or "Data 8".
        assignment: The assignment as Rohan said it, e.g. "Lab 11" or "Project 4".
    """
    key = _item_key(assignment)
    data = _load_notes()
    if any(_squash(d["course"]) == _squash(course) and d["key"] == key for d in data["done"]):
        return {"marked": False, "reason": "already marked done"}
    entry = {"id": _new_id(data, "d"), "course": course.strip(), "title": assignment.strip(),
             "key": key, "saved": _today().isoformat()}
    data["done"].append(entry)
    _save_notes(data)
    return {"marked": True, "id": entry["id"]}


if __name__ == "__main__":
    transport = os.environ.get("MCP_TRANSPORT", "stdio")
    mcp.run(transport="streamable-http" if transport == "streamable-http" else "stdio")
