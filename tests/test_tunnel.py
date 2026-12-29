import http.server
import io
import subprocess
import sys
import threading
import time

import pytest
from typer.testing import CliRunner

import tunnel_service
from errors import TunnelError


@pytest.fixture
def tunnel(monkeypatch):
    """A stand-in for the tunnel's own small server."""
    asked = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            asked.append(self.path)
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    server.asked = asked
    server.address = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setattr(tunnel_service, "started_here", False)
    monkeypatch.setattr(tunnel_service, "_prompt", None)
    yield server
    server.shutdown()


def test_the_library_still_understands_our_tunnel_command(monkeypatch):
    """The packaged app starts its tunnel through this call, so a renamed command breaks it completely."""
    from pymobiledevice3.cli import remote

    seen = {}
    monkeypatch.setattr(remote, "cli", lambda **kw: seen.update(kw))
    tunnel_service.run_tunneld_directly()
    monkeypatch.undo()
    assert CliRunner().invoke(remote.cli, [*seen["args"], "--help"]).exit_code == 0


def test_the_tunnel_has_somewhere_to_write_without_a_console(monkeypatch):
    """A Windows app has no stdout or stderr, and the tunnel's server stops at once without them."""
    from pymobiledevice3.cli import remote

    seen = []
    monkeypatch.setattr(remote, "cli", lambda **kw: seen.extend([sys.stdout, sys.stderr]))
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    tunnel_service.run_tunneld_directly()
    assert all(isinstance(stream, io.TextIOBase) for stream in seen)


@pytest.mark.skipif(tunnel_service.IS_WINDOWS, reason="macOS only")
def test_the_admin_log_is_not_in_a_shared_folder():
    assert not tunnel_service.MAC_LOG.startswith(("/tmp", "/private/tmp", "/var/tmp"))


@pytest.mark.parametrize("exe", [r"C:\Users\Jo Smith\iPhone Spoofer.exe", r"C:\100%PATH%\$HOME\a'b`c.exe"])
def test_windows_is_asked_for_the_program_itself(exe):
    calls = []

    def shell_execute(*args):
        calls.append(args)
        return 42

    args = ["--tunneld", "a b", 'say "hi"', "$x", "%TEMP%"]
    assert tunnel_service._start_windows(exe, args, shell_execute)
    assert calls == [(None, "runas", exe, r'--tunneld "a b" "say \"hi\"" $x %TEMP%', None, 0)]
    assert not tunnel_service._start_windows(exe, args, lambda *a: 5), "5 means the person said no"


def test_two_requests_at_once_ask_for_one_password(tunnel, monkeypatch):
    prompts, both = [], threading.Barrier(3)

    def prompt():
        prompts.append(1)
        time.sleep(0.1)
        monkeypatch.setattr(tunnel_service, "TUNNELD_URL", tunnel.address)
        return True

    monkeypatch.setattr(tunnel_service, "start_tunneld_with_admin", prompt)

    def ask():
        both.wait()
        tunnel_service.ensure_tunnel()

    threads = [threading.Thread(target=ask) for _ in range(2)]
    for t in threads:
        t.start()
    both.wait()
    for t in threads:
        t.join(5)
    assert prompts == [1]


def test_a_refused_prompt_is_refused_for_everyone_waiting(monkeypatch):
    prompts, errors = [], []

    def prompt():
        prompts.append(1)
        time.sleep(0.1)
        return False

    monkeypatch.setattr(tunnel_service, "start_tunneld_with_admin", prompt)

    def ask():
        try:
            tunnel_service.ensure_tunnel()
        except TunnelError as e:
            errors.append(str(e))

    first = threading.Thread(target=ask)
    first.start()
    while not prompts:
        time.sleep(0.001)
    ask()
    first.join(5)
    assert prompts == [1] and len(errors) == 2


def test_quitting_stops_the_tunnel_this_app_started(tunnel, monkeypatch):
    monkeypatch.setattr(tunnel_service, "TUNNELD_URL", tunnel.address)
    monkeypatch.setattr(tunnel_service, "started_here", True)
    tunnel_service.stop_tunnel()
    assert tunnel.asked == ["/shutdown"]


def test_quitting_leaves_someone_elses_tunnel_alone(tunnel, monkeypatch):
    monkeypatch.setattr(tunnel_service, "TUNNELD_URL", tunnel.address)
    tunnel_service.ensure_tunnel()
    tunnel_service.stop_tunnel()
    assert "/shutdown" not in tunnel.asked


def test_a_tunnel_that_was_slow_to_start_is_still_stopped(tunnel, monkeypatch):
    monkeypatch.setattr(tunnel_service, "start_tunneld_with_admin", lambda: True)
    monkeypatch.setattr(tunnel_service, "START_TIME", 0.05)
    with pytest.raises(TunnelError):
        tunnel_service.ensure_tunnel()
    threading.Timer(0.3, lambda: setattr(tunnel_service, "TUNNELD_URL", tunnel.address)).start()
    tunnel_service.stop_tunnel()
    assert tunnel.asked == ["/shutdown"]


@pytest.mark.skipif(tunnel_service.IS_WINDOWS, reason="macOS only")
def test_quitting_closes_an_open_password_prompt(tunnel, monkeypatch):
    prompt = subprocess.Popen(["sleep", "60"])
    monkeypatch.setattr(tunnel_service, "_prompt", prompt)
    began = time.monotonic()
    tunnel_service.stop_tunnel()
    assert prompt.poll() is not None and time.monotonic() - began < 2
    assert tunnel.asked == []
