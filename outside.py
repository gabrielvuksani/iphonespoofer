"""The free services on the web, asked the way their rules want: with the app's name, and not too often."""

import threading
import time
from concurrent.futures import Future, wait

import requests as http_requests

from errors import LookupFailed, Superseded


def get(url, params=None, timeout=5):
    return http_requests.get(url, params=params, headers={"User-Agent": "iPhoneSpoofer"}, timeout=timeout)


class Service:
    """One service. Its requests go out at least this many seconds apart, also when they come side by side."""

    def __init__(self, name, url, gap):
        self._name, self._url, self._gap = name, url, gap
        self._free = 0
        self._lock = threading.Lock()

    def _wait(self, called_off):
        """Take a turn, but only once it is there. So a question that is called off while it waits is never sent, and takes none."""
        while True:
            with self._lock:
                now = time.monotonic()
                if called_off.is_set():
                    raise Superseded()
                if now >= self._free:
                    self._free = now + self._gap
                    return
                left = self._free - now
            called_off.wait(left)

    def ask(self, path="", params=None, timeout=5, called_off=None):
        """What it says, as a dictionary. That can also be why it cannot help. Whoever calls it off hears nothing more at once.
        What was already sent goes on until its time is over, because nobody can take that back."""
        called_off = called_off or threading.Event()
        self._wait(called_off)
        said = Future()

        def send():
            try:
                said.set_result(get(self._url + path, params, timeout))
            except Exception as e:
                said.set_exception(e)

        threading.Thread(target=send, daemon=True).start()
        while not wait([said], timeout=0.05).done:
            if called_off.is_set():
                raise Superseded()
        try:
            answer = said.result()
        except http_requests.RequestException as e:
            print(f"[!] {self._name} did not answer: {e!r}")
            raise LookupFailed(f"{self._name} did not answer. Check your internet connection and try again.") from None
        try:
            data = answer.json()
        except ValueError:
            data = None
        return data if isinstance(data, dict) else {}

    def trouble(self):
        """For an answer that is of no use, and not because of what was asked."""
        return LookupFailed(f"{self._name} has a problem right now. Wait a minute and try again.")


photon = Service("Search", "https://photon.komoot.io/api/", 0.3)
osrm = Service("The road service", "https://router.project-osrm.org/route/v1/driving/", 1)
