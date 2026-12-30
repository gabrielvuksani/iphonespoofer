"""The phone in use: connects to it, notices when it goes, and picks it up again when it returns."""

import threading

import tunnel_service
from device_manager import DeviceManager
from errors import PhoneError, Problem, TunnelError
from location_service import LocationService

LOOK_EVERY = 3  # seconds
ABOUT = ("udid", "connection_type", "name", "ios_version", "model")


class Connection:
    def __init__(self):
        self.devices = DeviceManager()
        self.location = LocationService()
        self._lock = threading.Lock()       # one attempt to connect at a time
        self._asked = []                    # one for each time someone asked to connect, until that is over
        self._may_retry = False             # once for each time the phone goes away
        self._closed = threading.Event()

    def info(self, link=None):
        """Never waits, whatever the phone does. It is lost when the last connection ended by itself. One that stopped
        answering is not, because the person has heard about that already."""
        link = link or self.location.link.now
        about = link.phone if link.stage == "connected" else {}
        return {**{key: about.get(key) for key in ABOUT}, "connected": link.stage == "connected",
                "connecting": bool(self._asked) or link.stage == "again", "lost": link.stage == "lost"}

    def connect(self, wifi=False, udid=None, retries=10):
        """Connect to a phone. Without a name this shares an attempt that has just worked.
        Someone asked for it, so what it stopped is part of the answer and no interruption."""
        self._asked.append(True)
        try:
            tunnel_service.ensure_tunnel()
            with self._lock:
                stopped = None
                if udid or self.location.link.now.stage != "connected":
                    self.location.link.drop()
                    stopped = self.location.detach(on_purpose=True)
                    try:
                        self._connect(wifi, udid, retries)
                    except Problem as e:
                        if stopped:
                            raise type(e)(f"{e} The {stopped} stopped.") from e
                        raise
                return {**self.info(), "stopped": stopped}
        finally:
            self._asked.pop()

    def _connect(self, wifi=False, udid=None, retries=1):
        """It counts as connected once it has its place back, because only then can it be used."""
        self._may_retry = False
        simulator, about = self.devices.connect(wifi, udid, retries)
        if self._closed.is_set():
            return
        try:
            self.location.attach(simulator, self.devices.bridge, about["udid"], about)
        except PhoneError as e:
            self._let_go()
            raise PhoneError("The iPhone did not answer. Unlock it, check the connection, and press Connect.") from e

    def _let_go(self):
        self.location.detach()
        self.devices.disconnect()

    # ── Keeping an eye on the phone ────────────────────────

    def start(self):
        """Connect in the background, then keep watching."""
        threading.Thread(target=self._watch, daemon=True).start()

    def _watch(self):
        try:
            self.connect(retries=5)
        except Problem as e:
            self._tell(e)
        while not self._closed.wait(LOOK_EVERY):
            self.check()

    def _tell(self, problem):
        """Nobody pressed anything, so a problem has to show by itself. That no phone is there is none."""
        print(f"[*] Not connected: {problem}")
        self.location.link.failed(str(problem) if isinstance(problem, (TunnelError, PhoneError)) else None)

    def check(self):
        """Look once. The connection works only while the exact tunnel it uses is there and the phone answers."""
        if not self._lock.acquire(blocking=False):
            return
        try:
            tunnels = self.devices.look()
            if tunnels is None:
                return
            is_here = self.devices.wanted in [t["udid"] for t in tunnels]
            tries_again = is_here and (self._may_retry or self.devices.tunnel is not None)
            if self.location.link.looked(self.devices.tunnel in tunnels, tries_again):
                return
            if self.devices.tunnel:     # only now, because letting go can take seconds
                self._let_go()
            if tries_again:
                self._connect()
            elif not is_here:
                self._may_retry = True
        except Problem as e:
            self._tell(e)
        finally:
            self._lock.release()

    def close(self):
        """Every way out of the app ends here."""
        if self._closed.is_set():
            return
        self._closed.set()
        self.location.link.close()
        self._let_go()
        tunnel_service.close_prompt()
