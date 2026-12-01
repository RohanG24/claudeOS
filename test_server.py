"""End-to-end check of the MCP tools using the saved pages and a fake bCourses response.

Run with: python test_server.py
"""

import asyncio
import json
import os
from pathlib import Path

ROOT = Path(__file__).parent
os.environ["SCOUT_FIXTURE_DIR"] = str(ROOT / "fixtures")
os.environ["SCOUT_TODAY"] = "2026-11-30"
os.environ.pop("CANVAS_TOKEN", None)

import server  # noqa: E402


def test_sites_only_when_bcourses_is_down():
    out = server.get_upcoming_work(days=14)
    titles = {(i["course"], i["title"], i["due"]) for i in out["items"]}
    assert ("Data 8", "Lab 10", "2026-12-04") in titles
    assert ("CS 61A", "Lab 11 SQL Aggregation", "2026-12-02") in titles
    assert ("CS 61B", "Coding HW8: Sorting", "2026-12-09") in titles
    assert all(i["due"] >= "2026-11-30" for i in out["items"])
    assert any("bCourses unavailable" in w for w in out["warnings"])


def test_canvas_items_replace_matching_site_items():
    fake = [{
        "context_name": "COMPSCI 61A - LEC 001", "plannable_type": "assignment",
        "plannable": {"title": "Lab 11: SQL Aggregation", "due_at": "2026-12-03T06:59:00Z", "points_possible": 2},
        "submissions": {"submitted": False}, "html_url": "/courses/1/assignments/2",
    }]
    original = server._fetch_planner_items
    server._fetch_planner_items = lambda start, end: fake
    try:
        out = server.get_upcoming_work(days=14, course_filter="61A")
    finally:
        server._fetch_planner_items = original
    labs = [i for i in out["items"] if "Lab 11" in i["title"]]
    assert len(labs) == 1 and labs[0]["source"] == "bCourses", labs


def test_workload_groups_by_day():
    out = server.get_day_workload(days=7)
    assert out["days"][0]["date"] == "2026-11-30"
    dec4 = next(d for d in out["days"] if d["date"] == "2026-12-04")
    assert dec4["count"] >= 2 and dec4["est_hours"] > 0


def test_tools_are_registered():
    names = {t.name for t in asyncio.run(server.mcp.list_tools())}
    assert {"get_upcoming_work", "get_day_workload", "ping_canvas"} <= names


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
    print("all server tests passed")
    print(json.dumps(server.get_day_workload(days=7)["days"][:6], indent=1)[:2500])
