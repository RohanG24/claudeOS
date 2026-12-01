"""Run with: python -m pytest test_scout_sites.py   (or: python test_scout_sites.py)

Checks each parser against the saved Fall 2026 fixtures. The minimum counts are loose on
purpose: they catch a broken parser, not every title wording change.
"""

from pathlib import Path

from scout_sites import PARSERS, parse_date

FIXTURES = Path(__file__).parent / "fixtures"
MIN_ITEMS = {"data8": 15, "cs61a": 20, "cs61b": 20}


def _load(name: str) -> str:
    return (FIXTURES / f"{name}.html").read_text(encoding="utf-8", errors="ignore")


def test_parse_date_formats():
    assert parse_date("8/28") == "2026-08-28"
    assert parse_date("Wed 9/2") == "2026-09-02"
    assert parse_date("Fri Dec 11") == "2026-12-11"
    assert parse_date("Tue Sep 08") == "2026-09-08"
    assert parse_date("not a date") is None


def test_each_site_yields_dated_items():
    for name, parse in PARSERS.items():
        items = parse(_load(name))
        assert len(items) >= MIN_ITEMS[name], f"{name}: only {len(items)} items"
        for item in items:
            assert item["due"].startswith("2026-"), item
            assert item["title"], item


if __name__ == "__main__":
    test_parse_date_formats()
    test_each_site_yields_dated_items()
    print("all scout_sites tests passed")
