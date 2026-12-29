"""Tunnel service manager — cross-platform (macOS + Windows).

Starts pymobiledevice3's tunnel with admin rights, and stops it again.
- macOS: uses osascript for the standard password dialog
- Windows: asks for admin rights for the program itself
"""

import os
import platform
import shlex
import subprocess
import sys
import threading
import time
from concurrent.futures import Future

import requests as http_requests

from errors import TunnelError

TUNNELD_URL = "http://127.0.0.1:49151"
IS_WINDOWS = platform.system() == "Windows"
IS_FROZEN = getattr(sys, "frozen", False)

# The tunnel runs as root. Only root can write here, so nobody can swap the
# file for a link and have root overwrite something else.
MAC_LOG = "/var/log/iphonespoofer-tunneld.log"

PROMPT_TIME = 120   # seconds to type the password
START_TIME = 30     # seconds for the tunnel to answer
STOP_TIME = 10

started_here = False
_prompt = None      # the password prompt on a Mac, while it is open and after
_attempt = None
_attempt_lock = threading.Lock()


def is_tunneld_running():
    try:
        return http_requests.get(TUNNELD_URL, timeout=2).status_code == 200
    except http_requests.RequestException:
        return False


def _get_tunneld_command():
    """Return (executable, args_list) for running tunneld."""
    if IS_FROZEN:
        return sys.executable, ["--tunneld"]

    # Dev mode: try direct CLI, then python -m
    pmd3_name = "pymobiledevice3.exe" if IS_WINDOWS else "pymobiledevice3"
    pmd3 = os.path.join(os.path.dirname(sys.executable), pmd3_name)
    if os.path.exists(pmd3):
        return pmd3, ["remote", "tunneld"]

    return sys.executable, ["-m", "pymobiledevice3", "remote", "tunneld"]


def start_tunneld_with_admin():
    """Ask for admin rights and start the tunnel. False when the person says no."""
    exe, args = _get_tunneld_command()
    return _start_windows(exe, args) if IS_WINDOWS else _start_macos(exe, args)


def _start_macos(exe, args):
    global _prompt
    command = " ".join(shlex.quote(part) for part in [exe, *args])
    shell_cmd = f"nohup {command} > {shlex.quote(MAC_LOG)} 2>&1 &"
    # Escape backslashes and double-quotes for AppleScript string literal
    escaped = shell_cmd.replace("\\", "\\\\").replace('"', '\\"')
    _prompt = subprocess.Popen(
        ["osascript", "-e", f'do shell script "{escaped}" with administrator privileges'],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        return _prompt.wait(PROMPT_TIME) == 0
    except subprocess.TimeoutExpired:
        _prompt.kill()
        return False


def _start_windows(exe, args, shell_execute=None):
    """No shell reads the paths, so spaces and symbols in them are safe."""
    if shell_execute is None:
        import ctypes
        shell_execute = ctypes.windll.shell32.ShellExecuteW
    hidden, worked = 0, 32
    return shell_execute(None, "runas", exe, subprocess.list2cmdline(args), None, hidden) > worked


def ensure_tunnel():
    """Start the tunnel if none is running. Requests at the same time share one password prompt and its answer."""
    global _attempt
    if is_tunneld_running():
        return
    with _attempt_lock:
        mine = _attempt is None
        if mine:
            _attempt = Future()
        attempt = _attempt
    if mine:
        try:
            _start()
            attempt.set_result(None)
        except Exception as e:
            attempt.set_exception(e)
        finally:
            _attempt = None
    attempt.result()


def _start():
    global started_here
    print("[*] Starting tunnel (admin access required)...")
    if not start_tunneld_with_admin():
        raise TunnelError("The app needs admin rights to reach the iPhone. Press Connect and accept the prompt.")
    started_here = True
    give_up = time.monotonic() + START_TIME
    while not is_tunneld_running():
        if time.monotonic() > give_up:
            raise TunnelError("The connection to the iPhone is slow to start. Wait a moment, then press Connect."
                              + ("" if IS_WINDOWS else f" Details are in {MAC_LOG}."))
        time.sleep(0.5)
    print("[+] Tunnel ready")


def run_tunneld_directly():
    """Run tunneld in-process (called with --tunneld flag)."""
    # A Windows app has no console, and the tunnel's server needs somewhere to write.
    sys.stdout = sys.stdout or open(os.devnull, "w", encoding="utf-8")
    sys.stderr = sys.stderr or open(os.devnull, "w", encoding="utf-8")
    from pymobiledevice3.cli.remote import cli
    cli(args=["tunneld"], standalone_mode=False)


def stop_tunnel():
    """Ask a tunnel this app started to quit. It runs as root, so it would otherwise outlive the app."""
    accepted = started_here
    if _prompt and _prompt.poll() is None:
        _prompt.terminate()
        accepted = _prompt.wait() == 0
    if not accepted:
        return
    give_up = time.monotonic() + STOP_TIME
    while time.monotonic() < give_up:
        try:
            http_requests.get(f"{TUNNELD_URL}/shutdown", timeout=2)
            return
        except http_requests.RequestException:
            time.sleep(0.2)  # it may still be starting
