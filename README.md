# Study assistant (MCP)

Two tools for the Claude app: a scout that reads upcoming bCourses work, and an advisor that groups it by day.

## Setup

```bash
pip install -r requirements.txt
export CANVAS_TOKEN="<token from bCourses > Account > Settings > New Access Token>"
```

Check the connection:

```bash
python -c "import os; os.environ.setdefault('CANVAS_TOKEN', os.environ['CANVAS_TOKEN']); import server; print(server.ping_canvas())"
```

## Use from the Claude app on your phone

The phone app needs a remote server reachable over HTTPS, not a local stdio process.

```bash
MCP_TRANSPORT=streamable-http PORT=8000 python server.py
```

Put it behind HTTPS (for example a tunnel or a small hosted service), then add it in Claude's connector settings using the public URL. Check the current steps in the app, since the exact menu names change.

For desktop only, you can run it over stdio instead by adding it to the Claude Desktop config with `command: python`, `args: ["/path/to/server.py"]`, and `env: {CANVAS_TOKEN: ...}`.

## Tools

- `get_upcoming_work(days, course_filter)`: scout. Unsubmitted work due soon, trimmed to course, title, type, due date, and flags.
- `get_day_workload(days)`: advisor. Items grouped by day with an hours heuristic and overdue items.
- `ping_canvas()`: confirms the token and base URL.

## Notes

- The token is read only from the environment. Don't paste it into chat.
- Effort hours are guesses by item type. Adjust `EFFORT_HOURS` in `server.py` to match your pace.
- Canvas planner data includes only what bCourses exposes to your account. Standalone course sites and Gradescope aren't covered yet.
