"""Tunnel service manager for macOS and Windows.

Starts pymobiledevice3's tunnel with admin rights.
- macOS: uses osascript for the standard password dialog
- Windows: asks for admin rights for the program itself

The app cannot end something that has more rights than it has itself. So the tunnel is told
which app it belongs to, and ends itself when that app is gone, also after a crash.
"""

import asyncio
import os
import platform
import shlex
import signal
import subprocess
import sys
import threading
import time
import warnings
from concurrent.futures import Future
from contextlib import contextmanager
from urllib.parse import urlsplit

import psutil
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
STOP_TIME = 10      # seconds the tunnel gets to stop by itself
LOOK_EVERY = 0.5    # seconds between two looks at the app it belongs to

_prompt = None      # the password prompt on a Mac, while it is open and after
_attempt = None     # the last one, which can be over
_attempt_lock = threading.Lock()


def ask_tunnel(timeout):
    """What the tunnel answers. It is on this computer, so this never goes through a proxy the person has set up."""
    with http_requests.Session() as session:
        session.trust_env = False
        return session.get(TUNNELD_URL, timeout=timeout)


def is_tunneld_running():
    try:
        return ask_tunnel(timeout=2).status_code == 200
    except http_requests.RequestException:
        return False


def _get_tunneld_command():
    """Return (executable, args_list) for a tunnel that belongs to this app."""
    # -B, or Python could leave files behind that only an admin can delete.
    program = [] if IS_FROZEN else ["-B", os.path.join(os.path.dirname(os.path.abspath(__file__)), "main_app.py")]
    return sys.executable, [*program, "--tunneld", str(os.getpid()), str(time.time())]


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
        _prompt.wait()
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
    with _attempt_lock:
        # One that has its answer is over, also while the others are only just hearing it.
        mine = _attempt is None or _attempt.done()
        if mine:
            _attempt = Future()
        attempt = _attempt
    if mine:
        try:
            # Asked only here. An answer from before somebody else's attempt could be out of date by now.
            if not is_tunneld_running():
                _start()
            attempt.set_result(None)
        except BaseException as e:      # whatever it was, nobody is left waiting
            attempt.set_exception(e)
    attempt.result()


def _start():
    print("[*] Starting tunnel (admin access required)...")
    if not start_tunneld_with_admin():
        raise TunnelError("The app needs admin rights to reach the iPhone. Connect again and accept the prompt.")
    give_up = time.monotonic() + START_TIME
    while not is_tunneld_running():
        if time.monotonic() > give_up:
            raise TunnelError("The connection to the iPhone is slow to start. Wait a moment, then connect again."
                              + ("" if IS_WINDOWS else f" Details are in {MAC_LOG}."))
        time.sleep(0.5)
    print("[+] Tunnel ready")


def belong_to(args):
    """End this tunnel when its app is gone. The app, or start.sh, gives its process number and the time it asked.
    Without those, as in build.sh, the tunnel belongs to whatever started it."""
    try:
        owner = psutil.Process(int(args[0]) if args else os.getppid())
        # Numbers are used again. A process that began after the app asked is not the app.
        if args and owner.create_time() > float(args[1]):
            raise psutil.NoSuchProcess(owner.pid)
    except psutil.NoSuchProcess:
        sys.exit("The app that asked for this tunnel is gone.")
    signal.signal(signal.SIGINT, signal.default_int_handler)  # a shell starts background programs deaf to it
    threading.Thread(target=_end_with, args=(owner,), daemon=True).start()


def _end_with(owner):
    while _is_there(owner):
        time.sleep(LOOK_EVERY)
    _ask_to_stop()
    time.sleep(STOP_TIME)
    os._exit(1)


def _ask_to_stop():
    """What Ctrl+C does, so the tunnel can take away the network adapters it made."""
    if IS_WINDOWS:
        signal.raise_signal(signal.SIGINT)      # there, os.kill would end it on the spot
    else:
        os.kill(os.getpid(), signal.SIGINT)     # and here, only this wakes a tunnel that is waiting


def _is_there(process):
    try:
        return process.is_running() and process.status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


def run_tunneld_directly():
    """Run tunneld in-process (called with --tunneld flag)."""
    # A Windows app has no console, and the tunnel's server needs somewhere to write.
    sys.stdout = sys.stdout or open(os.devnull, "w", encoding="utf-8")
    sys.stderr = sys.stderr or open(os.devnull, "w", encoding="utf-8")
    if IS_WINDOWS:
        # The library asks for this when it starts by itself. With the usual one, it finds no iPhone over Wi-Fi there.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    from pymobiledevice3.cli.remote import cli
    with _only_for_this_computer():
        cli(args=["tunneld"], standalone_mode=False)


@contextmanager
def _only_for_this_computer():
    """The library's server answers whatever name it is asked by. So a website could give its own name the address of this
    computer, read which iPhones are here and end the tunnel. This lets in only the names this computer has for itself."""
    import uvicorn
    from starlette.middleware.trustedhost import TrustedHostMiddleware
    run, port, is_checked, is_over = uvicorn.run, urlsplit(TUNNELD_URL).port, False, False

    def run_checked(app, **about):
        nonlocal is_checked
        is_checked = True
        run(TrustedHostMiddleware(app, allowed_hosts=["127.0.0.1", "localhost"]), **about)

    def look(event, about):
        """Python says beforehand when anything takes a port. If an update of the library starts its server in another way,
        it does not get this one."""
        if event == "socket.bind" and not (is_checked or is_over) and about[1][1:2] == (port,):
            sys.exit("The tunnel's server does not start without its check of who asks. This version of pymobiledevice3 "
                     "starts it in a new way, so the app needs an update.")

    uvicorn.run = run_checked
    sys.addaudithook(look)      # nothing can take it away again, so it knows when this is over
    try:
        yield
    finally:
        uvicorn.run, is_over = run, True


def close_prompt():
    """Take away a password prompt that is still open. A tunnel that did start ends itself."""
    if _prompt and _prompt.poll() is None:
        _prompt.terminate()
        _prompt.wait()
