"""Reliable schedule times on the geyser's own wall clock.

The firmware runs an entry on the weekdays it flags (Sunday first), whether or not it says it repeats, so an entry with
no day set never runs. While a preset timer runs, the geyser applies no schedule; when the timer ends (or is cancelled),
its executor applies the latest enabled entry for that day at or before that minute, or its defaults. The next event is
then the timer's end. Nothing carries over midnight.

Every device time here is a naive wall time on the device's clock (see `pyezgeyser.clock`).
"""

from collections.abc import Sequence
from datetime import UTC, datetime, time, timedelta
from typing import Final

from .clock import clock_off, device_wall_clock
from .const import DEFAULT_SOURCE, DEFAULT_TARGET
from .models import NextEvent, Schedule

# How far `presetTimer` may be from the device clock plus `remaining` and still be the same timer. `remaining` is whole
# minutes rounded down (1 under a minute), so the two agree within a minute.
TIMER_TOLERANCE: Final = timedelta(minutes=2)

# Days ahead of today that are tried: 8 reaches the same weekday next week and one day more.
_LOOKAHEAD_DAYS: Final = 8

_Entry = tuple[time, Schedule]


def estimated_timer_end(device_clock: int | None, remaining: int | None) -> datetime | None:
    """The device clock plus `remaining` minutes: the earliest end `remaining` allows (it is rounded down).

    None without a timer (`remaining` None or 0) or without a device clock.
    """
    device_now = device_wall_clock(device_clock)
    if remaining is None or remaining <= 0 or device_now is None:
        return None
    return device_now + timedelta(minutes=remaining)


def preset_end(preset_timer: int | None, remaining: int | None, device_clock: int | None) -> datetime | None:
    """`presetTimer` as the running timer's end on the device's wall clock, when it agrees with the device clock.

    It must be within `TIMER_TOLERANCE` of the device clock plus `remaining` minutes. None when it is missing, 0, too
    far off, or there is no timer or device clock.
    """
    estimate = estimated_timer_end(device_clock, remaining)
    if estimate is None or preset_timer is None:
        return None
    exact = device_wall_clock(preset_timer)
    return exact if exact is not None and abs(exact - estimate) <= TIMER_TOLERANCE else None


def _entries(schedules: Sequence[Schedule]) -> list[_Entry] | None:
    """The enabled entries with their start; None unless every entry can be interpreted.

    An entry cannot be interpreted when its enabled flag is unknown, or when it is enabled without seven day flags or a
    naive start.
    """
    entries: list[_Entry] = []
    for schedule in schedules:
        if schedule.enabled is None:
            return None
        if not schedule.enabled:
            continue
        start = schedule.start
        if schedule.weekdays is None or start is None or start.tzinfo is not None:
            return None
        entries.append((start, schedule))
    return entries


def _in_force(entries: Sequence[_Entry], wall_time: datetime) -> Schedule | None:
    """The latest entry flagged for `wall_time`'s day starting at or before its minute; the first listed wins a tie."""
    day, minute = wall_time.date(), wall_time.replace(second=0, microsecond=0)
    applied: tuple[datetime, Schedule] | None = None
    for start, schedule in entries:
        begins = datetime.combine(day, start.replace(second=0, microsecond=0))
        # Only a later start replaces the entry kept, so the first listed wins a tie.
        if schedule.runs_on(day) and begins <= minute and (applied is None or begins > applied[0]):
            applied = (begins, schedule)
    return None if applied is None else applied[1]


def schedule_in_force(schedules: Sequence[Schedule], device_clock: int | None) -> Schedule | None:
    """The entry the firmware's executor applies at the device's current minute.

    That is today's latest enabled entry flagged for today starting at or before that minute (the first listed wins a
    tie). None when none has started today (yesterday's last one does not carry over midnight), without a device
    clock, or when an entry cannot be interpreted.
    """
    device_now = device_wall_clock(device_clock)
    if device_now is None:
        return None
    entries = _entries(schedules)
    return None if entries is None else _in_force(entries, device_now)


def next_event(
    schedules: Sequence[Schedule], device_clock: int | None, now: datetime, timer_end: datetime | None = None
) -> NextEvent | None:
    """The next schedule change; None unless every entry can be interpreted and the device clock agrees with `now`.

    `now` is the caller's current time, aware in its local zone; the event's `at` is the same wall time as an aware UTC
    instant. With `timer_end`, a running timer's end on the device's wall clock (`preset_end` or
    `estimated_timer_end`), the event is that end and what applies then.
    """
    device_now = device_wall_clock(device_clock)
    if device_now is None or clock_off(device_clock, now):
        return None
    entries = _entries(schedules)
    if entries is None:
        return None
    if timer_end is not None:
        if timer_end.tzinfo is not None:
            # An aware end is an instant: read it as the wall time it shows in `now`'s zone.
            timer_end = timer_end.astimezone(now.tzinfo).replace(tzinfo=None)
        return _timer_end_event(entries, timer_end, now)
    candidates: list[tuple[datetime, Schedule]] = []
    for start, schedule in entries:
        for offset in range(_LOOKAHEAD_DAYS + 1):
            day = device_now.date() + timedelta(days=offset)
            if not schedule.runs_on(day):
                continue
            candidate = datetime.combine(day, start)
            if candidate > device_now:
                candidates.append((candidate, schedule))
                break
    if not candidates:
        return None
    # The first entry wins a tie, as listed by the firmware (`min` keeps the first of equal keys).
    first, schedule = min(candidates, key=lambda candidate: candidate[0])
    # The device clock selects the occurrence; the event shows its scheduled wall time, as the Android app does.
    # Applying clock skew here could turn 04:30 into 04:29:59, displayed as 04:29.
    return _event(_instant(first, now), schedule)


def _timer_end_event(entries: Sequence[_Entry], end: datetime, now: datetime) -> NextEvent:
    """What the executor applies when the timer ends: the entry in force at that minute, or the firmware's defaults."""
    at = _instant(end, now)
    applied = _in_force(entries, end)
    if applied is None:
        return NextEvent(
            at=at, target_temp=DEFAULT_TARGET, source_code=DEFAULT_SOURCE, switch_over=False, timer_end=True
        )
    return _event(at, applied, timer_end=True)


def _event(at: datetime, schedule: Schedule, *, timer_end: bool = False) -> NextEvent:
    return NextEvent(
        at=at,
        target_temp=schedule.target_temp,
        source_code=schedule.source_code,
        switch_over=schedule.switch_over,
        weekdays=schedule.weekdays,
        timer_end=timer_end,
    )


def _instant(wall_time: datetime, now: datetime) -> datetime:
    """A device wall time as the instant it shows in `now`'s zone, in UTC."""
    return wall_time.replace(tzinfo=now.tzinfo).astimezone(UTC)
