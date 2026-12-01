# claudeOS: Bentley, a study assistant (MCP)

An MCP server that gives the Claude app a study assistant named Bentley.

- **Scout:** `get_upcoming_work(days, course_filter)` returns upcoming deadlines from the class websites in `courses.txt`, sorted by due date.
- **Advisor:** `get_day_workload(days)` groups that work by day with a rough hours estimate. The model in the Claude app does the planning.
- **Memory:** `remember`, `recall`, `forget`, and `mark_done` keep short notes and finished assignments in `bentley_notes.json` on the machine running the server. Finished assignments drop off the deadline lists. The notes file is in `.gitignore`, so it never goes to GitHub.

The server also sends instructions that tell Claude how to act as Bentley: check notes first, keep voice answers short, and confirm before any email action.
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
MCP_PATH="/mcp/$(cat .mcp_secret)" MCP_TRANSPORT=streamable-http PORT=8000 python server.py
```

Create `.mcp_secret` once with `python3 -c "import secrets; print(secrets.token_urlsafe(24))" > .mcp_secret`. The connector URL is then `https://<tunnel>/mcp/<secret>`. Anyone without the full URL gets a 404, which keeps your notes private. Treat that URL like a password.

Serve it over HTTPS, then add the public URL as a custom connector in the Claude app.

## Known limits

- Class-site dates have no year, so Fall 2026 is assumed. Update `YEAR` in `scout_sites.py` and the URLs in `courses.txt` each term.
- Class sites don't show what you've submitted, so items stay listed until their due date passes, and overdue work isn't tracked.
- Due times aren't captured yet, only dates.
- The parsers depend on each site's layout. If a site's layout changes, save a new copy into `fixtures/` and rerun the tests.
- Effort hours are guesses by item type. Tune `EFFORT_HOURS` in `server.py`.

## Deploy to Google Cloud (free, always on)

Uses the free-tier e2-micro VM, a free DuckDNS hostname, and Caddy for HTTPS. Scripts are in `deploy/gcp/`.

1. Create the VM: e2-micro, region **us-west1**, Debian 12, **Standard persistent disk** (not Balanced, which isn't free), 30 GB or less, and tick **Allow HTTP** and **Allow HTTPS** traffic.
2. At duckdns.org, sign in, create a subdomain, set it to the VM's external IP, and copy your token.
3. Click **SSH** on the VM in the console, then run:
   ```bash
   curl -fsSL https://raw.githubusercontent.com/RohanG24/claudeOS/main/deploy/gcp/setup.sh -o setup.sh
   sudo bash setup.sh <your-subdomain>
   ```
   Paste the DuckDNS token when asked. The script prints the connector URL.
4. Optional, to bring over notes: upload `bentley_notes.json` with the SSH window's upload button, then
   `sudo bash /opt/bentley/deploy/gcp/import-notes.sh ~/bentley_notes.json`.

Update after code changes: `sudo bash /opt/bentley/deploy/gcp/update.sh`. Logs: `sudo journalctl -u bentley -f`.
Show the connector URL again: `sudo grep MCP_PATH /etc/bentley/env`.

## Deploy to Fly.io (paid alternative, about $2-3/month)

Costs roughly $2-3/month (smallest shared machine plus a 1 GB volume). Fly.io needs a card; new accounts get a short trial, not a free tier.

```bash
brew install flyctl                       # or: curl -L https://fly.io/install.sh | sh
fly auth login                            # sign in or sign up in the browser
cd ~/claudeOS-repo && git pull
fly launch --no-deploy --copy-config --name bentley-<pick-something-unique>
fly volumes create bentley_data --size 1 --region sjc
fly secrets set MCP_PATH="/mcp/$(cat .mcp_secret)"
fly deploy --ha=false
```

Connector URL: `https://bentley-<your-name>.fly.dev/mcp/<contents of .mcp_secret>`.

Move existing notes to the server (optional):

```bash
fly ssh sftp shell
put bentley_notes.json /data/bentley_notes.json
```

After code changes: `git pull && fly deploy`. Logs: `fly logs`.
