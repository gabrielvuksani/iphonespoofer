"""The phone in use: connects to it, notices when it goes, and picks it up again when it returns."""

import threading

import tunnel_service
from device_manager import DeviceManager
from errors import PhoneError, Problem, TunnelError
from location_service import LocationService

LOOK_EVERY = 3  # seconds


class Connection:
    def __init__(self):
        self.devices = DeviceManager()
        self.location = LocationService()
        self._lock = threading.Lock()       # one attempt to connect at a time
        self._first_attempt = False
        self._may_retry = False             # once for each time the phone goes away
        self._closed = threading.Event()

    def info(self):
        return {**self.devices.info(), "connecting": self._first_attempt}

    def connect(self, wifi=False, udid=None, retries=10):
        """Connect to a phone. Without a name this shares an attempt that has just worked."""
        tunnel_service.ensure_tunnel()
        with self._lock:
            if udid or not self.devices.tunnel:
                self._connect(wifi, udid, retries)
            return self.info()

    def _connect(self, wifi=False, udid=None, retries=1):
        self._may_retry = False
        self.location.detach()
        self.devices.connect(wifi, udid, retries)
        try:
            if not self._closed.is_set():
                self.location.attach(self.devices.simulator, self.devices.bridge, self.devices.wanted)
        except Problem:
            self._let_go()
            raise

    def _let_go(self):
        self.location.detach()
        self.devices.disconnect()

    # ── Keeping an eye on the phone ────────────────────────

    def start(self):
        """Connect in the background, then keep watching."""
        self._first_attempt = True
        threading.Thread(target=self._watch, daemon=True).start()

    def _watch(self):
        try:
            self.connect(retries=5)
        except Problem as e:
            self._tell(e)
        finally:
            self._first_attempt = False
        while not self._closed.wait(LOOK_EVERY):
            self.check()

    def _tell(self, problem):
        """Nobody pressed anything, so a problem has to show by itself. That no phone is there is none."""
        print(f"[*] Not connected: {problem}")
        if isinstance(problem, (TunnelError, PhoneError)):
            self.location.report(str(problem), until_connected=True)

    def check(self):
        """Look once. The connection works only while the exact tunnel it uses is there and the phone answers."""
        if not self._lock.acquire(blocking=False):
            return
        try:
            tunnels = self.devices.look()
            if tunnels is None:
                return
            if self.devices.tunnel:
                if self.devices.tunnel in tunnels and not self.location.silent:
                    return
                self._let_go()
                self._may_retry = True
            if self.devices.wanted not in [t["udid"] for t in tunnels]:
                self._may_retry = True
            elif self._may_retry:
                self._connect()
        except Problem as e:
            self._tell(e)
        finally:
            self._lock.release()

    def close(self):
        """Every way out of the app ends here."""
        if self._closed.is_set():
            return
        self._closed.set()
        self._let_go()
        tunnel_service.close_prompt()
