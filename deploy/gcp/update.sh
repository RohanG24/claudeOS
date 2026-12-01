#!/usr/bin/env bash
# Pull the latest Bentley code and restart. Usage on the VM: sudo bash /opt/bentley/deploy/gcp/update.sh
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "Run with sudo." >&2; exit 1; }
git -C /opt/bentley pull -q
/opt/bentley/.venv/bin/pip install -q -r /opt/bentley/requirements.txt
systemctl restart bentley
sleep 3
systemctl is-active --quiet bentley && echo "Bentley updated and running." || { echo "Bentley failed to start:"; journalctl -u bentley -n 30 --no-pager; exit 1; }
