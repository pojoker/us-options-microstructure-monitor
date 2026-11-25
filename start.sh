#!/bin/sh
set -eu
root=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
exec /Users/jowang/miniconda3/bin/python3 "$root/app.py" "$@"
