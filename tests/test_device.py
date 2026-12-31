"""Which phone is in use, and whether its connection still works."""

import asyncio
import threading
import time
import types

import pytest
import requests

import device_manager
import location_service
import tunnel_service
from conftest import Phone
from connection import Connection
from errors import NoPhone, PhoneError, Problem, StillConnecting, TunnelError

USB = {"type": "USB", "address": "fd00::1", "port": 1}
WIFI = {"type": "WiFi", "address": "fd00::2", "port": 2}
YOURS = {"type": "WiFi", "address": "fd00::3", "port": 3}


@pytest.fixture
def link(monkeypatch):
    """A real connection, with stand-ins for the tunnel's list and the phones behind it."""
    monkeypatch.setattr(tunnel_service, "ensure_tunnel", lambda: None)
    c = Connection()
    c.seen = {"mine": [USB, WIFI], "yours": [YOURS]}
    c.phones = {}       # address -> what that connection was sent
    c.refuse = set()    # addresses that will not connect
    c.tries = 0

    def listing(timeout=3):
        if c.seen is None:
            raise requests.ConnectTimeout("slow")
        return [{"udid": udid, **tunnel} for udid, tunnels in c.seen.items() for tunnel in tunnels]

    async def connect(address, port):
        c.tries += 1
        if address in c.refuse:
            raise OSError("no developer mode")
        c.devices.simulator = c.phones[address] = Phone()

    monkeypatch.setattr(c.devices, "_list_tunnels", listing)
    monkeypatch.setattr(c.devices, "_init_connection", connect)
    yield c
    c.location.detach()


def test_connects_to_the_phone_you_picked(link):
    assert link.connect(udid="yours")["udid"] == "yours"
    assert link.connect(udid="mine")["connection_type"] == "USB"
    assert link.connect(udid="mine", wifi=True)["connection_type"] == "WiFi"


def test_says_so_when_the_phone_is_not_there(link):
    with pytest.raises(NoPhone, match="top right"):
        link.connect(udid="someone-else", retries=1)
    link.seen = {}
    with pytest.raises(NoPhone, match="Plug it in"):
        link.connect(retries=1)
    with pytest.raises(NoPhone, match="iPhone (when on|over) Wi-Fi"):     # what has to be switched on for that first
        link.connect(wifi=True, retries=1)


def test_notices_an_unplugged_phone_without_moving_it(link):
    link.connect(udid="yours")
    assert link.info()["connected"]
    del link.seen["yours"]
    link.check()
    info = link.info()
    assert not info["connected"] and info["connection_type"] is None
    phone = link.phones[YOURS["address"]]
    assert phone.sent == [] and phone.cleared == 0
    with pytest.raises(NoPhone):
        link.location.set_location(1, 2)


def test_a_slow_or_failed_look_is_not_a_disconnect(link):
    link.connect(udid="mine")
    seen, link.seen = link.seen, None
    link.check()
    link.check()
    assert link.info()["connected"]
    link.seen = seen
    link.check()
    assert link.info()["connected"] and link.tries == 1
    link.seen = None
    for _ in range(3):
        link.check()
    assert not link.info()["connected"], "a tunnel that never answers is gone"


def test_a_phone_that_returns_is_connected_again_and_gets_its_place(link):
    link.connect(udid="mine")
    link.location.set_location(40, -74)
    link.seen = {"yours": [YOURS]}
    link.check()
    assert not link.info()["connected"]
    link.seen["mine"] = [{**USB, "address": "fd00::9"}]
    link.check()
    assert link.info()["connected"]
    assert link.phones["fd00::9"].sent[0] == (40, -74)


def test_a_phone_that_was_away_for_hours_goes_back_to_its_real_place(link, clock):
    link.location._clock = clock
    link.connect(udid="mine")
    link.location.set_location(40, -74)
    link.seen = {}
    link.check()
    clock.time += 9 * 3600
    link.seen["mine"] = [{**USB, "address": "fd00::9"}]
    link.check()
    back = link.phones["fd00::9"]
    assert link.info()["connected"] and back.sent == [] and back.cleared == 1
    assert "away for a while" in link.location.status()["notices"][-1]["text"]


def test_a_replug_between_two_looks_is_noticed(link):
    """The phone is listed both times, but at a new address, so the old connection is dead."""
    link.connect(udid="mine")
    link.seen["mine"] = [{**USB, "port": 99}]
    link.check()
    assert link.info()["connected"] and link.tries == 2


def test_pulling_the_cable_moves_to_wifi(link):
    link.connect(udid="mine")
    link.seen["mine"] = [WIFI]
    link.check()
    assert link.info()["connection_type"] == "WiFi"


def test_the_app_never_picks_another_phone_by_itself(link):
    link.connect(udid="mine")
    link.location.set_location(40, -74)
    del link.seen["mine"]
    for _ in range(3):
        link.check()
    with pytest.raises(NoPhone, match="top right"):
        link.connect(retries=1)
    assert not link.info()["connected"]
    assert YOURS["address"] not in link.phones


def test_it_tries_once_each_time_the_phone_returns(link):
    link.connect(udid="mine")
    del link.seen["mine"]
    link.check()
    link.seen["mine"] = [USB]
    link.refuse.add(USB["address"])
    for _ in range(5):
        link.check()
    assert link.tries == 2
    del link.seen["mine"]
    link.check()
    link.seen["mine"], link.refuse = [USB], set()
    link.check()
    assert link.info()["connected"] and link.tries == 3


def said(link):
    return [n["text"] for n in link.location.status()["notices"]]


def test_a_phone_that_is_there_but_refuses_at_the_start_is_shown(link, monkeypatch):
    """Developer Mode is still off, as at the first use."""
    link.seen, link.refuse = {"mine": [USB]}, {USB["address"]}
    monkeypatch.setattr(link._closed, "wait", lambda seconds: True)
    link._watch()
    assert len(said(link)) == 1 and "Developer Mode" in said(link)[0]
    link.refuse = set()
    link.connect()
    assert said(link) == [], "it is solved"


def test_no_phone_at_all_is_no_problem(link, monkeypatch):
    link.seen = {}
    monkeypatch.setattr(link._closed, "wait", lambda seconds: True)
    monkeypatch.setattr(time, "sleep", lambda seconds: None)
    link._watch()
    link.check()
    assert said(link) == []


def test_a_phone_that_refuses_when_it_comes_back_is_shown_once(link):
    link.connect(udid="mine")
    link.refuse = {USB["address"]}
    for _ in range(3):
        del link.seen["mine"]
        link.check()
        link.seen["mine"] = [USB]
        for _ in range(3):
            link.check()
    assert len(said(link)) == 1 and "Developer Mode" in said(link)[0]
    link.refuse = set()
    link.connect()
    assert said(link) == []


def go_silent(link, clock):
    """The phone stops answering, but the tunnel goes on listing it."""
    phone = link.phones[USB["address"]]
    phone.broken = True
    clock.run(link.location, 20)


def test_a_phone_that_stops_answering_is_connected_again(link, clock):
    link.location._clock = clock
    link.connect(udid="mine")
    link.location.set_location(40, -74)
    link.check()
    assert link.tries == 1
    go_silent(link, clock)
    link.check()
    assert link.tries == 2 and link.info()["connected"]
    assert link.phones[USB["address"]].sent[0] == (40, -74), "it has its place back"
    assert said(link) == []
    link.check()
    assert link.tries == 2


def test_a_phone_that_stays_silent_is_tried_once_and_shown(link, clock):
    link.location._clock = clock
    link.connect(udid="mine")
    link.location.start_route([{"lat": 40, "lng": -74}, {"lat": 41, "lng": -74}], 5, track=True)
    link.refuse = {USB["address"]}
    go_silent(link, clock)
    for _ in range(5):
        link.check()
    assert link.tries == 2 and not link.info()["connected"]
    assert "so the route stopped" in said(link)[0] and "Developer Mode" in said(link)[1] and len(said(link)) == 2


STOPPED_ANSWERING = "The iPhone stopped answering. The app is connecting to it again."


def state(link):
    """What the badge shows. While anyone connects it says so, also when an iPhone works."""
    info = link.info()
    return next((key for key in ("connecting", "connected", "lost") if info[key]), None)


def test_a_phone_that_stopped_answering_does_not_count_as_connected(link, clock):
    """The status says the same as the notice, from that moment on, also while nobody can say which phones are there."""
    link.location._clock = clock
    link.connect(udid="mine")
    link.location.set_location(40, -74)
    link.phones[USB["address"]].broken = True
    clock.run(link.location, 10)
    assert state(link) == "connected" and said(link) == [], "a few missed answers are no reason"
    clock.run(link.location, 10)
    seen, link.seen = link.seen, None
    for look in (lambda: None, link.check, link.check):
        look()
        assert said(link) == [STOPPED_ANSWERING] and state(link) == "connecting"
        assert not link.info()["lost"] and link.info()["udid"] is None and link.tries == 1
    link.seen = seen
    link.check()
    assert state(link) == "connected" and link.tries == 2 and said(link) == []


@pytest.mark.parametrize("works", [True, False])
def test_the_status_goes_on_saying_that_a_silent_phone_is_being_connected(link, clock, monkeypatch, works):
    link.location._clock = clock
    link.connect(udid="mine")
    link.location.set_location(40, -74)
    go_silent(link, clock)
    if not works:
        link.refuse = {USB["address"]}
    seen = []
    for thing, name in ((link.location, "detach"), (link.devices, "disconnect"), (link.devices, "_find_tunnel")):
        def held(*args, real=getattr(thing, name), **kwargs):
            seen.append(state(link))
            result = real(*args, **kwargs)
            seen.append(state(link))
            return result
        monkeypatch.setattr(thing, name, held)
    link.check()
    assert set(seen) == {"connecting"} and len(seen) >= 8
    assert state(link) == ("connected" if works else None), "and when it failed it is not connecting any more"
    assert not link.info()["lost"] and len(said(link)) == (0 if works else 1)


GAVE_UP = "The iPhone stopped answering. Check the connection and press Connect."


def test_a_silent_phone_that_is_not_listed_any_more_is_given_up(link, clock):
    """It is not lost on top of that, or the page would say that it disconnected too."""
    link.location._clock = clock
    link.connect(udid="mine")
    link.location.set_location(40, -74)
    go_silent(link, clock)
    link.seen = {}
    link.check()
    assert state(link) is None and said(link) == [GAVE_UP]


def silent(link, clock):
    link.location._clock = clock
    link.connect(udid="mine")
    link.location.set_location(40, -74)
    go_silent(link, clock)
    assert state(link) == "connecting"


def while_it_lets_go(link, act):
    """This happens after the app has decided about the connection, and before it is let go of."""
    real = link.location.detach

    def detach(*args, **kwargs):
        link.location.detach = real
        act()
        return real(*args, **kwargs)

    link.location.detach = detach


def test_an_answer_that_comes_too_late_makes_nothing_connected(link, clock):
    silent(link, clock)
    link.refuse, seen = {USB["address"]}, []

    def warp():
        link.phones[USB["address"]].broken = False
        link.location.set_location(41, -74)
        seen.append((state(link), said(link)))

    while_it_lets_go(link, warp)
    link.check()
    assert seen == [("connecting", [STOPPED_ANSWERING])]
    assert state(link) is None and len(said(link)) == 1 and "Developer Mode" in said(link)[0]


@pytest.mark.parametrize("is_silent", [False, True])
def test_a_miss_that_comes_too_late_promises_nothing(link, clock, is_silent):
    """The iPhone is gone, and only then a movement on it misses its last answer."""
    if is_silent:
        silent(link, clock)
    else:
        link.location._clock = clock
        link.connect(udid="mine")
        link.location.set_location(40, -74)
    link.phones[USB["address"]].broken = True
    link.seen = {}
    while_it_lets_go(link, lambda: (link.location.start_wander(40, -74, 100, 5), clock.run(link.location, 10)))
    link.check()
    assert state(link) == (None if is_silent else "lost")
    assert "so the wander stopped" in said(link)[0] and said(link)[1:] == ([GAVE_UP] if is_silent else [])


class ThenOnce:
    """A lock. Right after it is let go of for the first time, this happens."""

    def __init__(self, lock, act):
        self.acquire, self.release, self._act = lock.acquire, lock.release, act

    def __enter__(self):
        self.acquire()

    def __exit__(self, *about):
        self.release()
        act, self._act = self._act, lambda: None
        act()


@pytest.mark.parametrize("press", ["worked", "failed", "waits"])
def test_a_first_attempt_that_failed_says_nothing_over_a_press_that_came_later(link, monkeypatch, press):
    """Someone pressed Connect just as the attempt of the start had failed. Only what became of that press counts."""
    monkeypatch.setattr(link._closed, "wait", lambda seconds: True)
    prompt, accepted, pressed = threading.Event(), threading.Event(), threading.Thread(target=link.connect)
    link.refuse, link.seen = {USB["address"]}, {"mine": [USB]}

    def connect():
        link.refuse = set()
        if press == "worked":
            link.connect()
        elif press == "failed":
            link.seen = {}
            with pytest.raises(NoPhone):
                link.connect(retries=1)
        else:
            monkeypatch.setattr(tunnel_service, "ensure_tunnel", lambda: (prompt.set(), accepted.wait(5)))
            pressed.start()
            assert prompt.wait(5)

    link._lock = ThenOnce(link._lock, connect)
    link._watch()
    assert state(link) == {"worked": "connected", "failed": None, "waits": "connecting"}[press]
    assert [text[:16] for text in said(link)] == (["No iPhone found."] if press == "failed" else [])
    if press == "waits":
        accepted.set()
        pressed.join(5)
        assert said(link) == [] and state(link) == "connected"


def test_a_prompt_that_is_refused_is_said_once(link, monkeypatch):
    """Someone pressed Connect while the prompt of the start was open, so both share it."""
    monkeypatch.setattr(link._closed, "wait", lambda seconds: True)
    asked = []

    def refused():
        asked.append(1)
        if len(asked) == 1:
            with pytest.raises(TunnelError):
                link.connect()
        raise TunnelError("The admin prompt was not accepted.")

    monkeypatch.setattr(tunnel_service, "ensure_tunnel", refused)
    link._watch()
    assert len(asked) == 2 and said(link) == ["The admin prompt was not accepted."] and state(link) is None


def test_the_app_says_that_it_connects_while_it_does_so_by_itself(link):
    """Not that there is no iPhone, and not why it did not work before."""
    link.connect(udid="mine")
    link.seen, link.refuse = {}, {USB["address"]}
    link.check()
    link.seen = {"mine": [USB]}
    link.check()
    assert state(link) == "lost" and "Developer Mode" in said(link)[0]
    link.seen = {}
    link.check()
    link.seen, seen, real = {"mine": [USB]}, [], link.devices._init_connection

    async def connect(address, port):
        seen.append((state(link), said(link)))
        await real(address, port)

    link.devices._init_connection = connect
    link.check()
    assert seen == [("connecting", [])], "while it tries"
    assert state(link) == "lost" and "Developer Mode" in said(link)[0], "and refused again it says so again"


def test_a_silent_phone_that_answers_a_command_counts_as_connected_again(link, clock):
    link.location._clock = clock
    link.connect(udid="mine")
    link.location.set_location(40, -74)
    go_silent(link, clock)
    link.phones[USB["address"]].broken = False
    link.location.set_location(41, -74)
    assert state(link) == "connected" and said(link) == []
    link.check()
    assert link.tries == 1


def test_connect_does_not_share_a_connection_that_went_silent(link, clock):
    """The page shows how to connect then. Pressing it has to do something."""
    link.location._clock = clock
    link.connect(udid="mine")
    link.location.set_location(40, -74)
    go_silent(link, clock)
    assert link.connect()["connected"] and link.tries == 2 and said(link) == []


def test_a_command_that_is_missed_while_nothing_is_held_shows_at_once(link):
    """Nothing else asks the phone then, so the app connects to it again. The page does not go on calling it connected."""
    link.connect(udid="mine")
    link.phones[USB["address"]].broken = True
    with pytest.raises(PhoneError):
        link.location.set_location(40, -74)
    assert state(link) == "connecting" and said(link) == [STOPPED_ANSWERING]
    link.check()
    assert state(link) == "connected" and link.tries == 2 and said(link) == []


def test_a_reset_that_got_no_answer_is_finished_by_connecting_again(link):
    link.connect(udid="mine")
    link.location.set_location(40, -74)
    link.phones[USB["address"]].broken = True
    with pytest.raises(PhoneError):
        link.location.clear_location()
    link.check()
    again = link.phones[USB["address"]]
    assert again.sent == [] and again.cleared == 1 and link.location.status()["real"]


def test_after_a_failed_switch_nothing_is_connected(link):
    link.connect(udid="mine")
    link.location.set_location(40, -74)
    link.refuse.add(YOURS["address"])
    with pytest.raises(PhoneError, match="Developer Mode"):
        link.connect(udid="yours", retries=1)
    old = link.phones[USB["address"]]
    count = len(old.sent)
    with pytest.raises(NoPhone):
        link.location.set_location(1, 2)
    for _ in range(3):
        link.check()
    assert not link.info()["connected"] and len(old.sent) == count


def test_switching_phones_moves_neither(link):
    link.connect(udid="mine")
    link.location.set_location(40, -74)
    link.connect(udid="yours")
    assert link.phones[YOURS["address"]].sent == []
    assert link.location.status()["location"] is None


ROUTE = [{"lat": 40, "lng": -74}, {"lat": 41, "lng": -74}]


@pytest.mark.parametrize("udid", ["yours", "mine"])
def test_switching_on_purpose_says_what_stopped_and_is_no_trouble(link, udid):
    link.connect(udid="mine")
    link.location.start_route(ROUTE, 5, track=True)
    assert link.connect(udid=udid)["stopped"] == "route"
    assert said(link) == [] and link.location.status()["moving"] is None
    assert link.connect(udid=udid)["stopped"] is None, "nothing was moving this time"


@pytest.mark.parametrize("trouble, says", [("refuses", "Developer Mode"), ("is gone", "is not here")])
def test_a_switch_that_fails_says_what_it_stopped(link, trouble, says):
    link.connect(udid="mine")
    link.location.start_wander(40, -74, 100, 5)
    if trouble == "refuses":
        link.refuse.add(YOURS["address"])
    else:
        del link.seen["yours"]
    with pytest.raises(Problem, match=f"{says}.* The wander stopped") as refused:
        link.connect(udid="yours", retries=1)
    assert said(link) == [str(refused.value)], "in every window"


@pytest.mark.parametrize("works", [True, False])
def test_the_status_says_that_someone_is_connecting_a_phone(link, monkeypatch, works):
    """So no window takes a switch for a lost connection, also when it fails, and also one that did not ask for it."""
    link.connect(udid="mine")
    seen, real = [], link.devices._init_connection

    async def connect(address, port):
        seen.append(link.info())
        await real(address, port)

    monkeypatch.setattr(link.devices, "_init_connection", connect)
    if works:
        link.connect(udid="yours")
    else:
        link.refuse.add(YOURS["address"])
        with pytest.raises(PhoneError):
            link.connect(udid="yours", retries=1)
    assert [(s["connected"], s["connecting"], s["lost"]) for s in (*seen, link.info())] == [(False, True, False), (works, False, False)]


def test_a_connection_that_ended_by_itself_is_lost(link):
    link.connect(udid="mine")
    assert not link.info()["lost"]
    link.seen = {}
    link.check()
    info = link.info()
    assert info["lost"] and not info["connected"] and not info["connecting"]
    with pytest.raises(NoPhone):
        link.connect(retries=1)
    assert not link.info()["lost"], "now someone knows, because the answer says so"


def watched(link, act, *halfway):
    """What the status says while each of these is held up, and after it. It never waits for them."""
    seen = []

    def look():
        info = link.info()
        seen.append((info["connected"], info["lost"]))

    def held(real):
        def slow(*args, **kwargs):
            asking = threading.Thread(target=look)
            asking.start()
            asking.join(2)
            assert not asking.is_alive(), "the status waits"
            return real(*args, **kwargs)
        return slow

    for thing, name in halfway:
        setattr(thing, name, held(getattr(thing, name)))
    try:
        act()
    except Problem as e:
        seen.append(type(e))
    finally:
        for thing, name in halfway:
            delattr(thing, name)
    look()
    return seen


CONNECTED, AWAY, LOST = (True, False), (False, False), (False, True)


def test_a_lost_phone_counts_as_lost_from_the_first_moment(link):
    """Closing the old connection can take seconds. A page that looks in between has to know that nobody asked for it."""
    link.connect(udid="mine")
    link.location.set_location(40, -74)
    link.seen = {}
    assert watched(link, link.check, (link.location, "detach"), (link.devices, "disconnect")) == [LOST, LOST, LOST]
    assert not any(link.info()[key] for key in ("udid", "name", "connection_type"))


def test_a_phone_counts_as_connected_once_its_place_is_set_again(link):
    link.connect(udid="mine")
    link.location.set_location(40, -74)
    link.connect(udid="yours")
    assert watched(link, lambda: link.connect(udid="mine"), (link.location, "attach"), (link.location, "_put")) == [AWAY, AWAY, CONNECTED]
    assert link.info()["udid"] == "mine"


def test_a_phone_that_does_not_take_its_place_back_never_counts_as_connected(link):
    """Another window said that it was connected, and never that it was not."""
    link.connect(udid="mine")
    link.location.set_location(40, -74)
    link.connect(udid="yours")
    real = link.devices._init_connection

    async def deaf(address, port):
        await real(address, port)
        link.devices.simulator.broken = True

    link.devices._init_connection = deaf
    seen = watched(link, lambda: link.connect(udid="mine"), (link.location, "_put"), (link.location, "detach"), (link.devices, "disconnect"))
    assert seen == [AWAY] * 5 + [PhoneError, AWAY]


def being_connected(link, how, takes_it):
    """The phone is connected again and asked to go back to its place. It has not answered yet, and does so when told to."""
    link.connect(udid="mine")
    link.location.set_location(40, -74)
    asked, answer = threading.Event(), threading.Event()

    class Slow(Phone):
        async def set(self, lat, lon):
            asked.set()
            await asyncio.get_running_loop().run_in_executor(None, answer.wait, 5)
            await super().set(lat, lon)

    async def connect(address, port):
        link.devices.simulator = link.phones["again"] = Slow()
        link.devices.simulator.broken = not takes_it

    def act():
        try:
            link.connect(udid="mine") if how == "pressed" else link.check()
        except Problem as e:
            failed.append(str(e))

    link.devices._init_connection, failed = connect, []
    link.seen["mine"] = [{**USB, "port": 99}]       # so the app picks it up again by itself too
    connecting = threading.Thread(target=act)
    connecting.start()
    assert asked.wait(5)

    def go_on():
        answer.set()
        connecting.join(5)
        assert not connecting.is_alive()
        assert failed in ([], said(link))
        return said(link)

    return go_on


def answers(command):
    """What each command says, in its own thread, because one that waits would hold up the test."""
    said = []

    def give():
        try:
            command()
            said.append("done")
        except Problem as e:
            said.append(type(e))

    thread = threading.Thread(target=give)
    thread.start()
    return thread, said


STARTED = {
    "a track": lambda s: s.start_route(ROUTE, 5, track=True),
    "a route": lambda s: s.start_route(ROUTE, 5),
    "a wander": lambda s: s.start_wander(41, -74, 100, 5),
    "a key": lambda s: s.start_joystick("n", 5, press="key"),
    "a Warp": lambda s: s.set_location(41, -74),
}


@pytest.mark.parametrize("lets_go", ["at once", "late"])
@pytest.mark.parametrize("how", ["pressed", "by itself"])
@pytest.mark.parametrize("takes_it", [True, False])
def test_a_phone_that_is_being_connected_is_not_there_yet(link, monkeypatch, takes_it, how, lets_go):
    """What someone presses meanwhile hears that the app is still at it. When it fails, nothing was waiting for it, so nothing was
    interrupted, whoever gets the lock first."""
    monkeypatch.setattr(location_service, "find_roads", lambda points, called_off: points)
    go_on, real = being_connected(link, how, takes_it), link._let_go
    if lets_go == "late":
        monkeypatch.setattr(link, "_let_go", lambda: (time.sleep(0.05), real()))
    given = [answers(lambda start=start: start(link.location)) for start in STARTED.values()]
    for thread, _ in given:
        thread.join(1)
    before = [list(said) for _, said in given]
    told = go_on()
    assert before == [[StillConnecting]] * len(STARTED)
    assert told == ([] if takes_it else ["The iPhone did not answer. Unlock it, check the connection, and connect again."])
    assert link.info()["connected"] == takes_it and link.location.status()["moving"] is None
    if takes_it:
        link.location.start_route(ROUTE, 5, track=True)
        assert link.location.status()["moving"] == "route", "a new one works at once"


@pytest.mark.parametrize("how", ["pressed", "by itself"])
@pytest.mark.parametrize("takes_it", [True, False])
def test_a_reset_pressed_while_a_phone_is_being_connected_is_done_or_kept(link, takes_it, how):
    go_on = being_connected(link, how, takes_it)
    thread, answer = answers(link.location.clear_location)
    give_up = time.monotonic() + 5
    while not any(move.kind == "reset" for move in link.location._asked):
        assert time.monotonic() < give_up, "the Reset never came in"
        time.sleep(0.001)
    go_on()
    thread.join(5)
    phone = link.phones["again"]
    if takes_it:
        assert answer == ["done"] and phone.sent == [(40, -74)] and phone.cleared == 1
    else:
        assert answer == [NoPhone] and phone.cleared == 0 and link.location.get_current() is None
        link.devices._init_connection = lambda address, port, phone=phone: asyncio.sleep(0, setattr(link.devices, "simulator", phone))
        phone.broken = False
        link.connect(udid="mine")
        assert phone.sent == [] and phone.cleared == 1
    link.location.detach()
    link.location.attach(back := Phone(), link.devices.bridge, "mine")
    assert back.sent == [] and back.cleared == 0 and link.location.status()["real"], "done once is done"


def test_a_phone_that_the_app_connects_again_is_not_lost_any_more(link):
    link.connect(udid="mine")
    link.location.set_location(40, -74)
    link.seen["mine"] = [{**USB, "port": 99}]
    assert watched(link, link.check, (link.location, "detach"), (link.location, "_put")) == [LOST, LOST, CONNECTED]


def test_the_status_does_not_wait_while_a_phone_connects(link):
    """Its name and the rest come all at once, also when it is slow."""
    asked, answer = threading.Event(), threading.Event()
    real = link.location.attach

    def slow(*about):
        asked.set()
        answer.wait(5)
        real(*about)

    link.location.attach = slow
    connecting = threading.Thread(target=lambda: link.connect(udid="mine"))
    connecting.start()
    assert asked.wait(5)
    began = time.monotonic()
    info = link.info()
    assert time.monotonic() - began < 2 and info["connecting"] and not info["connected"] and info["udid"] is None
    answer.set()
    connecting.join(5)
    assert link.info()["connected"] and not link.info()["connecting"]


def test_a_pulled_cable_is_an_interruption(link):
    link.connect(udid="mine")
    link.location.start_route(ROUTE, 5, track=True)
    link.seen = {}
    link.check()
    assert said(link) == ["The connection to the iPhone was interrupted, so the route stopped."]


def test_a_phone_that_stays_quiet_says_what_to_press(link, clock, monkeypatch):
    """It can be reached again but takes nothing. The app does not try a second time."""
    link.location._clock = clock
    link.connect(udid="mine")
    link.location.set_location(40, -74)

    async def connect(address, port):
        link.tries += 1
        link.devices.simulator = Phone()
        link.devices.simulator.broken = True

    monkeypatch.setattr(link.devices, "_init_connection", connect)
    go_silent(link, clock)
    for _ in range(4):
        link.check()
    assert link.tries == 2 and not link.info()["connected"]
    assert len(said(link)) == 1 and "connect again" in said(link)[0] and "try again" not in said(link)[0]


def test_a_phone_that_will_not_take_its_place_back_is_not_connected(link, monkeypatch):
    link.connect(udid="mine")
    link.location.set_location(40, -74)

    async def connect(address, port):
        link.devices.simulator = Phone()
        link.devices.simulator.broken = True

    monkeypatch.setattr(link.devices, "_init_connection", connect)
    with pytest.raises(Problem):
        link.connect(udid="mine")
    assert not link.info()["connected"]


def test_connect_during_the_first_attempt_shares_it(link, monkeypatch):
    waiting, ready = threading.Event(), threading.Event()

    def slow_tunnel():
        waiting.set()
        ready.wait(5)

    monkeypatch.setattr(tunnel_service, "ensure_tunnel", slow_tunnel)
    link.start()
    waiting.wait(5)
    assert link.info()["connecting"]
    pressed = threading.Thread(target=link.connect)
    pressed.start()
    ready.set()
    pressed.join(5)
    assert link.info()["connected"] and link.tries == 1
    link.close()


def test_closing_lets_go_of_the_phone_and_the_tunnel(link, monkeypatch):
    stopped = []
    monkeypatch.setattr(tunnel_service, "close_prompt", lambda: stopped.append(1))
    link.connect(udid="mine")
    link.location.set_location(40, -74)
    link.close()
    link.close()
    assert stopped == [1] and not link.info()["connected"]
    with pytest.raises(NoPhone):
        link.location.set_location(1, 2)


@pytest.mark.parametrize("moment", ["it is there", "it takes its place back"])
def test_closing_while_a_phone_is_being_connected_does_not_trip(link, monkeypatch, moment):
    monkeypatch.setattr(tunnel_service, "close_prompt", lambda: None)
    thing, name = (link.devices, "connect") if moment == "it is there" else (link.location, "attach")
    real = getattr(thing, name)

    def then_close(*args):
        found = real(*args)
        link.close()
        return found

    monkeypatch.setattr(thing, name, then_close)
    link.connect(udid="mine")
    assert link.location._simulator is None and link.phones[USB["address"]].sent == []


def test_a_phone_that_is_there_only_after_closing_is_not_shown_as_connected(link, monkeypatch):
    """Closing lands right after the last look at that, and lets go of everything. The iPhone still takes its place back."""
    monkeypatch.setattr(tunnel_service, "close_prompt", lambda: None)
    link.connect(udid="mine")
    link.location.set_location(40, -74)
    real = link._closed.is_set

    def is_set():
        monkeypatch.setattr(link._closed, "is_set", real)
        link.close()
        return False

    monkeypatch.setattr(link._closed, "is_set", is_set)
    assert not link.connect(udid="mine")["connected"]
    assert state(link) is None and link.phones[USB["address"]].sent[0] == (40, -74)


def test_a_refused_password_is_reported(link, monkeypatch):
    def refused():
        raise TunnelError("The admin prompt was not accepted.")

    monkeypatch.setattr(tunnel_service, "ensure_tunnel", refused)
    with pytest.raises(TunnelError):
        link.connect()
    assert link.tries == 0


def test_a_password_refused_at_the_start_is_shown(link, monkeypatch):
    def refused():
        raise TunnelError("The admin prompt was not accepted.")

    monkeypatch.setattr(tunnel_service, "ensure_tunnel", refused)
    monkeypatch.setattr(link._closed, "wait", lambda seconds: True)
    link._watch()
    assert "admin prompt" in link.location.status()["notices"][-1]["text"]
    assert not link.info()["connecting"]
    monkeypatch.setattr(tunnel_service, "ensure_tunnel", lambda: None)
    link.location.report("Missed.")
    link.connect(udid="mine")
    assert [n["text"] for n in link.location.status()["notices"]] == ["Missed."], "it is solved, so it is not shown again"


# ── How a phone is connected ───────────────────────────────────

@pytest.mark.parametrize("name, expected", [
    ("usbmux-00008110-001A2D3E4F5B801E-USB", "USB"),
    ("usbmux-00008110-001A2D3E4F5B801E-Network", "WiFi"),
    ("mobdev2-00008110-001A2D3E4F5B801E-192.168.1.7", "WiFi"),
    ("fe80::1c3d:2fff:fe11:2233%en7", None),    # a cable's own network, or Wi-Fi: both are named like this
    ("192.168.1.7", None),
    ("usbmux-00008110-001A2D3E4F5B801E", None),
    ("", None),
])
def test_the_connection_is_only_named_when_it_is_known(monkeypatch, name, expected):
    listed = {"mine": [{"interface": name, "tunnel-address": "fd00::1", "tunnel-port": 1}]}
    monkeypatch.setattr(tunnel_service, "ask_tunnel", lambda timeout: types.SimpleNamespace(json=lambda: listed))
    assert device_manager.DeviceManager._list_tunnels()[0]["type"] == expected


@pytest.mark.parametrize("answer", [
    [], None, 5, "ready", ["mine"], {"mine": 5}, {"mine": None}, {"mine": {"tunnel-address": "fd00::1"}}, {"mine": [5]}, {"mine": [None]},
    {"mine": [{"interface": None, "tunnel-address": "fd00::1", "tunnel-port": 1}]}, {"error": "not found"},
], ids=str)
def test_the_tunnel_of_another_program_counts_as_none(monkeypatch, answer):
    """It can sit on the same port and answer in any shape. The app goes on looking."""
    monkeypatch.setattr(tunnel_service, "ensure_tunnel", lambda: None)
    monkeypatch.setattr(tunnel_service, "ask_tunnel", lambda timeout: types.SimpleNamespace(json=lambda: answer))
    c = Connection()
    for _ in range(4):
        c.check()
    assert c.devices.look() == []
    with pytest.raises(NoPhone, match="No iPhone found"):
        c.connect(retries=1)
    with pytest.raises(TunnelError, match="could not look for iPhones"):    # nobody knows that there are none
        c.devices.get_all_devices()


UNKNOWN = {"type": None, "address": "fd00::4", "port": 4}


@pytest.mark.parametrize("tunnels, wifi, expected", [
    ([WIFI, UNKNOWN], False, UNKNOWN),
    ([UNKNOWN, WIFI, USB], False, USB),
    ([USB, UNKNOWN], True, UNKNOWN),
    ([USB, UNKNOWN, WIFI], True, WIFI),
    ([WIFI], False, WIFI),
])
def test_an_unknown_connection_comes_between_the_two(link, tunnels, wifi, expected):
    link.seen = {"mine": tunnels}
    assert link.connect(udid="mine", wifi=wifi)["connection_type"] == expected["type"]
    assert list(link.phones) == [expected["address"]]


def test_looking_at_the_menu_ends_no_connection(link):
    """It is no look of the app, however often someone opens it while the list cannot be read."""
    link.connect(udid="mine")
    link.location.start_route(ROUTE, 5, track=True)
    seen, link.seen = link.seen, None
    for _ in range(4):
        with pytest.raises(TunnelError):
            link.devices.get_all_devices()
    link.check()
    link.check()
    assert link.info()["connected"] and link.location.status()["moving"] == "route"
    link.seen = seen
    assert len(link.devices.get_all_devices()) == 2


def test_the_menu_that_can_be_read_does_not_hide_that_the_app_cannot(link):
    """Nor the other way round: only its own looks in a row count."""
    link.connect(udid="mine")
    seen, link.seen = link.seen, None
    link.check()
    link.check()
    link.seen = seen
    link.devices.get_all_devices()
    link.seen = None
    link.check()
    assert not link.info()["connected"]


def test_the_menu_lists_a_phone_whose_connection_is_unknown(link):
    link.seen = {"mine": [UNKNOWN, WIFI], "yours": [UNKNOWN]}
    assert link.devices.get_all_devices() == [
        {"udid": "mine", "connection_types": ["WiFi"]}, {"udid": "yours", "connection_types": []}]
