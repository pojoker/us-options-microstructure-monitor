#!/bin/sh
set -eu
root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
python=/Users/jowang/miniconda3/bin/python3
label=local.us-options-microstructure-dashboard
mode=${1:-install}
case "$mode" in
    install|--print) ;;
    *) printf 'Usage: %s [--print]\n' "$0" >&2; exit 2 ;;
esac

generate_plist() {
    "$python" - "$root" "$python" "$label" <<'PY'
import plistlib
import sys
from pathlib import Path

root, python, label = sys.argv[1:]
root = Path(root)
plistlib.dump({
    "Label": label,
    "ProgramArguments": [python, str(root / "scripts" / "update_daily.py"), "--scheduled"],
    "WorkingDirectory": str(root),
    "StartInterval": 1800,
    "RunAtLoad": True,
    "StandardOutPath": str(root / "data" / "launchd.log"),
    "StandardErrorPath": str(root / "data" / "launchd.log"),
}, sys.stdout.buffer)
PY
}

if [ "$mode" = "--print" ]; then
    generate_plist
    exit
fi
domain="gui/$(id -u)"
agents="$HOME/Library/LaunchAgents"
plist="$agents/$label.plist"
mkdir -p "$agents" "$root/data"
tmp=$(mktemp "$agents/$label.XXXXXX")
trap 'rm -f "$tmp"' EXIT
generate_plist > "$tmp"
plutil -lint "$tmp"
mv -f "$tmp" "$plist"
if launchctl print "$domain/$label" >/dev/null 2>&1; then
    launchctl bootout "$domain" "$plist"
fi
launchctl bootstrap "$domain" "$plist"
printf 'Installed %s\n' "$plist"
