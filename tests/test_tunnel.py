import http.server
import threading

import pytest
from typer.testing import CliRunner

import tunnel_service


def test_the_library_still_understands_our_tunnel_command(monkeypatch):
    """The packaged app starts its tunnel through this call, so a renamed command breaks it completely."""
    from pymobiledevice3.cli import remote

    seen = {}
    monkeypatch.setattr(remote, "cli", lambda **kw: seen.update(kw))
    tunnel_service.run_tunneld_directly()
    monkeypatch.undo()
    assert CliRunner().invoke(remote.cli, [*seen["args"], "--help"]).exit_code == 0


@pytest.mark.skipif(tunnel_service.IS_WINDOWS, reason="macOS only")
def test_the_admin_log_is_not_in_a_shared_folder():
    assert not tunnel_service._log_path().startswith(("/tmp", "/private/tmp", "/var/tmp"))


def test_quitting_asks_the_tunnel_to_stop(monkeypatch):
    asked = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            asked.append(self.path)
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(tunnel_service, "TUNNELD_URL", f"http://127.0.0.1:{server.server_port}")
    tunnel_service.stop_tunnel()
    server.shutdown()
    assert asked == ["/shutdown"]
