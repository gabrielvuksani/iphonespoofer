"""What the page says about the connection, whatever the iPhone does.

Random runs over the real connection: an iPhone goes silent, answers again, is unplugged, refuses or is switched, the list
of iPhones cannot be read, and people go on giving commands. Four rules hold after every step. "The app is connecting to it
again" shows exactly while it is going to, or does. While anyone connects, a person or the app by itself, the badge says so,
and no message says to press Connect or why an older attempt failed. Otherwise the words of the last press that failed are
there, and nothing else about the connection, until one of these ends them. And trying again never makes it later than doing
nothing.

    What happens                                    Words about any iPhone      Words about the one that was picked
    an iPhone gets connected                        go                          go if it is that one
    the same, between the press and its failure     there are none, as long as that connection is there
    a person's next press fails, or the app's own   are replaced                are replaced
    the iPhone in use goes silent for good          are replaced                are replaced
    someone closes them                             go, and none older come     go, and none older come

Only what the page is told counts here. When the app has to try, and how that ends, is worked out from the script.
"""

import contextlib
import random
import threading

import pytest

import app
import device_manager
import location_service
import tunnel_service
from conftest import Clock
from connection import LOOK_EVERY, Connection
from errors import PhoneError, Problem, TunnelError

AGAIN = "The iPhone stopped answering. The app is connecting to it again."
GAVE_UP = "The iPhone stopped answering. Check the connection and press Connect."
NOT_FOUND = ("No iPhone found. Plug it in, unlock it, tap Trust, and check that Developer Mode is on in Settings > Privacy & "
             "Security.")
NOT_HERE = "The iPhone you were using is not here. To use another one, pick it from the menu at the top right."
REFUSED = "The iPhone was found but did not connect. Unlock it, check that Developer Mode is on, and connect again."
DEAF = "The iPhone did not answer. Unlock it, check the connection, and connect again."
NO_ADMIN = "The app needs admin rights to reach the iPhone. Connect again and accept the prompt."
WHY_A_PRESS_FAILED = (NOT_FOUND, NOT_HERE, REFUSED, DEAF, NO_ADMIN)
HOME, CLOSE_BY, PARIS = (40.0, -74.0), (40.0001, -74.0), (48.8584, 2.2945)
LINE = [{"lat": 40.0, "lng": -74.0}, {"lat": 41.0, "lng": -74.0}]


class Wire:
    """One connection to an iPhone. In trouble it fails at once, or answers nothing until the app has waited long enough."""

    def __init__(self, world, trouble):
        self.world, self.trouble = world, trouble
        self.missed = 0         # answers in a row
        self.allowed = location_service.HOLD_MISSES_ALLOWED     # and how many it may, until the next answer

    async def set(self, lat, lon):
        self._answer()

    async def clear(self):
        self._answer()

    def _answer(self):
        self.world.note()
        self.world.meanwhile()
        if self.trouble == "answers nothing":
            self.world.clock.time += location_service.ANSWER_TIME
            self.world.meanwhile()
        if self.trouble:
            self.missed += 1
            if self.world.location.status()["moving"]:
                self.allowed = location_service.MISSES_ALLOWED
            raise OSError(self.trouble)
        self.missed, self.allowed = 0, location_service.HOLD_MISSES_ALLOWED


class Press:
    """Someone pressed Connect or picked an iPhone, and the admin prompt waits for an answer."""

    def __init__(self, world, udid):
        self.udid, self.error, self._accepted = udid, None, False
        self.began = world.connections
        self._waits, self._answer = threading.Event(), threading.Event()
        self._thread = threading.Thread(target=self._run, args=(world,), daemon=True)
        self._thread.press = self
        self._thread.start()
        assert self._waits.wait(5)

    def _run(self, world):
        try:
            world.link.connect(udid=self.udid, retries=1)
        except Problem as e:
            self.error = e

    def prompt(self):
        self._waits.set()
        self._answer.wait(30)
        if not self._accepted:
            raise TunnelError(NO_ADMIN)

    def answer(self, accepted):
        """And until this press is over."""
        self._accepted = accepted
        self._answer.set()
        self._thread.join(5)
        assert not self._thread.is_alive()


class World:
    """The real app, with a stand-in for all it can reach. Beside it stands what the page has to say."""

    def __init__(self, monkeypatch, bridge):
        monkeypatch.setattr(device_manager, "AsyncBridge", lambda: bridge)
        monkeypatch.setattr(tunnel_service, "ensure_tunnel", self._ensure_tunnel)
        self.clock = Clock()
        self.link = Connection()
        self.location = self.link.location
        self.location._clock = self.clock
        monkeypatch.setattr(app, "connection", self.link)
        self.page = app.app.test_client()
        self.link.devices._list_tunnels = self._list
        self.link.devices._init_connection = self._connect
        real = self.link.devices.disconnect
        self.link.devices.disconnect = lambda: (self.note(), real())
        # The world
        self.listed = {"mine": 1, "yours": 1}   # each iPhone and its port
        self.readable = True
        self.refuses = self.is_deaf = self.goes_meanwhile = self.no_admin = False
        self.wire = None        # the last connection
        self.tries, self.tried_at = 0, None
        self.during = None      # what the page was told while the app looked and connected
        self.meanwhile = lambda: None   # what people do while the app waits for an answer
        self.presses = []       # those that wait for the prompt
        self.next_look = self.clock.time + LOOK_EVERY
        # What has to come out
        self.stage = "none"
        self.reason = None      # why connecting did not work, and which iPhone was picked, if one was
        self.says_again = False     # until someone closes that
        self.wanted = self.using = None
        self.connections = 0
        self.was_away = False   # since the last try
        self.failed_looks = 0
        self.wants_reset = False

    # ── What the app reaches ───────────────────────────────

    def _ensure_tunnel(self):
        self.note()
        press = getattr(threading.current_thread(), "press", None)
        if press:
            press.prompt()
        elif self.no_admin:
            raise TunnelError(NO_ADMIN)

    def _list(self, timeout=3):
        is_for_connecting = timeout == 5
        if not self.readable:
            raise device_manager.http_requests.ConnectTimeout("slow")
        self.note()
        return [{"udid": udid, "type": "USB", "address": udid, "port": port} for udid, port in self.listed.items()
                if not (is_for_connecting and self.goes_meanwhile)]

    async def _connect(self, address, port):
        self.tries, self.tried_at = self.tries + 1, self.clock.time
        self.note()
        if self.refuses:
            raise OSError("no developer mode")
        self.wire = self.link.devices.simulator = Wire(self, "fails at once" if self.is_deaf else None)

    # ── What the page shows ────────────────────────────────

    def status(self):
        return self.page.get("/api/status").get_json()

    def shown(self):
        """The badge, and what is said about the connection."""
        status = self.status()
        phone, said = status["phone"], [n["text"] for n in status["notices"] if n.get("about") == "connection"]
        assert len(said) < 2, f"two messages about one thing: {said}"
        badge = "connecting" if phone["connecting"] else "connected" if phone["connected"] else "lost" if phone["lost"] else "no device"
        return badge, said[0] if said else None

    def note(self):
        if self.during is not None:
            self.during.append(self.shown())

    def expected(self, connects=False):
        """While anyone connects, only the one message that says so too."""
        if self.stage == "again":
            return "connecting", AGAIN if self.says_again else None
        if connects or self.presses:
            return "connecting", None
        return {"connected": "connected", "lost": "lost"}.get(self.stage, "no device"), self.reason and self.reason[0]

    def goes_silent(self):
        self.stage, self.says_again = "again", True

    def gives_up(self):
        self.stage, self.reason = "gave up", (GAVE_UP, None)

    def is_connected(self, udid):
        self.using = udid, self.listed[udid]
        self.works()

    def works(self):
        self.stage, self.connections = "connected", self.connections + 1
        if self.reason and self.reason[1] in (None, self.using[0]):
            self.reason = None

    def has_failed(self, error, picked, began):
        """A person's press. Its words count unless what it asked for has been connected since it began, and still is. One that
        was silent and answers after all counts as connected anew."""
        words = str(error)
        assert words.startswith(WHY_A_PRESS_FAILED) and type(error.notice) is int
        if not (self.stage == "connected" and self.connections > began and picked in (None, self.using[0])):
            self.reason = words, picked
            if self.expected()[1] == words:
                assert error.notice in [n["id"] for n in self.status()["notices"]], "the page finds them by their number"

    def compare(self):
        """The iPhone may have stopped answering, or answered again. Otherwise the page says the same as before."""
        shown = self.shown()
        if self.using:
            if not self.wire.missed:
                if self.stage == "again":
                    self.works()
                self.wants_reset = False
            elif self.stage == "connected" and shown == ("connecting", AGAIN):
                nothing_held = self.wants_reset or self.status()["location"] is None
                assert nothing_held or self.wire.missed >= self.wire.allowed, "it may miss more than that"
                self.goes_silent()
            assert self.stage == "again" or self.wire.missed < self.wire.allowed, "it still counts as connected"
        assert shown == self.expected()

    # ── What can happen ────────────────────────────────────

    def look(self):
        """The app looks which iPhones are there. This is the table of the ways out of the silence."""
        tries, self.during = self.tries, []
        self.link.check()
        during, self.during = self.during[1:], None     # the first one is from before it knew
        self.failed_looks = 0 if self.readable else self.failed_looks + 1
        too_early = 0 < self.failed_looks <= device_manager.FAILED_LOOKS_ALLOWED
        listed = self.listed if self.readable else {}
        works = self.stage == "connected" and listed.get(self.using[0]) == self.using[1]
        if too_early or works:
            assert self.tries == tries
            return self.compare()
        was_silent, here = self.stage in ("again", "gave up"), self.wanted in listed
        if self.stage == "connected":
            self.stage = "lost"
        if here and (self.using or self.was_away):
            if was_silent and self.stage != "again":
                self.goes_silent()
            at_it = self.expected(connects=True)
            self._tried(was_silent)
            assert set(self._until_connected(during, at_it)) == {at_it}, "while it was at it"
        else:
            if self.stage == "again":
                self.gives_up()
            assert self.tries == tries and set(during) <= {self.expected()}
            self.using, self.was_away = None, self.was_away or not here
        assert self.shown() == self.expected()

    def _until_connected(self, during, at_it):
        """The iPhone holds its place as soon as it is connected. That can be before the try itself is over, and after."""
        after = {("connecting", None), self.expected()} - {at_it} if self.using else set()
        while during and during[-1] in after:
            during.pop()
        return during

    def _tried(self, was_silent):
        self.using, self.was_away = None, False
        if self.goes_meanwhile:
            if was_silent:
                self.gives_up()
        elif self.refuses or self.wire.missed:
            self.stage = "lost" if self.stage == "lost" else "none"
            self.reason = REFUSED if self.refuses else DEAF, None
        else:
            self.is_connected(self.wanted)

    def connect(self, udid):
        """Someone presses Connect, or picks an iPhone. When that fails every window says why, until something else counts."""
        def act():
            try:
                self.link.connect(udid=udid, retries=1)
            except Problem as e:
                return e

        self._connected(udid, act, self.no_admin, self.connections)

    def press(self, udid):
        """The same, but the prompt waits for an answer, and until then anything can happen."""
        if len(self.presses) < 4:
            self.presses.append(Press(self, udid))
        self.compare()

    def answer(self, n, accepted=True):
        """The prompt is accepted, and of all that wait for it this press goes first. A lock is not fair, so it can be any."""
        if self.presses:
            press = self.presses.pop(n)
            self._connected(press.udid, lambda: press.answer(accepted) or press.error, not accepted, press.began)

    def _connected(self, udid, act, no_admin, began):
        tries, self.during, before = self.tries, [], self.expected(connects=True)
        error = act()
        during, self.during, worked = self.during, None, error is None
        assert isinstance(error, TunnelError) == no_admin
        if no_admin or udid is None and self.stage == "connected":     # it did not get that far, or did not have to
            assert self.tries == tries
        else:
            self.wanted = udid or self.wanted
            self.using, self.was_away, self.stage = None, False, "none"
            if worked:
                self.is_connected(self.wanted)
        if error:
            self.has_failed(error, udid, began)
        assert set(self._until_connected(during, before)) <= {before, ("connecting", None)}, "while it was at it"
        self.compare()

    def command(self, act):
        was_moving = self.status()["moving"]
        try:
            act(self.location)
        except PhoneError:
            if was_moving:      # it ended that, and nobody has to wait longer for having tried
                self.wire.allowed = location_service.MISSES_ALLOWED
            self.wants_reset = self.wants_reset or act is COMMANDS["Reset"]
        except Problem:
            pass
        self.clock.settle(self.location)
        self.compare()

    def wait(self, seconds):
        end = self.clock.time + seconds
        while self.clock.time < end:
            self.clock.run(self.location, min(self.next_look, end) - self.clock.time)
            self.compare()
            if self.clock.time >= self.next_look:
                self.look()
                self.next_look = self.clock.time + LOOK_EVERY

    def until_silent(self):
        """The app gives up on its answers, just after it has looked which iPhones are there."""
        for _ in range(200):
            if self.stage == "again":
                break
            self.clock.run(self.location, 0.5)
            self.compare()
        assert self.stage == "again"
        self.next_look = self.clock.time + LOOK_EVERY

    def has_missed(self, expected):
        assert self.stage == "connected" and bool(self.wire.missed) == expected

    def close_message(self):
        """Only what is on the screen can be closed. Nothing older comes up behind it."""
        if self.shown()[1]:
            self.reason, self.says_again = None, False
        for notice in self.status()["notices"]:
            self.page.delete(f"/api/notices/{notice['id']}")
        self.compare()


COMMANDS = {
    "Warp": lambda s: s.set_location(*PARIS),
    "Warp home": lambda s: s.set_location(*HOME),
    "Undo": lambda s: s.undo(**(s.status()["undo"] or {"lat": 0, "lon": 0})),
    "Reset": lambda s: s.clear_location(),
    "Start": lambda s: s.start_route(LINE, 5, track=True),
    "Wander": lambda s: s.start_wander(*CLOSE_BY, 100, 5),
    "a key": lambda s: s.start_joystick("n", 5, press="key"),
    "letting go": lambda s: s.stop("joystick", press="key"),
    "Stop": lambda s: s.stop("route"),
}
HAPPENS = {
    "goes silent": lambda w: setattr(w.wire, "trouble", "fails at once"),
    "answers nothing": lambda w: setattr(w.wire, "trouble", "answers nothing"),
    "answers again": lambda w: setattr(w.wire, "trouble", None),
    "unplugged": lambda w: w.listed.pop("mine", None),
    "plugged in": lambda w: w.listed.setdefault("mine", 1),
    "plugged in anew": lambda w: w.listed.update(mine=w.tries + 10),
    "no list": lambda w: setattr(w, "readable", False),
    "a list": lambda w: setattr(w, "readable", True),
    "refuses": lambda w: setattr(w, "refuses", not w.refuses),
    "deaf": lambda w: setattr(w, "is_deaf", not w.is_deaf),
    "goes meanwhile": lambda w: setattr(w, "goes_meanwhile", not w.goes_meanwhile),
    "no admin": lambda w: setattr(w, "no_admin", not w.no_admin),
    "Connect": lambda w: w.connect(None),
    "picks it again": lambda w: w.connect("mine"),
    "picks another": lambda w: w.connect("yours"),
    "Connect, and a prompt": lambda w: w.press(None),
    "picks another, and a prompt": lambda w: w.press("yours"),
    "picks it again, and a prompt": lambda w: w.press("mine"),
    "accepted, and the first goes on": lambda w: w.answer(0),
    "accepted, and the last goes on": lambda w: w.answer(-1),
    "the prompt is refused": lambda w: [w.answer(0, accepted=False) for _ in w.presses[:]],
    "closes the message": lambda w: w.close_message(),
    "opens the menu": lambda w: w.page.get("/api/devices"),
    **{f"{seconds} s": lambda w, seconds=seconds: w.wait(seconds) for seconds in (1, 4, 8, 20)},
    **{name: lambda w, act=act: w.command(act) for name, act in COMMANDS.items()},
}


def play(world, script):
    world.connect("mine")
    for n, what in enumerate(script):
        try:
            (HAPPENS | TO_SILENCE)[what](world)
            world.compare()
        except AssertionError as e:
            raise AssertionError(f"after {', '.join(script[:n + 1])}: {e}") from e
    while world.presses:
        world.answer(0, accepted=False)


def random_script(seed):
    dice = random.Random(seed)
    often = ["goes silent"] * 4 + ["answers nothing"] * 2 + ["answers again"] * 2 + ["Warp"] * 3 + ["4 s"] * 4 + ["8 s"] * 3 + ["20 s"] * 4
    often += ["Connect, and a prompt", "refuses", "unplugged", "plugged in"] * 2
    often += ["picks it again, and a prompt", "picks another, and a prompt", "the prompt is refused", "no admin", "picks another"]
    script = ["Warp home"] if dice.random() < 0.8 else []
    return script + [dice.choice([*HAPPENS, *often]) for _ in range(dice.randint(6, 20))]


TO_SILENCE = {"until it is silent": lambda w: w.until_silent(), "it missed that": lambda w: w.has_missed(True),
              "it has answered since": lambda w: w.has_missed(False)}
SILENT = ["Warp home", "goes silent", "until it is silent"]
NAMED = {
    "it is connected again": [*SILENT, "4 s"],
    "it answers a Warp after all": [*SILENT, "answers again", "Warp", "8 s"],
    "a Warp fails meanwhile": [*SILENT, "Warp", "1 s", "4 s"],
    "a Warp fails while the list cannot be read": [*SILENT, "no list", "Warp", "4 s", "Warp", "a list", "4 s"],
    "the place it holds is answered after a Warp that was not": [
        "Warp home", "goes silent", "Warp", "it missed that", "answers again", "4 s", "it has answered since"],
    "the list cannot be read any more": [*SILENT, "no list", "4 s", "4 s", "8 s", "a list", "4 s"],
    "it is not listed any more": [*SILENT, "unplugged", "8 s", "plugged in", "4 s"],
    "it is plugged in anew": [*SILENT, "plugged in anew", "4 s"],
    "it refuses": [*SILENT, "refuses", "8 s", "unplugged", "4 s", "refuses", "plugged in", "4 s"],
    "it is connected but takes no place": [*SILENT, "deaf", "8 s"],
    "it goes meanwhile": [*SILENT, "goes meanwhile", "8 s"],
    "Connect works": [*SILENT, "Connect", "4 s"],
    "Connect is refused": [*SILENT, "refuses", "Connect", "8 s"],
    "Connect finds none": [*SILENT, "goes meanwhile", "Connect", "8 s"],
    "Connect gets no admin rights": [*SILENT, "no admin", "Connect", "4 s"],
    "another one is picked": [*SILENT, "picks another", "8 s"],
    "a route stops, and the list cannot be read any more": ["Start", "goes silent", "until it is silent", "no list", "Warp", "8 s", "8 s", "a list", "4 s"],
    "a command is missed while nothing is held": ["goes silent", "Warp", "unplugged", "4 s"],
    "the message is closed": [*SILENT, "no list", "closes the message", "Warp", "4 s", "8 s", "closes the message", "a list", "4 s"],
    "the menu is opened while the list cannot be read": [*SILENT, "no list", "opens the menu", "opens the menu", "4 s", "a list", "4 s"],
    "a Warp ends a route that nobody answers": ["Start", "1 s", "goes silent", "Warp", "1 s", "1 s", "1 s"],
    "a route misses one, and later the place it holds misses more": [
        "Start", "goes silent", "1 s", "answers again", "4 s", "Stop", "goes silent", "8 s", "answers again", "4 s"],
    "a Warp every four seconds": ["Warp home", "goes silent", *["Warp", "4 s"] * 8],
    "Connect waits for the prompt after the app gave up": [
        *SILENT, "unplugged", "4 s", "Connect, and a prompt", "4 s", "the prompt is refused", "Connect, and a prompt", "plugged in",
        "accepted, and the first goes on", "4 s"],
    "the app gives up while Connect waits for the prompt": [
        *SILENT, "Connect, and a prompt", "unplugged", "4 s", "the prompt is refused", "4 s"],
    "the app tries again after a refusal": [
        *SILENT, "refuses", "4 s", "unplugged", "4 s", "plugged in", "4 s", "unplugged", "4 s", "refuses", "plugged in", "4 s"],
    "it is gone again before the app has tried again after a refusal": [
        *SILENT, "refuses", "4 s", "unplugged", "4 s", "goes meanwhile", "plugged in", "4 s"],
    "a prompt is refused while an iPhone works": ["Start", "picks another, and a prompt", "4 s", "the prompt is refused", "4 s"],
    "several press at once": [
        *SILENT, "Connect, and a prompt", "picks another, and a prompt", "Connect, and a prompt", "refuses",
        "accepted, and the last goes on", "refuses", "accepted, and the last goes on", "4 s", "accepted, and the first goes on"],
    # The table at the top, line by line
    "none is found, and then one gets connected": ["unplugged", "4 s", "Connect", "4 s", "plugged in", "4 s"],
    "another one is refused, and the first is plugged in anew": [
        "Warp home", "no admin", "picks another", "4 s", "plugged in anew", "4 s", "unplugged", "4 s", "plugged in", "4 s"],
    "another one is refused, and then the first is connected anew": ["no admin", "picks another", "no admin", "picks it again", "4 s"],
    "another one is refused, and then it is connected": ["no admin", "picks another", "no admin", "picks another", "4 s"],
    "the one in use is picked again and refused": ["Start", "no admin", "picks it again", "4 s", "Connect", "4 s"],
    "one gets connected while the prompt waits": [
        "unplugged", "4 s", "Connect, and a prompt", "picks another, and a prompt", "plugged in", "4 s", "the prompt is refused", "4 s"],
    "it was connected while the prompt waited, and is gone": [
        "unplugged", "4 s", "Connect, and a prompt", "plugged in", "4 s", "unplugged", "4 s", "the prompt is refused", "4 s"],
    "the app tries by itself while the prompt waits": [
        "unplugged", "4 s", "Connect, and a prompt", "refuses", "plugged in", "4 s", "the prompt is refused", "4 s"],
    "the app has a newer reason": ["unplugged", "4 s", "Connect", "refuses", "plugged in", "4 s"],
    "a second press fails for another reason": ["unplugged", "4 s", "Connect", "no admin", "picks another", "Connect"],
    "a press is refused while it is silent, and it answers after all": [*SILENT, "no admin", "Connect", "answers again", "Warp", "4 s"],
    "it is picked and refused while it is silent, and it answers after all": [
        *SILENT, "no admin", "picks it again", "answers again", "Warp", "4 s"],
    "it answers while the prompt waits, and then the prompt is refused": [
        *SILENT, "Connect, and a prompt", "answers again", "Warp", "the prompt is refused", "4 s"],
    "it was picked, answers while the prompt waits, and then the prompt is refused": [
        *SILENT, "picks it again, and a prompt", "answers again", "Warp", "the prompt is refused", "4 s"],
    "another one was picked, it answers while the prompt waits, and then the prompt is refused": [
        *SILENT, "picks another, and a prompt", "answers again", "Warp", "the prompt is refused", "4 s"],
    "it goes silent and answers while the prompt waits for it": [
        "Warp home", "picks it again, and a prompt", *SILENT, "answers again", "Warp", "the prompt is refused", "4 s"],
    "it is connected and goes silent before the prompt is refused": [
        "Warp home", "unplugged", "4 s", "Connect, and a prompt", "plugged in", "4 s", *SILENT, "the prompt is refused",
        "answers again", "Warp", "4 s"],
    "it goes silent after another one was refused, and answers again": [
        "Warp home", "no admin", "picks another", *SILENT, "answers again", "Warp", "4 s"],
    "it goes silent for good after another one was refused": ["Warp home", "no admin", "picks another", *SILENT, "unplugged", "4 s"],
    "that it goes silent is closed after another one was refused": [
        "Warp home", "no admin", "picks another", *SILENT, "closes the message", "answers again", "Warp", "4 s"],
    "the words are closed": ["Start", "refuses", "picks another", "closes the message", "4 s", "Connect", "closes the message", "4 s"],
}


@pytest.mark.parametrize("name", NAMED)
def test_the_ways_out_of_the_silence(monkeypatch, bridge, name):
    world = World(monkeypatch, bridge)
    play(world, NAMED[name])
    world.location.detach()


RUNS, PARTS = 240, 4


@pytest.mark.parametrize("part", range(PARTS))
def test_the_page_says_that_the_app_connects_again_exactly_while_it_does(monkeypatch, bridge, part):
    for seed in range(part, RUNS, PARTS):
        world = World(monkeypatch, bridge)
        try:
            play(world, random_script(seed))
        except AssertionError as e:
            raise AssertionError(f"seed {seed}, {e}") from e
        finally:
            world.location.detach()


def seconds_until_it_connects_again(monkeypatch, bridge, start, trouble, tried):
    """From the moment nothing is answered any more, with these commands at these times: until the page says that the app
    connects again and it stays that way, and until it does. As in the app, commands come in and it looks which iPhones are
    there while it waits for an answer too."""
    random.seed(1)      # a wander rests as long in every run
    world = World(monkeypatch, bridge)
    world.connect("mine")
    COMMANDS["Warp"](world.location)
    COMMANDS["Warp home"](world.location)
    COMMANDS[start](world.location)
    world.wait(4)
    clock, began, tried, threads, since = world.clock, world.clock.time, sorted(tried), [], None
    world.shown, world.next_look = lambda: None, began + LOOK_EVERY

    def begin(act, *about):
        def run():
            with contextlib.suppress(Problem):
                act(*about)

        thread = threading.Thread(target=run)
        thread.start()
        threads.append(thread)
        thread.join(0.005)      # by then it is in line

    def meanwhile():
        nonlocal since
        if world.tries == 1:
            since = (since or clock.time) if world.link.info()["connecting"] else None
        if clock.time >= world.next_look:
            world.next_look += LOOK_EVERY
            begin(world.link.check)
        while tried and clock.time - began >= tried[0][0]:
            begin(COMMANDS[tried.pop(0)[1]], world.location)

    world.wire.trouble, world.meanwhile = trouble, meanwhile
    while world.tries == 1 and clock.time - began < 90:
        clock.run(world.location, STEP)
        meanwhile()
        for thread in threads:
            thread.join(5)
    world.location.detach()
    if world.tries == 1:
        return float("inf"), float("inf")
    return (since or world.tried_at) - began, world.tried_at - began    # it can be too quick to be seen in between


STEP = 0.5      # seconds between two looks of this test, so it can see something that much later than it was
TRIES = ("Warp", "Warp home", "Undo", "Reset", "Start", "Wander", "a key")     # a Stop asks the iPhone for nothing


@pytest.mark.parametrize("trouble", ["fails at once", "answers nothing"])
@pytest.mark.parametrize("start", ["Warp home", "Start", "Wander"])
def test_trying_again_never_makes_it_later(monkeypatch, bridge, start, trouble):
    def seconds(tried):
        return seconds_until_it_connects_again(monkeypatch, bridge, start, trouble, tried)

    says, does = seconds([])
    # Whoever pressed something just before the app lets go gets an answer first.
    says, does = says + STEP, does + STEP + (location_service.ANSWER_TIME if trouble == "answers nothing" else 0)
    assert does < 65
    runs = [[(n, "Warp") for n in range(1, 90, step)] for step in (2, 5, 10)] + [[(0.1, "Warp")]]
    for seed in range(16):
        dice = random.Random(seed)
        runs.append(sorted((dice.uniform(0, says), dice.choice(TRIES)) for _ in range(dice.randint(1, 12))))
    for tried in runs:
        took = seconds(tried)
        assert took[0] <= says and took[1] <= does, f"{took} s with {tried[:12]}, and {says}, {does} without"
