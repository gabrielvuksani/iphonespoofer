"""Every order in which people, the app and an iPhone can do something to the connection, and what the page says after each
step. Random orders miss the rare ones, such as an iPhone that answers while the admin prompt still waits.

What has to come out goes by what someone saw: when the badge turned to connected, and when they pressed."""

from itertools import count

import pytest

from errors import NoPhone, PhoneError, TunnelError
from link import AGAIN, GAVE_UP, Link

A, B = "a", "b"


class Desk:
    """Someone with two iPhones, and what they should read. Two of their presses can wait for the prompt at once."""

    def __init__(self):
        self.link = Link(count(1))
        self.clock = count(1)
        self.badge, self.since = None, 0    # the iPhone it says is connected, and from when on
        self.reason = None                  # why connecting did not work, and what was picked
        self.presses = []                   # what was picked, when, and the try itself
        self.own = None                     # the app's own try, and whether nobody has pressed since
        self.says_again = False

    def do(self, step):
        kind, *about = step
        getattr(self, kind)(*about)
        self.look()

    def look(self):
        """The badge turned to connected: whatever asked for this iPhone, or for any, has got it."""
        now = self.link.now
        badge = now.phone["udid"] if now.stage == "connected" else None
        if badge and badge != self.badge:
            self.since = next(self.clock)
            if self.reason and self.reason[1] in (None, badge):
                self.reason = None
        self.badge = badge
        said = [n["text"] for n in now.notices]
        if now.stage == "again":
            assert said == [AGAIN] * self.says_again
        elif now.connecting:
            assert said == []
        else:
            assert said == ([self.reason[0]] if self.reason else [])

    def steps(self):
        now, has_lock = self.link.now, not self.own
        if len(self.presses) < 2:
            yield from (("press", picked) for picked in (None, A, B))
        for n in range(len(self.presses)):
            yield "refuse", n
            if has_lock:
                yield from (("accept", n, comes) for comes in (A, B, "none", "deaf"))
        if now.stage == "connected":
            yield ("goes_silent",)
        if now.stage == "again" and now.phone:
            yield ("answers",)
        if has_lock and now.stage in ("connected", "again", "gave up"):
            yield from (("app_looks", tries) for tries in (True, False))
        if self.own:
            yield from (("own_try_ends", how) for how in (A, "none", "deaf"))
        if now.notices:
            yield ("close",)

    # ── What can happen ────────────────────────────────────

    def press(self, picked):
        attempt = self.link.attempt(picked)
        attempt.__enter__()
        self.presses.append((picked, next(self.clock), attempt))
        self.own = self.own and (self.own[0], False)

    def refuse(self, n):
        self._fails(n, TunnelError(f"refused {next(self.clock)}"))

    def accept(self, n, comes):
        picked, _, attempt = self.presses[n]
        if picked is None and self.link.now.stage == "connected":   # it shares the one that is there
            del self.presses[n]
            return attempt.__exit__(None, None, None)
        self.link.drop()
        self.badge = None
        if comes in ("none", "deaf"):
            return self._fails(n, (NoPhone if comes == "none" else PhoneError)(f"{comes} {next(self.clock)}"))
        self._comes(picked or comes)
        del self.presses[n]
        attempt.__exit__(None, None, None)

    def _fails(self, n, error):
        picked, began, attempt = self.presses.pop(n)
        with pytest.raises(type(error)):
            attempt.__exit__(type(error), error, None) or _raise(error)
        got_it = self.badge and self.since > began and picked in (None, self.badge)
        if not got_it:
            self.reason = str(error), picked

    def _comes(self, udid):
        self.link.connected({"udid": udid, "connection": next(self.clock)})

    def goes_silent(self):
        self.link.stopped_answering()
        self.says_again = True

    def answers(self):
        self.link.answered()

    def app_looks(self, tries):
        was = self.link.now.stage
        assert not self.link.looked(False, tries)
        if was == "again" and not tries:
            self.reason = GAVE_UP, None
        elif was == "gave up" and tries:
            self.says_again = True
        if tries:
            attempt = self.link.attempt(by_itself=True)
            attempt.__enter__()
            self.own = attempt, True

    def own_try_ends(self, how):
        attempt, is_newest = self.own
        was, self.own = self.link.now.stage, None
        if how == A:
            self._comes(A)
            return attempt.__exit__(None, None, None)
        error = (NoPhone if how == "none" else PhoneError)(f"own {how} {next(self.clock)}")
        assert attempt.__exit__(type(error), error, None)
        if how == "deaf" and is_newest:
            self.reason = str(error), None
        elif how == "none" and was == "again":
            self.reason = GAVE_UP, None

    def close(self):
        notice, = self.link.now.notices
        self.link.close_message(notice["id"])
        self.says_again, self.reason = False, None

    def where(self):
        """All that decides what can come next. Two orders that lead to the same need to be followed only once."""
        now, seen = self.link.now, lambda reason: reason and (reason[0].split()[0], reason[1])
        return (now.stage, now.phone and now.phone["udid"], now.attempts, seen(self.reason), self.says_again, bool(now.again),
                seen(now.reason and (now.reason.text, now.reason.picked)), self.own and self.own[1],
                tuple((picked, self.since > began) for picked, began, _ in self.presses))


def _raise(error):
    raise error


def test_the_page_says_the_right_thing_after_every_order_of_events():
    """It goes on until no step leads anywhere new, which takes eleven."""
    seen, ways = set(), [()]
    while ways:
        longer = []
        for way in ways:
            desk = Desk()
            for step in way:
                desk.do(step)
            for step in list(desk.steps()):
                desk = Desk()
                for before in way:
                    desk.do(before)
                try:
                    desk.do(step)
                except AssertionError as e:
                    raise AssertionError(f"after {[*way, step]}: {e}") from e
                if (where := desk.where()) not in seen:
                    seen.add(where)
                    longer.append((*way, step))
        ways = longer
    assert len(seen) > 4000, "it has been everywhere"
