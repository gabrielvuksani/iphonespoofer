"""One movement at a time, and the phone only goes where it was told."""

import concurrent.futures
import contextlib
import json
import threading
import time

import pytest
import requests

import geo
import location_service
import outside
from conftest import Phone
from errors import ConnectionEnded, LookupFailed, NoPhone, OtherPhone, OutOfDate, PhoneError, Problem, Superseded

HOME, PARIS, ROME = (40.0, -74.0), (48.8584, 2.2945), (41.8902, 12.4922)
STREET = [{"lat": 40.0, "lng": -74.0}, {"lat": 40.01, "lng": -74.0}]  # 1,112 m


real_find_roads = location_service.find_roads


@pytest.fixture(autouse=True)
def roads(monkeypatch):
    """Directions come back as the same points, unless a test replaces this."""
    monkeypatch.setattr(location_service, "find_roads", lambda points, called_off: points)


@pytest.fixture(autouse=True)
def page(service, clock):
    """An open page goes on saying that the key is held, unless a test closes it."""
    def still_held():
        with contextlib.suppress(Problem):
            service.keep_steering("key")

    clock.page = still_held


def near(place, other, metres=6):
    return geo.distance(place, other) <= metres


def moving_now(service):
    return service.status()["moving"]


def is_silent(service):
    """It stopped answering, so the app connects to it again."""
    return service.link.now.stage == "again"


def undo(service, shown=None):
    """Like the page, it says which place the button showed."""
    service.undo(**(shown or service.status()["undo"] or {"lat": 0, "lon": 0}))


def waits(service, kind):
    """It came in and has not had its turn yet."""
    return any(move.kind == kind for move in service._asked)


# ── Setting, holding and resetting ─────────────────────────────

def test_a_place_is_held_with_a_small_drift(service, phone, clock):
    service.set_location(*HOME)
    clock.run(service, 60)
    assert phone.sent[0] == HOME
    assert len(phone.sent) > 30
    assert all(near(p, HOME) for p in phone.sent)
    assert service.get_current() == {"lat": 40.0, "lon": -74.0}


def test_reset_stops_moving_the_phone(service, phone, clock):
    service.set_location(43.65, -79.38)
    service.clear_location()
    count = len(phone.sent)
    clock.run(service, 60)
    assert phone.cleared == 1
    assert service.get_current() is None
    assert len(phone.sent) == count


@pytest.mark.parametrize("start", [
    lambda s: s.start_route(STREET, 5),
    lambda s: s.start_wander(*HOME, 200, 5),
    lambda s: s.start_joystick("n", 5, press="key"),
])
def test_reset_while_moving_sends_nothing_more(service, phone, clock, start):
    service.set_location(*HOME)
    start(service)
    clock.run(service, 5)
    service.clear_location()
    count = len(phone.sent)
    clock.run(service, 60)
    assert len(phone.sent) == count and service.get_current() is None


def test_reset_waits_for_a_place_still_on_its_way(service, bridge):
    """The phone answers slowly. The clear has to come after the last place, not before it."""
    import asyncio

    order = []

    class Slow(Phone):
        async def set(self, lat, lon):
            await asyncio.sleep(0.03)
            order.append("set")

        async def clear(self):
            order.append("clear")

    service.attach(Slow(), bridge, "slow")
    service.set_location(*HOME)
    service.start_joystick("n", 5, press="key")
    service.clear_location()
    time.sleep(0.1)
    assert order[-1] == "clear" and order.count("clear") == 1


def test_a_failed_reset_says_so_and_keeps_the_place(service, phone, clock):
    service.set_location(*HOME)
    phone.broken = True
    with pytest.raises(PhoneError):
        service.clear_location()
    assert service.get_current() == {"lat": 40.0, "lon": -74.0}
    phone.broken = False
    count = len(phone.sent)
    clock.run(service, 30)
    assert len(phone.sent) == count, "nobody asked for the place again"


def test_a_reset_that_failed_is_finished_when_the_phone_is_back(service, phone, bridge):
    service.set_location(*HOME)
    phone.broken = True
    with pytest.raises(PhoneError):
        service.clear_location()
    back = Phone()
    service.attach(back, bridge, "mine")
    assert back.sent == [] and back.cleared == 1
    assert service.get_current() is None


def test_a_place_on_its_way_cannot_undo_a_reset_that_fails(service, phone, bridge, clock):
    """Warp is still being sent when Reset is pressed, and then the clear gets no answer."""
    sending, answer = threading.Event(), threading.Event()
    real = phone.set

    async def slow(lat, lon):
        import asyncio

        sending.set()
        await asyncio.get_running_loop().run_in_executor(None, answer.wait, 5)
        await real(lat, lon)
        phone.broken = True

    phone.set = slow
    warp = threading.Thread(target=service.set_location, args=PARIS)
    warp.start()
    sending.wait(5)
    refused = []

    def reset():
        try:
            service.clear_location()
        except PhoneError:
            refused.append(1)

    asking = threading.Thread(target=reset)
    asking.start()
    while not waits(service, "reset"):
        time.sleep(0.001)
    answer.set()
    warp.join(5)
    asking.join(5)
    assert refused == [1]
    phone.set, phone.broken = real, False
    count = len(phone.sent)
    clock.run(service, 60)
    assert len(phone.sent) == count, "the place is not put back after someone asked for it to go"
    back = Phone()
    service.attach(back, bridge, "mine")
    assert back.sent == [] and back.cleared == 1


def test_a_place_chosen_after_a_failed_reset_is_kept(service, phone, bridge):
    service.set_location(*HOME)
    phone.broken = True
    with pytest.raises(PhoneError):
        service.clear_location()
    phone.broken = False
    service.set_location(*PARIS)
    back = Phone()
    service.attach(back, bridge, "mine")
    assert back.sent[0] == PARIS and back.cleared == 0


def test_a_reset_that_waits_is_done_also_when_a_start_without_a_road_comes_after_it(service, phone, bridge, monkeypatch):
    def no_road(points, called_off):
        raise LookupFailed("No road goes there.")

    monkeypatch.setattr(location_service, "find_roads", no_road)
    service.set_location(*HOME)
    with service._lock:
        reset = threading.Thread(target=service.clear_location)
        reset.start()
        while not waits(service, "reset"):
            time.sleep(0.001)
        with pytest.raises(LookupFailed):
            service.start_route(STREET, 5)
    reset.join(5)
    assert phone.cleared == 1 and service.status()["real"]
    back = Phone()
    service.attach(back, bridge, "mine")
    assert back.sent == []


def test_a_reset_is_not_lost_with_a_warp_that_finds_no_phone(service, bridge, monkeypatch):
    """Both wait when the connection goes. The Warp would have taken the place of the Reset, but it never began."""
    service.set_location(*HOME)
    real, gone, said = service._turn, threading.Event(), {}

    def late(move):
        gone.wait(5)
        return real(move)

    def ask(kind, act):
        with pytest.raises(NoPhone if kind == "reset" else ConnectionEnded) as refused:
            act()
        said[kind] = str(refused.value)

    monkeypatch.setattr(service, "_turn", late)
    asking = []
    for kind, act in (("reset", service.clear_location), ("place", lambda: service.set_location(*PARIS))):
        asking.append(threading.Thread(target=ask, args=(kind, act)))
        asking[-1].start()
        while not waits(service, kind):
            time.sleep(0.001)
    service.detach()
    gone.set()
    for each in asking:
        each.join(5)
    assert "as soon as it is connected again" in said["reset"] and "nothing was changed" in said["place"]
    service.attach(back := Phone(), bridge, "mine")
    assert back.sent == [] and back.cleared == 1


@pytest.mark.parametrize("on_purpose", [False, True])
def test_a_new_warp_does_not_silence_one_from_the_connection_before(service, bridge, on_purpose):
    """Whoever waits longest does not always go first. The new one replaces only what was asked for its own connection."""
    said = []

    def ask():
        try:
            service.set_location(*PARIS)
        except Problem as e:
            said.append(e)

    service.set_location(*HOME)
    old = threading.Thread(target=ask)
    real, back = service._turn, Phone()
    ready, go = threading.Event(), threading.Event()

    def late(move):
        ready.set()
        go.wait(5)
        return real(move)

    service._turn = late
    old.start()
    assert ready.wait(5)
    service._turn = real
    service.detach(on_purpose)
    service.attach(back, bridge, "mine")
    service.set_location(*ROME)
    go.set()
    old.join(5)
    assert [type(e) for e in said] == [ConnectionEnded] and PARIS not in back.sent and near(back.sent[-1], ROME)


def test_nothing_more_is_sent_while_a_connection_ends(service, bridge, clock):
    """The phone is slow with one step of a route. After it the connection goes first, not the next step."""
    import asyncio

    asked, answer = threading.Event(), threading.Event()

    class Slow(Phone):
        async def set(self, lat, lon):
            asked.set()
            await asyncio.get_running_loop().run_in_executor(None, answer.wait, 5)
            await super().set(lat, lon)

    slow = Slow()
    answer.set()
    service.attach(slow, bridge, "mine")
    service.start_route(STREET, 5, track=True)
    clock.settle(service)
    answer.clear()
    asked.clear()
    clock.time += 1
    assert asked.wait(5)
    sent = len(slow.sent)
    ending = threading.Thread(target=service.detach)
    ending.start()
    while service._connection:
        time.sleep(0.001)
    clock.time += 60        # so the next step is due the moment this one is over
    answer.set()
    ending.join(5)
    time.sleep(0.02)
    assert len(slow.sent) == sent + 1 and moving_now(service) is None


def test_nothing_begins_on_a_connection_that_did_not_take_the_place_back(service, bridge):
    """A Warp is given while the phone is asked to go back to where it was. It never answers, so it was never connected."""
    service.set_location(*HOME)
    service.detach()
    asked, said = [], []

    def warp():
        try:
            service.set_location(*PARIS)
        except Problem as e:
            said.append(type(e))

    waiting = threading.Thread(target=warp)

    class Deaf(Phone):
        async def set(self, lat, lon):
            asked.append((lat, lon))
            waiting.start()
            waiting.join(5)
            raise OSError("no answer")

    with pytest.raises(PhoneError):
        service.attach(Deaf(), bridge, "mine")
    waiting.join(5)
    assert asked == [HOME] and said == [NoPhone]
    service.detach()
    service.attach(back := Phone(), bridge, "mine")
    service.set_location(*ROME)
    assert back.sent[:2] == [HOME, ROME]


def test_a_pause_belongs_to_its_connection_too(service, bridge, clock):
    """It would hold a route that was started after it."""
    shown = service.status()["connection"]
    service.detach()
    service.attach(Phone(), bridge, "mine")
    service.start_route(STREET, 5)
    with pytest.raises(ConnectionEnded):
        service.pause_route(True, phone="mine", connection=shown)
    assert not service.status()["route"]["paused"]


def test_a_reset_without_the_phone_is_kept_for_its_return(service, bridge, clock):
    service.set_location(*HOME)
    service.set_location(*PARIS)
    service.detach()
    with pytest.raises(NoPhone, match="as soon as it is connected again while the app is open"):
        service.clear_location()
    state = service.status()
    assert state["location"] is None and state["undo"] is None
    back = Phone()
    service.attach(back, bridge, "mine")
    clock.run(service, 30)
    assert back.sent == [] and back.cleared == 1
    service.attach(again := Phone(), bridge, "mine")
    assert again.sent == [] and again.cleared == 0, "done once is done"


@pytest.mark.parametrize("returns", [False, True])
def test_a_reset_pressed_just_as_the_phone_goes_is_not_lost(service, monkeypatch, bridge, returns):
    """The app lets go of the phone, and may pick it up again, before the Reset gets its turn."""
    service.set_location(*HOME)
    back, real = Phone(), service._turn

    def late(*args, **kwargs):
        service.detach()
        if returns:
            service.attach(back, bridge, "mine")
        return real(*args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(service, "_turn", late)
        if returns:
            service.clear_location()
        else:
            with pytest.raises(NoPhone, match="as soon as it is connected again while the app is open"):
                service.clear_location()
    if not returns:
        service.attach(back, bridge, "mine")
        assert back.sent == []
    assert back.cleared == 1 and service.get_current() is None


def overtaken(service, monkeypatch, act):
    """This got in line, and before its thread wakes up someone picks another iPhone. Gives back what lets it wake up."""
    ready, go, said, real = threading.Event(), threading.Event(), [], service._turn

    def late(move):
        ready.set()
        go.wait(5)
        return real(move)

    def ask():
        try:
            act()
            said.append("done")
        except Problem as e:
            said.append(e)

    with monkeypatch.context() as m:
        m.setattr(service, "_turn", late)
        waiting = threading.Thread(target=ask)
        waiting.start()
        assert ready.wait(5)

    def wake():
        go.set()
        waiting.join(5)
        return said[0]

    return wake


def test_a_reset_that_another_phone_overtakes_is_kept_for_its_own(service, phone, bridge, monkeypatch):
    service.set_location(*HOME)
    wake = overtaken(service, monkeypatch, lambda: service.clear_location(phone="mine"))
    service.detach(on_purpose=True)
    service.attach(yours := Phone(), bridge, "yours")
    service.set_location(*ROME, phone="yours")
    service.set_location(*PARIS, phone="yours")
    answer = wake()
    assert type(answer) is NoPhone and "as soon as it is connected again" in str(answer)
    state = service.status()
    assert yours.cleared == phone.cleared == 0 and near(yours.sent[-1], PARIS) and state["undo"] == location_service.as_dict(ROME)
    service.detach(on_purpose=True)
    service.attach(back := Phone(), bridge, "mine")
    assert back.sent == [] and back.cleared == 1 and service.status()["real"]


@pytest.mark.parametrize("then_warp", [False, True])
def test_a_reset_that_wakes_up_once_its_phone_is_back_is_done_unless_a_warp_came_after_it(service, bridge, clock, monkeypatch, then_warp):
    service.set_location(*HOME)
    wake = overtaken(service, monkeypatch, lambda: service.clear_location(phone="mine"))
    service.attach(Phone(), bridge, "yours")
    service.attach(back := Phone(), bridge, "mine")
    if then_warp:
        service.set_location(*PARIS, phone="mine")
        assert type(wake()) is Superseded
        service.attach(again := Phone(), bridge, "mine")
        assert back.cleared == again.cleared == 0 and again.sent[0] == PARIS
    else:
        assert wake() == "done" and back.cleared == 1
        count = len(back.sent)
        clock.run(service, 10)
        assert len(back.sent) == count


def test_a_reset_for_a_phone_that_is_not_in_use_is_refused(service, bridge):
    """It never got in line, so nothing is kept."""
    service.set_location(*HOME)
    service.attach(Phone(), bridge, "yours")
    with pytest.raises(OtherPhone):
        service.clear_location(phone="mine")
    service.attach(back := Phone(), bridge, "mine")
    assert back.cleared == 0 and back.sent[0] == HOME


@pytest.mark.parametrize("command", ["warp", "undo", "joystick", "route", "wander", "reset"])
def test_while_the_app_connects_nothing_tells_the_person_to_connect(service, command):
    """It can connect by itself a moment later, and then the answer is still on the screen. So each one says how it was."""
    def said():
        with pytest.raises(NoPhone) as refused:
            COMMANDS[command](service, "mine")
        return str(refused.value)

    service.link.looked(False, False)
    service.detach()
    alone = said()
    with service.link.attempt():
        connecting = said()
    if command == "reset":      # it is kept
        assert alone == connecting == ("Your iPhone was not connected. It goes back to its real location as soon as it is "
                                       "connected again while the app is open.")
    else:
        assert connecting == "The app was still connecting, so nothing was changed. Try again when your iPhone is connected."
        assert alone == "No iPhone was connected, so nothing was changed."
    assert said() == alone


def test_a_reset_before_any_phone_was_used_asks_for_one(clock):
    with pytest.raises(NoPhone, match="No iPhone was connected"):
        location_service.LocationService(clock).clear_location()


# ── Away for a short or a long while ───────────────────────────

@pytest.mark.parametrize("minutes, back_at_place", [(9, True), (11, False)])
def test_a_place_is_given_back_only_after_a_short_absence(service, bridge, clock, minutes, back_at_place):
    service.set_location(*PARIS)
    clock.run(service, 30)
    service.detach()
    clock.run(service, minutes * 60)
    service.detach()  # connecting again lets go once more first, which must not restart the count
    back = Phone()
    service.attach(back, bridge, "mine")
    clock.run(service, 30)
    said = [n["text"] for n in service.status()["notices"]]
    if back_at_place:
        assert back.sent[0] == PARIS and back.cleared == 0 and said == []
    else:
        assert back.sent == [] and back.cleared == 1
        assert service.get_current() is None
        assert said == ["Your iPhone was away for a while, so it went back to its real location."]


def test_a_night_asleep_counts_as_an_absence(service, bridge, clock):
    """The computer slept, so nothing noticed the phone leave until it was already back."""
    service.set_location(*PARIS)
    clock.run(service, 30)
    with service._lock:         # asleep: nothing runs, but the time passes
        clock.time += 9 * 3600
        service._simulator.broken = True
    clock.run(service, 3)
    service.detach()
    back = Phone()
    service.attach(back, bridge, "mine")
    assert back.sent == [] and back.cleared == 1


def test_the_clock_goes_on_while_the_computer_sleeps():
    """On a Mac Python's usual clock stands still then."""
    if hasattr(time, "CLOCK_MONOTONIC"):
        assert abs(location_service.Clock.now() - time.clock_gettime(time.CLOCK_MONOTONIC)) < 1


def test_a_long_pause_is_not_an_absence(service, bridge, clock):
    service.start_route(STREET, 5)
    clock.run(service, 5)
    service.pause_route(True)
    clock.run(service, 20 * 60)
    here = service.get_current()
    service.detach()
    back = Phone()
    service.attach(back, bridge, "mine")
    assert back.sent[0] == tuple(here.values()) and back.cleared == 0


def test_the_place_goes_after_exactly_ten_minutes(service, bridge, clock):
    """The README promises it for less than 10 minutes."""
    service.set_location(*PARIS)
    service.detach()
    clock.time += 600
    back = Phone()
    service.attach(back, bridge, "mine")
    assert back.sent == [] and back.cleared == 1


def sleep(clock, service, seconds):
    """The computer sleeps: nothing runs, but the time passes."""
    with service._lock:
        clock.time += seconds


def test_a_short_sleep_during_a_pause_is_not_an_absence(service, bridge, clock):
    service.start_route(STREET, 5)
    clock.run(service, 5)
    service.pause_route(True)
    sleep(clock, service, 90)
    clock.run(service, 700)
    here = service.get_current()
    service.detach()
    back = Phone()
    service.attach(back, bridge, "mine")
    assert back.sent[0] == tuple(here.values()) and back.cleared == 0


def test_a_phone_that_went_away_while_paused_and_asleep_was_away(service, phone, bridge, clock):
    service.start_route(STREET, 5)
    clock.run(service, 5)
    service.pause_route(True)
    with service._lock:
        clock.time += 700
        phone.broken = True
    clock.run(service, 5)
    service.detach()
    back = Phone()
    service.attach(back, bridge, "mine")
    assert back.sent == [] and back.cleared == 1


def test_a_long_absence_is_told_once_the_phone_really_went_back(service, bridge, clock):
    service.set_location(*PARIS)
    service.detach()
    clock.run(service, 3600)
    deaf = Phone()
    deaf.broken = True
    with pytest.raises(PhoneError):
        service.attach(deaf, bridge, "mine")
    service.detach()
    assert service.status()["notices"] == []
    back = Phone()
    service.attach(back, bridge, "mine")
    assert back.sent == [] and back.cleared == 1 and len(service.status()["notices"]) == 1


@pytest.mark.parametrize("lat, lon", [(91, 0), (float("nan"), 0), (0, float("inf"))])
def test_a_wrong_place_never_reaches_the_phone(service, phone, lat, lon):
    for go in (service.set_location, lambda a, b: service.start_wander(a, b, 100, 5),
               lambda a, b: service.start_route([{"lat": 0, "lng": 0}, {"lat": a, "lng": b}], 5)):
        with pytest.raises(Problem):
            go(lat, lon)
    assert phone.sent == []


# ── Undo ───────────────────────────────────────────────────────

def test_undo_goes_back_to_the_last_place_that_was_set(service, phone):
    service.set_location(*HOME)
    assert service.status()["undo"] is None
    service.set_location(*PARIS)
    assert service.status()["undo"] == {"lat": 40.0, "lon": -74.0}
    undo(service)
    assert service.get_current() == {"lat": 40.0, "lon": -74.0}
    assert service.status()["undo"] is None
    with pytest.raises(Problem):
        undo(service)


def test_undo_goes_nowhere_else_than_the_page_said(service, phone):
    """Another window or a schedule moved the phone since."""
    service.set_location(*HOME)
    service.set_location(*PARIS)
    shown = service.status()["undo"]
    service.set_location(*ROME)
    count = len(phone.sent)
    with pytest.raises(OutOfDate, match="48.8584,\u00a02.2945"):
        undo(service, shown)
    assert len([p for p in phone.sent[count:] if not near(p, ROME)]) == 0
    assert service.status()["undo"] == {"lat": PARIS[0], "lon": PARIS[1]}, "it still goes there"
    undo(service)
    assert service.get_current() == {"lat": PARIS[0], "lon": PARIS[1]}


def test_a_failed_move_does_not_change_undo(service, phone):
    service.set_location(*HOME)
    service.set_location(*PARIS)
    phone.broken = True
    with pytest.raises(PhoneError):
        service.set_location(*ROME)
    assert service.status()["undo"] == {"lat": 40.0, "lon": -74.0}
    assert service.get_current() == {"lat": PARIS[0], "lon": PARIS[1]}


def test_reset_clears_undo(service):
    service.set_location(*HOME)
    service.set_location(*PARIS)
    service.clear_location()
    assert service.status()["undo"] is None


# ── One movement at a time ─────────────────────────────────────

STARTS = {
    "route": lambda s: s.start_route(STREET, 5, mode="loop"),
    "wander": lambda s: s.start_wander(*HOME, 200, 5),
    "joystick": lambda s: s.start_joystick("n", 5, press="key"),
}


@pytest.mark.parametrize("first", STARTS)
@pytest.mark.parametrize("second", STARTS)
def test_starting_one_movement_ends_the_other(service, phone, clock, first, second):
    service.set_location(*HOME)
    STARTS[first](service)
    clock.run(service, 10)
    STARTS[second](service)
    clock.run(service, 1)
    before = len(phone.sent)
    clock.run(service, 20)
    assert moving_now(service) == second
    # Two movers at once would send twice as often, and jump between their places.
    assert len(phone.sent) - before <= (102 if second == "joystick" else 22)
    hops = [geo.distance(a, b) for a, b in zip(phone.sent[before:], phone.sent[before + 1:])]
    assert max(hops) < 3


@pytest.mark.parametrize("first", STARTS)
def test_setting_a_place_ends_any_movement(service, phone, clock, first):
    service.set_location(*HOME)
    STARTS[first](service)
    clock.run(service, 5)
    service.set_location(*PARIS)
    count = len(phone.sent)
    clock.run(service, 30)
    assert moving_now(service) is None
    assert all(near(p, PARIS) for p in phone.sent[count - 1:])


@pytest.mark.parametrize("kind", STARTS)
def test_stopping_holds_the_phone_where_it_is(service, phone, clock, kind):
    service.set_location(*HOME)
    STARTS[kind](service)
    clock.run(service, 5)
    service.stop(kind)
    here = tuple(service.get_current().values())
    count = len(phone.sent)
    clock.run(service, 30)
    assert moving_now(service) is None
    assert len(phone.sent) > count and all(near(p, here) for p in phone.sent[count:])


@pytest.mark.parametrize("kind", STARTS)
def test_stopping_something_that_is_not_moving_does_nothing(service, phone, clock, kind):
    service.stop(kind)
    clock.run(service, 5)
    assert phone.sent == []
    other = "wander" if kind != "wander" else "route"
    service.set_location(*HOME)
    STARTS[other](service)
    service.stop(kind)
    assert moving_now(service) == other


def test_a_stop_that_arrives_first_still_wins(service, phone, clock):
    """The move is waiting for its turn when the finger is already off the key."""
    service.set_location(*HOME)
    outcome = []

    def move():
        try:
            service.start_joystick("n", 5, press="key")
        except Superseded:
            outcome.append("skipped")

    with service._lock:
        late = threading.Thread(target=move)
        late.start()
        while not waits(service, "joystick"):
            time.sleep(0.001)
        stop = threading.Thread(target=service.stop, args=("joystick",))
        stop.start()
        while waits(service, "joystick"):
            time.sleep(0.001)
    late.join(2)
    stop.join(2)
    clock.run(service, 20)
    assert outcome == ["skipped"] and moving_now(service) is None
    assert service.get_current() == {"lat": 40.0, "lon": -74.0}


def test_a_step_that_is_already_due_is_not_sent_after_stop(service, clock):
    """The phone is busy. The next step waits for it, and so does Stop, but whoever goes first the phone stays where it is."""
    service.set_location(*HOME)
    for _ in range(10):
        service.start_joystick("n", 300, press="key")
        clock.run(service, 1)
        with service._lock:
            here = service.get_current()
            with clock._changed:
                clock.time += 0.5
                clock._changed.notify_all()
            time.sleep(0.01)
            stopping = threading.Thread(target=service.stop, args=("joystick",))
            stopping.start()
            while moving_now(service):
                time.sleep(0.001)
        stopping.join(5)
        assert service.get_current() == here


@pytest.mark.parametrize("newer, expected", [
    (lambda s: s.set_location(*PARIS), PARIS),
    (lambda s: s.clear_location(), None),
    (lambda s: s.stop("route"), HOME),
])
def test_directions_that_come_back_late_are_thrown_away(service, phone, clock, monkeypatch, newer, expected):
    asked, answer = threading.Event(), threading.Event()

    def slow(points, called_off):
        asked.set()
        answer.wait(5)
        return points

    monkeypatch.setattr(location_service, "find_roads", slow)
    service.set_location(*HOME)
    outcome = []

    def start():
        try:
            service.start_route([{"lat": 1, "lng": 1}, {"lat": 1.1, "lng": 1}], 5)
        except Superseded:
            outcome.append("skipped")

    looking = threading.Thread(target=start)
    looking.start()
    asked.wait(5)
    newer(service)
    count = len(phone.sent)
    answer.set()
    looking.join(5)
    clock.run(service, 20)
    assert outcome == ["skipped"] and moving_now(service) is None
    if expected is None:
        assert len(phone.sent) == count
    else:
        assert near(phone.sent[-1], expected)


def test_stopping_something_else_leaves_directions_alone(service, monkeypatch):
    service.set_location(*HOME)

    def look(points, called_off):
        service.stop("joystick")
        return points

    monkeypatch.setattr(location_service, "find_roads", look)
    service.start_route(STREET, 5)
    assert moving_now(service) == "route"


# ── When the phone stops answering ─────────────────────────────

@pytest.mark.parametrize("kind", STARTS)
def test_a_movement_stops_when_the_phone_stops_answering(service, phone, clock, kind):
    service.set_location(*HOME)
    STARTS[kind](service)
    clock.run(service, 5)
    last = service.get_current()
    phone.broken = True
    clock.run(service, 60)
    state = service.status()
    assert state["moving"] is None
    assert "stopped answering" in state["notices"][-1]["text"]
    assert state["location"] == last
    if kind == "route":
        assert not state["route"]["completed"] and state["route"]["progress_pct"] < 5


def test_a_place_that_can_no_longer_be_held_says_so(service, phone, clock):
    service.set_location(*HOME)
    phone.broken = True
    clock.run(service, 10)
    assert service.status()["notices"] == []
    clock.run(service, 10)
    assert "connecting to it again" in service.status()["notices"][-1]["text"]
    assert is_silent(service)


@pytest.mark.parametrize("kind, paused", [("route", False), ("route", True), ("wander", False), ("joystick", False)])
def test_a_movement_that_ends_with_the_connection_says_so(service, bridge, clock, kind, paused):
    service.set_location(*HOME)
    STARTS[kind](service)
    if paused:
        service.pause_route(True)
    clock.run(service, 3)
    service.detach()
    said = f"The connection to the iPhone was interrupted, so the {kind} stopped."
    assert [n["text"] for n in service.status()["notices"]] == [said]
    service.attach(Phone(), bridge, "mine")
    assert [n["text"] for n in service.status()["notices"]] == [said], "it still has to be read"


def test_nothing_is_said_when_nothing_was_moving(service, bridge):
    service.set_location(*HOME)
    service.detach()
    service.attach(Phone(), bridge, "mine")
    assert service.status()["notices"] == []


def test_a_phone_that_only_missed_a_command_is_left_connected(service, phone):
    """While it is held, that shows whether it still answers."""
    service.set_location(*HOME)
    phone.broken = True
    with pytest.raises(PhoneError):
        service.set_location(*PARIS)
    assert not is_silent(service)


@pytest.mark.parametrize("start, misses", [("route", 2), (None, 9)])
def test_nothing_is_sent_after_the_command_that_shows_that_it_is_silent(service, phone, clock, start, misses):
    """Whatever is sent then takes its five seconds too, and only makes the app connect again later."""
    service.set_location(*HOME)
    if start:
        STARTS[start](service)
    asked = []

    async def missed(*place):
        asked.append(place)
        raise OSError("tunnel is gone")

    phone.set = missed
    while len(asked) < misses:
        clock.run(service, 0.5)
    assert len(asked) == misses and not is_silent(service)
    with pytest.raises(PhoneError):
        service.set_location(*PARIS)
    assert is_silent(service)
    clock.run(service, 10)
    assert asked[misses:] == [PARIS]


def test_a_phone_that_answers_again_is_not_silent_any_more(service, phone, clock):
    """Connecting again would only end what someone has just started."""
    service.start_route(STREET, 5)
    phone.broken = True
    clock.run(service, 10)
    assert is_silent(service)
    phone.broken = False
    service.set_location(*HOME)
    assert not is_silent(service)


def test_a_missed_command_counts_when_nothing_else_would_notice(service, phone, bridge):
    """Nothing is held before the first place, or after a Reset, so nobody would ever ask the phone again."""
    phone.broken = True
    with pytest.raises(PhoneError):
        service.set_location(*HOME)
    assert is_silent(service)
    service.attach(phone, bridge, "mine")
    assert not is_silent(service)
    phone.broken = False
    service.set_location(*HOME)
    phone.broken = True
    with pytest.raises(PhoneError):
        service.clear_location()
    assert is_silent(service)


def test_an_undo_with_nothing_to_undo_leaves_a_route_running(service):
    service.start_route(STREET, 5)
    with pytest.raises(Problem):
        undo(service)
    assert moving_now(service) == "route"


def test_a_late_answer_never_reaches_the_phone(bridge):
    """A place that took too long is called off, so it cannot arrive after something newer."""
    import asyncio

    arrived, may_arrive = [], asyncio.Event()

    async def slow():
        await may_arrive.wait()
        arrived.append(1)

    with pytest.raises(concurrent.futures.TimeoutError):     # before Python 3.11 that is not the same as TimeoutError
        bridge.run(slow(), timeout=0.01)
    bridge.loop.call_soon_threadsafe(may_arrive.set)
    for _ in range(3):
        bridge.run(asyncio.sleep(0))    # whatever could go on now has had its turn
    assert arrived == []


def test_one_missed_answer_does_not_stop_a_route(service, phone, clock):
    service.set_location(*HOME)
    service.start_route(STREET, 5)
    clock.run(service, 5)
    phone.broken = True
    clock.run(service, 2)
    phone.broken = False
    clock.run(service, 10)
    assert moving_now(service) == "route" and service.status()["notices"] == []


def test_nothing_is_sent_without_a_phone(service, phone):
    service.set_location(*HOME)
    service.detach()
    count = len(phone.sent)
    for act in (lambda: service.set_location(*PARIS), service.clear_location, lambda: service.start_route(STREET, 5),
                lambda: service.start_wander(*HOME, 100, 5), lambda: service.start_joystick("n", 5, press="key")):
        with pytest.raises(NoPhone):
            act()
    assert len(phone.sent) == count


# ── A place belongs to one phone ───────────────────────────────

def test_the_same_phone_gets_its_place_back(service, bridge):
    service.set_location(43.65, -79.38)
    service.detach()
    again = Phone()
    service.attach(again, bridge, "mine")
    assert again.sent[0] == (43.65, -79.38)
    assert service.get_current() == {"lat": 43.65, "lon": -79.38}


def test_the_wait_belongs_to_the_phone_that_jumped(service, bridge, clock):
    def left():
        return service.status()["cooldown"]["remaining_seconds"]

    service.set_location(*HOME)
    service.set_location(*PARIS)
    assert left() == 7200
    service.attach(Phone(), bridge, "yours")
    assert left() == 0 and not service.status()["cooldown"]["active"]
    clock.run(service, 60)
    service.set_location(40, -74)
    service.set_location(40.04, -74)
    assert left() == 120, "this one has its own"
    service.attach(Phone(), bridge, "mine")
    assert left() == 7140
    service.set_location(PARIS[0] + 0.01, PARIS[1])
    assert left() == 7140, "a short jump does not cut it short"


def test_real_location_is_only_said_once_the_phone_confirmed_a_reset(service, phone, bridge):
    def real():
        return service.status()["real"]

    assert not real(), "an older place can still be on a phone that was just connected"
    service.set_location(*HOME)
    phone.broken = True
    with pytest.raises(PhoneError):
        service.clear_location()
    assert not real()
    phone.broken = False
    service.clear_location()
    assert real()
    service.attach(Phone(), bridge, "yours")
    assert not real(), "this is another one"
    service.attach(phone, bridge, "mine")
    assert real()
    phone.broken = True
    with pytest.raises(PhoneError):
        service.set_location(*HOME)
    assert not real(), "without an answer nobody knows whether it went there"


def test_another_phone_is_left_alone(service, phone, bridge, clock):
    service.set_location(*HOME)
    service.set_location(*PARIS)
    yours, mine = Phone(), Phone()
    service.attach(yours, bridge, "yours")
    clock.run(service, 30)
    state = service.status()
    assert yours.sent == [] and yours.cleared == 0
    assert state["location"] is None and state["undo"] is None and not state["cooldown"]["active"]
    service.attach(mine, bridge, "mine")
    assert mine.sent[0] == PARIS


COMMANDS = {
    "warp": lambda s, phone: s.set_location(*ROME, phone=phone),
    "undo": lambda s, phone: s.undo(*HOME, phone=phone),
    "reset": lambda s, phone: s.clear_location(phone=phone),
    "joystick": lambda s, phone: s.start_joystick("n", 5, press="other", phone=phone),
    "route": lambda s, phone: s.start_route(STREET, 5, phone=phone),
    "wander": lambda s, phone: s.start_wander(*ROME, 200, 5, phone=phone),
    "pause": lambda s, phone: s.pause_route(True, phone=phone),
    "resume": lambda s, phone: s.pause_route(False, phone=phone),
}


@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize("shown", ["yours", ""], ids=["another phone", "no phone"])
def test_a_command_for_another_phone_changes_nothing(service, phone, clock, command, shown):
    service.set_location(*HOME)
    service.set_location(*PARIS)
    service.start_route(FAR, 5)
    if command == "resume":
        service.pause_route(True)
    clock.run(service, 3)
    before = service.status()
    with pytest.raises(OtherPhone, match="nothing was changed"):
        COMMANDS[command](service, shown)
    clock.run(service, 3)
    after = service.status()
    assert after["moving"] == "route" and after["route"]["paused"] == before["route"]["paused"]
    assert after["undo"] == before["undo"] and phone.cleared == 0
    assert all(near(p, PARIS, 50) for p in phone.sent[-3:])


class SwitchFirst:
    """The lock of the service. Before a command gets it, something else has its turn."""

    def __init__(self, service, meanwhile):
        self.service, self.real, self.meanwhile = service, service._lock, meanwhile

    def __enter__(self):
        self.service._lock = self.real
        self.meanwhile()
        return self.real.__enter__()

    def __exit__(self, *about):
        return self.real.__exit__(*about)


@pytest.mark.parametrize("command", [name for name in COMMANDS if name not in ("pause", "resume")])     # those never wait
def test_a_phone_switched_while_a_command_waits_is_not_moved(service, bridge, clock, command):
    """The page showed one phone, and by the time it is this command's turn another one is connected. A Reset is kept for its own."""
    service.set_location(*HOME)
    service.set_location(*PARIS)
    yours = Phone()

    def switch():
        service.attach(yours, bridge, "yours")
        service.start_route(FAR, 5, phone="yours")

    service._lock = SwitchFirst(service, switch)
    with pytest.raises(NoPhone if command == "reset" else OtherPhone):
        COMMANDS[command](service, "mine")
    state = service.status()
    assert state["moving"] == "route" and not state["route"]["paused"]
    clock.run(service, 3)
    assert yours.cleared == 0 and all(near(p, PARIS, 50) for p in yours.sent)


class SlowPhone(Phone):
    """It answers only when it is told to."""

    def __init__(self):
        super().__init__()
        self.asked, self.answer = threading.Event(), threading.Event()
        self.answer.set()

    async def set(self, lat, lon):
        import asyncio

        self.asked.set()
        await asyncio.get_running_loop().run_in_executor(None, self.answer.wait, 10)
        await super().set(lat, lon)

    def is_busy_with(self, act):
        """From here on it does not answer. Gives back the thread that waits for that."""
        self.answer.clear()
        self.asked.clear()
        thread = threading.Thread(target=act)
        thread.start()
        assert self.asked.wait(5)
        return thread


def quickly(act):
    """Without waiting for the phone, which would take until somebody lets it answer, ten seconds at most."""
    began = time.monotonic()
    act()
    assert time.monotonic() - began < 2


@pytest.mark.parametrize("kind", STARTS)
def test_a_stop_does_not_wait_for_the_phone(service, bridge, clock, kind):
    """What was moving it sees that it was stopped, sends nothing more, and holds the place it has by then."""
    service.attach(slow := SlowPhone(), bridge, "mine")
    service.set_location(*HOME)
    STARTS[kind](service)
    clock.settle(service)
    step = slow.is_busy_with(lambda: setattr(clock, "time", clock.time + 5))
    quickly(lambda: service.stop(kind))
    assert moving_now(service) is None
    slow.answer.set()
    step.join(5)
    clock.run(service, 0.1)
    here = service.get_current()
    clock.run(service, 20)
    assert service.get_current() == here and service._move.kind == "hold"
    assert len(slow.sent) > 5 and all(near(p, tuple(here.values())) for p in slow.sent[-5:])
    assert not (service.status()["route"] or {}).get("completed")


@pytest.mark.parametrize("kind", STARTS)
def test_a_stop_reaches_what_is_only_just_beginning(service, bridge, clock, kind):
    """Its first place is on its way to the phone, or a Warp before it is."""
    service.attach(slow := SlowPhone(), bridge, "mine")
    service.set_location(*HOME)
    clock.settle(service)
    warp = slow.is_busy_with(lambda: service.set_location(*PARIS))
    said = []

    def start():
        try:
            STARTS[kind](service)
        except Superseded:
            said.append("skipped")

    starting = threading.Thread(target=start)
    starting.start()
    while not waits(service, kind):
        time.sleep(0.001)
    quickly(lambda: service.stop(kind))
    slow.answer.set()
    for thread in (warp, starting):
        thread.join(5)
    clock.run(service, 5)
    assert said == ["skipped"] and moving_now(service) is None and near(slow.sent[-1], PARIS)


def test_a_route_stopped_at_its_last_step_was_not_completed(service, bridge, clock):
    service.attach(slow := SlowPhone(), bridge, "mine")
    service.start_route([{"lat": 40.0, "lng": -74.0}, {"lat": 40.00001, "lng": -74.0}], 5, track=True)
    clock.settle(service)
    step = slow.is_busy_with(lambda: setattr(clock, "time", clock.time + 5))
    service.stop("route")
    slow.answer.set()
    step.join(5)
    clock.run(service, 5)
    assert not service.status()["route"]["completed"] and service._move.kind == "hold"


def test_pause_and_resume_do_not_wait_for_the_phone(service, bridge, clock):
    """Also when the route has only just begun."""
    service.attach(slow := SlowPhone(), bridge, "mine")
    service.set_location(*HOME)
    clock.settle(service)
    starting = slow.is_busy_with(lambda: service.start_route(STREET, 5, track=True))
    quickly(lambda: service.pause_route(True))
    slow.answer.set()
    starting.join(5)
    clock.run(service, 20)
    state = service.status()["route"]
    assert state["paused"] and state["left_km"] == state["distance_km"], "it is held where it begins"
    step = slow.is_busy_with(lambda: setattr(clock, "time", clock.time + 5))
    quickly(lambda: service.pause_route(False))
    slow.answer.set()
    step.join(5)
    clock.run(service, 20)
    assert not service.status()["route"]["paused"] and service.status()["route"]["left_km"] < state["left_km"]


@pytest.mark.parametrize("kind", STARTS)
def test_a_stop_leaves_what_begins_right_after_it_alone(service, kind):
    """It begins before the one that was stopped has seen that."""
    service.set_location(*HOME)
    STARTS[kind](service)
    with service._lock:
        service.stop(kind)
        starting = threading.Thread(target=lambda: STARTS[kind](service))
        starting.start()
        while not waits(service, kind):
            time.sleep(0.001)
    starting.join(5)
    time.sleep(0.02)
    assert moving_now(service) == kind
    service.stop(kind)
    assert moving_now(service) is None


@pytest.mark.parametrize("kind", STARTS)
def test_a_stop_for_another_phone_ends_nothing(service, bridge, monkeypatch, kind):
    """Neither what moves the phone in use nor a start that is still looking up its roads."""
    service.attach(Phone(), bridge, "yours")
    service.set_location(*HOME)
    STARTS[kind](service)

    def stop(shown):
        with pytest.raises(OtherPhone, match="nothing was changed"):
            service.stop(kind, phone=shown)

    for shown in ("mine", ""):
        stop(shown)
    assert moving_now(service) == kind
    if kind == "route":
        looking_up(service, monkeypatch, lambda: stop("mine"))
        assert moving_now(service) == "route"
    service.stop(kind, phone="yours")
    assert moving_now(service) is None


@pytest.mark.parametrize("kind", STARTS)
def test_a_phone_switched_right_after_a_stop_goes_on(service, bridge, kind):
    service.set_location(*HOME)
    STARTS[kind](service)
    with service._lock:
        service.stop(kind, phone="mine")
        switching = threading.Thread(target=lambda: service.attach(Phone(), bridge, "yours"))
        switching.start()
    switching.join(5)
    service.set_location(*HOME)
    STARTS[kind](service)
    time.sleep(0.02)
    assert service.status()["target"] == "yours" and moving_now(service) == kind


def test_a_refused_command_does_not_call_off_one_that_is_waiting(service, monkeypatch):
    def look(points, called_off):
        with pytest.raises(OtherPhone):
            service.set_location(*ROME, phone="yours")
        return points

    monkeypatch.setattr(location_service, "find_roads", look)
    service.start_route(STREET, 5, phone="mine")
    assert moving_now(service) == "route"


def test_the_status_names_the_phone_it_is_about(service, bridge, clock):
    """Also while that one is away, because a Reset still reaches it then."""
    assert location_service.LocationService(clock).status()["target"] is None
    service.set_location(*HOME)
    service.detach()
    assert service.status()["target"] == "mine"
    with pytest.raises(NoPhone, match="as soon as"):
        service.clear_location(phone=service.status()["target"])
    service.attach(back := Phone(), bridge, "mine")
    assert back.cleared == 1


def test_directions_for_one_phone_never_move_another(service, bridge, monkeypatch, clock):
    yours = Phone()

    def look(points, called_off):
        service.attach(yours, bridge, "yours")
        return points

    monkeypatch.setattr(location_service, "find_roads", look)
    with pytest.raises(ConnectionEnded):
        service.start_route(STREET, 5)
    clock.run(service, 5)
    assert yours.sent == []


# ── Speed, distance and staying inside the circle ──────────────

@pytest.mark.parametrize("speed", [5, 40])
@pytest.mark.parametrize("points", [
    [(40.0, -74.0), (40.004, -74.0)],
    [(40.0, -74.0), (40.0001, -74.0), (40.0001, -73.999), (40.003, -73.999), (40.003, -73.9991)],
])
def test_a_route_takes_as_long_as_its_speed_says(service, phone, clock, speed, points):
    service.start_route([{"lat": a, "lng": b} for a, b in points], speed)
    length = sum(geo.distance(a, b) for a, b in zip(points, points[1:]))
    expected = length / (speed / 3.6)
    clock.run(service, expected * 0.5)
    halfway = service.status()["route"]
    assert halfway["progress_pct"] == pytest.approx(50, abs=3)
    assert halfway["left_km"] == pytest.approx(length / 2000, abs=0.02)
    clock.run(service, expected * 0.47)
    assert moving_now(service) == "route"
    clock.run(service, expected * 0.06 + 2)
    state = service.status()
    assert state["moving"] is None and state["route"]["completed"]
    assert near(tuple(state["location"].values()), points[-1], 0.1)
    hops = [geo.distance(a, b) for a, b in zip(phone.sent, phone.sent[1:])]
    assert max(hops) <= max(speed / 3.6 * 1.05, 10)


def test_varied_speed_still_averages_out(service, clock):
    service.start_route(STREET, 40, vary_speed=True)
    clock.run(service, 111 / 40 * 3.6 * 5)
    assert service.status()["route"]["progress_pct"] == pytest.approx(50, abs=6)


def test_pause_and_resume(service, phone, clock):
    service.start_route(STREET, 40)
    clock.run(service, 20)
    service.pause_route(True)
    clock.run(service, 1)
    here, count, before = tuple(service.get_current().values()), len(phone.sent), service.status()["route"]
    clock.run(service, 300)
    held = phone.sent[count:]
    assert before["paused"] and moving_now(service) == "route"
    assert 190 <= len(held) <= 210 and all(near(p, here) for p in held), "it is held like at any other time"
    assert tuple(service.get_current().values()) == here
    service.pause_route(False)
    clock.run(service, 10)
    after = service.status()["route"]
    assert 5 < after["progress_pct"] - before["progress_pct"] < 13


def test_ping_pong_walks_back_and_loop_goes_round(service, phone, clock):
    lap = 1112 / (40 / 3.6)
    service.start_route(STREET, 40, mode="pingpong")
    clock.run(service, lap * 2 + 3)
    assert near(tuple(service.get_current().values()), HOME, 60)
    service.start_route(STREET, 40, mode="loop")
    clock.run(service, 5)
    first = len(phone.sent)
    clock.run(service, lap * 4)
    hops = [geo.distance(a, b) for a, b in zip(phone.sent[first:], phone.sent[first + 1:])]
    assert moving_now(service) == "route"
    assert max(hops) < 12, "a loop walks back to its start instead of jumping there"


def test_a_slow_answer_does_not_make_the_phone_race(service, phone, clock):
    """Time lost waiting for the phone is not made up with a burst of steps."""
    service.start_route(STREET, 5)
    clock.run(service, 3)
    real, held = phone.set, []

    async def slow(lat, lon):
        if not held:
            held.append(True)
            clock.time += 30
        await real(lat, lon)

    phone.set = slow
    clock.run(service, 1)
    count = len(phone.sent)
    clock.run(service, 5)
    assert len(phone.sent) - count <= 6


def test_a_recorded_track_is_followed_as_it_is(service, phone, clock, monkeypatch):
    def refuse(points, called_off):
        raise AssertionError("a track needs no directions")

    monkeypatch.setattr(location_service, "find_roads", refuse)
    points = [{"lat": 40 + n / 100000, "lng": -74.0} for n in range(1000)]
    assert service.start_route(points, 40, track=True)["distance_km"] == pytest.approx(1.11, abs=0.01)
    clock.run(service, 5)
    assert moving_now(service) == "route"


@pytest.mark.parametrize("count, mode, limit", [(101, "once", 100), (100, "loop", 99), (101, "pingpong", 100)])
def test_too_many_stops_are_refused_before_anything_changes(service, phone, clock, monkeypatch, count, mode, limit):
    """Length is no proof of a recorded track. Without roads the phone would cross whatever lies between."""
    service.start_route(STREET, 5)
    monkeypatch.setattr(location_service, "find_roads", lambda points, called_off: pytest.fail("asked for too many"))
    points = [{"lat": 40 + n / 1000, "lng": -74.0} for n in range(count)]
    with pytest.raises(Problem, match=f"{count} points.* {limit}"):
        service.start_route(points, 5, mode=mode)
    clock.run(service, 5)
    assert moving_now(service) == "route"


@pytest.mark.parametrize("count, mode", [(100, "once"), (99, "loop")])
def test_as_many_stops_as_roads_can_take_are_fine(service, count, mode):
    service.start_route([{"lat": 40 + n / 1000, "lng": -74.0} for n in range(count)], 5, mode=mode)
    assert moving_now(service) == "route"


# ── Starting and finishing a route ─────────────────────────────

FAR = [{"lat": PARIS[0], "lng": PARIS[1]}, {"lat": PARIS[0] + 0.01, "lng": PARIS[1]}]


def test_starting_a_route_far_away_is_a_jump_like_warp(service, phone, clock):
    service.set_location(*HOME)
    service.start_route(FAR, 5)
    state = service.status()
    assert state["cooldown"]["total_seconds"] == 7200
    assert state["undo"] == {"lat": HOME[0], "lon": HOME[1]}
    clock.run(service, 3)
    assert phone.sent.count(PARIS) == 1
    undo(service)
    assert service.get_current() == {"lat": HOME[0], "lon": HOME[1]} and moving_now(service) is None


def test_starting_a_route_nearby_leaves_a_longer_wait_running(service, clock):
    service.set_location(*HOME)
    service.set_location(*PARIS)
    clock.run(service, 60)
    service.start_route([{"lat": PARIS[0] + 0.001, "lng": PARIS[1]}, FAR[1]], 5)
    assert service.status()["undo"] == {"lat": PARIS[0], "lon": PARIS[1]}
    assert service.status()["cooldown"]["remaining_seconds"] == 7140


def test_a_route_the_phone_refuses_does_not_start(service, phone, clock):
    service.set_location(*HOME)
    phone.broken = True
    with pytest.raises(PhoneError):
        service.start_route(FAR, 5)
    phone.broken = False
    clock.run(service, 10)
    assert moving_now(service) is None and near(phone.sent[-1], HOME)
    assert service.status()["undo"] is None


@pytest.mark.parametrize("mode", ["loop", "pingpong"])
def test_no_place_is_sent_twice_where_a_lap_ends(service, phone, clock, mode):
    service.start_route(STREET[:1] + [{"lat": 40.001, "lng": -74.0}], 40, mode=mode)
    clock.run(service, 120)
    assert all(a != b for a, b in zip(phone.sent, phone.sent[1:]))


SHORT = [{"lat": 0, "lng": 0}, {"lat": 0, "lng": 0.00019}]  # 21 m


def refuse(phone, place, times):
    """The phone does not take this one place, this many times."""
    real, left = phone.set, [times]

    async def choosy(lat, lon):
        if left[0] and (lat, lon) == place:
            left[0] -= 1
            raise OSError("not now")
        await real(lat, lon)

    phone.set = choosy


def test_a_route_is_only_finished_when_the_phone_took_its_last_place(service, phone, clock):
    refuse(phone, (0, 0.00019), 1000)
    service.start_route(SHORT, 40, track=True)
    clock.run(service, 20)
    state = service.status()
    assert state["moving"] is None and not state["route"]["completed"]
    assert state["route"]["progress_pct"] < 100
    assert "so the route stopped" in state["notices"][0]["text"]


def test_a_last_place_that_is_taken_at_the_second_try_finishes_the_route(service, phone, clock):
    refuse(phone, (0, 0.00019), 2)
    service.start_route(SHORT, 40, track=True)
    clock.run(service, 20)
    state = service.status()
    assert state["route"]["completed"] and state["route"]["progress_pct"] == 100
    assert state["location"] == {"lat": 0, "lon": 0.00019} and state["notices"] == []


def test_a_place_that_was_missed_is_not_skipped(service, phone, clock):
    service.start_route(STREET, 40)
    clock.run(service, 5)
    phone.broken = True
    clock.run(service, 2)
    phone.broken = False
    clock.run(service, 5)
    assert max(geo.distance(a, b) for a, b in zip(phone.sent, phone.sent[1:])) < 12


def test_the_running_route_can_be_drawn_again(service, clock):
    """A page that was opened again asks what the phone is following."""
    with pytest.raises(Problem):
        service.running_route()
    started = service.start_route(STREET, 5, mode="loop")
    assert service.running_route() == started
    assert started["id"] == service.status()["route"]["id"]
    assert started["waypoints"] == STREET and not started["track"]
    assert (started["speed_kmh"], started["mode"], started["vary_speed"]) == (5, "loop", False)
    assert len(started["path"]) == 3
    assert service.start_route(STREET, 5, track=True)["id"] != started["id"]
    service.stop("route")
    with pytest.raises(Problem):
        service.running_route()


def looking_up(service, monkeypatch, meanwhile, ends=None, phone=None):
    """Start a route, and do something while its roads are being looked up."""
    def look(points, called_off):
        meanwhile()
        if ends:
            raise ends
        return points

    monkeypatch.setattr(location_service, "find_roads", look)
    return service.start_route(STREET, 40, mode="pingpong", vary_speed=True, phone=phone)


def test_a_lookup_can_be_seen_by_a_page_that_was_opened_later(service, monkeypatch):
    seen = []
    started = looking_up(service, monkeypatch, lambda: seen.extend([service.status(), service.running_route()]))
    state, drawn = seen
    assert state["moving"] is None
    assert state["lookup"] == {"id": started["id"], "error": None}
    assert drawn == {**started, "path": None, "distance_km": None}
    assert (drawn["speed_kmh"], drawn["mode"], drawn["vary_speed"]) == (40, "pingpong", True)
    assert service.status()["lookup"] is None and moving_now(service) == "route"


@pytest.mark.parametrize("newer", [
    lambda s: s.stop("route"), lambda s: s.set_location(*PARIS), lambda s: s.clear_location(), lambda s: s.start_wander(*HOME, 200, 5),
], ids=["stop", "warp", "reset", "wander"])
def test_a_lookup_that_was_called_off_is_gone_at_once(service, monkeypatch, newer):
    service.set_location(*HOME)
    seen = []
    with pytest.raises(Superseded):
        looking_up(service, monkeypatch, lambda: [newer(service), seen.append(service.status()["lookup"])])
    assert seen == [None] and service.status()["lookup"] is None


def test_a_lookup_that_fails_tells_why_also_to_a_page_that_did_not_ask(service, monkeypatch):
    with pytest.raises(LookupFailed):
        looking_up(service, monkeypatch, lambda: None, ends=LookupFailed("No road goes there."))
    assert service.status()["lookup"]["error"] == "No road goes there."
    with pytest.raises(Problem):
        service.running_route()
    service.set_location(*HOME)
    assert service.status()["lookup"] is None, "something newer was asked for"


CALLED_OFF = {
    "stop": lambda s: s.stop("route"),
    "warp": lambda s: s.set_location(*PARIS),
    "reset": lambda s: s.clear_location(),
    "wander": lambda s: s.start_wander(*HOME, 200, 5),
    "a lost connection": lambda s: s.detach(),
}


@pytest.mark.parametrize("newer", CALLED_OFF)
def test_a_lookup_that_was_called_off_fails_without_a_word(service, monkeypatch, newer):
    """The road service gives up seconds later. Nobody is waiting for that any more."""
    service.set_location(*HOME)
    with pytest.raises(Superseded):
        looking_up(service, monkeypatch, lambda: CALLED_OFF[newer](service), ends=LookupFailed("No road goes there."))
    assert service.status()["lookup"] is None


def test_a_start_without_a_phone_leaves_nothing_behind(service, bridge):
    """It is told at once, so there is nothing to show any more."""
    service.detach()
    with pytest.raises(NoPhone):
        service.start_route(STREET, 5)
    assert service.status()["lookup"] is None
    service.attach(Phone(), bridge, "mine")
    assert service.status()["lookup"] is None


def test_a_start_that_was_called_off_stays_silent_after_a_switch(service, bridge, monkeypatch):
    """First the Stop, or the switch alone. Either way the person knows already when the roads come back."""
    for stops_first in (True, False):
        service.attach(Phone(), bridge, "mine")
        said = []

        def switch():
            if stops_first:
                service.stop("route", phone="mine")
            said.append(service.detach(on_purpose=True))
            service.attach(Phone(), bridge, "yours")

        with pytest.raises(Superseded):
            looking_up(service, monkeypatch, switch, phone="mine")
        assert said == [None if stops_first else "route"] and service.status()["notices"] == []


def test_a_failed_lookup_is_gone_after_stop(service, monkeypatch):
    with pytest.raises(LookupFailed):
        looking_up(service, monkeypatch, lambda: None, ends=LookupFailed("No road goes there."))
    service.stop("route")
    assert service.status()["lookup"] is None


@pytest.mark.parametrize("minutes", [0.1, 11])
def test_a_lookup_ends_with_the_connection_and_says_so(service, bridge, monkeypatch, clock, minutes):
    """Its roads arrive after the same phone is back."""
    service.set_location(*HOME)
    back = Phone()

    def reconnect():
        service.detach()
        said.extend(n["text"] for n in service.status()["notices"])
        clock.time += minutes * 60
        service.attach(back, bridge, "mine")

    said = []
    with pytest.raises(Superseded):
        looking_up(service, monkeypatch, reconnect)
    clock.run(service, 5)
    assert said == ["The connection to the iPhone was interrupted, so the route stopped."]
    assert moving_now(service) is None and all(near(p, HOME) for p in back.sent)
    assert (back.sent[:1], back.cleared) == (([HOME], 0) if minutes < 10 else ([], 1))


def test_a_reset_survives_the_connection_a_lookup_does_not(service, bridge, monkeypatch):
    service.set_location(*HOME)
    back = Phone()

    def reset_without_the_phone():
        service.detach()
        with pytest.raises(NoPhone):
            service.clear_location()
        service.attach(back, bridge, "mine")

    with pytest.raises(Superseded):
        looking_up(service, monkeypatch, reset_without_the_phone)
    assert back.sent == [] and back.cleared == 1 and service.status()["real"]


def test_everything_that_ends_with_the_connection_is_named(service, monkeypatch):
    service.set_location(*HOME)
    service.start_wander(*HOME, 200, 5)
    with pytest.raises(Superseded):
        looking_up(service, monkeypatch, service.detach)
    assert [n["text"] for n in service.status()["notices"]] == [
        "The connection to the iPhone was interrupted, so the wander and the route stopped."]


def test_a_key_that_cannot_steer_leaves_a_lookup_alone(service, monkeypatch):
    """Before the first place there is nothing to steer from."""
    def press():
        with pytest.raises(Problem, match="Set a place first"):
            service.start_joystick("n", 5, press="key")

    looking_up(service, monkeypatch, press)
    assert moving_now(service) == "route"


def test_a_lookup_beside_a_running_route(service, monkeypatch, clock):
    """Another window starts a second one. Until its roads are there the first goes on."""
    first = service.start_route(STREET, 5)
    seen = []
    second = looking_up(service, monkeypatch, lambda: seen.append(service.status()))
    assert seen[0]["moving"] == "route" and seen[0]["route"]["id"] == first["id"] and seen[0]["lookup"]["id"] == second["id"]


@pytest.mark.parametrize("command", [lambda s: s.set_location(*PARIS), lambda s: s.clear_location()], ids=["warp", "reset"])
def test_a_command_that_fails_says_what_it_ended(service, phone, clock, command):
    service.set_location(*HOME)
    for expected in (True, False):  # the second time nothing is moving any more
        if expected:
            service.start_wander(*HOME, 200, 5)
        phone.broken = True
        with pytest.raises(PhoneError) as refused:
            command(service)
        assert ("The wander has stopped." in str(refused.value)) is expected


@pytest.mark.parametrize("kind", STARTS)
def test_the_status_says_how_fast_it_really_goes(service, clock, kind):
    service.set_location(*HOME)
    assert service.status()["speed_kmh"] is None
    STARTS[kind](service)
    clock.run(service, 2)
    assert service.status()["speed_kmh"] == 5
    service.stop(kind)
    assert service.status()["speed_kmh"] is None


def test_wander_stays_in_its_circle(service, phone, clock):
    service.set_location(*HOME)
    service.start_wander(*PARIS, 200, 15)
    clock.run(service, 600)
    places = phone.sent[phone.sent.index(PARIS):]
    assert len(places) > 100
    assert max(geo.distance(p, PARIS) for p in places) <= 200
    assert max(geo.distance(a, b) for a, b in zip(places, places[1:])) <= 15 / 3.6 * 1.05
    assert service.status()["cooldown"]["active"], "going to the marker is a jump, like Warp"


def test_wander_inside_the_circle_starts_from_here(service, phone, clock):
    service.set_location(*HOME)
    here = geo.offset(HOME, 50, 0)
    service.start_wander(*here, 200, 5)
    count = len(phone.sent)
    clock.run(service, 3)
    assert here not in phone.sent
    assert all(near(p, HOME, 8) for p in phone.sent[count:])


@pytest.mark.parametrize("bad", [0, -1, float("nan"), float("inf"), None])
def test_speed_and_radius_must_be_above_zero(service, phone, bad):
    service.set_location(*HOME)
    for act in (lambda: service.start_wander(*HOME, 100, bad), lambda: service.start_wander(*HOME, bad, 5),
                lambda: service.start_route(STREET, bad), lambda: service.start_joystick("n", bad, press="key")):
        with pytest.raises(Problem, match="above zero"):
            act()
    assert moving_now(service) is None


def test_a_route_needs_two_different_points(service):
    for points in ([], STREET[:1], STREET[:1] * 3):
        with pytest.raises(Problem):
            service.start_route(points, 5)


def test_the_joystick_goes_the_right_way_at_the_right_speed(service, phone, clock):
    with pytest.raises(Problem):
        service.start_joystick("n", 5, press="key")
    service.set_location(*HOME)
    service.start_joystick("ne", 36, press="key")
    clock.run(service, 10)
    here = tuple(service.get_current().values())
    assert geo.distance(HOME, here) == pytest.approx(100, abs=4)
    assert here[0] > HOME[0] and here[1] > HOME[1]


# ── Steering needs a page that goes on asking for it ───────────

def test_steering_ends_by_itself_when_the_page_goes_quiet(service, phone, clock):
    service.set_location(*HOME)
    service.start_joystick("n", 36, press="key")
    clock.run(service, 10)
    here = tuple(service.get_current().values())
    clock.page = lambda: None   # reloaded, closed, hung, or its last message was lost
    clock.run(service, 60)
    state = service.status()
    assert state["moving"] is None and state["notices"] == []
    there = tuple(state["location"].values())
    assert geo.distance(here, there) <= 10 * 2, "it went on for two seconds at most"
    assert all(near(p, there) for p in phone.sent[-20:]) and phone.sent[-1] != there, "and is held there"


def test_steering_that_ends_by_itself_finishes_no_route(service, clock):
    service.start_route(STREET, 5)
    service.start_joystick("n", 5, press="key")
    clock.page = lambda: None
    clock.run(service, 10)
    assert not service.status()["route"]["completed"]


def test_a_held_key_moves_evenly(service, phone, clock):
    """Saying that it is still held sends nothing extra and starts nothing again."""
    service.set_location(*HOME)
    service.start_joystick("n", 36, press="key")
    clock.run(service, 1)
    count = len(phone.sent)
    clock.run(service, 20)
    hops = [geo.distance(a, b) for a, b in zip(phone.sent[count:], phone.sent[count + 1:])]
    assert len(hops) == pytest.approx(100, abs=2) and max(hops) < 2.1 and min(hops) > 1.9


def test_the_page_is_heard_while_the_phone_is_slow(service):
    """The phone takes its time to answer, and the lock is taken until it does."""
    service.set_location(*HOME)
    service.start_joystick("n", 5, press="key")
    with service._lock:
        asking = threading.Thread(target=service.keep_steering, args=("key",))
        asking.start()
        asking.join(2)
        assert not asking.is_alive()


def test_a_phone_that_takes_seconds_to_answer_does_not_end_a_held_key(service, phone, clock):
    service.set_location(*HOME)
    real = phone.set

    async def slow(lat, lon):
        for _ in range(8):      # four seconds, in which the page goes on
            clock.time += 0.5
            clock.page()
        await real(lat, lon)

    phone.set = slow
    count = len(phone.sent)
    service.start_joystick("n", 5, press="key")
    give_up = time.monotonic() + 5
    while len(phone.sent) < count + 20 and time.monotonic() < give_up:
        time.sleep(0.001)
    assert len(phone.sent) >= count + 20 and moving_now(service) == "joystick"
    service.stop("joystick")
    phone.set = real


@pytest.mark.parametrize("held", [True, False])
def test_a_key_that_waits_for_its_turn_is_heard_all_the_time(service, clock, held):
    """The phone takes five seconds for something else. Then the key counts as held only if the page went on saying so."""
    service.set_location(*HOME)
    if not held:
        clock.page = lambda: None
    with service._lock:
        pressed = threading.Thread(target=service.start_joystick, args=("n", 36), kwargs={"press": "key"})
        pressed.start()
        while not waits(service, "joystick"):
            time.sleep(0.001)
        for _ in range(10):
            clock.time += 0.5
            clock.page()
    pressed.join(5)
    clock.run(service, 5)
    gone = geo.distance(HOME, tuple(service.get_current().values()))
    assert moving_now(service) == ("joystick" if held else None)
    assert gone == pytest.approx(50 if held else 0, abs=3)


def test_a_command_goes_before_the_next_step(service, phone, clock):
    """On a slow phone the next step is due at once. Whoever moves the phone does not take the lock again before others had it."""
    service.set_location(*HOME)
    service.start_joystick("n", 5, press="key")
    clock.run(service, 1)
    move, count = service._arrive("place"), len(phone.sent)
    with clock._changed:
        clock.time += 1
        clock._changed.notify_all()
    time.sleep(0.05)
    assert len(phone.sent) == count
    with service._turn(move) as ended:
        assert ended == "joystick"


def test_a_missed_step_is_not_sent_again_after_the_page_went_quiet(service, phone, clock):
    """The page goes away during one slow step that fails. Its key is not held any more when that is noticed."""
    service.set_location(*HOME)
    clock.run(service, 1)
    real, tried = phone.set, []

    async def slow_and_then_fine(lat, lon):
        tried.append((lat, lon))
        if len(tried) == 1:
            clock.page = lambda: None
            clock.time += 4
            raise OSError("no answer")
        await real(lat, lon)

    phone.set = slow_and_then_fine
    service.start_joystick("n", 300, press="key")
    clock.run(service, 20)
    assert geo.distance(tried[0], HOME) == pytest.approx(16.7, abs=0.2)
    assert tried[0] not in phone.sent and all(near(p, HOME) for p in phone.sent)
    assert moving_now(service) is None and service.get_current() == {"lat": HOME[0], "lon": HOME[1]}
    assert len(tried) > 5, "it is held where it was"


def test_a_missed_step_is_sent_again_while_the_key_is_held(service, phone, clock):
    service.set_location(*HOME)
    real, tried = phone.set, []

    async def fails_once(lat, lon):
        tried.append((lat, lon))
        if len(tried) == 1:
            raise OSError("no answer")
        await real(lat, lon)

    phone.set = fails_once
    service.start_joystick("n", 36, press="key")
    clock.run(service, 5)
    assert tried[0] == tried[1] == phone.sent[1] and moving_now(service) == "joystick"


def test_a_late_stop_leaves_a_newer_press_alone(service, clock):
    service.set_location(*HOME)
    service.start_joystick("n", 5, press="first")
    service.start_joystick("e", 5, press="key")
    service.stop("joystick", press="first")
    clock.run(service, 5)
    assert moving_now(service) == "joystick"
    service.stop("joystick", press="key")
    assert moving_now(service) is None


def test_the_stop_button_ends_any_steering(service):
    service.set_location(*HOME)
    service.start_joystick("n", 5, press="key")
    service.stop("joystick")
    assert moving_now(service) is None


def test_holding_a_key_never_starts_anything_again(service, clock):
    """Something newer took over. The key is still down, but the phone stays where it was sent."""
    service.set_location(*HOME)
    service.start_joystick("n", 5, press="key")
    clock.run(service, 3)
    service.set_location(*PARIS)
    with pytest.raises(Superseded):
        service.keep_steering("key")
    clock.run(service, 5)
    assert moving_now(service) is None and near(tuple(service.get_current().values()), PARIS, 1)
    with pytest.raises(Superseded):
        service.keep_steering("never pressed")


def test_a_page_that_was_only_busy_is_told_that_steering_stopped(service, clock):
    service.set_location(*HOME)
    service.start_joystick("n", 5, press="key")
    clock.page = lambda: None
    clock.run(service, 5)
    with pytest.raises(Problem, match="Press again"):
        service.keep_steering("key")


def test_cooldown_counts_down_after_a_jump(service, clock):
    service.set_location(*HOME)
    assert not service.status()["cooldown"]["active"]
    service.set_location(40.04, -74.0)
    assert service.status()["cooldown"] == {"active": True, "remaining_seconds": 120, "total_seconds": 120}
    clock.run(service, 90)
    assert service.status()["cooldown"]["remaining_seconds"] == 30
    clock.run(service, 31)
    assert not service.status()["cooldown"]["active"]


@pytest.fixture
def road_service(monkeypatch):
    """Stands in for the road service, and notes what it was asked."""
    import types

    seen = types.SimpleNamespace(reply=None, asked=[])

    def get(url, params, headers, timeout):
        seen.asked.append((params, headers))
        if isinstance(seen.reply, Exception):
            raise seen.reply
        return seen.reply

    monkeypatch.setattr(outside.http_requests, "get", get)
    monkeypatch.setattr(outside.osrm, "_gap", 0)
    return seen


def replies(data, status=200):
    answer = requests.Response()
    answer.status_code = status
    answer._content = (data if isinstance(data, str) else json.dumps(data)).encode()
    return answer


def test_a_road_far_from_the_points_is_not_used(road_service):
    """The road service goes to the nearest road however far that is, unless it is told not to."""
    road_service.reply = replies({"code": "NoSegment", "message": "Could not find a matching segment"}, 400)
    with pytest.raises(LookupFailed, match="closer to a road"):
        real_find_roads([(0, -30), (0, -31)], threading.Event())
    params, headers = road_service.asked[0]
    assert params["radiuses"] == "2000;2000" and headers["User-Agent"].startswith("iPhoneSpoofer")


@pytest.mark.parametrize("reply, says", [
    (requests.ConnectionError(), "internet connection"),
    (replies({"code": "TooBig", "message": "Too many coordinates"}, 400), "Wait a minute"),
    (replies({"message": "Too Many Requests"}, 429), "Wait a minute"),
    (replies("<h1>Bad gateway</h1>", 502), "Wait a minute"),
])
def test_trouble_at_the_road_service_is_not_blamed_on_the_points(road_service, reply, says):
    road_service.reply = reply
    with pytest.raises(LookupFailed, match=says):
        real_find_roads([(0, -30), (0, -31)], threading.Event())


@pytest.mark.parametrize("routes", [
    [], None, [{}], [{"geometry": {"coordinates": []}}], [{"geometry": {"coordinates": [[-74]]}}],
    [{"geometry": {"coordinates": [[-74, 40], [-74, 95]]}}], [{"geometry": {"coordinates": [[-74, 40], ["x", 40]]}}],
])
def test_an_answer_without_a_usable_route_is_trouble_at_the_service(road_service, routes):
    """Whatever it says is on the map, or it never gets to the phone."""
    road_service.reply = replies({"code": "Ok", "routes": routes})
    with pytest.raises(LookupFailed, match="Wait a minute"):
        real_find_roads([(0, -30), (0, -31)], threading.Event())


def test_a_lookup_that_was_called_off_is_never_sent(service, clock, monkeypatch):
    """Three times start and stop while the service hangs. Each start is answered at once, also the one whose question is
    out already. The rules of the service leave a second between two questions."""
    monkeypatch.setattr(location_service, "find_roads", real_find_roads)
    monkeypatch.setattr(outside.osrm, "_gap", 60)       # so nothing more leaves until this test says so
    monkeypatch.setattr(outside.osrm, "_free", 0)
    asked, answers = [], threading.Event()

    def get(url, **about):
        asked.append((time.monotonic(), url.rsplit("/", 1)[1]))
        if len(asked) == 1:
            answers.wait(20)
        lines = [[float(n) for n in point.split(",")] for point in asked[-1][1].split(";")]
        return replies({"code": "Ok", "routes": [{"geometry": {"coordinates": lines}}]})

    monkeypatch.setattr(outside.http_requests, "get", get)
    outcome = []

    def start(lat):
        try:
            outcome.append(service.start_route([{"lat": lat, "lng": 1}, {"lat": lat + 0.1, "lng": 1}], 5)["id"])
        except Superseded:
            outcome.append("skipped")

    waiting = []
    for lat in (10, 20, 30):
        waiting.append(threading.Thread(target=start, args=(lat,)))
        waiting[-1].start()
        time.sleep(0.03)
        before = time.monotonic()
        service.stop("route")
        assert time.monotonic() - before < 2, "Stop does not wait for the service"
        assert service.status()["lookup"] is None
        waiting[-1].join(2)
        assert not waiting[-1].is_alive(), "or it would go on taking a place in the browser"
    assert outside.osrm._free - asked[0][0] < 61, "the two in between cost the next one no time"
    outside.osrm._free = free = time.monotonic() + 0.3
    start(40)
    assert [url[:8] for _, url in asked] == ["1.000000", "1.000000"] and "40.0" in asked[1][1], "and they never left"
    assert asked[1][0] >= free, "but the next one waits for its turn"
    assert moving_now(service) == "route" and outcome.count("skipped") == 3
    answers.set()
    time.sleep(0.05)    # the late answer changes nothing
    assert near(tuple(service.get_current().values()), (40, 1), 50)


def test_a_path_along_roads(road_service):
    road_service.reply = replies({"code": "Ok", "routes": [{"geometry": {"coordinates": [[-74, 40], [-74, 40.01]]}}]})
    assert real_find_roads([(40, -74), (40.01, -74)], threading.Event()) == [(40, -74), (40.01, -74)]
