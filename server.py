"""Study assistant MCP server.

Exposes two groups of tools to the Claude app:
  - Scout: pulls upcoming assignments from Canvas (bCourses) and returns a
    trimmed, token-light summary.
  - Advisor: buckets that work into days with a workload estimate so the chat
    model can plan the day without re-reading raw data.

Config (environment variables):
  CANVAS_BASE_URL   default https://bcourses.berkeley.edu
  CANVAS_TOKEN      personal access token generated in bCourses account settings
  MCP_TRANSPORT     "stdio" (default, local) or "streamable-http" (remote, for phone)
  PORT              HTTP port when MCP_TRANSPORT=streamable-http (default 8000)
"""

from __future__ import annotations

import os
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

import httpx
from mcp.server.fastmcp import FastMCP

CANVAS_BASE_URL = os.environ.get("CANVAS_BASE_URL", "https://bcourses.berkeley.edu").rstrip("/")
CANVAS_TOKEN = os.environ.get("CANVAS_TOKEN", "")

mcp = FastMCP(
    "study-assistant",
    host=os.environ.get("HOST", "0.0.0.0"),
    port=int(os.environ.get("PORT", "8000")),
)

# Rough per-item effort guesses (hours) used only for the advisor's workload view.
# These are heuristics, not measurements; the chat model should say so if it reports them.
EFFORT_HOURS = {"assignment": 2.0, "quiz": 1.0, "discussion_topic": 0.5, "planner_note": 0.25}


def _canvas_client() -> httpx.Client:
    if not CANVAS_TOKEN:
        raise RuntimeError("CANVAS_TOKEN is not set. Generate a token in bCourses account settings.")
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
        params: dict | None = {
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "per_page": 100,
        }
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
    due = plannable.get("due_at") or item.get("plannable_date")
    kind = item.get("plannable_type", "")
    return {
        "course": item.get("context_name", ""),
        "title": plannable.get("title", ""),
        "type": kind,
        "due": due,
        "points": plannable.get("points_possible"),
        "missing": bool(subs.get("missing")),
        "late": bool(subs.get("late")),
        "url": CANVAS_BASE_URL + item["html_url"] if item.get("html_url", "").startswith("/") else item.get("html_url", ""),
    }


def _parse_due(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


@mcp.tool()
def get_upcoming_work(days: int = 14, course_filter: str = "") -> dict:
    """Scout: list unsubmitted assignments, quizzes and discussions due in the next N days from bCourses.

    Args:
        days: How many days ahead to look (1-60).
        course_filter: Optional case-insensitive substring to match course names, e.g. "CS 61A".

    Returns a compact list sorted by due date. Overdue unsubmitted work is included and flagged.
    """
    days = max(1, min(days, 60))
    today = datetime.now(timezone.utc).date()
    start = today - timedelta(days=7)  # include recently overdue work
    end = today + timedelta(days=days)

    raw = _fetch_planner_items(start, end)
    trimmed = [t for t in (_trim(i) for i in raw) if t is not None]
    if course_filter:
        needle = course_filter.lower()
        trimmed = [t for t in trimmed if needle in t["course"].lower()]

    trimmed.sort(key=lambda t: t["due"] or "9999")
    return {"count": len(trimmed), "items": trimmed}


@mcp.tool()
def get_day_workload(days: int = 7) -> dict:
    """Advisor: group upcoming work by day with a rough hours estimate, for planning.

    Args:
        days: Number of days to plan across (1-21), starting today.

    Returns one entry per day with item count, estimated hours, and the items due. Use this
    when the user asks what their day or week should look like. Estimates are heuristics.
    """
    days = max(1, min(days, 21))
    today = datetime.now(timezone.utc).date()
    end = today + timedelta(days=days)

    raw = _fetch_planner_items(today - timedelta(days=7), end)
    trimmed = [t for t in (_trim(i) for i in raw) if t is not None]

    by_day: dict[str, list[dict]] = defaultdict(list)
    overdue: list[dict] = []
    for t in trimmed:
        due = _parse_due(t["due"])
        if due is None:
            continue
        due_day = due.astimezone().date()  # server local time
        if due_day < today:
            overdue.append(t)
        elif due_day <= end:
            by_day[due_day.isoformat()].append(t)

    plan = []
    for offset in range(days):
        d = (today + timedelta(days=offset)).isoformat()
        items = by_day.get(d, [])
        hours = sum(EFFORT_HOURS.get(i["type"], 1.0) for i in items)
        plan.append({"date": d, "count": len(items), "est_hours": hours, "items": items})

    return {
        "overdue": overdue,
        "days": plan,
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
