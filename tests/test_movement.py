"""One movement at a time, and the phone only goes where it was told."""

import threading
import time

import pytest

import geo
import location_service
from conftest import Phone
from errors import LookupFailed, NoPhone, PhoneError, Problem, Superseded

HOME, PARIS, ROME = (40.0, -74.0), (48.8584, 2.2945), (41.8902, 12.4922)
STREET = [{"lat": 40.0, "lng": -74.0}, {"lat": 40.01, "lng": -74.0}]  # 1,112 m


real_find_roads = location_service.find_roads


@pytest.fixture(autouse=True)
def roads(monkeypatch):
    """Directions come back as the same points, unless a test replaces this."""
    monkeypatch.setattr(location_service, "find_roads", lambda points: points)


def near(place, other, metres=6):
    return geo.distance(place, other) <= metres


def moving_now(service):
    return service.status()["moving"]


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
    lambda s: s.start_joystick("n", 5),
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
    service.start_joystick("n", 5)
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
    service.undo()
    assert service.get_current() == {"lat": 40.0, "lon": -74.0}
    assert service.status()["undo"] is None
    with pytest.raises(Problem):
        service.undo()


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
    "joystick": lambda s: s.start_joystick("n", 5),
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
            service.start_joystick("n", 5)
        except Superseded:
            outcome.append("skipped")

    with service._lock:
        late = threading.Thread(target=move)
        late.start()
        while service._newest is None or service._newest.kind != "joystick":
            time.sleep(0.001)
        stop = threading.Thread(target=service.stop, args=("joystick",))
        stop.start()
        while not service._newest.stop.is_set():
            time.sleep(0.001)
    late.join(2)
    stop.join(2)
    clock.run(service, 20)
    assert outcome == ["skipped"] and moving_now(service) is None
    assert service.get_current() == {"lat": 40.0, "lon": -74.0}


@pytest.mark.parametrize("newer, expected", [
    (lambda s: s.set_location(*PARIS), PARIS),
    (lambda s: s.clear_location(), None),
    (lambda s: s.stop("route"), HOME),
])
def test_directions_that_come_back_late_are_thrown_away(service, phone, clock, monkeypatch, newer, expected):
    asked, answer = threading.Event(), threading.Event()

    def slow(points):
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

    def look(points):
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
    assert "stopped answering" in state["problem"]["text"]
    assert state["location"] == last
    if kind == "route":
        assert not state["route"]["completed"] and state["route"]["progress_pct"] < 5


def test_a_place_that_can_no_longer_be_held_says_so(service, phone, clock):
    service.set_location(*HOME)
    phone.broken = True
    clock.run(service, 10)
    assert service.status()["problem"] is None
    clock.run(service, 10)
    assert "Press Warp" in service.status()["problem"]["text"]


def test_an_undo_with_nothing_to_undo_leaves_a_route_running(service):
    service.start_route(STREET, 5)
    with pytest.raises(Problem):
        service.undo()
    assert moving_now(service) == "route"


def test_a_late_answer_never_reaches_the_phone(bridge):
    """A place that took too long is called off, so it cannot arrive after something newer."""
    import asyncio

    arrived = []

    async def slow():
        await asyncio.sleep(0.05)
        arrived.append(1)

    with pytest.raises(Exception):
        bridge.run(slow(), timeout=0.01)
    time.sleep(0.1)
    assert arrived == []


def test_one_missed_answer_does_not_stop_a_route(service, phone, clock):
    service.set_location(*HOME)
    service.start_route(STREET, 5)
    clock.run(service, 5)
    phone.broken = True
    clock.run(service, 2)
    phone.broken = False
    clock.run(service, 10)
    assert moving_now(service) == "route" and service.status()["problem"] is None


def test_nothing_is_sent_without_a_phone(service, phone):
    service.set_location(*HOME)
    service.detach()
    count = len(phone.sent)
    for act in (lambda: service.set_location(*PARIS), service.clear_location, lambda: service.start_route(STREET, 5),
                lambda: service.start_wander(*HOME, 100, 5), lambda: service.start_joystick("n", 5)):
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


def test_directions_for_one_phone_never_move_another(service, bridge, monkeypatch, clock):
    yours = Phone()

    def look(points):
        service.attach(yours, bridge, "yours")
        return points

    monkeypatch.setattr(location_service, "find_roads", look)
    with pytest.raises(Superseded):
        service.start_route(STREET, 5)
    clock.run(service, 5)
    assert yours.sent == []


# ── Speed, distance and staying inside the circle ──────────────

def walk(service, clock, phone, seconds):
    """Places sent, with the time each one was sent."""
    track = []
    real = phone.set

    async def note(lat, lon):
        await real(lat, lon)
        track.append((clock.now(), (lat, lon)))

    phone.set = note
    clock.run(service, seconds)
    return track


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
    count, before = len(phone.sent), service.status()["route"]
    clock.run(service, 300)
    assert before["paused"] and len(phone.sent) == count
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
    def refuse(points):
        raise AssertionError("a track needs no directions")

    monkeypatch.setattr(location_service, "find_roads", refuse)
    points = [{"lat": 40 + n / 100000, "lng": -74.0} for n in range(1000)]
    assert service.start_route(points, 40, track=True)["distance_km"] == pytest.approx(1.11, abs=0.01)
    clock.run(service, 5)
    service.start_route(points, 40)
    assert moving_now(service) == "route", "more stops than the road service takes are a path too"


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
                lambda: service.start_route(STREET, bad), lambda: service.start_joystick("n", bad)):
        with pytest.raises(Problem, match="above zero"):
            act()
    assert moving_now(service) is None


def test_a_route_needs_two_different_points(service):
    for points in ([], STREET[:1], STREET[:1] * 3):
        with pytest.raises(Problem):
            service.start_route(points, 5)


def test_the_joystick_goes_the_right_way_at_the_right_speed(service, phone, clock):
    with pytest.raises(Problem):
        service.start_joystick("n", 5)
    service.set_location(*HOME)
    service.start_joystick("ne", 36)
    clock.run(service, 10)
    here = tuple(service.get_current().values())
    assert geo.distance(HOME, here) == pytest.approx(100, abs=4)
    assert here[0] > HOME[0] and here[1] > HOME[1]


def test_cooldown_counts_down_after_a_jump(service, clock):
    service.set_location(*HOME)
    assert not service.status()["cooldown"]["active"]
    service.set_location(40.04, -74.0)
    assert service.status()["cooldown"] == {"active": True, "remaining_seconds": 120, "total_seconds": 120}
    clock.run(service, 90)
    assert service.status()["cooldown"]["remaining_seconds"] == 30
    clock.run(service, 31)
    assert not service.status()["cooldown"]["active"]


def test_a_road_far_from_the_points_is_not_used(monkeypatch):
    """The road service goes to the nearest road however far that is, unless it is told not to."""
    import types

    asked = []

    def get(url, params, timeout):
        asked.append(params)
        return types.SimpleNamespace(json=lambda: {"code": "NoSegment", "message": "Could not find a matching segment"})

    monkeypatch.setattr(location_service.http_requests, "get", get)
    with pytest.raises(LookupFailed, match="closer to a road"):
        real_find_roads([(0, -30), (0, -31)])
    assert asked[0]["radiuses"] == "2000;2000"
