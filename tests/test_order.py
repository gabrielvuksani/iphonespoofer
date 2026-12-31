"""What was called off stays off, whichever message arrives first. With real requests to the real server."""

import http.client
import json
import threading
import time
import uuid

import pytest
from werkzeug.serving import make_server

import app
import geo
import location_service
from conftest import Phone

HOME, ROME = {"lat": 40.0, "lon": -74.0}, {"lat": 41.8902, "lon": 12.4922}
STREET = [{"lat": 48.0, "lng": 2.0}, {"lat": 48.1, "lng": 2.0}]
OTHER = [{"lat": -33.0, "lng": 151.0}, {"lat": -33.1, "lng": 151.0}]
noted = threading.Semaphore(0)      # one for each message the app has begun to read


class Noted(location_service.Order):
    def __init__(self):
        super().__init__()
        noted.release()


@pytest.fixture
def server(phone, bridge, monkeypatch):
    location = location_service.LocationService()
    monkeypatch.setattr(app.connection, "location", location)
    monkeypatch.setattr(app, "Order", Noted)
    location.attach(phone, bridge, "mine")
    location.set_location(*HOME.values())
    running = make_server("127.0.0.1", 0, app.app, threaded=True)
    threading.Thread(target=running.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    yield running.server_port
    running.shutdown()
    running.server_close()
    location.detach()


class Message:
    """One request, which can be held up on its way or while it is being read."""

    def __init__(self, port, path, body):
        self._body, self._path = json.dumps(body).encode(), path
        self._connection = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
        self._sent = 0

    def _send_most(self):
        self._connection.putrequest("POST", self._path)
        self._connection.putheader("Content-Type", "application/json")
        self._connection.putheader("Content-Length", str(len(self._body)))
        self._connection.endheaders()
        self._sent = len(self._body) - 1
        self._connection.send(self._body[:self._sent])

    def begin(self):
        """All but the end of it arrives, and the app begins to read it."""
        while noted.acquire(blocking=False):
            pass
        self._send_most()
        assert noted.acquire(timeout=10)

    def finish(self):
        if not self._sent:
            self._send_most()
        self._connection.send(self._body[self._sent:])
        answer = self._connection.getresponse()
        self.said = json.loads(answer.read())
        self._connection.close()
        return answer.status


class Page:
    """Numbers what it sends, like the real one, and says which connection it showed at the press."""

    def __init__(self, port):
        self._port, self._id, self._turn = port, str(uuid.uuid4()), 0

    def give(self, path, **body):
        self._turn += 1
        here = {"phone": "mine", "connection": status()["connection"]}
        return Message(self._port, path, {**here, "page": self._id, "turn": self._turn, **body})

    def do(self, path, **body):
        return self.give(path, **body).finish()


@pytest.fixture
def page(server):
    return Page(server)


def status():
    return app.connection.location.status()


def moving():
    return status()["moving"]


def unplug(on_purpose=False):
    """As the connection does it: first the status says so, then it lets go."""
    app.connection.location.link.drop()
    app.connection.location.detach(on_purpose)


def went_near(phone, place, metres=5000):
    return any(geo.distance(sent, place) < metres for sent in phone.sent)


START = ("/api/route/start", {"waypoints": STREET, "speed": 5, "track": True})
NEWER = {
    "stop": [("/api/route/stop", {})],
    "stop and reset": [("/api/route/stop", {}), ("/api/location/clear", {})],
    "reset": [("/api/location/clear", {})],
    "warp": [("/api/location/set", ROME)],
    "wander": [("/api/wander/start", {**HOME, "radius": 100, "speed": 5})],
    "another route": [("/api/route/start", {"waypoints": OTHER, "speed": 5, "track": True})],
}


@pytest.mark.parametrize("held_up", ["on its way", "while it is read"])
@pytest.mark.parametrize("newer", NEWER)
def test_a_late_start_does_nothing(page, phone, newer, held_up):
    late = page.give(START[0], **START[1])
    if held_up == "while it is read":
        late.begin()
    for path, body in NEWER[newer]:
        assert page.do(path, **body) == 200
    before = moving(), status()["real"]
    assert late.finish() == 409
    time.sleep(0.05)
    assert not went_near(phone, (48.0, 2.0)) and (moving(), status()["real"]) == before
    assert page.do(START[0], **START[1]) == 200 and moving() == "route", "a new one starts as always"


@pytest.mark.parametrize("held_up", ["on its way", "while it is read"])
def test_a_late_start_of_a_very_long_track_does_nothing(page, phone, held_up):
    long = [{"lat": 48 + n / 1e6, "lng": 2.0} for n in range(300_000)]
    late = page.give(START[0], waypoints=long, speed=5, track=True)
    outcome = []
    if held_up == "while it is read":   # all of it has arrived, and reading it takes longer than the two after it
        reading = threading.Thread(target=lambda: outcome.append(late.finish()))
        late.begin()
        reading.start()
    assert page.do("/api/route/stop") == 200 and page.do("/api/location/clear") == 200
    if held_up == "on its way":
        outcome.append(late.finish())
    else:
        reading.join(20)
    time.sleep(0.05)
    assert outcome == [409] and moving() is None and status()["real"] and not went_near(phone, (48.0, 2.0))


@pytest.mark.parametrize("newer", ["stop and reset", "warp"])
def test_a_page_that_was_opened_again_calls_off_what_the_old_one_sent(server, phone, newer):
    """Reloading does not take back what is already on its way."""
    old = Page(server)
    for _ in range(5):
        old.give("/api/route/stop")
    late = old.give(START[0], **START[1])
    late.begin()
    reloaded = Page(server)
    for path, body in NEWER[newer]:
        assert reloaded.do(path, **body) == 200, "it counts from one again"
    assert late.finish() == 409
    assert moving() is None and not went_near(phone, (48.0, 2.0))


def test_two_windows_both_work(server):
    one, two = Page(server), Page(server)
    for _ in range(3):
        assert one.do("/api/location/set", **ROME) == 200
    assert two.do(START[0], **START[1]) == 200 and moving() == "route"
    assert one.do("/api/route/stop") == 200 and moving() is None
    assert two.do("/api/wander/start", **ROME, radius=100, speed=5) == 200 and moving() == "wander"


KINDS = {
    "route": START,
    "wander": ("/api/wander/start", {**HOME, "radius": 100, "speed": 5}),
    "joystick": ("/api/joystick/move", {"direction": "n", "speed": 5, "press": "2"}),
}


@pytest.mark.parametrize("kind", KINDS)
def test_a_late_stop_leaves_what_was_started_after_it_alone(page, kind):
    path, body = KINDS[kind]
    late = page.give(f"/api/{kind}/stop")
    assert page.do(path, **body) == 200
    assert late.finish() == 409, "so nobody says that it stopped"
    assert moving() == kind
    assert page.do(f"/api/{kind}/stop") == 200 and moving() is None


def test_a_late_stop_still_ends_what_it_was_meant_for(page, monkeypatch):
    """The wander goes on while a later start looks up its roads."""
    asked, answer = threading.Event(), threading.Event()

    def roads(points, called_off):
        asked.set()
        answer.wait(10)
        return points

    monkeypatch.setattr(location_service, "find_roads", roads)
    page.do(*KINDS["wander"][:1], **KINDS["wander"][1])
    late = page.give("/api/wander/stop")
    start = page.give(START[0], waypoints=STREET, speed=5)
    outcome = []
    starting = threading.Thread(target=lambda: outcome.append(start.finish()))
    starting.start()
    assert asked.wait(10) and moving() == "wander"
    assert late.finish() == 200 and moving() is None and status()["lookup"], "the start goes on"
    answer.set()
    starting.join(10)
    assert outcome == [200] and moving() == "route"


@pytest.mark.parametrize("path, name", [("/api/location/set", "Warp"), ("/api/location/clear", "Reset"), ("/api/location/undo", "Undo")])
def test_what_comes_too_late_says_so_unless_the_phone_goes_somewhere_else_now(page, path, name):
    page.do("/api/location/set", **ROME)
    late, later = page.give(path, **HOME), page.give(path, **HOME)
    assert page.do(*KINDS["joystick"][:1], **KINDS["joystick"][1]) == 200
    assert late.finish() == 410 and late.said["error"].startswith(f"{name} was skipped") and moving() == "joystick"
    assert page.do("/api/location/set", **ROME) == 200
    assert later.finish() == 409, "a later Warp took its place, so there is nothing to tell"


@pytest.mark.parametrize("kind", ["wander", "joystick"])
def test_stopping_something_else_calls_no_route_off(page, kind):
    """As when a key is let go just after pressing Start."""
    late = page.give(START[0], **START[1])
    assert page.do(f"/api/{kind}/stop") == 200
    assert late.finish() == 200 and moving() == "route"


def test_what_is_refused_calls_nothing_off(page):
    late = page.give(START[0], **START[1])
    assert page.do("/api/location/set", lat=91, lon=0) == 400
    assert page.do("/api/location/set", **{**ROME, "phone": "yours"}) == 412
    assert page.do("/api/location/undo", **ROME) == 400
    assert late.finish() == 200 and moving() == "route"


@pytest.mark.parametrize("late, newer", [("resume", "pause"), ("pause", "resume")])
def test_pause_and_resume_keep_their_order(page, late, newer):
    page.do(START[0], **START[1])
    if late == "resume":
        page.do("/api/route/pause")
    old = page.give(f"/api/route/{late}")
    assert page.do(f"/api/route/{newer}") == 200
    assert old.finish() == 409
    assert status()["route"]["paused"] == (newer == "pause")


def test_a_late_resume_leaves_a_newer_route_paused(page):
    page.do(START[0], **START[1])
    late = page.give("/api/route/resume")
    page.do(START[0], waypoints=OTHER, speed=5, track=True)
    page.do("/api/route/pause")
    assert late.finish() == 409 and status()["route"]["paused"]


def test_the_stop_button_ends_the_press_it_was_meant_for(page):
    """It lets go of the key and asks to stop. The second message comes after the next press."""
    page.do("/api/joystick/move", direction="n", speed=5, press="1")
    assert page.do("/api/joystick/stop", press="1") == 200
    late = page.give("/api/joystick/stop")
    assert page.do("/api/joystick/move", direction="e", speed=5, press="2") == 200
    assert late.finish() == 409 and moving() == "joystick"


def test_the_stop_button_of_a_page_that_was_opened_again_stops_what_is_running(server):
    old = Page(server)
    for _ in range(5):
        old.do("/api/joystick/stop")
    old.do("/api/joystick/move", direction="n", speed=5, press="1")
    assert Page(server).do("/api/joystick/stop") == 200 and moving() is None


OTHERS = {
    "warp": ("/api/location/set", ROME),
    "undo": ("/api/location/undo", HOME),
    "pause": ("/api/route/pause", {}),
}
ENDINGS = {"pulled": (False, "mine"), "the same one again": (True, "mine"), "another one": (True, "yours")}


@pytest.mark.parametrize("held_up", ["in the browser", "while it is read"])
@pytest.mark.parametrize("ending", ENDINGS)
@pytest.mark.parametrize("command", [*KINDS, *OTHERS])
def test_a_command_ends_with_the_connection_it_was_pressed_for(page, phone, bridge, command, ending, held_up):
    """The iPhone is back before the message is, or before the rest of it. Nobody asked this connection for it."""
    page.do("/api/location/set", **{"lat": 40.01, "lon": -74.0})
    path, body = {**KINDS, **OTHERS}[command]
    late = page.give(path, **body)
    if held_up == "while it is read":
        late.begin()
    on_purpose, udid = ENDINGS[ending]
    unplug(on_purpose)
    app.connection.location.attach(back := Phone(), bridge, udid)
    sent, before = len(phone.sent), status()
    assert late.finish() == (412 if udid == "yours" else 410) and "othing was changed" in late.said["error"]
    after = status()
    assert [after[key] for key in ("moving", "location", "lookup", "notices")] == [before[key] for key in ("moving", "location", "lookup", "notices")]
    assert len(phone.sent) == sent and not went_near(back, (48.0, 2.0)) and not went_near(back, tuple(ROME.values()))
    if udid == "mine" and command != "pause":
        again = page.give(path, **body)
        assert again.finish() == 200, "a new one works at once"


@pytest.mark.parametrize("held_up", ["in the browser", "while it is read"])
@pytest.mark.parametrize("command", [*KINDS, "warp"])
def test_what_was_given_without_an_iphone_does_not_wait_for_one(page, bridge, command, held_up):
    """A moment earlier it would have been refused. How long it takes must not decide where the iPhone goes."""
    path, body = {**KINDS, **OTHERS}[command]
    unplug()
    late = page.give(path, **body)
    if held_up == "while it is read":
        late.begin()
    app.connection.location.attach(back := Phone(), bridge, "mine")
    assert late.finish() == 410 and moving() is None and status()["location"] == HOME
    assert not went_near(back, (48.0, 2.0)) and not went_near(back, tuple(ROME.values()))
    assert page.do(path, **body) == 200, "a new one works at once"


@pytest.mark.parametrize("shown", ["nothing", None, "7", 7.0, True])
def test_a_command_that_names_no_connection_is_for_none(page, phone, shown):
    path, body = OTHERS["warp"]
    message = page.give(path, **{**body, "connection": shown})
    assert message.finish() == 410 and "othing was changed" in message.said["error"]
    unplug()
    message = page.give(path, **{**body, "connection": shown})
    assert message.finish() == 503 and "No iPhone was connected" in message.said["error"]
    assert all(geo.distance(sent, tuple(HOME.values())) <= 6 for sent in phone.sent) and phone.cleared == 0, "it is only held where it was"


def test_each_connection_has_a_number_of_its_own(bridge):
    """Also one that an earlier run of the app gave. None is shown while there is no connection."""
    numbers = []
    for _ in range(2):
        location = location_service.LocationService()
        assert location.status()["connection"] is None
        for udid in ("mine", "mine", "yours"):
            location.attach(Phone(), bridge, udid)
            numbers.append(location.status()["connection"])
        location.link.looked(False, False)
        assert location.status()["connection"] is None
        location.detach()
        time.sleep(0.01)    # opening the app again takes longer
    assert numbers == sorted(set(numbers)) and len(numbers) == 6


def test_a_reset_that_is_still_being_read_reaches_its_iphone(page, bridge):
    late = page.give("/api/location/clear")
    late.begin()
    unplug()
    app.connection.location.attach(back := Phone(), bridge, "mine")
    assert late.finish() == 200 and back.cleared == 1 and status()["real"]


def test_a_press_that_is_already_over_does_not_begin(page):
    late = page.give("/api/joystick/move", direction="n", speed=5, press="1")
    assert page.do("/api/joystick/stop", press="1") == 200
    assert late.finish() == 409 and moving() is None
