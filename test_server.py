"""End-to-end check of the MCP tools using the saved class pages.

Run with: python test_server.py
"""

import asyncio
import os
from pathlib import Path

ROOT = Path(__file__).parent
os.environ["SCOUT_FIXTURE_DIR"] = str(ROOT / "fixtures")
os.environ["SCOUT_TODAY"] = "2026-11-30"

import server  # noqa: E402


def test_upcoming_work_from_sites():
    out = server.get_upcoming_work(days=14)
    titles = {(i["course"], i["title"], i["due"]) for i in out["items"]}
    assert ("Data 8", "Lab 10", "2026-12-04") in titles
    assert ("CS 61A", "Lab 11 SQL Aggregation", "2026-12-02") in titles
    assert ("CS 61B", "Coding HW8: Sorting", "2026-12-09") in titles
    assert all(i["due"] >= "2026-11-30" for i in out["items"])
    assert out["warnings"] == []


def test_course_filter():
    out = server.get_upcoming_work(days=14, course_filter="61a")
    assert out["items"] and all(i["course"] == "CS 61A" for i in out["items"])


def test_workload_groups_by_day():
    out = server.get_day_workload(days=7)
    assert out["days"][0]["date"] == "2026-11-30"
    dec4 = next(d for d in out["days"] if d["date"] == "2026-12-04")
    assert dec4["count"] >= 2 and dec4["est_hours"] > 0


def test_tools_are_registered():
    names = {t.name for t in asyncio.run(server.mcp.list_tools())}
    assert names == {"get_upcoming_work", "get_day_workload"}


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
    print("all server tests passed")
