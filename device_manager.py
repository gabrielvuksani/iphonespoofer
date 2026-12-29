import asyncio
import atexit
import threading
import time

import requests as http_requests

from pymobiledevice3.remote.remote_service_discovery import RemoteServiceDiscoveryService
from pymobiledevice3.services.dvt.instruments.dvt_provider import DvtProvider
from pymobiledevice3.services.dvt.instruments.location_simulation import LocationSimulation


TUNNELD_PORT = 49151


class AsyncBridge:
    """Persistent asyncio event loop in a background thread."""

    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def run(self, coro):
        future = asyncio.run_coroutine_threadsafe(coro, self.loop)
        return future.result(timeout=30)


class DeviceManager:
    def __init__(self):
        self.rsd = None
        self.provider = None
        self.simulator = None
        self.bridge = AsyncBridge()
        self.device_info = {
            "name": None,
            "ios_version": None,
            "udid": None,
            "model": None,
            "connected": False,
            "connection_type": None,
        }
        atexit.register(self.shutdown)

    # ── Tunnel discovery ───────────────────────────────────

    @staticmethod
    def _list_tunnels(timeout=3):
        """Every phone the tunnel can see right now, as {udid, type, address, port}."""
        data = http_requests.get(f"http://127.0.0.1:{TUNNELD_PORT}", timeout=timeout).json()
        return [
            {
                "udid": udid,
                "type": "USB" if "USB" in entry.get("interface", "") else "WiFi",
                "address": entry["tunnel-address"],
                "port": entry["tunnel-port"],
            }
            for udid, entries in data.items()
            for entry in entries
        ]

    def _find_tunnel(self, prefer_wifi=False, udid=None, retries=15, delay=2):
        """Wait for a phone. Picks the one asked for, over the preferred connection if it has it."""
        wanted = "WiFi" if prefer_wifi else "USB"
        for attempt in range(retries):
            if attempt:
                time.sleep(delay)
            try:
                found = [t for t in self._list_tunnels(timeout=5) if udid in (None, t["udid"])]
            except (http_requests.RequestException, ValueError, KeyError) as e:
                print(f"  [{attempt + 1}/{retries}] Waiting for tunnel... ({e})")
                continue
            if found:
                return next((t for t in found if t["type"] == wanted), found[0])
            print(f"  [{attempt + 1}/{retries}] No iPhone found yet")
        raise ConnectionError(
            "No iPhone found. Plug it in, unlock it, tap Trust, and check that "
            "Developer Mode is on in Settings > Privacy & Security."
        )

    def get_all_devices(self):
        """Each phone once, with the ways it can be reached."""
        try:
            tunnels = self._list_tunnels()
        except (http_requests.RequestException, ValueError, KeyError):
            return []
        devices = {}
        for t in tunnels:
            devices.setdefault(t["udid"], set()).add(t["type"])
        return [{"udid": udid, "connection_types": sorted(types)} for udid, types in devices.items()]

    # ── Connection management ──────────────────────────────

    async def _init_connection(self, tunnel_address, tunnel_port):
        self.rsd = RemoteServiceDiscoveryService((tunnel_address, tunnel_port))
        await self.rsd.connect()

        props = {}
        try:
            props = self.rsd.peer_info.get("Properties", {})
        except Exception:
            pass

        self.device_info["name"] = props.get("DeviceClass", "iPhone")
        self.device_info["ios_version"] = (
            props.get("HumanReadableProductVersionString")
            or props.get("OSVersion")
            or "Unknown"
        )
        self.device_info["model"] = props.get("ProductType", "Unknown")
        self.device_info["udid"] = props.get("UniqueDeviceID", self.device_info.get("udid"))

        self.provider = DvtProvider(self.rsd)
        await self.provider.connect()

        self.simulator = LocationSimulation(self.provider)
        await self.simulator.connect()

    def connect(self, prefer_wifi=False, udid=None, retries=15, delay=2):
        """Connect to a phone, leaving any current one first."""
        self.disconnect()
        tunnel = self._find_tunnel(prefer_wifi=prefer_wifi, udid=udid, retries=retries, delay=delay)
        conn_type = tunnel["type"]
        self.device_info["udid"] = tunnel["udid"]
        self.device_info["connection_type"] = conn_type

        self.bridge.run(self._init_connection(tunnel["address"], tunnel["port"]))

        self.device_info["connected"] = True
        print(f"[+] Connected ({conn_type}): {self.device_info['name']} | "
              f"iOS {self.device_info['ios_version']} | "
              f"{self.device_info['model']}")
        return self.get_device_info()

    def disconnect(self):
        """Disconnect from the current device."""
        if self.provider:
            try:
                self.bridge.run(self.provider.close())
            except Exception:
                pass
            self.provider = None
            self.simulator = None
        if self.rsd:
            try:
                self.bridge.run(self.rsd.close())
            except Exception:
                pass
            self.rsd = None
        self.device_info["connected"] = False
        self.device_info["connection_type"] = None

    def get_device_info(self):
        """What we know about the phone. Says connected only while the tunnel still sees it."""
        info = dict(self.device_info)
        if info["connected"]:
            info["connected"] = any(d["udid"] == info["udid"] for d in self.get_all_devices())
        return info

    def shutdown(self):
        self.disconnect()
