import pytest

from device_manager import DeviceManager

USB = {"interface": "USB", "tunnel-address": "fd00::1", "tunnel-port": 1}
WIFI = {"interface": "en0", "tunnel-address": "fd00::2", "tunnel-port": 2}


@pytest.fixture
def manager(monkeypatch):
    m = DeviceManager()
    m.seen = {"mine": [USB, WIFI], "yours": [WIFI]}
    entries = lambda: [
        {"udid": u, "type": "USB" if e is USB else "WiFi", "address": e["tunnel-address"], "port": e["tunnel-port"]}
        for u, es in m.seen.items() for e in es
    ]
    monkeypatch.setattr(m, "_list_tunnels", lambda timeout=3: entries())

    async def connect(address, port):
        m.connected_to = address

    monkeypatch.setattr(m, "_init_connection", connect)
    return m


def test_connects_to_the_phone_you_picked(manager):
    assert manager.connect(udid="yours")["udid"] == "yours"
    assert manager.connect(udid="mine")["connection_type"] == "USB"
    assert manager.connect(udid="mine", prefer_wifi=True)["connection_type"] == "WiFi"


def test_says_so_when_the_phone_is_not_there(manager):
    with pytest.raises(ConnectionError, match="No iPhone found"):
        manager.connect(udid="someone-else", retries=1)


def test_notices_an_unplugged_phone_without_moving_it(manager, phone):
    manager.connect(udid="yours")
    manager.simulator = phone
    assert manager.get_device_info()["connected"]
    del manager.seen["yours"]
    assert not manager.get_device_info()["connected"]
    assert phone.sent == [] and phone.cleared == 0
