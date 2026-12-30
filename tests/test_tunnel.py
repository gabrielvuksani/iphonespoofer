import contextlib
import http.server
import io
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import psutil
import pytest
from typer.testing import CliRunner

import tunnel_service
from errors import TunnelError

ROOT = Path(__file__).resolve().parent.parent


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


def test_quitting_leaves_someone_elses_tunnel_alone(tunnel, monkeypatch):
    monkeypatch.setattr(tunnel_service, "TUNNELD_URL", tunnel.address)
    tunnel_service.ensure_tunnel()
    tunnel_service.close_prompt()
    assert set(tunnel.asked) == {"/"}


@pytest.mark.skipif(tunnel_service.IS_WINDOWS, reason="macOS only")
def test_quitting_closes_an_open_password_prompt(tunnel, monkeypatch):
    prompt = subprocess.Popen(["sleep", "60"])
    monkeypatch.setattr(tunnel_service, "_prompt", prompt)
    began = time.monotonic()
    tunnel_service.close_prompt()
    assert prompt.poll() is not None and time.monotonic() - began < 2


# ── The tunnel ends with the app it belongs to ─────────────────
#
# Real processes, without admin rights: only the library's tunnel is a stand-in, which says it is up and then waits.

STAND_IN = """
import os, signal, sys, time
def cli(args, standalone_mode):
    if os.environ.get("DEAF"):
        signal.signal(signal.SIGINT, signal.SIG_IGN)
    print("up", os.getpid(), flush=True)
    while True:
        time.sleep(0.05)
"""

# The library's tunnel is this server too, waiting for phones. It tidies up its network adapters in its last part.
SERVER = """
import contextlib, os, signal, socket, sys
import uvicorn
if sys.platform != "win32" and os.environ.get("AS_ON_WINDOWS"):
    import tunnel_service
    tunnel_service.IS_WINDOWS = True
    os.kill = lambda pid, sig: os._exit(sig)    # what Windows does with every signal but its own two
def cli(args, standalone_mode):
    @contextlib.asynccontextmanager
    async def lifespan(app):
        print("up", os.getpid(), flush=True)
        yield
        print("tidied up", flush=True)
    async def app(scope, receive, send):
        async with lifespan(app):
            await receive()
            await send({"type": "lifespan.startup.complete"})
            await receive()
        await send({"type": "lifespan.shutdown.complete"})
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        uvicorn.Server(uvicorn.Config(app, lifespan="on", log_level="error")).run(sockets=[s])
"""
# Nothing at all wakes this one by itself.
IDLE = """
import os, threading
def cli(args, standalone_mode):
    print("up", os.getpid(), flush=True)
    try:
        threading.Event().wait()
    finally:
        print("tidied up", flush=True)
"""
STILL_THERE = 1.5   # seconds after which a tunnel that is going to stop would have stopped
GONE_WITHIN = 10


@pytest.fixture
def processes(tmp_path):
    """Starts processes that find the stand-in, and ends whatever a test leaves behind."""
    package = tmp_path / "pymobiledevice3" / "cli"
    package.mkdir(parents=True)
    for folder in (package.parent, package):
        (folder / "__init__.py").touch()
    (package / "remote.py").write_text(STAND_IN, encoding="utf-8")
    started = []

    def pretend(stand_in):
        (package / "remote.py").write_text(stand_in, encoding="utf-8")

    def start(*command, **more):
        env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(tmp_path), str(ROOT)]), **more}
        p = subprocess.Popen(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        started.append(p)
        return p

    def find(pid):
        """One that a started process started, which would outlive the test if the tunnel did not end itself."""
        started.append(psutil.Process(pid))
        return started[-1]

    start.find, start.pretend = find, pretend
    yield start
    for p in started:
        with contextlib.suppress(psutil.NoSuchProcess):
            p.kill()
        p.wait(GONE_WITHIN)


def app_like(start):
    """Stands in for the app: a process that is simply there."""
    return start(sys.executable, "-c", "import time; time.sleep(60)")


def is_up(tunnel):
    return tunnel.stdout.readline().startswith("up")


def first_line(log):
    """What a tunnel in the background says once it is up. A busy computer can take a while to start it."""
    give_up, said = time.monotonic() + GONE_WITHIN, ""
    while not said.endswith("\n"):
        assert time.monotonic() < give_up, said
        time.sleep(0.05)
        said = log.read_text(encoding="utf-8") if log.exists() else ""
    return said


def command_for(pid, asked=None):
    exe, args = tunnel_service._get_tunneld_command()
    assert args[-2:] == [str(os.getpid()), args[-1]]
    return [exe, *args[:-2], str(pid), args[-1] if asked is None else str(asked)]


def test_the_tunnel_ends_when_its_app_does(processes):
    owner = app_like(processes)
    time.sleep(0.05)
    tunnel = processes(*command_for(owner.pid))
    assert is_up(tunnel)
    time.sleep(STILL_THERE)
    assert tunnel.poll() is None, "its app is still there"
    owner.kill()    # what a crash or a force quit looks like from outside
    owner.wait()
    tunnel.wait(GONE_WITHIN)


def test_a_tunnel_whose_app_has_already_quit_never_starts(processes):
    """The app was closed while the password prompt was open, and then someone typed the password."""
    owner = app_like(processes)
    command = command_for(owner.pid)
    owner.kill()
    owner.wait()
    tunnel = processes(*command)
    tunnel.wait(GONE_WITHIN)
    assert "up" not in tunnel.stdout.read()


def test_a_newer_process_with_the_same_number_is_not_the_app(processes):
    """Numbers of processes are used again. The app was there before the tunnel was asked for."""
    asked = time.time() - 60
    owner = app_like(processes)
    tunnel = processes(*command_for(owner.pid, asked))
    tunnel.wait(GONE_WITHIN)
    assert "up" not in tunnel.stdout.read() and owner.poll() is None


def test_a_tunnel_that_does_not_listen_is_ended_anyway(processes):
    owner = app_like(processes)
    time.sleep(0.05)
    script = f"import tunnel_service as t; t.STOP_TIME = 0.5; t.belong_to(['{owner.pid}', '{time.time()}']); t.run_tunneld_directly()"
    tunnel = processes(sys.executable, "-c", script, DEAF="1")
    assert is_up(tunnel)
    owner.kill()
    owner.wait()
    tunnel.wait(GONE_WITHIN)


@pytest.mark.parametrize("windows", [False, True], ids=["as here", "as on Windows"])
def test_the_tunnel_tidies_up_before_it_ends(processes, windows):
    """Ended on the spot it would leave its network adapter behind, at every quit."""
    processes.pretend(SERVER)
    owner = app_like(processes)
    time.sleep(0.05)
    tunnel = processes(*command_for(owner.pid), **({"AS_ON_WINDOWS": "1"} if windows else {}))
    assert is_up(tunnel)
    owner.kill()
    owner.wait()
    tunnel.wait(tunnel_service.STOP_TIME / 2)   # by itself, long before the hard stop
    assert "tidied up" in tunnel.stdout.read()


@pytest.mark.skipif(tunnel_service.IS_WINDOWS, reason="macOS only")
def test_a_tunnel_that_waits_for_nothing_wakes_up_to_stop(processes):
    processes.pretend(IDLE)
    owner = app_like(processes)
    time.sleep(0.05)
    tunnel = processes(*command_for(owner.pid))
    assert is_up(tunnel)
    owner.kill()
    owner.wait()
    tunnel.wait(tunnel_service.STOP_TIME / 2)
    assert "tidied up" in tunnel.stdout.read()


@pytest.mark.skipif(tunnel_service.IS_WINDOWS, reason="macOS only")
@pytest.mark.parametrize("lives", [True, False])
def test_the_tunnel_of_start_sh_belongs_to_that_script(processes, tmp_path, lives):
    """The real line from the script. Its shell may be gone before Python has even started."""
    line = next(x for x in (ROOT / "start.sh").read_text(encoding="utf-8").splitlines() if "--tunneld" in x)
    slow = tmp_path / "python"
    slow.write_text(f'#!/bin/sh\n[ -n "$LATE" ] && sleep 1\nexec "{sys.executable}" "$@"\n', encoding="utf-8")
    slow.chmod(0o755)
    log = tmp_path / "tunnel.log"
    script = f'cd "{ROOT}"; VPYTHON="{slow}"; TUNNEL_LOG="{log}"\n{line}\necho $!\n' + ("sleep 60" if lives else "kill -9 $$")
    shell = processes("/bin/bash", "-c", script, **({} if lives else {"LATE": "1"}))
    tunnel = processes.find(int(shell.stdout.readline()))
    if lives:
        assert first_line(log).startswith("up")
        time.sleep(STILL_THERE)
        assert tunnel.is_running(), "its script is still there"
        shell.kill()
    shell.wait()
    tunnel.wait(GONE_WITHIN)
    assert lives or "up" not in log.read_text(encoding="utf-8")


def test_without_a_name_it_belongs_to_whoever_started_it(processes):
    """How build.sh starts it."""
    script = f"import subprocess, sys, time; subprocess.Popen([sys.executable, {str(ROOT / 'main_app.py')!r}, '--tunneld']); time.sleep(60)"
    starter = processes(sys.executable, "-c", script)
    tunnel = processes.find(int(starter.stdout.readline().split()[1]))
    time.sleep(STILL_THERE)
    assert tunnel.is_running()
    starter.kill()
    starter.wait()
    tunnel.wait(GONE_WITHIN)


def test_the_tunnel_part_touches_no_saved_things(processes, tmp_path):
    """It runs with admin rights, so a folder or file it made would be out of the person's hands."""
    owner = app_like(processes)
    time.sleep(0.05)
    home = tmp_path / "home"
    home.mkdir()
    tunnel = processes(*command_for(owner.pid), HOME=str(home), APPDATA=str(home))
    assert is_up(tunnel)
    assert list(home.iterdir()) == []


@pytest.mark.skipif(tunnel_service.IS_WINDOWS, reason="macOS only")
def test_a_force_quit_app_takes_its_tunnel_along(processes, tmp_path):
    """The whole way: the app asks osascript, a shell starts the tunnel in the background, and the app is killed."""
    fake = tmp_path / "bin" / "osascript"
    fake.parent.mkdir()
    (tmp_path / "ask.py").write_text(r"""
import subprocess, sys
text = sys.argv[2].removeprefix('do shell script "').removesuffix('" with administrator privileges')
subprocess.run(["/bin/sh", "-c", text.replace('\\"', '"').replace("\\\\", "\\")], check=True)
""", encoding="utf-8")
    fake.write_text(f"""#!/bin/sh\nexec "{sys.executable}" "{tmp_path / 'ask.py'}" "$@"\n""", encoding="utf-8")
    fake.chmod(0o755)
    log = tmp_path / "a log.txt"
    script = f"import time, tunnel_service as t; t.MAC_LOG = {str(log)!r}; print(t.start_tunneld_with_admin(), flush=True); time.sleep(60)"
    the_app = processes(sys.executable, "-c", script, PATH=f"{fake.parent}:{os.environ['PATH']}")
    assert the_app.stdout.readline() == "True\n"
    said = first_line(log)
    assert said.startswith("up")
    tunnel = processes.find(int(said.split()[1]))
    the_app.kill()
    the_app.wait()
    tunnel.wait(GONE_WITHIN)
