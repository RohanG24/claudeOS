#!/usr/bin/env bash
# Move an uploaded bentley_notes.json into place. Usage: sudo bash /opt/bentley/deploy/gcp/import-notes.sh ~/bentley_notes.json
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "Run with sudo." >&2; exit 1; }
SRC="${1:?path to bentley_notes.json}"
python3 -c "import json,sys; json.load(open(sys.argv[1]))" "$SRC"   # refuse a broken file
install -o bentley -g bentley -m 600 "$SRC" /var/lib/bentley/bentley_notes.json
systemctl restart bentley
echo "Notes imported."
