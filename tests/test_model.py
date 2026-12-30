"""The rule for the order of commands, as a small model, and random runs that compare the app with it.

The phone ends up as if the commands that began had been obeyed one by one, in the order the person gave them.
One that was replaced before it began counts as never given.

The model says beforehand how each command is answered, what the phone gets and what is moving in the end. The app
then plays the same script with real threads. Nothing is left to timing: the phone and the road service answer when
the script says so, and time stands still, so places do not drift and routes do not walk on.

With two windows a late message can make their order go round in a circle. Then its place in line decides: it goes
right before the first one there that was given after it.

A command belongs to the connection that its window showed when it was pressed, however long its message takes. What has
not begun when that one ends, ends with it, whichever iPhone comes next. When the window showed none it is for none, and an
iPhone is only there once it has its place back. Only a Reset waits for its iPhone. Whoever ends the connection names the
starts it called off, so those stay silent, and every other command says so itself.
"""

import random
import threading

import pytest

import geo
import location_service
from errors import ConnectionEnded, LookupFailed, PhoneError, Problem

PLACES = [(40.0, -74.0), (48.8584, 2.2945), (41.8902, 12.4922), (-33.8568, 151.2153)]
MOVERS = ("place", "reset", "undo", "wander", "joystick", "route")
# What has not begun yet, and what may replace it. Its own Stop always may, and so may letting go of the key.
REPLACED_BY = {"route": MOVERS, **dict.fromkeys(("place", "reset", "undo", "wander", "joystick"), ("place", "reset"))}
DONE, NOT_NOW, SKIPPED, SKIPPED_AND_TOLD, OTHER_PHONE, FAILED, NO_PHONE = 200, 400, 409, 410, 412, 502, 503
CHANGED = SKIPPED_AND_TOLD      # Undo would go somewhere else than it said
ENDED = "ended with its connection"
NONE_SHOWN = 0      # what the app makes of a command from a window that showed no connection
PHONES = ("mine", "yours")


class Command:
    """What a person did in one window. The window numbers it at once, and its message can arrive much later."""

    def __init__(self, page, turn, kind, where=None, press=None, stops=None, roads=False):
        self.page, self.turn, self.kind = page, turn, kind
        self.phone = "mine"     # the one the window showed when it was pressed
        self.connection = None  # and over which connection, if there was one
        self.where = where      # a place, the middle of a circle, the start of a route, or what the label of Undo said
        self.press = press      # which press of a key this is, or lets go of
        self.stops = stops      # for a Stop: what kind
        self.roads = roads      # a route whose roads are looked up first
        self.arrived = None
        self.answer = None

    def is_after(self, other):
        return self.turn > other.turn if self.page == other.page else self.arrived > other.arrived

    def is_stop_of(self, other):
        return self.stops == other.kind and self.press in (None, other.press) and self.is_after(other)

    @property
    def speed(self):
        """Another one for each command, so the status shows whose movement it is."""
        return self.page * 1000 + self.turn

    def __repr__(self):
        about = [self.where and PLACES.index(self.where), self.press, self.roads and "roads", self.phone != "mine" and self.phone]
        return f"{'AB'[self.page - 1]}{self.turn} {'stop ' + self.stops if self.stops else self.kind}" + "".join(f" {a}" for a in about if a or a == 0)


RESTORING = Command(0, 0, "restoring")      # what the phone is asked first over a new connection, if it had a place


class Model:
    def __init__(self):
        self.place = self.undo = self.moving = None
        self.real = self.wants_reset = False
        self.target, self.known = "mine", {}    # the phone in use, and what the app knows about the other one
        self.connections = 1
        self.connected = True
        self.there = 1          # the connection that takes commands, if any. None as soon as it begins to end
        self.shows = dict.fromkeys((1, 2), ("mine", 1))     # what each window was told last
        self.leaving = None     # what the end of this one called off, while the phone still answers the last command
        self.told = []          # what the end of each one named
        self.notices = set()    # and what the person was told about it, when nobody had asked for that
        self.log = []           # what began and what happened to the connection, for the check of the model itself
        self.line = []          # what waits, has its roads looked up or found none, in the order it was given
        self.no_road = []       # those last ones. The page shows them until something newer begins
        self.refused = None     # a start the phone did not answer, which is shown as long
        self.looking = []       # the starts the road service has not answered yet, also when nobody wants them any more
        self.at_phone = None    # the command the phone has not answered yet
        self.stopped = False    # and whether what it starts was stopped meanwhile
        self.had_turn = []      # what began, and what was refused because it came too late
        self.stops = []         # those that nothing from the same window has followed yet
        self.stopped_ones = []  # for the check of the model itself
        self.sent = []          # what the phone took
        self.arrivals = 0

    # ── What can happen ────────────────────────────────────

    def look(self, page):
        """This window asks for the status. Until the next time it goes on showing that, whatever happens."""
        self.shows[page] = self.target, self.there

    def press(self, command):
        command.phone, command.connection = self.shows[command.page]

    def arrive(self, command):
        self.arrivals += 1
        command.arrived = self.arrivals

    def read(self, command):
        if command.stops:
            return self._stop(command)
        command.answer = self._too_late(command)
        if command.answer:
            return
        at = next((n for n, c in enumerate(self.line) if c.is_after(command)), len(self.line))
        self.line.insert(at, command)
        if command.roads:
            self.looking.append(command)
        self._go_on()

    def roads(self, command, found):
        self.looking.remove(command)
        if command not in self.line:
            command.answer = SKIPPED
        elif found:
            self._go_on()
        else:
            self.no_road.append(command)
            command.answer = FAILED

    def phone_answers(self, well):
        command, self.at_phone = self.at_phone, None
        if command is RESTORING:
            return self._restored(well)
        if command.kind == "reset":
            self.wants_reset = not well
        if well:
            self._act(command)
        elif command.kind == "route" and not self.stopped:
            self.refused = command
        command.answer = DONE if well else FAILED
        self.stopped = False
        if self.leaving is not None:
            self.told.append(self._is_gone())
        self._go_on()

    def lose(self, on_purpose):
        """The cable is pulled, or someone picks an iPhone, also the same one. Nothing begins any more. The phone still
        gets to answer the last command, and until then a key can be let go."""
        self.there = None
        self.leaving, self.on_purpose = [c for c in self._pending() if c.kind == "route"], on_purpose
        for c in self.leaving:
            self._skip(c)
        if not self.at_phone:
            self.told.append(self._is_gone())
            self._go_on()

    def connect(self, phone):
        if phone != self.target:
            self.known[self.target] = self.place, self.real, self.wants_reset
            self.place, self.real, self.wants_reset = self.known.get(phone, (None, False, False))
            self.target, self.undo, self.refused, self.line, self.no_road = phone, None, None, [], []
        self.connections += 1
        self.log.append(("connect", phone))
        if self.place or self.wants_reset:
            self.at_phone = RESTORING
        else:
            self._is_there()

    def _restored(self, well):
        """When the phone did not answer it never was connected, so there is nothing to end and nothing to tell."""
        self.log.append(("restored", well))
        if well:
            if self.wants_reset:
                self._act(Command(0, 0, "reset"))
            else:
                self._send(self.place)
            self._is_there()
        self._go_on()

    def _is_there(self):
        self.connected = True
        self.there = self.connections

    def _is_gone(self):
        """Over at last. Gives back what that ended."""
        for c in self._pending():
            if c.kind != "reset":
                self.line.remove(c)
                c.answer = ENDED
        ended = " and the ".join(dict.fromkeys(c.kind for c in (self.moving, *self.leaving) if c)) or None
        if ended and not self.on_purpose:
            self.notices.add(f"The connection to the iPhone was interrupted, so the {ended} stopped.")
        self.moving, self.leaving, self.connected = None, None, False
        self.log.append(("gone",))
        return ended

    # ── The rule ───────────────────────────────────────────

    @staticmethod
    def _last_word_is_after(command, others):
        """Whether one of them was given after it. Of each window only the last one counts. What that window gave before
        was there before it, for the other window too, however late it arrives."""
        last = {c.page: c for c in sorted(others, key=lambda c: c.turn)}
        return any(c.is_after(command) for c in last.values())

    def _too_late(self, command):
        """Why it does not even get in line."""
        is_late = self._last_word_is_after(command, self.had_turn) or self._last_word_is_after(
            command, [stop for stop in self.stops if stop.stops == command.kind and stop.press in (None, command.press)])
        replaced = self._last_word_is_after(command, [c for c in self.had_turn if c.kind in ("place", "reset")])
        is_told = command.kind in ("place", "reset", "undo") and not replaced
        if is_late and not is_told:     # whatever happened since, nobody is waiting for it
            self._has_turn(command)
            return SKIPPED
        if command.phone != self.target:
            return OTHER_PHONE
        if command.kind != "reset" and command.connection != self.there:
            return ENDED
        if is_late:
            self._has_turn(command)
            return SKIPPED_AND_TOLD
        return NO_PHONE if self.there is None and command.kind != "reset" else None

    def _has_turn(self, command):
        self.had_turn.append(command)
        self.stops = [stop for stop in self.stops if stop.page != command.page or stop.is_after(command)]

    def _stop(self, stop):
        """It ends every older one of its kind, and never a newer one."""
        if stop.phone != self.target:
            stop.answer = OTHER_PHONE
            return
        self.stops.append(stop)
        self.line = [c for c in self.line if not (c in self.no_road and stop.is_stop_of(c))]
        if self.refused and stop.is_stop_of(self.refused):
            self.refused = None
        here = [c for c in (*self._pending(), self.moving, self.at_phone if not self.stopped else None) if c and c.kind == stop.stops]
        ended = [c for c in here if stop.is_stop_of(c)]
        self.stopped_ones += ended
        for c in ended:
            if c in self.line:
                self._skip(c)
            elif c is self.moving:
                self.moving = None
            else:
                self.stopped = True
        # A Stop always does its work. Only when there was none and a newer one goes on, nobody may say that it stopped.
        stop.answer = SKIPPED if not ended and any(c.is_after(stop) for c in here) else DONE

    def _pending(self):
        return [c for c in self.line if c not in self.no_road]

    def _skip(self, command):
        self.line.remove(command)
        if command not in self.looking:
            command.answer = SKIPPED

    def _cannot(self, command):
        if command.kind == "undo" and self.undo and self.undo != command.where:
            return CHANGED
        nothing_there = command.kind == "joystick" and not self.place or command.kind == "undo" and not self.undo
        return NOT_NOW if nothing_there else None

    def _go_on(self):
        while not self.at_phone:
            ready = [c for c in self._pending() if c not in self.looking]
            if not ready:
                return
            able = [c for c in ready if not self._cannot(c)]
            command = next(c for n, c in enumerate(ready)
                           if not any(later in able and later.kind in REPLACED_BY[c.kind] for later in ready[n + 1:]))
            if command not in able:
                self.line.remove(command)
                command.answer = self._cannot(command)
                continue
            self.line = self._pending()
            for older in self.line[:self.line.index(command)]:
                self._skip(older)
            self.line.remove(command)
            self._has_turn(command)
            self.log.append(("turn", command))
            self.moving = self.refused = None
            if not self.connected:      # only a Reset is still there. It is done as soon as the phone is back
                self.place = self.undo = None
                self.wants_reset = True
                command.answer = NO_PHONE
            elif self._asks_the_phone(command):
                self.at_phone = command
                if command.kind != "reset":
                    self.real = False
            else:
                self._act(command)
                command.answer = DONE

    def _asks_the_phone(self, command):
        return command.kind != "joystick" and (command.kind != "wander" or self._is_outside(command))

    def _is_outside(self, wander):
        return not self.place or geo.distance(wander.where, self.place) > 100

    def _act(self, command):
        if command.kind == "reset":
            self._send("clear")
            self.place, self.undo, self.real, self.wants_reset = None, None, True, False
        elif command.kind == "undo":
            self._go(self.undo)
            self.undo = None
        elif command.kind in ("place", "route") or command.kind == "wander" and self._is_outside(command):
            self._go(command.where)
        if command.kind in ("wander", "joystick", "route") and not self.stopped:
            self.moving = command

    def _go(self, place):
        self._send(place)
        if self.place and self.place != place:
            self.undo = self.place
        self.place, self.real, self.wants_reset = place, False, False

    def _send(self, what):
        self.sent.append((self.target, self.connections, what))

    def state(self):
        """What the page would show."""
        return {
            "location": location_service.as_dict(self.place), "undo": location_service.as_dict(self.undo), "real": self.real,
            "moving": self.moving and self.moving.kind, "whose": self.moving and self.moving.speed,
            "lookup": "going on" if any(c.kind == "route" for c in self._pending()) else "failed" if self.line or self.refused else None,
            "sent": self.sent[:], "target": self.target, "notices": sorted(self.notices), "told": self.told[:],
        }


# ── The app, playing the same script ───────────────────────────

class StillClock:
    """No time passes. What is moving waits for its next step until something ends it."""

    now = staticmethod(lambda: 1000.0)
    wait = staticmethod(lambda event, seconds: event.wait())


class Phone:
    """One connection to a phone. What it is sent says which."""

    def __init__(self, udid, connection):
        self.set = lambda lat, lon: (udid, connection, (lat, lon))
        self.clear = lambda: (udid, connection, "clear")


class Stage:
    """Runs each command in its own thread, and knows where every one of them is."""

    PATIENCE = 10   # seconds, only ever used up when something is stuck

    def __init__(self, monkeypatch):
        self._changed = threading.Condition()
        self._where = {}        # thread -> where it is
        self._replies = {}      # thread -> what the phone or the road service says to it
        self._threads = {}
        self.answers = {}
        self.sent, self.told = [], []
        self.connections = 1
        self.service = location_service.LocationService(StillClock)
        self.service.attach(Phone("mine", 1), self, "mine")
        self.shows, self.given_for = {}, {}
        for page in (1, 2):
            self.look(page)
        self.service._lock = Watched(self.service._lock, self)
        monkeypatch.setattr(location_service, "find_roads", lambda points, called_off: self._wait_for("roads", points))

    def run(self, what, timeout):
        """The way to the phone."""
        if threading.current_thread() in self._where:   # holding still after a movement is not part of the script
            self._wait_for("phone", what)
            self.sent.append(what)

    def says(self, where):
        me = threading.current_thread()
        with self._changed:
            if me in self._where:
                self._where[me] = where
                self._changed.notify_all()

    def _wait_for(self, whom, result):
        me = threading.current_thread()
        with self._changed:
            self._where[me] = whom
            self._changed.notify_all()
            assert self._changed.wait_for(lambda: me in self._replies, self.PATIENCE)
            if not self._replies.pop(me):
                raise LookupFailed("no road") if whom == "roads" else OSError("no answer")
        return result

    def _reply(self, thread, well):
        with self._changed:
            self._where[thread] = "busy"    # said here, so nobody takes it for settled before it woke up
            self._replies[thread] = well
            self._changed.notify_all()
        self._settle()

    def _settle(self):
        """Until each of them has an answer, or can only go on when the script says so."""
        def is_settled():
            places = list(self._where.values())
            return "busy" not in places and ("phone" in places or "line" not in places)

        with self._changed:
            assert self._changed.wait_for(is_settled, self.PATIENCE), f"stuck: {sorted(self._where.values())}"

    # What can happen
    def look(self, page):
        status = self.service.status()
        self.shows[page] = {"phone": status["target"], "connection": status["connection"] or NONE_SHOWN}

    def press(self, command):
        self.given_for[command] = self.shows[command.page]

    def arrive(self, command):
        command.order = location_service.Order()
        command.order.page, command.order.turn = command.page, command.turn

    def read(self, command):
        self._begin(command, lambda: self._obey(command))

    def lose(self, on_purpose):
        def let_go():
            self.service.link.drop() if on_purpose else self.service.link.looked(False, False)
            self.told.append(self.service.detach(on_purpose))

        self._begin(object(), let_go)

    def connect(self, phone):
        self.connections += 1
        connection = Phone(phone, self.connections)

        def attach():
            try:
                self.service.attach(connection, self, phone)
            except PhoneError:
                self.service.detach()

        self._begin(object(), attach)

    def _begin(self, name, act):
        def run():
            act()
            with self._changed:
                self._where.pop(threading.current_thread(), None)
                self._changed.notify_all()

        self._threads[name] = thread = threading.Thread(target=run, daemon=True)
        self._where[thread] = "busy"
        thread.start()
        self._settle()

    def roads(self, command, found):
        self._reply(self._threads[command], found)

    def phone_answers(self, well):
        asked = [thread for thread, where in self._where.items() if where == "phone"]
        assert asked, "the phone was asked for nothing"
        self._reply(asked[0], well)

    def _obey(self, command):
        s, given = self.service, {**self.given_for[command], "order": command.order}
        if command.stops or command.kind == "reset":    # these go by the iPhone alone
            del given["connection"]
        try:
            if command.stops:
                s.stop(command.stops, press=command.press, **given)
            elif command.kind == "place":
                s.set_location(*command.where, **given)
            elif command.kind == "reset":
                s.clear_location(**given)
            elif command.kind == "undo":
                s.undo(*command.where, **given)
            elif command.kind == "wander":
                s.start_wander(*command.where, 100, command.speed, **given)
            elif command.kind == "joystick":
                s.start_joystick("n", command.speed, press=command.press, **given)
            else:
                lat, lon = command.where
                s.start_route([{"lat": lat, "lng": lon}, {"lat": lat + 0.01, "lng": lon}], command.speed, track=not command.roads, **given)
            answer = DONE
        except ConnectionEnded:
            answer = ENDED
        except Problem as e:
            answer = e.status
        except Exception as e:
            answer = repr(e)
        self.answers[command] = answer

    def state(self):
        """Without what the state of the connection says. That depends on whether the phone answers and not on the order,
        and tests/test_silence.py holds the app to it."""
        s, about_the_connection = self.service.status(), self.service.link.now.notices
        return {**{key: s[key] for key in ("location", "undo", "real", "moving")}, "whose": s["speed_kmh"],
                "lookup": s["lookup"] and ("failed" if s["lookup"]["error"] else "going on"), "sent": self.sent[:],
                "target": s["target"], "notices": sorted(n["text"] for n in s["notices"] if n not in about_the_connection), "told": self.told[:]}


class Watched:
    """The lock of the service. Tells the stage who is waiting for it."""

    def __init__(self, lock, stage):
        self._lock, self._stage = lock, stage

    def __enter__(self):
        self._stage.says("line")
        self._lock.__enter__()
        self._stage.says("busy")

    def __exit__(self, *about):
        return self._lock.__exit__(*about)

    def wait(self, *about):
        self._stage.says("line")
        try:
            return self._lock.wait(*about)
        finally:
            self._stage.says("busy")

    def __getattr__(self, name):
        return getattr(self._lock, name)


def play(script, monkeypatch):
    """Everything in which the app differs from the model."""
    model, wrong = Model(), []
    stage = Stage(monkeypatch)
    commands = [event[1] for event in script if event[0] == "read"]
    for command in commands:
        command.answer = None
    try:
        for n, (what, *about) in enumerate(script):
            for side in (model, stage):
                getattr(side, what)(*about)
            if not model.at_phone and "phone" not in stage._where.values():
                wrong += [f"after {n + 1}, {key}: {got}, not {model.state()[key]}"
                          for key, got in stage.state().items() if got != model.state()[key]]
        wrong += [f"{command}: {stage.answers.get(command)}, not {command.answer}" for command in commands
                  if stage.answers.get(command) != command.answer]
    except AssertionError as e:     # it is somewhere else than the model, so the script ends here
        wrong.append(f"at {n + 1}, {what}: {e}")
    finally:
        stage.service._lock = stage.service._lock._lock
        with stage._changed:        # let go of whatever still waits
            stage._where.clear()
            stage._replies = Always()
            stage._changed.notify_all()
        for thread in stage._threads.values():
            thread.join(stage.PATIENCE)
        stage.service.detach()
    return wrong


class Always(dict):
    """An answer for everybody."""

    def __contains__(self, thread):
        return True

    def pop(self, thread):
        return True


def pressed(command):
    """In a window that shows what is true at that moment."""
    return [("look", command.page), ("press", command)]


def sent(*commands):
    return [event for command in commands for event in (*pressed(command), ("arrive", command), ("read", command))]


def ending(model):
    """Whatever still waits for the phone or for roads gets its answer."""
    while model.at_phone or model.looking:
        event = ("phone_answers", True) if model.at_phone else ("roads", model.looking[0], True)
        getattr(model, event[0])(*event[1:])
        yield event


def told(script):
    """The script with its ending. The model fills in the answers once more when it is played."""
    model = Model()
    for what, *about in script:
        getattr(model, what)(*about)
    return [*script, *ending(model)]


def random_script(seed):
    """Two windows. Most messages arrive at once, some late, and some are read long after they arrived. In every second
    script the connection ends now and then, and the same iPhone or the other one comes next. A window can still show the
    connection from before."""
    dice, model, script = random.Random(seed), Model(), []
    turns, presses, held = {1: 0, 2: 0}, {1: 0, 2: 0}, {1: None, 2: None}
    on_its_way, being_read = [], []

    def happens(what, *about):
        script.append((what, *about))
        getattr(model, what)(*about)

    def give():
        page = dice.choice((1, 1, 1, 2))
        turns[page] += 1
        if dice.random() < 0.9:
            happens("look", page)
        kind = dice.choice(["place", "place", "reset", "reset", "wander", "joystick", "joystick", "joystick", "route", "route", "route", "stop", "stop"]
                           + ["undo"] * (4 if model.undo else 1))
        about = {}
        if kind == "joystick":      # press a key, change the direction, or let go
            if held[page] and dice.random() < 0.6:
                kind, about = "stop", {"stops": "joystick", "press": held[page]}
                held[page] = None
            else:
                if not held[page]:
                    presses[page] += 1
                    held[page] = f"{'AB'[page - 1]}-key{presses[page]}"
                about = {"press": held[page]}
        elif kind == "stop":
            about = {"stops": dice.choice(("route", "route", "wander", "joystick"))}
        elif kind == "undo":        # mostly what the page shows now, and sometimes what it showed long ago
            about = {"where": model.undo if model.undo and dice.random() < 0.8 else dice.choice(PLACES)}
        elif kind in ("place", "wander", "route"):
            about = {"where": dice.choice(PLACES), "roads": kind == "route" and dice.random() < 0.7}
        happens("press", command := Command(page, turns[page], kind, **about))
        return command

    happens("press", first := Command(1, 0, "place", PLACES[0]))
    happens("arrive", first)
    happens("read", first)
    if dice.random() < 0.7:
        happens("phone_answers", True)
    for _ in range(dice.randint(4, 14)):
        can = ["give"] * 6 + ["late"] * bool(on_its_way) + ["read"] * bool(being_read)
        can += ["roads"] * 2 * bool(model.looking) + ["phone"] * 2 * bool(model.at_phone)
        if seed % 2 and model.leaving is None and model.at_phone is not RESTORING:
            can += ["lose"] * 3 if model.connected else ["connect"] * 5 if not model.at_phone else []
        what = dice.choice(can)
        if what == "give":
            command, luck = give(), dice.random()
            if luck < 0.25:
                on_its_way.append(command)
            else:
                happens("arrive", command)
                being_read.append(command) if luck < 0.4 else happens("read", command)
        elif what == "late":
            command = on_its_way.pop(dice.randrange(len(on_its_way)))
            happens("arrive", command)
            happens("read", command)
        elif what == "read":
            happens("read", being_read.pop(dice.randrange(len(being_read))))
        elif what == "roads":
            happens("roads", dice.choice(model.looking), dice.random() < 0.7)
        elif what == "lose":
            happens("lose", dice.random() < 0.6)
        elif what == "connect":
            happens("connect", model.target if dice.random() < 0.5 else next(p for p in PHONES if p != model.target))
        else:
            happens("phone_answers", dice.random() < 0.9)
    for command in being_read:
        happens("read", command)
    for command in on_its_way:
        happens("arrive", command)
        happens("read", command)
    script.extend(ending(model))
    return script


# ── What is compared ───────────────────────────────────────────

A, B, C, D = PLACES


def c(turn, kind, where=None, page=1, **about):
    return Command(page, turn, kind, where, **about)


def named():
    """The faults that were found, and what is easily lost. Each begins at the second place, so there is something to undo."""
    def after(*commands):
        return [*sent(c(0, "place", D)), ("phone_answers", True), *sent(c(1, "place", A)), ("phone_answers", True), *sent(*commands)]

    key = {"press": "key"}
    lost = c(4, "route", C, roads=True)
    stopped, stop_wander = c(3, "wander", A), c(4, "stop", stops="wander")
    looked_up = c(5, "route", C, roads=True)
    wander, start = c(3, "wander", C), c(4, "route", D, roads=True)

    def around(command, *between, where):
        """The connection ends while the phone answers a Warp and this waits, while this is still being read, or before its
        message has even left the browser."""
        busy, back = [*sent(c(2, "place", B)), *pressed(command)], ("phone_answers", True)
        if where == "waits":
            return [*after()[:-1], *busy, ("arrive", command), ("read", command), ("lose", between[0]), back, *between[1:]]
        if where == "is being read":
            return [*after(), *busy, ("arrive", command), back, ("lose", between[0]), *between[1:], ("read", command)]
        return [*after(), *busy, back, ("lose", between[0]), *between[1:], ("arrive", command), ("read", command)]

    again, other, back = ("connect", "mine"), ("connect", "yours"), ("phone_answers", True)
    lost_ones = {
        f"{kind} {where}, {how}": around(c(3, kind, place, **about), *between, where=where)
        for kind, place, about in (("place", C, {}), ("reset", None, {}), ("undo", D, {}), ("wander", C, {}), ("joystick", None, key), ("route", C, {}))
        for where in ("waits", "is being read", "is on its way")
        for how, between in (("the cable is pulled", (False, again, back)), ("another iPhone is picked", (True, other)),
                             ("the same one is picked again", (True, again, back)), ("no iPhone comes back", (False,)))
    }
    roads, stop = c(3, "route", C, roads=True), c(4, "stop", stops="route")
    return {
        **lost_ones,
        "roads come back after a switch": [*after(c(2, "place", B)), back, *sent(roads), ("lose", True), other, ("roads", roads, True)],
        "roads come back after a Stop and a switch": [
            *after(c(2, "place", B)), back, *sent(roads, stop), ("lose", True), other, ("roads", roads, True)],
        "roads fail after the same iPhone is back": [*after(c(2, "place", B)), back, *sent(roads), ("lose", False), again, back, ("roads", roads, False)],
        "a Start is given without an iPhone, and read once it is back": [
            *after(c(2, "place", B)), back, ("lose", False), *pressed(late := c(3, "route", C)), ("arrive", late), again, back, ("read", late), *sent(c(4, "place", C))],
        "a Warp is given and read without an iPhone": [*after(c(2, "place", B)), back, ("lose", False), *sent(c(3, "place", C)), again, back],
        "a Warp while the same iPhone is connecting, and one after it": [
            *after(c(2, "place", B)), back, ("lose", False), again, *sent(c(3, "place", C)), back, *sent(c(4, "place", D))],
        "a Warp is given while the iPhone is connecting, and read once it is there": [
            *after(c(2, "place", B)), back, ("lose", False), again, *pressed(early := c(3, "place", C)), ("arrive", early), back, ("read", early)],
        "a Start is given while the iPhone does not take its place back": [
            *after(c(2, "place", B)), back, ("lose", False), again, *sent(c(3, "route", C, roads=True), c(4, "route", D)), ("phone_answers", False)],
        "a Reset while the same iPhone is connecting": [*after(c(2, "place", B)), back, ("lose", False), again, *sent(c(3, "reset")), back],
        "a Warp is given while the iPhone does not take its place back": [
            *after(c(2, "place", B)), back, ("lose", False), again, *sent(c(3, "place", C), c(4, "reset")), ("phone_answers", False), again, back],
        "a Warp in a window that still shows the connection from before": [
            *after(c(2, "place", B)), back, ("look", 1), ("lose", False), again, back, ("press", old := c(3, "place", C)), ("arrive", old),
            ("read", old), *sent(c(4, "place", C))],
        "a Warp in a window that shows no iPhone yet": [
            *after(c(2, "place", B)), back, ("lose", False), ("look", 1), again, back, ("press", none := c(3, "place", C)), ("arrive", none),
            ("read", none), *sent(c(4, "place", C))],
        "a Reset waits for its own iPhone, not for the next": [
            *after()[:-1], *sent(c(2, "reset")), ("lose", True), back, other, ("lose", True), again, back],
        "a Start runs while a Warp waits, and both end": [
            *after(c(2, "route", B)), ("phone_answers", True), *sent(c(3, "place", C), c(4, "route", D), c(5, "wander", A)), ("lose", False), back],
        "Reset waits, then a key": after(c(2, "place", B), c(3, "reset"), c(4, "joystick", **key)),
        "Warp waits, then a key": after(c(2, "place", B), c(3, "place", C), c(4, "joystick", **key)),
        "Reset waits, then Undo": after(c(2, "place", B), c(3, "reset"), c(4, "undo", D)),
        "Reset waits, then a wander": after(c(2, "place", B), c(3, "reset"), c(4, "wander", C)),
        "Reset waits, then a Start without a road": [*after(c(2, "place", B), c(3, "reset"), lost), ("roads", lost, False)],
        "Reset waits, then a Warp": after(c(2, "place", B), c(3, "reset"), c(4, "place", C)),
        "Undo while Reset is at work": after(c(2, "reset"), c(3, "undo", D)),
        "Undo waits, then Reset and Undo": after(c(2, "place", B), c(3, "undo", D), c(4, "reset"), c(5, "undo", D)),
        "Warp waits, then Undo with the label from before": after(c(2, "place", B), c(3, "undo", D)),
        "Undo with a label that is out of date": [*after(c(2, "place", B)), ("phone_answers", True), *sent(c(3, "undo", D))],
        "a wander's Stop arrives after a Start": [
            *after(stopped, looked_up, stop_wander), *sent(c(6, "stop", stops="route")), ("roads", looked_up, True)],
        "Stop, Start and Wander arrive backwards": after(c(5, "stop", stops="route"), start, wander),
        "a key is let go before its turn, and the Start before it goes on": after(
            c(2, "place", B), c(3, "route", C), c(4, "joystick", **key), c(5, "stop", stops="joystick", **key)),
        "a Start waits, then Undo": after(c(2, "place", B), c(3, "route", C), c(4, "undo", A)),
        "a late Reset after a key": after(c(4, "joystick", **key), c(3, "reset")),
        "a late Reset after a Warp and a key": after(c(4, "place", B), c(5, "joystick", **key), c(3, "reset")),
        "letting go in one window leaves the other alone": after(
            c(2, "place", B), c(3, "joystick", **key), c(1, "stop", page=2, stops="joystick", press="other")),
    }


@pytest.mark.parametrize("name", named())
def test_the_app_does_what_the_rule_says(monkeypatch, name):
    assert play(told(named()[name]), monkeypatch) == []


RUNS, PARTS = 1600, 8


@pytest.mark.parametrize("part", range(PARTS))
def test_random_commands_end_as_the_rule_says(monkeypatch, part):
    for seed in range(part, RUNS, PARTS):
        script = random_script(seed)
        wrong = play(script, monkeypatch)
        assert wrong == [], f"seed {seed}: " + ", ".join(" ".join(map(str, event)) for event in script)


def test_the_model_keeps_its_own_rule():
    """Those that began, obeyed one by one in the order they were given, lead to the same end."""
    seen = {}
    for seed in range(RUNS):
        model, script = Model(), random_script(seed)
        for what, *about in script:
            getattr(model, what)(*about)
        given = [event[1] for event in script if event[0] == "arrive"]

        def when(command):      # what a window gave before something was there before it, however late it arrives
            return min(c.arrived for c in given if c.page == command.page and c.turn >= command.turn)

        def is_before(a, b):    # next to another window it is only sure when both ways of looking at it agree
            return a.turn < b.turn if a.page == b.page else a.arrived < b.arrived and when(a) < when(b)

        began = [event[1] for event in model.log if event[0] == "turn"]
        assert not any(is_before(later, earlier) for n, earlier in enumerate(began) for later in began[n + 1:]), seed
        simple = Model()
        for what, *about in model.log:
            simple.moving = None
            if what == "connect":
                simple.connect(*about)
            elif what == "restored" and about[0]:
                simple._act(Command(0, 0, "reset")) if simple.wants_reset else simple._send(simple.place)
            elif what == "turn" and about[0].answer == DONE:
                simple._act(*about)
            elif what == "turn" and about[0].kind != "reset":
                simple.real = False
            elif what == "turn":
                simple.wants_reset = True
                if about[0].answer == NO_PHONE:
                    simple.place = simple.undo = None
        if simple.moving in model.stopped_ones:
            simple.moving = None
        assert simple.state() == {**model.state(), "lookup": None, "notices": [], "told": []}, seed
        for command in model.had_turn:
            seen[command.kind, command.answer] = seen.get((command.kind, command.answer), 0) + 1
    assert all(seen.get((kind, DONE), 0) > 50 for kind in MOVERS) and all(
        seen.get((kind, SKIPPED_AND_TOLD), 0) > 5 for kind in ("place", "reset", "undo")), f"too little happens in them: {seen}"


def test_the_connection_ends_at_every_moment():
    """How it ends, against where a command is then. The random scripts have to go through all of them."""
    seen = {}
    for seed in range(RUNS):
        model, on_its_way, arrived, script = Model(), [], [], random_script(seed)
        for n, (what, *about) in enumerate(script):
            if what == "press" and not about[0].stops:
                on_its_way.append(about[0])
            elif what == "arrive" and about[0] in on_its_way:
                on_its_way.remove(about[0])
                arrived.append(about[0])
            elif what == "read" and about[0] in arrived:
                arrived.remove(about[0])
            elif what == "lose":
                after = next((event[1] for event in script[n:] if event[0] == "connect"), None)
                how = "nobody" if after is None else "pulled" if not about[0] else "the same" if after == model.target else "another"
                looked_up = [c for c in model.looking if c in model.line]
                for where, commands in (("on its way", on_its_way), ("being read", arrived), ("looked up", looked_up), ("at the iPhone", [model.at_phone] if model.at_phone else []),
                                        ("in line", [c for c in model._pending() if c not in looked_up])):
                    seen[how, where] = seen.get((how, where), 0) + len(commands)
            getattr(model, what)(*about)
    assert all(seen.get((how, where), 0) > 10 for how in ("pulled", "the same", "another")
               for where in ("on its way", "being read", "in line", "looked up", "at the iPhone")), f"too little happens in them: {seen}"
