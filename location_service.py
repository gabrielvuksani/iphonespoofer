"""Moves the phone. One thing moves it at a time, and commands take their turns in the order they were given."""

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
from errors import ConnectionEnded, LookupFailed, NoPhone, OtherPhone, OutOfDate, PhoneError, Problem, StillConnecting, Superseded
from link import Link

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
MISSES_ALLOWED = 3      # unanswered in a row before a movement stops
HOLD_MISSES_ALLOWED = 10
AWAY_ALLOWED = 600      # seconds. A phone that was away for less gets its place back
ROAD_WITHIN = 2000      # metres from a point to its nearest road, or the phone would land far from the click
MAX_STOPS = 100         # the road service takes no more
BUTTONS = {"place": "Warp", "reset": "Reset", "undo": "Undo"}   # each changes where the phone is, once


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


class Turns(threading.Condition):
    """The lock around the phone. Whoever lets go of it wakes all who wait, because it can be their turn now."""

    def __init__(self):
        super().__init__(threading.Lock())

    def __exit__(self, *about):
        self.notify_all()
        return super().__exit__(*about)


class Movement:
    """Something that wants to move the phone. Its stop event ends it, even before it has begun."""

    def __init__(self, kind, phone=None, connection=None, order=None, press=None, speed=None, route=None, place=None, seen=0):
        self.kind = kind
        self.phone = phone          # the one it is for, or None for whichever is in use
        self.connection = connection    # and the connection it was given for
        self.order = order
        self.ready = kind != "route"    # it only waits for its turn. A route looks up its roads first
        self.speed = speed
        self.route = route
        self.place = place          # Undo: where the page said that it goes
        self.error = None           # why it could not start
        self.stop = threading.Event()
        self.paused = False         # then the phone is held where it is
        self.press = press          # steering: which press of a key or button this is
        self.seen = seen            # and when the page last said that it goes on
        self.went_quiet = False     # it ended because the page no longer did

    def gives_way_to(self, later):
        """Whether this is not needed any more once that one begins. A place and a Reset say where the phone goes, so
        nothing before them counts. The others go on from wherever it is by then. A route gives way to all of them,
        because nobody waits for its roads."""
        return self.kind == "route" or later.kind in ("place", "reset")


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
        self._lock = Turns()
        self._line = threading.Lock()   # for a look at the order of the commands. Never held while the phone is asked
        self._asked = []            # what has not begun, in the order it was given: it waits, looks up its roads, or failed to
        self._latest = None         # the last one that had its turn, also when it is over
        self._connection = 0        # the number of the one that takes commands. 0 as soon as it begins to end
        self._last = {}             # (page, what) -> the last command of that page that did this, so a late one is known
        self._move = None           # what is moving the phone now, or holding it still
        self._route = None
        self._simulator = None
        self._bridge = None
        self._misses = 0            # how often in a row the phone in use did not answer, whatever it was asked
        self._missed_moving = False     # whether a movement was going on at one of those
        self._phone = None          # the phone in use, or the last one
        self._known = {}            # every phone since the app was opened
        self._undo = None
        self._notices = ()          # what the person has not closed yet
        self._notice_lock = threading.Lock()
        self._ids = count(int(time.time() * 1000))  # for notices and connections. Never one that an earlier run of the app used
        self.link = Link(self._ids)

    # ── The phone in use ───────────────────────────────────

    def attach(self, simulator, bridge, phone, about=None):
        """Use this connection. A phone gets its own place back after a short absence. A new one is left alone.
        Only once that is done is it there for commands. So when it fails, nothing was waiting for it."""
        with self._lock:
            self._leave()
            if self._phone is None or phone != self._phone.udid:
                with self._line:
                    self._asked = [move for move in self._asked if not move.error]
                    self._latest = None
                    self._phone, self._undo, self._route = self._known.setdefault(phone, KnownPhone(phone)), None, None
            place = self._phone.place
            away = place is not None and self._clock.now() - self._phone.heard >= AWAY_ALLOWED
            self._bridge = bridge
            if away or self._phone.wants_reset:
                self._reset(simulator)
            elif place:
                self._put(place, simulator)
            number = next(self._ids)
            with self._line:
                self._simulator, self._connection = simulator, number
            self.link.connected({**(about or {"udid": phone}), "connection": number})
            self._hold()
            if away:
                self.report("Your iPhone was away for a while, so it went back to its real location.", "warning")

    def detach(self, on_purpose=False):
        """Send nothing more over this connection, and begin nothing that was asked for it, whichever phone comes next.
        Gives back what this ended. Whoever does it on purpose tells the person, and otherwise a notice does. So the
        starts it names stay silent, and every other command that had not begun says so itself."""
        with self._line:
            self._connection = 0    # now, because the phone may still be busy with the last one, and another could follow
            starts = [move for move in self._asked if move.kind == "route" and not move.error]
            self._call_off(starts)
        with self._lock:
            ended = " and the ".join(dict.fromkeys(move.kind for move in (self._moving(), *starts) if move)) or None
            self._leave()
        if ended and not on_purpose:
            self.report(f"The connection to the iPhone was interrupted, so the {ended} stopped.")
        return ended

    def _leave(self):
        """This connection is over. Of all that was asked for it only a Reset stays, and waits for its phone. With the lock."""
        self._end()
        with self._line:
            if self._simulator:
                self._asked = [move for move in self._asked if move.kind == "reset" or move.error]
            self._simulator, self._bridge, self._connection = None, None, 0
        self._misses, self._missed_moving = 0, False

    def _is_ending(self):
        """The phone may still answer the last command. Until that is over nothing begins."""
        return self._simulator is not None and not self._connection

    # ── Talking to the phone (only with the lock) ──────────
    # Over the connection in use, or over a new one that is not there for commands yet.

    @property
    def _place(self):
        return self._phone.place if self._phone else None

    def _send(self, call, *args):
        try:
            self._bridge.run(call(*args), timeout=ANSWER_TIME)
        except Exception as e:
            print(f"[!] The iPhone did not take that: {e!r}")
            self._misses += 1
            raise PhoneError() from e
        self._phone.heard = self._clock.now()
        self._misses, self._missed_moving = 0, False
        self.link.answered()

    def _is_silent(self, move):
        """Whether it missed too many answers in a row, now that it missed one more. A movement may miss fewer than holding
        a place. That stays so when a command ends the movement and gets no answer either, or whoever tries again would
        wait longer than whoever does nothing."""
        if move and not move.paused:
            self._missed_moving = True
        return self._misses >= (MISSES_ALLOWED if self._missed_moving else HOLD_MISSES_ALLOWED)

    def _put(self, place, new=None):
        self._phone.is_real = False  # also when no answer comes, because it may still have arrived
        self._send((new or self._simulator).set, *place)
        self._phone.place, self._phone.wants_reset = place, False

    def _reset(self, new=None):
        """Back to real GPS. Until the phone has confirmed it, or a new place is chosen, it gets no place by itself."""
        self._phone.wants_reset = True
        self._send((new or self._simulator).clear)
        self._phone.wants_reset, self._phone.is_real = False, True
        self._phone.place = self._undo = None

    @staticmethod
    def _reset_later(phone):
        """This one is away, so it goes back to real GPS as soon as it returns."""
        phone.wants_reset, phone.place = True, None
        raise NoPhone("Your iPhone was not connected. It goes back to its real location as soon as it is connected again "
                      "while the app is open.")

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
    # The phone ends up as if the commands that began had been obeyed one by one, in the order the person gave them.
    # One that was replaced before it began counts as never given. tests/test_model.py holds the app to this.

    def _is_for_this_phone(self, move):
        return move.phone is None or not self._phone or move.phone == self._phone.udid

    def _check_phone(self, phone):
        """Someone chose this for the phone they saw. By now another one can be in use."""
        if phone is not None and self._phone and phone != self._phone.udid:
            raise OtherPhone()

    def _check_connection(self, connection):
        """They also chose it for the connection they saw, or for none. By now that can be over, however long this took to
        get here."""
        if connection is not None and connection != self._connection:
            raise ConnectionEnded()

    def _note(self, order, *whats):
        """Remember the last command that did this. With the line."""
        for what in whats:
            last = self._last.get((order.page, what))
            if not (last and last.is_after(order)):
                self._last[order.page, what] = order

    def _note_turn(self, move):
        """The Stops that this page gave before it are covered by it, so they can be forgotten. With the line."""
        page, order = move.order.page, move.order
        self._last = {(p, what): last for (p, what), last in self._last.items()
                      if p != page or what == "place" or last.is_after(order)}
        self._note(order, "turn", *(["place"] if move.kind in ("place", "reset") else []))

    def _is_late(self, order, *whats):
        """Whether one that was given after this did one of these already. With the line."""
        return any(what in whats and other.is_after(order) for (_, what), other in self._last.items())

    def _arrive(self, kind, phone=None, connection=None, order=None, **about):
        """Get in line, in the order the commands were given. This ends nothing yet.
        It is too late once a later one began, or one that was itself too late. Then the phone has moved on without it.
        What the app does by itself names no connection, so it is for the one in use now."""
        move = Movement(kind, phone, connection, order or Order(), seen=self._clock.now(), **about)
        with self._line:
            is_late = self._is_late(move.order, "turn", (kind, None), (kind, move.press))
            if is_late and (kind not in BUTTONS or self._is_late(move.order, "place")):
                self._note_turn(move)
                raise Superseded()
            nobody = self._phone is None or not self._connection and kind != "reset"
            if not nobody or connection is not None:    # with nobody there, no other phone was in the way of a schedule
                self._check_phone(phone)
            if kind != "reset":
                self._check_connection(connection)
            if is_late:
                self._note_turn(move)
                raise OutOfDate(f"{BUTTONS[kind]} was skipped, because something newer came first. "
                                f"Press {BUTTONS[kind]} again if needed.")
            if nobody:
                raise StillConnecting() if self.link.now.connecting else NoPhone()
            move.connection = self._connection
            place = next((n for n, other in enumerate(self._asked) if other.order.is_after(move.order)), len(self._asked))
            self._asked = [*self._asked[:place], move, *self._asked[place:]]
        return move

    def _call_off(self, moves):
        """These will not begin any more, or stop before their next step. With the line."""
        for move in moves:
            move.stop.set()
        self._asked = [move for move in self._asked if move not in moves]

    def _refusal(self, move):
        """Why it could not begin now, if anything is in the way. With the lock."""
        if move.kind == "joystick" and not self._place:
            return Problem("Set a place first, then steer from there.")
        if move.kind == "undo" and not self._undo:
            return Problem("There is nothing to undo.")
        if move.kind == "undo" and move.place != self._undo:
            return OutOfDate("Undo goes back to another place now: {:.4f},\u00a0{:.4f}. Press it again to go there.".format(*self._undo))
        return None

    def _next(self):
        """Whose turn it is: the first in line that gives way to no later one. With the lock."""
        waiting = [move for move in self._asked if move.ready and self._is_for_this_phone(move)]
        able = [move for move in waiting if not self._refusal(move)]
        return next((move for n, move in enumerate(waiting)
                     if not any(later in able and move.gives_way_to(later) for later in waiting[n + 1:])), None)

    def _begin(self, move):
        """Take the turn if it has come. Only now all that was given before it is over. Gives back what never began,
        or None as long as another one goes first. With the lock."""
        with self._line:
            if move.stop.is_set():
                raise Superseded()          # whoever set it has told the person, or is what they asked for instead
            if move.kind == "reset" and not self._is_for_this_phone(move):
                self._reset_later(self._known[move.phone])
            self._check_phone(move.phone)   # again, because it may have been switched since
            if move.kind != "reset":
                self._check_connection(move.connection)
            if self._is_ending() or self._next() is not move:
                return None
            refusal = self._refusal(move)
            if refusal:
                raise refusal
            replaced = [other for other in self._asked[:self._asked.index(move)] if self._is_for_this_phone(other)]
            self._call_off(replaced)
            self._asked = [other for other in self._asked if not other.error]
            self._latest = move
            self._note_turn(move)
            return [other for other in replaced if not other.error]

    @contextmanager
    def _turn(self, move):
        """Wait for the turn, end whatever is moving the phone and say what that was, then act. If nothing new starts,
        the phone holds its place."""
        with self._lock:
            try:
                while (replaced := self._begin(move)) is None:
                    self._lock.wait()
            finally:
                with self._line:
                    self._asked = [other for other in self._asked if other is not move]
            moving = self._moving()
            ended = next((other.kind for other in (moving, *replaced) if other and other.kind not in BUTTONS), None)
            self._end()
            try:
                yield ended
            except PhoneError as e:
                move.error = str(e)
                if self._is_silent(moving) or not self._can_hold():     # otherwise holding it shows whether it answers
                    self.link.stopped_answering()
                if ended:
                    raise PhoneError(f"{e} The {ended} has stopped.") from e
                raise
            finally:
                if self._move is None and self.link.now.stage == "connected":   # a silent one would only take its time again
                    self._hold()

    def _moving(self):
        """What is moving the phone, if anything. One that was stopped is over, also while its last step is on the way."""
        move = self._move
        return move if move and move.kind != "hold" and not move.stop.is_set() else None

    def _end(self):
        if self._move:
            self._move.stop.set()
            self._move = None

    def _start(self, move, steps, pause=0):
        self._move = move
        threading.Thread(target=self._run, args=(move, steps, pause), daemon=True).start()

    def _run(self, move, steps, pause):
        """Send one place after another until the steps run out or something ends this movement. A Stop only says so and waits
        for nothing, so it is this that ends then.

        Commands go before the next step. A lock is not fair, so a slow phone could keep them out for a long time.
        A place the phone did not take is sent again, so nothing is skipped and the last one counts too.
        Steering looks before each of them, also one that is sent again, whether the key is still held.
        While it is paused the phone is held where it is, so its answers go on showing that it is there.
        """
        due = self._clock.now()
        for place, next_pause in steps:
            taken = False
            while not taken:
                now = self._clock.now()
                due = max(due + pause, now)
                self._clock.wait(move.stop, due - now)
                with self._lock:
                    while self._move is move and (self._is_ending() or self._next()):
                        self._lock.wait()
                    if self._move is not move:
                        return
                    if move.kind == "joystick" and self._clock.now() - move.seen > HELD_FOR:
                        move.went_quiet = True
                    if move.went_quiet or move.stop.is_set():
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
                    except PhoneError:
                        if self._is_silent(move):
                            self._end()
                            if move.kind != "hold":
                                self.report(f"The iPhone stopped answering, so the {move.kind} stopped.")
                            return self.link.stopped_answering()
            pause = next_pause
        with self._lock:
            if self._move is move:
                self._route.completed = not move.stop.is_set()  # only a route has a last step
                self._end()
                self._hold()

    def stop(self, kind, press=None, phone=None, order=None):
        """Stop every older route, wander or steering, whether it moves, waits or looks up its roads. Whatever was given
        after this goes on, and so does everything of another kind. With a press named it ends only that one.
        This only says so, and never waits for the phone. What was moving it sends no further place and holds it."""
        order = order or Order()
        with self._line:
            self._check_phone(phone)
            self._note(order, (kind, press))
            same = [move for move in (*self._asked, self._latest) if move and move.kind == kind and not move.stop.is_set()]
            older = [move for move in same if press in (None, move.press) and order.is_after(move.order)]
            self._call_off(older)
            goes_on = all(move.error for move in older) and any(move.order.is_after(order) and not move.error for move in same)
        if goes_on:
            raise Superseded()      # it ended nothing and there is a newer one, so nobody may say that it stopped

    # ── Setting a place ────────────────────────────────────

    def set_location(self, lat, lon, phone=None, connection=None, order=None):
        """Go there. Gives back what kind of movement that ended, if any."""
        place = geo.check_place(lat, lon)
        with self._turn(self._arrive("place", phone, connection, order)) as ended:
            self._jump(place)
        return ended

    def undo(self, lat, lon, phone=None, connection=None, order=None):
        """Go back to this place, if that is still where the last jump came from."""
        with self._turn(self._arrive("undo", phone, connection, order, place=geo.check_place(lat, lon))):
            self._jump(self._undo)
            self._undo = None

    def clear_location(self, phone=None, order=None):
        """Back to real GPS. A phone that is away gets there as soon as it returns, so this belongs to no connection."""
        with self._turn(self._arrive("reset", phone, order=order)):
            if self._simulator is None:
                self._undo = None
                self._reset_later(self._phone)
            self._reset()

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

    def start_joystick(self, direction, speed_kmh, press=None, phone=None, connection=None, order=None):
        """Go this way for as long as the page goes on saying that this press is held."""
        if direction not in DIRECTIONS:
            raise Problem("Pick a direction.")
        speed = geo.check_above_zero(speed_kmh, "speed")
        move = self._arrive("joystick", phone, connection, order, press=press, speed=speed)
        with self._turn(move):
            self._start(move, self._joystick_steps(self._place, DIRECTIONS[direction], speed / 3.6))

    def _joystick_steps(self, here, direction, speed):
        north, east = direction
        metres = speed * JOYSTICK_STEP / math.hypot(north, east)
        while True:
            here = geo.offset(here, north * metres, east * metres)
            yield here, JOYSTICK_STEP

    def keep_steering(self, press):
        """The page says this press is still held. Starts nothing, and never waits for the lock: the phone can be slow.
        It counts from the moment it was pressed, so one that still waits for its turn is heard too."""
        with self._line:
            mine = [move for move in (*self._asked, self._latest) if move and move.kind == "joystick" and move.press == press]
        for move in mine:
            move.seen = self._clock.now()
        if any(not move.stop.is_set() for move in mine):
            return
        if any(move.went_quiet for move in mine):
            raise Problem("Steering stopped, because this window was busy. Press again to go on.")
        raise Superseded()

    # ── Routes ─────────────────────────────────────────────

    def start_route(self, points, speed_kmh, mode="once", vary_speed=False, track=False, phone=None, connection=None, order=None):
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
        move = self._arrive("route", phone, connection, order, speed=speed, route=route)
        try:
            route.follow(stops if track else find_roads(stops, move.stop))
            if not route.length:
                raise Problem("Those points are all in the same place.")
        except Problem as e:
            with self._line:
                if move.stop.is_set():
                    raise Superseded() from None    # whatever went wrong, nobody is waiting for it any more
                move.error = str(e)
            raise
        move.ready = True
        with self._turn(move):
            steps = route.steps()
            first, pause = next(steps)
            self._jump(first)
            self._route = route
            self._start(move, steps, pause)
        return route.describe()

    def _lookup(self):
        """The newest route that was asked for and does not move the phone yet. When there is none, the newest that failed."""
        routes = [move for move in (*reversed(self._asked), self._latest) if move and move.kind == "route"
                  and move is not self._move and not move.stop.is_set()]
        return max(routes, key=lambda move: not move.error, default=None)

    def running_route(self):
        """The one that is being looked up, or else the one the phone is following."""
        asked, move = self._lookup(), self._moving()
        if asked and not asked.error:
            return asked.route.describe()
        if not move or move.kind != "route":
            raise Problem("No route is running.")
        return move.route.describe()

    def pause_route(self, paused, phone=None, connection=None, order=None):
        """Like a Stop this only says so. It also counts for a route whose first place is still on its way to the phone."""
        order = order or Order()
        with self._line:
            self._check_phone(phone)
            if self._is_late(order, "turn", "pause", ("route", None)):
                raise Superseded()
            self._check_connection(connection)
            self._note(order, "pause")
            move = self._latest
            if not move or move.kind != "route" or move.error or move.stop.is_set():
                raise Problem("No route is running.")
            move.paused = paused

    # ── Wander ─────────────────────────────────────────────

    def start_wander(self, lat, lon, radius_m, speed_kmh, phone=None, connection=None, order=None):
        """Walk about inside a circle. From outside it, go to the middle first."""
        center = geo.check_place(lat, lon)
        radius = geo.check_above_zero(radius_m, "radius")
        speed = geo.check_above_zero(speed_kmh, "speed")
        move = self._arrive("wander", phone, connection, order, speed=speed)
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

    def report(self, text, type="error"):
        """Tell the person about something that happened while they were not pressing anything. It stays until they close it.
        What the state of the connection says is no part of this, because that goes when the state does."""
        with self._notice_lock:
            if text not in [n["text"] for n in self._notices]:
                self._notices = (*self._notices, {"id": next(self._ids), "text": text, "type": type})

    def close_notice(self, notice_id):
        with self._notice_lock:
            self._notices = tuple(n for n in self._notices if n["id"] != notice_id)
        self.link.close_message(notice_id)

    def status(self, link=None):
        """Never waits for the lock, so the page keeps answering while the phone is slow. Whoever shows more of the
        connection gives its state along, so both are from the same moment."""
        link, asked = link or self.link.now, self._lookup()
        move, route, phone, now = self._moving(), self._route, self._phone, self._clock.now()
        began, ends = phone.cooldown if phone else (0, 0)
        return {
            "target": phone.udid if phone else None,  # the phone all this is about, also while it is away
            "connection": link.phone["connection"] if link.phone else None,    # a command says both, as they were when it was given
            "moving": move.kind if move else None,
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
            "notices": [*self._notices, *link.notices],
        }
