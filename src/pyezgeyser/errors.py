"""Exceptions raised by pyezgeyser. No message ever contains a response body."""


class GeyserError(Exception):
    """Base class: the geyser did not give a usable answer, or the request was not sent."""


class GeyserConnectionError(GeyserError):
    """No answer: timed out, connection refused or reset, or the name did not resolve to a local address."""


class GeyserResponseError(GeyserError):
    """Something answered, but not the way an ezGeyser does: a non-2xx status, an oversized or unparsable body."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class GeyserCommandError(GeyserResponseError):
    """The geyser refused a control, for example `400 Invalid timer configuration values`; `status` is set."""


class RequestRefused(GeyserError):  # noqa: N818 - a verdict, like the Android app's RequestRefusedException
    """The client's guard refused to send a request: not on the allow-list, or not to a local-network host."""
