"""The phone in use: connects to it, notices when it goes, and picks it up again when it returns."""

import threading

import tunnel_service
from device_manager import DeviceManager
from errors import PhoneError, Problem, TunnelError
from location_service import LocationService

LOOK_EVERY = 3  # seconds
NO_PHONE = dict.fromkeys(("udid", "connection_type", "name", "ios_version", "model"), None) | {"connected": False, "lost": False}
AGAIN = {**NO_PHONE, "connecting": True}    # it stopped answering, so the app connects to it again


class Connection:
    def __init__(self):
        self.devices = DeviceManager()
        self.location = LocationService()
        self._lock = threading.Lock()       # one attempt to connect at a time
        self._asked = []                    # one for each time someone asked to connect, until that is over
        self._now = NO_PHONE                # what the page may know. Always replaced whole, so it never says half of two things
        self._may_retry = False             # once for each time the phone goes away
        self._closed = threading.Event()

    def info(self):
        """Never waits, whatever the phone does. It is lost when the last connection ended by itself. One that stopped
        answering is not, because the person has heard about that already."""
        return {"connecting": bool(self._asked), **(AGAIN if self.location.silent else self._now)}

    def connect(self, wifi=False, udid=None, retries=10):
        """Connect to a phone. Without a name this shares an attempt that has just worked.
        Someone asked for it, so what it stopped is part of the answer and no interruption."""
        self._asked.append(True)
        try:
            tunnel_service.ensure_tunnel()
            with self._lock:
                stopped = None
                if udid or not self.devices.tunnel or self.location.silent:
                    self._now = NO_PHONE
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
        self.devices.connect(wifi, udid, retries)
        if self._closed.is_set():
            return
        about = self.devices.info()     # now, because close() can let go of it while its place is set
        try:
            self.location.attach(self.devices.simulator, self.devices.bridge, self.devices.wanted)
        except PhoneError as e:
            self._let_go()
            raise PhoneError("The iPhone did not answer. Unlock it, check the connection, and press Connect.") from e
        self._now = {**about, "connected": True, "lost": False}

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
                is_listed = self.devices.tunnel in tunnels
                if is_listed and not self.location.silent:
                    return
                self._may_retry = True
                self._now = AGAIN if is_listed else {**NO_PHONE, "lost": True}  # first, because letting go can take seconds
                self._let_go()
            if self.devices.wanted not in [t["udid"] for t in tunnels]:
                self._may_retry = True
            elif self._may_retry:
                self._connect()
        except Problem as e:
            self._now = {**NO_PHONE, "lost": self._now["lost"]}
            self._tell(e)
        finally:
            self._lock.release()

    def close(self):
        """Every way out of the app ends here."""
        if self._closed.is_set():
            return
        self._closed.set()
        self._now = NO_PHONE
        self._let_go()
        tunnel_service.close_prompt()
