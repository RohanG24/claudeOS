# claudeOS: study assistant (MCP)

An MCP server the Claude app uses as a control center for coursework.

- **Scout:** `get_upcoming_work(days, course_filter)` returns upcoming deadlines from the class websites in `courses.txt`, sorted by due date.
- **Advisor:** `get_day_workload(days)` groups that work by day with a rough hours estimate. The model in the Claude app does the planning.
If a class site is down, the scout uses the last saved copy and says how old that copy is. No logins or tokens are needed, since all three sites are public.

## Files

| File | What it is |
|---|---|
| `server.py` | The MCP server and tools |
| `scout_sites.py` | Parsers for the Data 8, CS 61A, and CS 61B sites |
| `courses.txt` | Class websites the scout reads |
| `fixtures/` | Saved copies of the class pages, used by the tests |
| `test_scout_sites.py`, `test_server.py` | Tests that run against the saved pages, with no network needed |

## Run locally

```bash
pip install -r requirements.txt
python test_scout_sites.py && python test_server.py      # offline tests
python -c "import server, json; print(json.dumps(server.get_upcoming_work(14), indent=1))"   # live sites
```

## Run for the phone

```bash
MCP_TRANSPORT=streamable-http PORT=8000 python server.py
```

Serve it over HTTPS, then add the public URL as a custom connector in the Claude app.

## Known limits

- Class-site dates have no year, so Fall 2026 is assumed. Update `YEAR` in `scout_sites.py` and the URLs in `courses.txt` each term.
- Class sites don't show what you've submitted, so items stay listed until their due date passes, and overdue work isn't tracked.
- Due times aren't captured yet, only dates.
- The parsers depend on each site's layout. If a site's layout changes, save a new copy into `fixtures/` and rerun the tests.
- Effort hours are guesses by item type. Tune `EFFORT_HOURS` in `server.py`.
