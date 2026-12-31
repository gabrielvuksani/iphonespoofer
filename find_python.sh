#!/bin/bash
# Prints a Python that can run the app: 3.10 or newer, and 3.13 or newer if there is one, for Wi-Fi.
# sudo leaves Homebrew and the user's own folder out of PATH, so they are added here.
PATH="$PATH:/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin"
for name in python3.13 python3.14 python3.12 python3.11 python3.10 python3; do
    found="$(command -v "$name")" || continue
    if "$found" -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
        echo "$found"
        exit 0
    fi
done
echo "[!] Python 3.10 or newer was not found. Install it with: brew install python@3.13" >&2
exit 1
