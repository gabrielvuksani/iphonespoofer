#!/bin/bash
# Developer mode: starts tunnel + Flask server in terminal.
# For the GUI app, use build.sh to create the .app + DMG instead.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

VENV_DIR="$SCRIPT_DIR/.venv"
TUNNEL_LOG=/var/log/iphonespoofer-tunneld.log
TUNNEL_URL=http://127.0.0.1:49151
TUNNELD_PID=""
APP_PORT=8080

# Runs however the script ends, so the tunnel never outlives it.
cleanup() {
    if [ -n "$TUNNELD_PID" ] && kill -0 "$TUNNELD_PID" 2>/dev/null; then
        echo "[*] Stopping the tunnel..."
        kill "$TUNNELD_PID" 2>/dev/null || true
        wait "$TUNNELD_PID" 2>/dev/null || true
    fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

stop() {
    echo "[!] $1" >&2
    exit 1
}

echo "=================================================="
echo "  iPhone Location Spoofer (Dev Mode)"
echo "=================================================="
echo ""

# ── Sudo check ───────────────────────────────────────────
[ "$EUID" -eq 0 ] || stop "Run with: sudo ./start.sh"
REAL_USER="${SUDO_USER:-$USER}"

as_user() { sudo -u "$REAL_USER" -H "$@"; }

# ── Python ───────────────────────────────────────────────
PYTHON="$(as_user ./find_python.sh)" || exit 1
version_of() { "$1" -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>/dev/null || true; }
PY_VER="$(version_of "$PYTHON")"
echo "[+] Python $PY_VER ($PYTHON)"

# ── Venv (owned by real user, recreate if Python version changed) ──
if [ "$(stat -f '%Su' "$VENV_DIR" 2>/dev/null)" = "root" ] || [ "$(version_of "$VENV_DIR/bin/python3")" != "$PY_VER" ]; then
    echo "[*] Creating venv..."
    rm -rf "$VENV_DIR"
    as_user "$PYTHON" -m venv "$VENV_DIR" || stop "Could not create $VENV_DIR."
fi
VPYTHON="$VENV_DIR/bin/python3"

echo "[*] Installing deps..."
as_user "$VPYTHON" -m pip install --disable-pip-version-check --no-cache-dir -q -r requirements.txt \
    || stop "Could not install what the app needs. The reason is above."
echo "[+] Ready"

# ── Check port ───────────────────────────────────────────
if lsof -nP -iTCP:"$APP_PORT" -sTCP:LISTEN >/dev/null 2>&1; then
    stop "Port $APP_PORT is already in use. Close the other app and try again."
fi

# ── Tunnel ───────────────────────────────────────────────
echo ""
# It is on this computer, so no proxy is asked.
asks_tunnel() { curl -sf --noproxy '*' "$TUNNEL_URL" &>/dev/null; }
if asks_tunnel; then
    echo "[+] Tunnel running"
else
    echo "[*] Starting tunnel..."
    # It belongs to this script. The time is rounded up, or the script could seem to have begun after it asked.
    "$VPYTHON" -B main_app.py --tunneld $$ $(($(date +%s) + 1)) > "$TUNNEL_LOG" 2>&1 &
    TUNNELD_PID=$!
    for _ in $(seq 1 30); do
        kill -0 "$TUNNELD_PID" 2>/dev/null || { cat "$TUNNEL_LOG" >&2; stop "The tunnel stopped. The reason is above."; }
        asks_tunnel && break
        sleep 1
    done
    asks_tunnel || stop "The tunnel did not start in 30 seconds. See $TUNNEL_LOG."
    echo "[+] Tunnel ready"
fi

# ── Launch ───────────────────────────────────────────────
echo ""
(sleep 2 && as_user open "http://127.0.0.1:$APP_PORT" 2>/dev/null) &
as_user "$VPYTHON" app.py
