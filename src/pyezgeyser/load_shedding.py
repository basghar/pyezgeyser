"""Counts failed ignitions and the time spent waiting to retry gas, from `/quickStatus` `gas` and `lsMin`.

After an ignition fails, the firmware sets `gas` to 0 and waits 10 minutes before it tries again; `lsMin` counts the
minutes left, rounded up. It names this "LOADSHEDDING STATE". A retry that fails starts the next wait after a few
seconds with `gas` back at 1, which a 1-second poll can miss, so a jump in `lsMin` during a wait also counts as a new
failure. Target 0, cancelling the timer, and switch-over during a power cut also end a wait, without a retry.

To keep history small, the totals change only when something happens: a failure adds one when it is seen, and a wait
adds its time when it ends. The retry time is set once per wait, not counted down.
"""

from datetime import datetime, timedelta
import math
from typing import Final

from .const import LOAD_SHEDDING_WAIT_MINUTES
from .models import QuickStatus

# Minutes the firmware waits after a failed ignition (600,000 ms).
WAIT_MINUTES: Final = LOAD_SHEDDING_WAIT_MINUTES
# Seconds without a reading after which a wait stops counting at the last reading that saw it.
STALE_AFTER: Final = 30.0


class LoadSheddingTracker:
    """One geyser's failed ignitions and waits since the tracker was created; feed it every `/quickStatus` reading.

    `failures` counts failed ignitions seen; `seconds` is the total of the waits that have ended; `waiting` is whether
    the geyser reports a wait (None before the first reading or while it sends no `gas`); `retry_at` is when it will
    try gas again (None while it is not waiting). `retry_at` is up to a minute late until `lsMin` first ticks down,
    unless the wait was seen to start.
    """

    def __init__(self) -> None:
        self.failures = 0
        self.seconds = 0.0
        self.waiting: bool | None = None
        self.retry_at: datetime | None = None
        self._ls_min: int | None = None
        # When the last reading was taken; minus infinity before the first, which then counts as after a gap.
        self._at = -math.inf
        self._started: float | None = None
        # Whether `retry_at` is exact, rather than up to a minute late from `lsMin` rounding up.
        self._exact = False

    def update(self, gas: bool | None, ls_min: int | None, at: float, now: datetime) -> None:
        """Add a reading of `gas` and `lsMin` taken at `at` (seconds, monotonic) and `now` (wall time)."""
        gap = at - self._at > STALE_AFTER
        if gap:
            # Count only the time a reading saw: the wait may have ended while the geyser did not answer.
            self._end(self._at)
        previous = self.waiting
        waiting = None if gas is None else not gas
        if not waiting:
            self._end(at)
            self.retry_at = None
        else:
            rose = ls_min is not None and self._ls_min is not None and ls_min > self._ls_min
            # A wait that started before the first reading counts only within its first minute.
            fresh = previous is None and ls_min is not None and ls_min >= WAIT_MINUTES
            if previous is False or (previous is True and rose) or fresh:
                self._end(at)
                self.failures += 1
            if self._started is None:
                self._started = at
                self._exact = previous is False and not gap
                self.retry_at = now + timedelta(minutes=ls_min) if ls_min else None
            elif not self._exact and ls_min and self._ls_min is not None and ls_min < self._ls_min:
                # `lsMin` just ticked down, so exactly `ls_min` whole minutes are left.
                self._exact = True
                self.retry_at = now + timedelta(minutes=ls_min)
        self.waiting = waiting
        self._ls_min = ls_min if waiting else None
        self._at = at

    def update_from(self, status: QuickStatus, at: float, now: datetime) -> None:
        """Add a `/quickStatus` reading taken at `at` (seconds, monotonic) and `now` (wall time)."""
        self.update(status.gas, status.load_shedding_minutes, at, now)

    def _end(self, at: float) -> None:
        if self._started is not None:
            self.seconds += max(at - self._started, 0.0)
            self._started = None
