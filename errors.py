"""What can go wrong, in words the person using the app can act on. They say how it was, because the connection can be another
one by the time someone reads them. How it is, only the page's badge says. tests/test_wording.py holds the app to this."""


class Problem(Exception):
    """Something the person can put right, such as a wrong number."""

    status = 400


class NoPhone(Problem):
    status = 503

    def __init__(self, text="No iPhone was connected, so nothing was changed."):
        super().__init__(text)


class StillConnecting(NoPhone):
    def __init__(self):
        super().__init__("The app was still connecting, so nothing was changed. Try again when your iPhone is connected.")


class OtherPhone(Problem):
    """A command for one iPhone arrived while another was in use."""

    status = 412

    def __init__(self):
        super().__init__("Another iPhone was in use by then, so nothing was changed. Look at the top right, then try again.")


class ConnectionEnded(Problem):
    """This was given for a connection that is over, or for none. There can be a new one by now, that the page did not show yet."""

    status = 410

    def __init__(self):
        super().__init__("The connection to the iPhone was not the same any more, so nothing was changed. "
                         "Look at the top right, then try again.")


class PhoneError(Problem):
    status = 502

    def __init__(self, text="The iPhone did not answer. Check the connection and try again."):
        super().__init__(text)


class LookupFailed(Problem):
    """An outside service did not help."""

    status = 502


class OutOfDate(Problem):
    """This was about something that has changed since, so nothing was done. The person does not know that yet."""

    status = 410


class Superseded(Problem):
    """A newer command took over before this one began. Whoever gave that one expects nothing else."""

    status = 409

    def __init__(self):
        super().__init__("Skipped, because something newer took over.")


class StorageError(Problem):
    status = 500


class TunnelError(Problem):
    """The admin connection to the phone did not start, or does not answer."""

    status = 503
