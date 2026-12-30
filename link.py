"""What the app knows about its connection to the phone, and what the page says about it."""

import threading
from typing import NamedTuple


class State(NamedTuple):
    """Never changed, only replaced. So whoever reads it once has a badge and a message that belong together."""

    stage: str = "none"         # none, connected, again (it went silent and gets connected again), gave up, or lost
    phone: dict | None = None   # what is known about it, for as long as this connection is in use
    message: str | None = None  # until the state is another one, or someone closes it
    id: int | None = None       # of the message

    @property
    def notices(self):
        return [{"id": self.id, "text": self.message, "type": "error"}] if self.message else []


def _again(phone=None):
    return State("again", phone, "The iPhone stopped answering. The app is connecting to it again.")


def _gave_up():
    return State("gave up", None, "The iPhone stopped answering. Check the connection and press Connect.")


class Link:
    """The one state of the connection. Whoever talks to the phone says when it is connected, answers or stops answering.
    Whoever looks which phones are there says the rest. An answer only counts while the state holds the phone. So one that
    comes while the app already lets go of it makes nothing connected again."""

    def __init__(self, ids):
        self.now = State()
        self._ids = ids
        self._lock = threading.Lock()   # nobody waits for anything while holding it
        self._closed = False

    def _change(self, new):
        with self._lock:
            state = State() if self._closed else new(self.now)
            is_same = state.message == self.now.message
            self.now = state._replace(id=self.now.id if is_same else next(self._ids))
            return self.now

    def connected(self, phone):
        self._change(lambda now: State("connected", phone))

    def answered(self):
        self._change(lambda now: State("connected", now.phone) if now.stage == "again" and now.phone else now)

    def stopped_answering(self):
        self._change(lambda now: _again(now.phone) if now.stage == "connected" else now)

    def looked(self, is_listed, tries_again):
        """Gives back whether the connection still works. One that had stopped answering is not lost on top of that."""
        def new(now):
            if now.stage == "connected":
                return now if is_listed else State("lost")
            if now.stage == "again":
                return now._replace(phone=None) if tries_again else _gave_up()
            return _again() if now.stage == "gave up" and tries_again else now

        return self._change(new).stage == "connected"

    def failed(self, why):
        """The app tried to connect by itself. It gives a reason when the person can do something about it."""
        def new(now):
            if now.phone:       # someone else has connected one since
                return now
            if why:
                return State("lost" if now.stage == "lost" else "none", message=why)
            return _gave_up() if now.stage == "again" else now

        self._change(new)

    def drop(self):
        """Someone connects a phone. The answer to that says how it ended, so nothing is left to say here."""
        self._change(lambda now: State())

    def close(self):
        """The app ends, so nothing is connected any more, whatever is still on its way."""
        self._closed = True
        self.drop()

    def close_message(self, message_id):
        self._change(lambda now: now._replace(message=None) if now.id == message_id else now)
