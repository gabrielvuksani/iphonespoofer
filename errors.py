"""What can go wrong, in words the person using the app can act on."""


class Problem(Exception):
    """Something the person can put right, such as a wrong number."""

    status = 400


class NoPhone(Problem):
    status = 503

    def __init__(self, text="No iPhone is connected. Plug it in and connect first."):
        super().__init__(text)


class OtherPhone(Problem):
    """A command for one iPhone arrived while another was in use."""

    status = 412

    def __init__(self):
        super().__init__("The iPhone in use is another one now. Nothing was changed. Look at the top right, then try again.")


class ConnectionEnded(Problem):
    """The connection this was given for ended before it began. The person does not know that yet."""

    status = 410

    def __init__(self):
        super().__init__("The connection to the iPhone ended first, so nothing was changed. Try again once it is connected.")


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
