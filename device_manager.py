"""Finds iPhones through the tunnel and connects to one."""

import asyncio
import concurrent.futures
import contextlib
import threading
import time

import requests as http_requests
from pymobiledevice3.dtx import DTXNsError
from pymobiledevice3.remote.remote_service_discovery import RemoteServiceDiscoveryService
from pymobiledevice3.services.dvt.instruments.device_info import DeviceInfoService
from pymobiledevice3.services.dvt.instruments.dvt_provider import DvtProvider
from pymobiledevice3.services.dvt.instruments.location_simulation import LocationSimulation

import tunnel_service
from errors import NoPhone, PhoneError, TunnelError

FAILED_LOOKS_ALLOWED = 2    # in a row, before a silent tunnel counts as gone
NO_LIST = (http_requests.RequestException, ValueError, KeyError, TypeError, AttributeError)     # no answer, or one from another program

NOT_FOUND = ("No iPhone found. Plug it in, unlock it, tap Trust, and check that "
             "Developer Mode is on in Settings > Privacy & Security.")
NOT_FOUND_BY_WIFI = ("No iPhone found. Wi-Fi has to be switched on once: plug the iPhone in, pick it in "
                     + ("iTunes and turn on \u201cSync with this iPhone over Wi-Fi\u201d." if tunnel_service.IS_WINDOWS
                        else "Finder and turn on \u201cShow this iPhone when on Wi-Fi\u201d.")
                     + " Then keep it unlocked and on the same Wi-Fi as this computer.")


def connection_type(interface):
    """USB or WiFi, or None when the tunnel's name for the connection does not say. A plain address can be either."""
    if interface.startswith("mobdev2-") or interface.startswith("usbmux-") and interface.endswith("-Network"):
        return "WiFi"
    if interface.startswith("usbmux-") and interface.endswith("-USB"):
        return "USB"
    return None


class AsyncBridge:
    """Persistent asyncio event loop in a background thread."""

    def __init__(self):
        self.loop = asyncio.SelectorEventLoop()     # the usual one on Windows can swallow what the phone answers
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def run(self, coro, timeout=30):
        future = asyncio.run_coroutine_threadsafe(coro, self.loop)
        try:
            return future.result(timeout)
        except concurrent.futures.TimeoutError:
            future.cancel()  # or it could still reach the phone later, after something newer
            raise


class Simulator(LocationSimulation):
    """The library's simulator, with a clear that fails when the phone did not get it."""

    async def clear(self):
        """The library asks for no answer here, so over a dead link it would look done. The phone does answer when
        asked to open a channel, and it gets everything on this connection in order. So its answer means it got the clear."""
        await super().clear()
        try:
            answer = await self.dtx.open_channel(DeviceInfoService)
        except DTXNsError:
            return  # no is an answer too
        self._closing = asyncio.create_task(self._close(answer))  # kept, or Python may drop it halfway

    @staticmethod
    async def _close(channel):
        """Nobody waits for this. The clear has already arrived, whatever happens here."""
        with contextlib.suppress(Exception):
            async with channel:
                pass


class DeviceManager:
    def __init__(self):
        self.bridge = AsyncBridge()
        self.simulator = None
        self.tunnel = None      # the exact tunnel in use
        self.wanted = None      # the phone the person uses, remembered while it is away
        self._rsd = None
        self._provider = None
        self._about = {}
        self._failed_looks = 0

    # ── Finding phones ─────────────────────────────────────

    @staticmethod
    def _list_tunnels(timeout=3):
        """Every way the tunnel can reach a phone right now, as {udid, type, address, port}."""
        data = tunnel_service.ask_tunnel(timeout).json()
        return [
            {
                "udid": udid,
                "type": connection_type(entry.get("interface", "")),
                "address": entry["tunnel-address"],
                "port": entry["tunnel-port"],
            }
            for udid, entries in data.items()
            for entry in entries
        ]

    def look(self):
        """The tunnels in sight, or None when it is too early to say."""
        try:
            tunnels = self._list_tunnels()
        except NO_LIST:
            self._failed_looks += 1
            return None if self._failed_looks <= FAILED_LOOKS_ALLOWED else []
        self._failed_looks = 0
        return tunnels

    def _find_tunnel(self, prefer_wifi, udid, retries, delay=2):
        """Wait for a phone. Picks the one asked for, over the preferred connection if it has it."""
        order = ("WiFi", None, "USB") if prefer_wifi else ("USB", None, "WiFi")
        others = False
        for attempt in range(retries):
            if attempt:
                time.sleep(delay)
            try:
                tunnels = self._list_tunnels(timeout=5)
            except NO_LIST as e:
                print(f"  [{attempt + 1}/{retries}] Waiting for tunnel... ({e})")
                continue
            found = [t for t in tunnels if udid in (None, t["udid"])]
            if found:
                return min(found, key=lambda t: order.index(t["type"]))
            others = bool(tunnels)
            print(f"  [{attempt + 1}/{retries}] No iPhone found yet")
        if others:
            raise NoPhone("The iPhone you were using is not here. To use another one, pick it from the menu at the top right.")
        raise NoPhone(NOT_FOUND_BY_WIFI if prefer_wifi else NOT_FOUND)

    def get_all_devices(self):
        """Each phone once, with the ways it can be reached as far as they are known. Only for the menu: what the app does
        depends on its own looks."""
        try:
            tunnels = self._list_tunnels()
        except NO_LIST as e:
            raise TunnelError("The app could not look for iPhones. Try again in a moment, or press Connect if none is connected.") from e
        devices = {}
        for t in tunnels:
            devices.setdefault(t["udid"], set()).add(t["type"])
        return [{"udid": udid, "connection_types": sorted(types - {None})} for udid, types in devices.items()]

    # ── Connecting ─────────────────────────────────────────

    async def _init_connection(self, address, port):
        self._rsd = RemoteServiceDiscoveryService((address, port))
        await self._rsd.connect()

        props = (self._rsd.peer_info or {}).get("Properties", {})
        self._about = {
            "name": props.get("DeviceClass", "iPhone"),
            "ios_version": props.get("HumanReadableProductVersionString") or props.get("OSVersion") or "Unknown",
            "model": props.get("ProductType", "Unknown"),
        }

        self._provider = DvtProvider(self._rsd)
        await self._provider.connect()

        self.simulator = Simulator(self._provider)
        await self.simulator.connect()

    def connect(self, prefer_wifi=False, udid=None, retries=10):
        """Connect to a phone, leaving any current one first. Unless told otherwise, stay with the same phone.
        Gives back the way to it and what is known about it, because close() can let go of both at any moment."""
        self.disconnect()
        if udid:
            self.wanted = udid
        tunnel = self._find_tunnel(prefer_wifi, self.wanted, retries)
        try:
            self.bridge.run(self._init_connection(tunnel["address"], tunnel["port"]))
        except Exception as e:
            print(f"[!] Could not connect: {e!r}")
            self.disconnect()
            raise PhoneError("The iPhone was found but did not connect. Unlock it, check that Developer Mode is on, and connect again.") from e
        simulator, about = self.simulator, self._about
        self.tunnel = tunnel
        self.wanted = tunnel["udid"]
        print(f"[+] Connected over {tunnel['type'] or 'an unknown connection'}")
        return simulator, {"udid": tunnel["udid"], "connection_type": tunnel["type"], **about}

    def disconnect(self):
        self.tunnel = self.simulator = None
        self._about = {}
        for service in (self._provider, self._rsd):
            if service:
                try:
                    self.bridge.run(service.close(), timeout=5)
                except Exception:
                    pass  # it is already gone
        self._provider = self._rsd = None
