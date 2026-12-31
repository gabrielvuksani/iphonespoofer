"""What the app knows about its connection to the phone, and what the page says about it."""

import threading
from contextlib import contextmanager
from typing import NamedTuple

from errors import PhoneError, Problem, TunnelError

AGAIN = "The iPhone stopped answering. The app is connecting to it again."
GAVE_UP = "The iPhone stopped answering. Check the connection and press Connect."


class Message(NamedTuple):
    id: int
    text: str
    picked: str | None = None   # the phone someone picked, when it says why that one was not connected


class State(NamedTuple):
    """Never changed, only replaced. So whoever reads it once has a badge and a message that belong together."""

    stage: str = "none"         # none, connected, again (it went silent and gets connected again), gave up, or lost
    phone: dict | None = None   # what is known about it, for as long as this connection is in use
    reason: Message | None = None   # why connecting did not work the last time, whoever tried. Nothing else keeps that
    again: Message | None = None    # that it connects again, for as long as it does
    attempts: int = 0           # to connect a phone that are under way, by a person or by the app itself

    @property
    def connecting(self):
        return self.attempts > 0 or self.stage == "again"

    @property
    def notices(self):
        """One at most. While anyone connects, nothing says to press Connect or why it did not work before. If that changes
        nothing, it is there again afterwards. The page has to know which one this is, because it hears of its own press first."""
        message = self.again if self.stage == "again" else None if self.attempts else self.reason
        return [{"id": message.id, "text": message.text, "type": "error", "about": "connection"}] if message else []


class Link:
    """The one state of the connection. Whoever talks to the phone says when it is connected, answers or stops answering.
    Whoever looks which phones are there says the rest. An answer only counts while the state holds the phone. So one that
    comes while the app already lets go of it makes nothing connected again."""

    def __init__(self, ids):
        self.now = State()
        self._ids = ids
        self._lock = threading.Lock()   # nobody waits for anything while holding it
        self._closed = False
        self._newest = None             # the attempt that began last
        self._times = 0                 # that a phone has been connected, or has answered after all

    def _says(self, text, picked=None):
        return Message(next(self._ids), text, picked)

    def _change(self, new, attempts=0):
        with self._lock:
            state = State() if self._closed else new(self.now)
            self.now = state._replace(attempts=self.now.attempts + attempts)
            return self.now

    @contextmanager
    def attempt(self, picked=None, by_itself=False):
        """Someone connects a phone, from the press until it is over, whatever that has to wait for. If it fails, everyone can
        read why, and the error knows that message by its number."""
        self._newest = mine = object()
        before = self._times
        self._change(lambda now: now, attempts=1)
        after = lambda now: now
        try:
            yield
        except Problem as e:
            reason, is_trouble = self._says(str(e), picked), isinstance(e, (TunnelError, PhoneError))
            if by_itself:
                print(f"[*] Not connected: {e}")
                after = lambda now: self._after_its_own(now, reason, is_trouble, self._newest is mine)
            else:
                after = lambda now: self._after_a_press(now, reason, before)
                e.notice = reason.id
                raise
        finally:
            self._change(after, attempts=-1)

    def _after_a_press(self, now, reason, before):
        """It counts, unless what was asked for has been connected since, and still is."""
        is_there = now.stage == "connected" and self._times > before and reason.picked in (None, now.phone["udid"])
        return now if is_there else now._replace(reason=reason)

    def _after_its_own(self, now, reason, is_trouble, is_newest):
        """Nobody waited for this one. So it says nothing to someone who has pressed Connect since."""
        if now.phone:       # someone else has connected one since
            return now
        if is_trouble:
            return State("lost" if now.stage == "lost" else "none", reason=reason if is_newest else now.reason)
        return self._gave_up() if now.stage == "again" else now     # that no phone is there is no trouble by itself

    def _gave_up(self):
        return State("gave up", reason=self._says(GAVE_UP))

    def connected(self, phone):
        self._change(lambda now: self._works(now, phone))

    def answered(self):
        self._change(lambda now: self._works(now, now.phone) if now.stage == "again" and now.phone else now)

    def _works(self, now, phone):
        """Only why another one that was picked did not work still counts then."""
        self._times += 1
        goes_on = now.reason and now.reason.picked not in (None, phone["udid"])
        return State("connected", phone, now.reason if goes_on else None)

    def stopped_answering(self):
        self._change(lambda now: now._replace(stage="again", again=self._says(AGAIN)) if now.stage == "connected" else now)

    def looked(self, is_listed, tries_again):
        """Gives back whether the connection still works. One that had stopped answering is not lost on top of that."""
        def new(now):
            if now.stage == "connected":
                return now if is_listed else State("lost", reason=now.reason)
            if now.stage == "again":
                return now._replace(phone=None) if tries_again else self._gave_up()
            return now._replace(stage="again", again=self._says(AGAIN)) if now.stage == "gave up" and tries_again else now

        return self._change(new).stage == "connected"

    def drop(self):
        """Someone connects a phone, so the one in use is let go."""
        self._change(lambda now: State(reason=now.reason))

    def close(self):
        """The app ends, so nothing is connected any more, whatever is still on its way."""
        self._closed = True
        self.drop()

    def close_message(self, message_id):
        """Nothing older comes up behind it."""
        def new(now):
            if now.again and now.again.id == message_id:
                return now._replace(again=None, reason=None)
            return now._replace(reason=None) if now.reason and now.reason.id == message_id else now

        self._change(new)
