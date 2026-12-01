#!/usr/bin/env bash
# One-time setup for Bentley on a Google Cloud e2-micro VM (Debian 12).
#
# Usage (on the VM):
#   curl -fsSL https://raw.githubusercontent.com/RohanG24/claudeOS/main/deploy/gcp/setup.sh -o setup.sh
#   sudo bash setup.sh <your-subdomain>          # e.g. sudo bash setup.sh bentley-rohan
#
# It asks for your DuckDNS token (hidden as you type), then:
#   - installs Python, Caddy, and Bentley in /opt/bentley
#   - stores notes and the page cache in /var/lib/bentley
#   - creates a secret URL path in /etc/bentley/env (readable by root only)
#   - keeps <subdomain>.duckdns.org pointed at this VM, every 5 minutes
#   - serves Bentley over HTTPS at https://<subdomain>.duckdns.org/mcp/<secret>
# Safe to run again; it keeps the existing secret and notes.
set -euo pipefail

SUB="${1:-}"
if [[ -z "$SUB" || "$SUB" == *.* ]]; then
  echo "Usage: sudo bash setup.sh <duckdns-subdomain>   (just the name, e.g. bentley-rohan)" >&2
  exit 1
fi
if [[ $EUID -ne 0 ]]; then echo "Run with sudo." >&2; exit 1; fi
DOMAIN="$SUB.duckdns.org"
REPO="https://github.com/RohanG24/claudeOS.git"

echo "==> Installing packages"
apt-get update -q
apt-get install -y -q python3 python3-venv git curl debian-keyring debian-archive-keyring apt-transport-https gnupg
if ! command -v caddy >/dev/null; then
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | gpg --dearmor --yes -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' > /etc/apt/sources.list.d/caddy-stable.list
  apt-get update -q
  apt-get install -y -q caddy
fi

echo "==> Creating the bentley user and folders"
id bentley >/dev/null 2>&1 || useradd --system --home /var/lib/bentley --shell /usr/sbin/nologin bentley
install -d -o bentley -g bentley -m 700 /var/lib/bentley
install -d -m 700 /etc/bentley

echo "==> Getting the code"
if [[ -d /opt/bentley/.git ]]; then
  git -C /opt/bentley pull -q
else
  git clone -q "$REPO" /opt/bentley
fi
python3 -m venv /opt/bentley/.venv
/opt/bentley/.venv/bin/pip install -q --upgrade pip
/opt/bentley/.venv/bin/pip install -q -r /opt/bentley/requirements.txt

echo "==> Secret URL path"
if [[ ! -f /etc/bentley/env ]]; then
  SECRET="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
  cat > /etc/bentley/env <<ENV
MCP_PATH=/mcp/$SECRET
MCP_TRANSPORT=streamable-http
HOST=127.0.0.1
PORT=8080
NOTES_FILE=/var/lib/bentley/bentley_notes.json
SCOUT_CACHE_DIR=/var/lib/bentley/.cache
SCOUT_TZ=America/Los_Angeles
PYTHONUNBUFFERED=1
ENV
  chmod 600 /etc/bentley/env
fi
# Let Bentley accept requests addressed to the public domain (older installs lack this line).
grep -q '^MCP_ALLOWED_HOSTS=' /etc/bentley/env || echo "MCP_ALLOWED_HOSTS=$DOMAIN" >> /etc/bentley/env
MCP_PATH="$(grep '^MCP_PATH=' /etc/bentley/env | cut -d= -f2-)"

echo "==> DuckDNS"
if [[ ! -f /etc/bentley/duckdns.sh ]]; then
  read -r -s -p "Paste your DuckDNS token (hidden): " TOKEN < /dev/tty; echo
  [[ -n "$TOKEN" ]] || { echo "No token given." >&2; exit 1; }
  cat > /etc/bentley/duckdns.sh <<DDNS
#!/bin/sh
curl -fsS -o /var/lib/bentley/duckdns.last "https://www.duckdns.org/update?domains=$SUB&token=$TOKEN&ip="
DDNS
  chmod 700 /etc/bentley/duckdns.sh
  unset TOKEN
fi
/etc/bentley/duckdns.sh
if [[ "$(cat /var/lib/bentley/duckdns.last 2>/dev/null)" != "OK" ]]; then
  echo "DuckDNS update failed. Check the subdomain and token, then: sudo rm /etc/bentley/duckdns.sh && sudo bash setup.sh $SUB" >&2
  exit 1
fi
echo "*/5 * * * * root /etc/bentley/duckdns.sh" > /etc/cron.d/bentley-duckdns

echo "==> Service"
cat > /etc/systemd/system/bentley.service <<UNIT
[Unit]
Description=Bentley study assistant (MCP server)
After=network-online.target
Wants=network-online.target

[Service]
User=bentley
Group=bentley
WorkingDirectory=/opt/bentley
EnvironmentFile=/etc/bentley/env
ExecStart=/opt/bentley/.venv/bin/python server.py
Restart=always
RestartSec=5
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=/var/lib/bentley
PrivateTmp=true

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now bentley
systemctl restart bentley

echo "==> HTTPS with Caddy"
cat > /etc/caddy/Caddyfile <<CADDY
$DOMAIN {
    reverse_proxy 127.0.0.1:8080
}
CADDY
systemctl reload caddy || systemctl restart caddy

echo "==> Checking"
sleep 5
CODE="$(curl -s -o /dev/null -w '%{http_code}' -X POST "http://127.0.0.1:8080$MCP_PATH" \
  -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"setup","version":"0"}}}')"
if [[ "$CODE" == "200" ]]; then echo "Bentley is running."; else echo "Bentley answered $CODE. See: sudo journalctl -u bentley -n 50" >&2; fi
PUBLIC="$(curl -s -o /dev/null -w '%{http_code}' -X POST "https://$DOMAIN$MCP_PATH" \
  -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"setup","version":"0"}}}' || true)"
echo "Through HTTPS: $PUBLIC (200 is good; 000 can mean the certificate is still being issued, so wait a minute and rerun)"

echo
echo "Connector URL (treat it like a password; don't share it or commit it):"
echo "  https://$DOMAIN$MCP_PATH"
echo "HTTPS may take a minute the first time while Caddy gets a certificate."
