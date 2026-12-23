#!/bin/sh
set -eu

script_dir=$(CDPATH='' cd -P -- "$(dirname -- "$0")" && pwd)
for interpreter in python3 python; do
    if command -v "$interpreter" >/dev/null 2>&1; then
        exec "$interpreter" "$script_dir/install.py" "$@"
    fi
done
echo "Python 3.9 or later is required." >&2
exit 1
