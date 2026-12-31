import os
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Keep tests away from the real saved places. The app picks its folder when it is
# imported, so this has to happen before any test file loads.
os.environ["HOME"] = os.environ["APPDATA"] = tempfile.mkdtemp(prefix="iphonespoofer-tests-")

import storage  # noqa: E402

assert storage.DATA_DIR.startswith(os.environ["HOME"]), "tests would touch real data"


@pytest.fixture(autouse=True)
def no_real_tunnel(monkeypatch):
    """No test may ask for a password, or reach a tunnel that is really running."""
    import tunnel_service

    def refuse(*args):
        raise AssertionError("a test asked for admin rights")

    monkeypatch.setattr(tunnel_service, "start_tunneld_with_admin", refuse)
    monkeypatch.setattr(tunnel_service, "TUNNELD_URL", "http://127.0.0.1:1")


@pytest.fixture(autouse=True)
def empty_data_folder():
    for saved in Path(storage.DATA_DIR).iterdir():
        saved.unlink()


class Phone:
    """Stands in for the connected iPhone and remembers what it was sent."""

    def __init__(self):
        self.sent = []
        self.cleared = 0
        self.broken = False

    async def set(self, lat, lon):
        if self.broken:
            raise OSError("tunnel is gone")
        self.sent.append((lat, lon))

    async def clear(self):
        if self.broken:
            raise OSError("tunnel is gone")
        self.cleared += 1


@pytest.fixture
def phone():
    return Phone()


@pytest.fixture(scope="session")
def bridge():
    from device_manager import AsyncBridge

    return AsyncBridge()


class StillClock:
    """No time passes. What is moving waits for its next step until something ends it."""

    now = staticmethod(lambda: 1000.0)
    wait = staticmethod(lambda event, seconds: event.wait())


@pytest.fixture(autouse=True)
def no_time_passes(monkeypatch):
    """Or a slow computer could decide a test. One that is about time takes a clock of its own."""
    from location_service import LocationService

    monkeypatch.setattr(LocationService.__init__, "__defaults__", (StillClock,))


class Clock:
    """Time that only passes when a test says so."""

    def __init__(self):
        self.time = 1000.0
        self._changed = threading.Condition()
        self._waiting = {}
        self.page = lambda: None    # what an open page does all the time

    def now(self):
        return self.time

    def wait(self, event, seconds):
        me = object()
        with self._changed:
            due = self.time + seconds
            self._waiting[me] = (due, event)
            while self.time < due and not event.is_set():
                self._changed.wait(0.001)
            del self._waiting[me]
        return event.is_set()

    def _next(self):
        with self._changed:
            return min((due for due, event in self._waiting.values() if due > self.time and not event.is_set()),
                       default=None)

    def settle(self, service):
        """Let the thread that moves the phone finish what it is doing now."""
        give_up = time.monotonic() + 5
        while service._move and self._next() is None:
            assert time.monotonic() < give_up, "the movement got stuck"
            time.sleep(0.0005)

    def run(self, service, seconds):
        end = self.time + seconds
        while True:
            self.settle(service)
            self.page()
            due = self._next()
            with self._changed:
                self.time = max(self.time, end if due is None or due > end else due)    # a phone can take its time too
                self._changed.notify_all()
            if self.time >= end:
                return self.settle(service)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def service(phone, bridge, clock):
    from location_service import LocationService

    s = LocationService(clock)
    s.attach(phone, bridge, "mine")
    yield s
    s.detach()
