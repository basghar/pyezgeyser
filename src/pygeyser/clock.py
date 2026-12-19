"""The geyser's clock.

The firmware's `now` (`/quickStatus`), `currentUnixTime` (`/liveData`) and `presetTimer` are its **local wall time
written as if it were UTC epoch seconds**, not a true instant. Decode them with UTC calendar fields and no time-zone
conversion: in Pakistan, treating `now` as a real instant would add five hours.
"""

from datetime import UTC, datetime

from .const import CLOCK_TOLERANCE


def device_wall_clock(device_seconds: int | None) -> datetime | None:
    """`device_seconds` as a naive local wall time; None when it is unsent (None or 0) or out of range."""
    if device_seconds is None or device_seconds <= 0:
        return None
    try:
        return datetime.fromtimestamp(device_seconds, UTC).replace(tzinfo=None)
    except (ValueError, OSError, OverflowError):
        return None


def clock_off(device_seconds: int | None, now: datetime) -> bool | None:
    """Whether the device clock is more than `CLOCK_TOLERANCE` from `now`, the caller's local time; None if unsent.

    `now` may be naive (local) or aware; an aware `now` is compared by its own wall-clock fields.
    """
    device_now = device_wall_clock(device_seconds)
    return None if device_now is None else abs(device_now - now.replace(tzinfo=None)) > CLOCK_TOLERANCE
