"""What the phone's own link says about a Reset. Both ends use the library's real connection."""

import asyncio
import socket
import types

import pytest
from pymobiledevice3.dtx import DTXConnection, DTXService, dtx_on_invoke
from pymobiledevice3.services.dvt.instruments.device_info import DeviceInfoService
from pymobiledevice3.services.dvt.instruments.dvt_provider import DvtProvider
from pymobiledevice3.services.dvt.instruments.location_simulation import LocationSimulationService

import location_service
from device_manager import Simulator
from errors import PhoneError
from location_service import LocationService


class Link:
    """A simulator on one end and a stand-in phone on the other."""

    def __init__(self, bridge):
        self.bridge = bridge
        self.heard = heard = []

        class OnThePhone(DTXService):
            IDENTIFIER = LocationSimulationService.IDENTIFIER

            @dtx_on_invoke("simulateLocationWithLatitude:longitude:")
            async def place(self, lat, lon):
                heard.append((lat, lon))

            @dtx_on_invoke("stopLocationSimulation")
            async def stop(self):
                heard.append("clear")

        self.on_the_phone = OnThePhone
        self.simulator = bridge.run(self._open())

    async def _open(self):
        here, there = socket.socketpair()
        self.app, self.phone = [DTXConnection(*await asyncio.open_connection(sock=end)) for end in (here, there)]
        self.phone.register_service(self.on_the_phone)
        await asyncio.gather(self.app.connect(), self.phone.connect())
        simulator = Simulator(DvtProvider(types.SimpleNamespace(product_version="18.0"), dtx=self.app))
        await simulator.connect()
        return simulator

    def go_quiet(self):
        """The cable is out, but this side has not noticed: what it sends goes nowhere and nothing comes back."""
        async def stop_listening():
            self.phone._writer.transport.pause_reading()

        self.bridge.run(stop_listening())

    def close(self):
        async def both():
            for end in (self.app, self.phone):
                await end.aclose()

        self.bridge.run(both())


@pytest.fixture
def link(bridge, monkeypatch):
    monkeypatch.setattr(location_service, "ANSWER_TIME", 1)
    link = Link(bridge)
    yield link
    link.close()


def test_a_reset_the_phone_got_works(link, bridge, clock):
    service = LocationService(clock)
    service.attach(link.simulator, bridge, "mine")
    for _ in range(2):
        service.set_location(1, 2)
        service.clear_location()
        assert link.heard[-1] == "clear" and service.get_current() is None
    service.detach()


def test_a_phone_that_refuses_the_question_did_get_the_clear(link, bridge, clock):
    """The question is only there for its answer, and no is an answer too."""
    class Refuses(DTXService):
        IDENTIFIER = DeviceInfoService.IDENTIFIER

        def __init__(self, ctx):
            raise RuntimeError("not here")

    link.phone.register_service(Refuses)
    service = LocationService(clock)
    service.attach(link.simulator, bridge, "mine")
    service.set_location(1, 2)
    service.clear_location()
    assert link.heard[-1] == "clear" and service.get_current() is None
    service.detach()


def test_a_reset_on_a_quiet_link_is_an_error_and_stays_wanted(link, bridge, clock, phone):
    """The library sends the clear without asking for an answer, so it cannot tell by itself."""
    service = LocationService(clock)
    service.attach(link.simulator, bridge, "mine")
    service.set_location(1, 2)
    link.go_quiet()
    with pytest.raises(PhoneError):
        service.clear_location()
    assert service.get_current() == {"lat": 1.0, "lon": 2.0}
    service.detach()
    service.attach(phone, bridge, "mine")
    assert phone.sent == [] and phone.cleared == 1
    service.detach()
