"""Moves the phone. One thing moves it at a time, and only while it is still the newest thing asked for."""

import math
import random
import threading
import time
import uuid
from bisect import bisect_right
from contextlib import contextmanager
from itertools import accumulate, count

import geo
import outside
from errors import LookupFailed, NoPhone, OtherPhone, PhoneError, Problem, Superseded

# (distance in km, typical wait in seconds) after a jump
COOLDOWN_TABLE = [
    (1, 60), (5, 120), (10, 420), (25, 660), (30, 840),
    (65, 1320), (81, 1500), (100, 2100), (250, 2700),
    (500, 3600), (750, 4800), (1000, 7200),
]

DIRECTIONS = {
    "n":  (1, 0), "s":  (-1, 0), "e":  (0, 1), "w":  (0, -1),
    "ne": (1, 1), "nw": (1, -1), "se": (-1, 1), "sw": (-1, -1),
}

ROUTE_MODES = ("once", "loop", "pingpong")
STEP = 1.0              # seconds between two places on a route or a wander
JOYSTICK_STEP = 0.2
HELD_FOR = 1.5          # seconds that steering goes on after the page last said the key is held
HOLD_STEP = 1.5
ANSWER_TIME = 5         # seconds the phone gets to answer
MISSES_ALLOWED = 3      # unanswered places in a row before a movement stops
HOLD_MISSES_ALLOWED = 10
AWAY_ALLOWED = 600      # seconds. A phone that was away for less gets its place back
ROAD_WITHIN = 2000      # metres from a point to its nearest road, or the phone would land far from the click
MAX_STOPS = 100         # the road service takes no more


class Clock:
    @staticmethod
    def now():
        """Goes on while the computer sleeps. On a Mac Python's own steady clock stands still then."""
        return time.clock_gettime(time.CLOCK_MONOTONIC) if hasattr(time, "CLOCK_MONOTONIC") else time.monotonic()

    @staticmethod
    def wait(event, seconds):
        return event.wait(seconds)


def as_dict(place):
    return {"lat": place[0], "lon": place[1]} if place else None


def cooldown_seconds(km):
    if km <= 0:
        return 0
    return next((seconds for limit, seconds in COOLDOWN_TABLE if km <= limit), 7200)


def find_roads(points, called_off):
    """A path along real roads through the points. Nothing is asked any more once it is called off."""
    stops = ";".join(f"{lon:.6f},{lat:.6f}" for lat, lon in points)
    found = outside.osrm.ask(stops, timeout=15, called_off=called_off, params={
        "geometries": "geojson", "overview": "full", "radiuses": ";".join([str(ROAD_WITHIN)] * len(points))})
    if found.get("code") in ("NoSegment", "NoRoute"):
        raise LookupFailed("No road goes through those points. Move them closer to a road and try again.")
    try:
        path = [geo.check_place(lat, lon) for lon, lat in found["routes"][0]["geometry"]["coordinates"]]
    except (LookupError, TypeError, ValueError, Problem):
        path = []
    if len(path) < 2:
        raise outside.osrm.trouble()
    return path


class Order:
    """When a command was given. A page numbers its own, because a later one can arrive first.
    Between two pages the one that arrived first counts as the earlier one, also when it takes longer to read."""

    _arrivals = count(1)

    def __init__(self):
        self.arrived = next(self._arrivals)
        self.page = self.turn = None

    def is_after(self, other):
        if self.page and self.page == other.page:
            return self.turn > other.turn
        return self.arrived > other.arrived


class Movement:
    """Something that wants to move the phone. Its stop event ends it, even before it has begun."""

    def __init__(self, kind, phone=None, order=None, press=None, speed=None, route=None, seen=0):
        self.kind = kind
        self.phone = phone          # the one it is for, or None for whichever is in use
        self.order = order
        self.begun = False          # it had its turn
        self.speed = speed
        self.route = route
        self.error = None           # why the route could not start
        self.stop = threading.Event()
        self.paused = False         # then the phone is held where it is
        self.press = press          # steering: which press of a key or button this is
        self.seen = seen            # and when the page last said that it goes on


class Route:
    """What someone asked for, then the path for it, and how far along it the phone is."""

    def __init__(self, points, track, speed_kmh, mode, vary_speed):
        self.id = uuid.uuid4().hex
        self.points = points
        self.track = track
        self.speed_kmh = speed_kmh
        self.mode = mode
        self.vary_speed = vary_speed
        self.path = None
        self.done = 0.0
        self.completed = False

    def follow(self, path):
        self.marks = list(accumulate((geo.distance(a, b) for a, b in zip(path, path[1:])), initial=0.0))
        self.length = self.marks[-1]
        self.path = path

    def at(self, metres):
        leg = min(bisect_right(self.marks, metres), len(self.path) - 1)
        start, end = self.marks[leg - 1], self.marks[leg]
        fraction = (metres - start) / (end - start) if end > start else 1
        return geo.between(self.path[leg - 1], self.path[leg], min(fraction, 1))

    def steps(self):
        """Each place, and the seconds until the next. The next is only asked for once the phone took the last."""
        done, backwards = 0.0, False
        while True:
            if done == self.length and self.mode != "once":  # where one lap ends the next begins
                done, backwards = 0.0, self.mode == "pingpong" and not backwards
            pace = self.speed_kmh / 3.6 * (random.uniform(0.8, 1.2) if self.vary_speed else 1)
            left = self.length - done
            ahead = min(pace * STEP, left)
            yield self.at(left if backwards else done), ahead / pace
            self.done = done
            if not left:
                return
            done = self.length if ahead == left else done + ahead

    def describe(self):
        """What the page draws, and how it runs. The path and its length are only known once the roads are."""
        return {
            "id": self.id,
            "waypoints": [{"lat": lat, "lng": lon} for lat, lon in self.points],
            "track": self.track,
            "path": self.path,
            "distance_km": round(self.length / 1000, 2) if self.path else None,
            "speed_kmh": self.speed_kmh,
            "mode": self.mode,
            "vary_speed": self.vary_speed,
        }

    def status(self, paused):
        return {
            "id": self.id,
            "paused": paused,
            "completed": self.completed,
            "progress_pct": round(self.done / self.length * 100, 1),
            "distance_km": round(self.length / 1000, 2),
            "left_km": round((self.length - self.done) / 1000, 2),
            "speed_kmh": self.speed_kmh,
            "mode": self.mode,
        }


class KnownPhone:
    """What the app knows about one phone. It stays while the phone is away or another one is in use."""

    def __init__(self, udid):
        self.udid = udid
        self.place = None           # where it was last confirmed to be
        self.heard = 0              # when it last answered
        self.wants_reset = False    # it has to go back to real GPS and has not confirmed it
        self.is_real = False        # it confirmed a Reset, and was sent no place since
        self.cooldown = (0, 0)      # when the wait after a jump began and when it ends


class LocationService:
    """The one owner of where the phone is.

    A movement sends each place while it holds the lock, and only if it is still the current one.
    So ending it takes no waiting: once a command has the lock, nothing older can reach the phone.
    """

    def __init__(self, clock=Clock):
        self._clock = clock
        self._lock = threading.Lock()
        self._line = threading.Lock()   # for a look at the order of the commands. Never held while the phone is asked
        self._called_off = {}       # (page, kind) -> the last command of that page that called this kind off, None is every kind
        self._newest = None         # the last command that was let in, even if it has not had its turn yet
        self._move = None           # what is moving the phone now
        self._route = None
        self._simulator = None
        self._bridge = None
        self.silent = False         # the phone in use stopped answering, so this connection is of no more use
        self._phone = None          # the phone in use, or the last one
        self._known = {}            # every phone since the app was opened
        self._undo = None
        self._notices = ()          # what the person has not closed yet
        self._notice_lock = threading.Lock()
        self._notice_ids = count(int(time.time() * 1000))  # never one that an earlier run of the app used

    # ── The phone in use ───────────────────────────────────

    def attach(self, simulator, bridge, phone):
        """Use this connection. A phone gets its own place back after a short absence. A new one is left alone."""
        with self._lock:
            self._end()
            if self._phone is None or phone != self._phone.udid:
                with self._line:    # what was asked for the other phone is not for this one
                    if self._newest and self._newest.phone is None:
                        self._newest.stop.set()
                    self._newest = None
                self._phone, self._undo, self._route = self._known.setdefault(phone, KnownPhone(phone)), None, None
            self._simulator, self._bridge, self.silent = simulator, bridge, False
            place = self._phone.place
            away = place is not None and self._clock.now() - self._phone.heard >= AWAY_ALLOWED
            if away or self._phone.wants_reset:
                self._reset()
            elif place:
                self._put(place)
                self._hold()
            self._drop_notices(lambda n: n["until_connected"])
            if away:
                self.report("Your iPhone was away for a while, so it is back at its real location.", "warning")

    def detach(self, on_purpose=False):
        """Send nothing more over this connection. A command that is still waiting finds out that the phone is gone.
        Gives back what this ended. Whoever does it on purpose tells the person."""
        with self._lock:
            ended = [self._move.kind] if self._move and self._move.kind != "hold" else []
            with self._line:
                asked = self._lookup()
                if asked and not asked.error:
                    asked.stop.set()
                    ended += [] if ended == ["route"] else ["route"]
            self._end()
            self._simulator, self._bridge, self.silent = None, None, False
        ended = " and the ".join(ended) or None
        if ended and not on_purpose:
            self.report(f"The connection to the iPhone was interrupted, so the {ended} stopped.")
        return ended

    # ── Talking to the phone (only with the lock) ──────────

    @property
    def _place(self):
        return self._phone.place if self._phone else None

    def _send(self, call, *args):
        try:
            self._bridge.run(call(*args), timeout=ANSWER_TIME)
        except Exception as e:
            print(f"[!] The iPhone did not take that: {e!r}")
            raise PhoneError() from e
        self._phone.heard = self._clock.now()
        self.silent = False

    def _put(self, place):
        self._phone.is_real = False  # also when no answer comes, because it may still have arrived
        self._send(self._simulator.set, *place)
        self._phone.place, self._phone.wants_reset = place, False

    def _reset(self):
        """Back to real GPS. Until the phone has confirmed it, or a new place is chosen, it gets no place by itself."""
        self._phone.wants_reset = True
        if self._simulator:
            self._send(self._simulator.clear)
            self._phone.wants_reset, self._phone.is_real = False, True
        self._phone.place = self._undo = None

    def _jump(self, place):
        before = self._place
        self._put(place)
        if before and before != place:
            self._undo = before
            now = self._clock.now()
            ends = now + cooldown_seconds(geo.distance(before, place) / 1000)
            if ends > self._phone.cooldown[1]:  # a short jump does not cut a longer wait short
                self._phone.cooldown = (now, ends)

    # ── Taking turns ───────────────────────────────────────

    def _check_phone(self, phone):
        """Someone chose this for the phone they saw. By now another one can be in use."""
        if phone is not None and self._phone and phone != self._phone.udid:
            raise OtherPhone()

    def _sign_in(self, order, calls_off, heeds):
        """The one rule for every command, asked with the line: what was called off stays off, whichever arrives first.
        So one that was given before another that called its kind off is too late, and does nothing at all."""
        if any(kind in (None, *heeds) and other.is_after(order) for (_, kind), other in self._called_off.items()):
            raise Superseded()
        self._called_off[order.page, calls_off] = order

    def _arrive(self, kind, phone=None, order=None, **about):
        """Whatever wants to move the phone signs in as it arrives, and calls off all that was asked for before.
        One that is refused, as for another phone, does not get that far, so it calls nothing off."""
        self._check_phone(phone)
        move = Movement(kind, phone, order or Order(), seen=self._clock.now(), **about)
        with self._line:
            self._sign_in(move.order, None, (kind,))
            if self._newest and not self._newest.begun:
                self._newest.stop.set()
            self._newest = move
        return move

    @contextmanager
    def _turn(self, move, away_too=False):
        """End whatever is moving the phone, and say what that was, then act. If nothing new starts, the phone holds its place."""
        with self._lock:
            with self._line:
                if move.stop.is_set():
                    raise Superseded()
                self._check_phone(move.phone)  # again, because it may have been switched since
                move.begun = True
            if self._phone is None or self._simulator is None and not away_too:
                raise NoPhone()
            ended = self._move.kind if self._move and self._move.kind != "hold" else None
            self._end()
            try:
                yield ended
            except PhoneError as e:
                self.silent = not self._can_hold()  # otherwise holding it shows whether it answers
                if ended:
                    raise PhoneError(f"{e} The {ended} has stopped.") from e
                raise
            finally:
                if self._move is None:
                    self._hold()

    def _end(self):
        if self._move:
            self._move.stop.set()
            self._move = None

    def _start(self, move, steps, pause=0):
        self._move = move
        threading.Thread(target=self._run, args=(move, steps, pause), daemon=True).start()

    def _run(self, move, steps, pause):
        """Send one place after another until the steps run out or something ends this movement.

        A place the phone did not take is sent again, so nothing is skipped and the last one counts too.
        Steering looks before each of them, also one that is sent again, whether the key is still held.
        While it is paused the phone is held where it is, so its answers go on showing that it is there.
        """
        due, misses = self._clock.now(), 0
        for place, next_pause in steps:
            taken = False
            while not taken:
                now = self._clock.now()
                due = max(due + pause, now)
                if self._clock.wait(move.stop, due - now):
                    return
                with self._lock:
                    if self._move is not move:
                        return
                    if move.kind == "joystick" and self._went_quiet(move):
                        self._end()
                        return self._hold()
                    holding = move.paused
                    pause = HOLD_STEP if holding else max(next_pause, STEP)
                    try:
                        if holding:
                            self._send(self._simulator.set, *self._drift())
                        else:
                            self._put(place)
                            taken = True
                        misses = 0
                    except PhoneError:
                        misses += 1
                        if misses >= (HOLD_MISSES_ALLOWED if holding else MISSES_ALLOWED):
                            self._end()
                            self.silent = True
                            if move.kind == "hold":
                                self.report("The iPhone stopped answering. The app is connecting to it again.", until_connected=True)
                            else:
                                self.report(f"The iPhone stopped answering, so the {move.kind} stopped.")
                            return
            pause = next_pause
        with self._lock:
            if self._move is move:
                self._end()
                if move.kind == "route":
                    self._route.completed = True
                self._hold()

    def stop(self, kind, press=None, order=None):
        """Stop a route, a wander or the joystick, also one that has not begun yet. Leaves everything else alone,
        also what was started after this was asked for. With a press named it ends only that one."""
        order = order or Order()

        def is_meant(move):
            return move and move.kind == kind and press in (None, move.press) and not move.order.is_after(order)

        with self._line:
            self._sign_in(order, kind, (kind,))
            if is_meant(self._newest):
                self._newest.stop.set()
        with self._lock:
            if is_meant(self._move):
                self._end()
                self._hold()

    # ── Setting a place ────────────────────────────────────

    def set_location(self, lat, lon, phone=None, order=None):
        """Go there. Gives back what kind of movement that ended, if any."""
        place = geo.check_place(lat, lon)
        asked = self._lookup()
        with self._turn(self._arrive("place", phone, order)) as ended:
            self._jump(place)
        return ended or ("route" if asked and not asked.error else None)

    def undo(self, phone=None, order=None):
        self._check_phone(phone)
        if not self._undo:
            raise Problem("There is nothing to undo.")
        with self._turn(self._arrive("place", phone, order)):
            if self._undo:
                self._jump(self._undo)
                self._undo = None

    def clear_location(self, phone=None, order=None):
        """Back to real GPS. A phone that is away gets there as soon as it returns."""
        with self._turn(self._arrive("reset", phone, order), away_too=True):
            self._reset()
            if self._simulator is None:
                raise NoPhone("Your iPhone is not connected. It goes back to its real location as soon as you connect it "
                              "while the app is open.")

    def get_current(self):
        return as_dict(self._place)

    def _hold(self):
        """Keep the phone where it is: a movement that stays paused before its first step."""
        if self._can_hold():
            move = Movement("hold")
            move.paused = True
            self._start(move, [(self._place, 0)])

    def _can_hold(self):
        return bool(self._simulator and self._place and not self._phone.wants_reset)

    def _drift(self):
        """A place close by. Real GPS is never quite still either."""
        metres, angle = random.uniform(1, 5), random.uniform(0, 2 * math.pi)
        return geo.offset(self._place, metres * math.cos(angle), metres * math.sin(angle))

    # ── Joystick ───────────────────────────────────────────

    def _check_start(self):
        if self._simulator and not self._place:
            raise Problem("Set a place first, then steer from there.")

    def start_joystick(self, direction, speed_kmh, press=None, phone=None, order=None):
        """Go this way for as long as the page goes on saying that this press is held."""
        if direction not in DIRECTIONS:
            raise Problem("Pick a direction.")
        speed = geo.check_above_zero(speed_kmh, "speed")
        self._check_phone(phone)
        self._check_start()
        move = self._arrive("joystick", phone, order, press=press, speed=speed)
        with self._turn(move):
            self._check_start()     # again, because a Reset may have come first
            self._start(move, self._joystick_steps(self._place, DIRECTIONS[direction], speed / 3.6))

    def _joystick_steps(self, here, direction, speed):
        north, east = direction
        metres = speed * JOYSTICK_STEP / math.hypot(north, east)
        while True:
            here = geo.offset(here, north * metres, east * metres)
            yield here, JOYSTICK_STEP

    def _went_quiet(self, move):
        return self._clock.now() - move.seen > HELD_FOR

    def keep_steering(self, press):
        """The page says this press is still held. Starts nothing, and never waits for the lock: the phone can be slow."""
        mine = [move for move in (self._newest, self._move) if move and move.kind == "joystick" and move.press == press]
        going = [move for move in mine if not move.stop.is_set()]
        for move in going:
            move.seen = self._clock.now()
        if mine and not going and self._went_quiet(mine[0]):
            raise Problem("Steering stopped, because this window was busy. Press again to go on.")
        if not going:
            raise Superseded()

    # ── Routes ─────────────────────────────────────────────

    def start_route(self, points, speed_kmh, mode="once", vary_speed=False, track=False, phone=None, order=None):
        """Walk through the points, along roads, or exactly as given when they already are a track."""
        speed = geo.check_above_zero(speed_kmh, "speed")
        points = geo.check_points(points)
        if len(points) < 2:
            raise Problem("A route needs at least two points.")
        if mode not in ROUTE_MODES:
            raise Problem("Pick how the route repeats.")
        stops = points + points[:1] if mode == "loop" and points[0] != points[-1] else points
        if not track and len(stops) > MAX_STOPS:
            raise Problem(f"That route has {len(points)} points, and roads can only be looked up for "
                          f"{MAX_STOPS - len(stops) + len(points)}. Use fewer points.")
        route = Route(points, track, speed, mode, vary_speed)
        move = self._arrive("route", phone, order, speed=speed, route=route)
        try:
            if self._simulator is None:
                raise NoPhone()
            route.follow(stops if track else find_roads(stops, move.stop))
            if not route.length:
                raise Problem("Those points are all in the same place.")
            steps = route.steps()
            with self._turn(move):
                first, pause = next(steps)
                self._jump(first)
                self._route = route
                self._start(move, steps, pause)
        except Problem as e:
            if move.stop.is_set():
                raise Superseded() from None    # whatever went wrong, nobody is waiting for it any more
            move.error = str(e)
            raise
        return route.describe()

    def _lookup(self):
        """The newest thing asked for, when that is a route that has not begun: its roads are being looked up, or it failed."""
        move = self._newest
        return move if move and move.route and move is not self._move and not move.stop.is_set() else None

    def running_route(self):
        """The one that is being looked up, or else the one the phone is following."""
        asked, move = self._lookup(), self._move
        if asked and not asked.error:
            return asked.route.describe()
        if not move or move.kind != "route":
            raise Problem("No route is running.")
        return move.route.describe()

    def pause_route(self, paused, phone=None, order=None):
        with self._lock:
            self._check_phone(phone)
            with self._line:
                self._sign_in(order or Order(), "pause", ("pause", "route"))
            if not self._move or self._move.kind != "route":
                raise Problem("No route is running.")
            self._move.paused = paused

    # ── Wander ─────────────────────────────────────────────

    def start_wander(self, lat, lon, radius_m, speed_kmh, phone=None, order=None):
        """Walk about inside a circle. From outside it, go to the middle first."""
        center = geo.check_place(lat, lon)
        radius = geo.check_above_zero(radius_m, "radius")
        speed = geo.check_above_zero(speed_kmh, "speed")
        move = self._arrive("wander", phone, order, speed=speed)
        with self._turn(move):
            if not self._place or geo.distance(center, self._place) > radius:
                self._jump(center)
            self._start(move, self._wander_steps(self._place, center, radius, speed / 3.6))

    def _wander_steps(self, here, center, radius, speed):
        while True:
            metres, angle = random.uniform(0, radius), random.uniform(0, 2 * math.pi)
            target = geo.offset(center, metres * math.cos(angle), metres * math.sin(angle))
            seconds = geo.distance(here, target) / speed
            count = max(1, math.ceil(seconds / STEP))
            for n in range(1, count + 1):
                yield geo.between(here, target, n / count), seconds / count
            here = target
            yield here, random.uniform(1, 4)

    # ── What the screen shows ──────────────────────────────

    def report(self, text, type="error", until_connected=False):
        """Tell the person about something that happened while they were not pressing anything. It stays until they close it.
        What keeps the phone from connecting is one problem at a time, so the newest takes the place of the last."""
        if until_connected:
            self._drop_notices(lambda n: n["until_connected"] and n["text"] != text)
        with self._notice_lock:
            if text not in [n["text"] for n in self._notices]:
                notice = {"id": next(self._notice_ids), "text": text, "type": type, "until_connected": until_connected}
                self._notices = (*self._notices, notice)

    def _drop_notices(self, are_over):
        with self._notice_lock:
            self._notices = tuple(n for n in self._notices if not are_over(n))

    def close_notice(self, notice_id):
        self._drop_notices(lambda n: n["id"] == notice_id)

    def status(self):
        """Never waits for the lock, so the page keeps answering while the phone is slow."""
        asked = self._lookup()
        move, route, phone, now = self._move, self._route, self._phone, self._clock.now()
        began, ends = phone.cooldown if phone else (0, 0)
        return {
            "target": phone.udid if phone else None,  # the phone all this is about, also while it is away
            "moving": move.kind if move and move.kind != "hold" else None,
            "speed_kmh": move.speed if move else None,
            "lookup": {"id": asked.route.id, "error": asked.error} if asked else None,
            "location": self.get_current(),
            "real": bool(phone and phone.is_real),
            "undo": as_dict(self._undo),
            "route": route.status(bool(move and move.kind == "route" and move.paused)) if route else None,
            "cooldown": {
                "active": ends > now,
                "remaining_seconds": max(0, round(ends - now)),
                "total_seconds": round(ends - began),
            },
            "notices": list(self._notices),
        }
