"""Schedule calculations use the device's timezone-free clock (ported from the Home Assistant integration's tests)."""

from datetime import UTC, datetime, time, timedelta, timezone

import pytest

from pyezgeyser.clock import clock_off, device_wall_clock
from pyezgeyser.const import CLOCK_TOLERANCE, DEFAULT_SOURCE, DEFAULT_TARGET
from pyezgeyser.models import HeatingMode, NextEvent, Schedule
from pyezgeyser.schedule import (
    TIMER_TOLERANCE,
    estimated_timer_end,
    next_event,
    preset_end,
    schedule_in_force,
)

EVERY_DAY = (True,) * 7
NO_DAY = (False,) * 7
Days = tuple[bool, bool, bool, bool, bool, bool, bool]


def only(*indexes: int) -> Days:
    """Day flags with only the given Sunday-first indexes set (0 Sunday, 3 Wednesday, 6 Saturday)."""
    flags = [index in indexes for index in range(7)]
    return (flags[0], flags[1], flags[2], flags[3], flags[4], flags[5], flags[6])


def entry(
    start: str | time | None = "21:00",
    target: float | None = None,
    days: Days | None = EVERY_DAY,
    *,
    enabled: bool | None = True,
    repeats: bool | None = None,
    source: int | None = None,
    switch_over: bool | None = None,
    id: str = "",
) -> Schedule:
    return Schedule(
        id=id,
        enabled=enabled,
        repeats=repeats,
        start=time.fromisoformat(start) if isinstance(start, str) else start,
        weekdays=days,
        target_temp=target,
        source_code=source,
        switch_over=switch_over,
    )


def encode(wall_time: datetime) -> int:
    """A wall time as the firmware writes it: its fields read as UTC epoch seconds."""
    return int(wall_time.replace(tzinfo=UTC).timestamp())


def test_tolerances() -> None:
    assert timedelta(minutes=2) == TIMER_TOLERANCE == CLOCK_TOLERANCE


def test_device_wall_clock_and_sunday_first() -> None:
    zone = timezone(timedelta(hours=5))
    now = datetime(2026, 11, 11, 20, 0, tzinfo=zone)  # Wednesday
    encoded = int(datetime(2026, 11, 11, 20, 0, tzinfo=UTC).timestamp())
    schedule = entry("04:30", days=only(4), repeats=True)  # Thursday
    event = next_event([schedule], encoded, now)
    assert event is not None
    assert event.at == datetime(2026, 11, 11, 23, 30, tzinfo=UTC)
    assert next_event([schedule], encoded, now + timedelta(minutes=3)) is None


def test_disabled_invalid_and_one_off() -> None:
    now = datetime(2026, 11, 11, 20, tzinfo=UTC)
    encoded = int(now.timestamp())
    assert next_event([Schedule(enabled=False)], encoded, now) is None
    assert next_event([Schedule(enabled=True)], encoded, now) is None
    assert next_event([entry("21:00", repeats=False)], encoded, now) == NextEvent(
        at=now + timedelta(hours=1), target_temp=None, weekdays=EVERY_DAY
    )


def test_an_unknown_enabled_flag_or_an_aware_start_is_not_interpreted() -> None:
    now = datetime(2026, 11, 11, 20, tzinfo=UTC)
    encoded = int(now.timestamp())
    good = entry("21:00", 50)
    assert next_event([good], encoded, now) is not None
    # `isEnabled` missing or not a boolean: the parser leaves it None, and nothing is guessed.
    assert next_event([good, entry("22:00", enabled=None)], encoded, now) is None
    assert next_event([good, entry(time(22, 0, tzinfo=UTC))], encoded, now) is None
    # A disabled entry is never looked at, however malformed.
    assert next_event([good, Schedule(enabled=False, start=None, weekdays=None)], encoded, now) == next_event(
        [good], encoded, now
    )


def test_scheduled_target_and_tie() -> None:
    now = datetime(2026, 11, 11, 20, tzinfo=UTC)
    encoded = int(now.timestamp())

    def target(*entries: Schedule) -> tuple[datetime, float | None] | None:
        event = next_event(list(entries), encoded, now)
        return (event.at, event.target_temp) if event else None

    in_an_hour = now + timedelta(hours=1)
    assert target(entry("22:00", 50, source=1), entry("21:00", 60, source=1), entry("21:00", 55, source=1)) == (
        in_an_hour,
        60.0,
    )
    assert target(entry("21:00", 0, source=1)) == (in_an_hour, 0.0)
    # HA's raw `"value": true` target: the parser reads a boolean as no number, so the target is unknown.
    assert target(entry("21:00", None, source=1)) == (in_an_hour, None)


def test_next_event_reads_source_switch_over_and_days() -> None:
    now = datetime(2026, 11, 11, 20, tzinfo=UTC)
    days = only(0, 6)
    schedule = entry("21:00", 55, days, repeats=True, source=1, switch_over=True)
    # 2026-11-11 is a Wednesday, so the next Sunday-first match is Saturday the 14th.
    event = next_event([schedule], int(now.timestamp()), now)
    assert event == NextEvent(
        at=now + timedelta(days=3, hours=1), target_temp=55.0, source_code=1, switch_over=True, weekdays=days
    )
    assert event is not None
    assert event.mode is HeatingMode.GAS_WITH_BACKUP
    assert not event.heating_off
    # HA's raw `switchOver: 2` and `source: 1.5`: the parser leaves both None, and so does the event.
    schedule = entry("21:00", None, days, repeats=True)
    event = next_event([schedule], int(now.timestamp()), now)
    assert event is not None
    assert (event.target_temp, event.source_code, event.switch_over) == (None, None, None)
    assert event.mode is None


def test_clock_off_compares_the_wall_clocks_with_two_minutes_tolerance() -> None:
    now = datetime(2026, 11, 11, 20, 0, tzinfo=timezone(timedelta(hours=5)))
    encoded = int(datetime(2026, 11, 11, 20, 0, tzinfo=UTC).timestamp())
    assert clock_off(encoded, now) is False
    assert clock_off(encoded + 120, now) is False
    assert clock_off(encoded - 120, now) is False
    assert clock_off(encoded + 121, now) is True
    assert clock_off(encoded - 121, now) is True
    # Read as an instant, the same clock would be five hours off.
    assert clock_off(int(now.timestamp()), now) is True
    assert clock_off(0, now) is None
    assert clock_off(None, now) is None
    assert device_wall_clock(encoded) == datetime(2026, 11, 11, 20, 0)


@pytest.mark.parametrize("skew_seconds", [-120, -60, -1, 0, 1, 30, 60, 120])
@pytest.mark.parametrize("start", ["04:30", "00:00"])
def test_next_event_preserves_scheduled_time_with_clock_skew(skew_seconds: int, start: str) -> None:
    zone = timezone(timedelta(hours=5))
    now = datetime(2026, 11, 11, 20, tzinfo=zone)
    encoded = int(now.replace(tzinfo=UTC).timestamp()) + skew_seconds

    event = next_event([entry(start, repeats=False)], encoded, now)

    assert event is not None
    hour, minute = map(int, start.split(":"))
    expected = datetime(2026, 11, 12, hour, minute, tzinfo=zone)
    assert event.at == expected.astimezone(UTC)
    assert event.at.astimezone(zone).strftime("%H:%M:%S") == f"{start}:00"


def test_device_clock_still_selects_the_next_occurrence() -> None:
    zone = timezone(timedelta(hours=5))
    now = datetime(2026, 11, 12, 4, 29, 50, tzinfo=zone)
    encoded = int(now.replace(tzinfo=UTC).timestamp()) + 20

    event = next_event([entry("04:30", repeats=False)], encoded, now)

    assert event is not None
    assert event.at == datetime(2026, 11, 13, 4, 30, tzinfo=zone).astimezone(UTC)


def test_an_entry_runs_on_its_flagged_days_whether_or_not_it_repeats() -> None:
    # Wednesday 2026-11-11 20:00; the firmware checks only the day flags (Sunday first), as the Android app does.
    now = datetime(2026, 11, 11, 20, tzinfo=UTC)
    encoded = int(now.timestamp())
    friday = only(5)

    event = next_event([entry("21:00", days=friday, repeats=False)], encoded, now)
    assert event is not None
    assert event.at == datetime(2026, 11, 13, 21, tzinfo=UTC)
    assert event.weekdays == friday
    # No day set: it never runs. Flags missing or malformed (the parser leaves them None): no event at all.
    assert next_event([entry("21:00", days=NO_DAY, repeats=False)], encoded, now) is None
    assert next_event([entry("21:00", days=None, repeats=False)], encoded, now) is None
    assert next_event([entry("21:00", days=None, repeats=True)], encoded, now) is None


# Further cases from the Android app's NextScheduleCalculatorTest. Tuesday 2026-11-10 12:00, device and caller alike.
TUESDAY_NOON = datetime(2026, 11, 10, 12, tzinfo=UTC)


def _next_at(schedules: list[Schedule], now: datetime = TUESDAY_NOON) -> datetime | None:
    event = next_event(schedules, int(now.timestamp()), now)
    return None if event is None else event.at.replace(tzinfo=None)


def test_later_today_tomorrow_and_the_same_weekday_next_week() -> None:
    assert _next_at([entry("18:30")]) == datetime(2026, 11, 10, 18, 30)
    assert _next_at([entry("09:00")]) == datetime(2026, 11, 11, 9, 0)
    # Tuesday only, already past today: next Tuesday.
    assert _next_at([entry("09:00", days=only(2))]) == datetime(2026, 11, 17, 9, 0)
    # From Saturday into Sunday.
    saturday_night = datetime(2026, 11, 14, 22, tzinfo=UTC)
    assert _next_at([entry("06:00", days=only(0))], saturday_night) == datetime(2026, 11, 15, 6, 0)
    # A Sunday flag fires on a Sunday still ahead today.
    sunday_morning = datetime(2026, 11, 15, 5, tzinfo=UTC)
    assert _next_at([entry("06:00", days=only(0))], sunday_morning) == datetime(2026, 11, 15, 6, 0)


@pytest.mark.parametrize(
    ("index", "day"),
    [(0, 15), (1, 16), (2, 17), (3, 11), (4, 12), (5, 13), (6, 14)],  # Sunday first; Tuesday 12:00 already passed.
)
def test_every_weekday_flag_is_that_day_with_sunday_at_index_0(index: int, day: int) -> None:
    assert _next_at([entry("09:00", days=only(index))]) == datetime(2026, 11, day, 9, 0)


def test_equal_to_now_is_not_next_and_midnight_just_after_midnight_is_a_day_away() -> None:
    assert _next_at([entry("12:00")]) == datetime(2026, 11, 11, 12, 0)
    just_after_midnight = datetime(2026, 11, 10, 0, 0, 30, tzinfo=UTC)
    assert _next_at([entry("00:00")], just_after_midnight) == datetime(2026, 11, 11, 0, 0)


def test_the_earliest_wins_regardless_of_order_and_disabled_entries_are_skipped() -> None:
    assert _next_at([entry("20:00"), entry("14:00"), entry("18:00")]) == datetime(2026, 11, 10, 14, 0)
    assert _next_at([entry("13:00", enabled=False), entry("15:00")]) == datetime(2026, 11, 10, 15, 0)
    assert _next_at([]) is None
    assert _next_at([entry("13:00", enabled=False)]) is None


def test_a_tie_on_the_same_instant_goes_to_the_first_listed() -> None:
    event = next_event([entry("18:30", 45), entry("18:30", 55)], int(TUESDAY_NOON.timestamp()), TUESDAY_NOON)
    assert event is not None
    assert event.target_temp == 45.0


def test_no_event_without_a_device_clock_or_with_the_clock_off() -> None:
    assert next_event([entry("18:30")], None, TUESDAY_NOON) is None
    assert next_event([entry("18:30")], 0, TUESDAY_NOON) is None
    assert next_event([entry("18:30")], int(TUESDAY_NOON.timestamp()) + 121, TUESDAY_NOON) is None


def test_the_fixture_entry_runs_at_0430_at_50_degrees_whatever_the_callers_zone() -> None:
    schedule = entry("04:30", 50, repeats=True, source=1, switch_over=False)
    zone = timezone(timedelta(hours=5))
    now = datetime(2026, 11, 10, 16, 50, tzinfo=zone)
    event = next_event([schedule], encode(now), now)
    assert event is not None
    assert event.at.astimezone(zone) == datetime(2026, 11, 11, 4, 30, tzinfo=zone)
    assert (event.target_temp, event.mode) == (50.0, HeatingMode.GAS_ONLY)


# Timer ends. Wednesday 2026-11-11 20:00 on the device, which agrees with the caller (UTC here).
NOW = datetime(2026, 11, 11, 20, tzinfo=UTC)
CLOCK = int(NOW.timestamp())
DEFAULTS = (0.0, 1, False, None)


def _at_end(schedules: list[Schedule], end: datetime) -> NextEvent | None:
    return next_event(schedules, CLOCK, NOW, end.replace(tzinfo=None))


def _settings(event: NextEvent | None) -> tuple[object, ...] | None:
    return None if event is None else (event.target_temp, event.source_code, event.switch_over, event.weekdays)


def test_the_defaults_are_the_firmwares() -> None:
    assert DEFAULTS[:2] == (DEFAULT_TARGET, DEFAULT_SOURCE)


def test_a_timer_ends_with_the_latest_entry_at_or_before_its_end_that_day() -> None:
    end = datetime(2026, 11, 11, 21, 30, 40, tzinfo=UTC)
    schedules = [
        entry("06:00", 40, source=2, switch_over=False),
        entry("21:30", 50, source=1, switch_over=True),
        # Later than the end's minute, so not yet applied; the next event is the end, never this entry.
        entry("21:31", 60),
        entry("18:00", 45),
    ]
    event = _at_end(schedules, end)
    assert event == NextEvent(
        at=end, target_temp=50.0, source_code=1, switch_over=True, weekdays=EVERY_DAY, timer_end=True
    )
    # The end keeps its seconds: it is the geyser's own expiry.
    assert event.at == end
    # Without an entry by then, the firmware's defaults: heating off, gas, no switch-over, no days.
    assert _settings(_at_end([entry("21:31", 60)], end)) == DEFAULTS
    assert _settings(_at_end([], end)) == DEFAULTS
    defaults = _at_end([], end)
    assert defaults is not None
    assert defaults.timer_end is True
    assert defaults.heating_off
    assert defaults.mode is HeatingMode.GAS_ONLY
    # A normal next event is not a timer end.
    normal = next_event(schedules, CLOCK, NOW)
    assert normal is not None
    assert normal.timer_end is False


def test_a_timer_end_given_as_an_aware_time_is_read_in_the_zone_of_now() -> None:
    end = datetime(2026, 11, 11, 21, 30, 40)
    schedules = [entry("21:30", 50)]
    # 02:30:40 the next day at UTC+5 is 21:30:40 in NOW's zone (UTC).
    aware = datetime(2026, 11, 12, 2, 30, 40, tzinfo=timezone(timedelta(hours=5)))
    assert next_event(schedules, CLOCK, NOW, aware) == _at_end(schedules, end)


def test_a_timer_ending_after_midnight_applies_only_that_days_entries() -> None:
    end = datetime(2026, 11, 12, 0, 20, tzinfo=UTC)  # Thursday
    thursday = only(4)
    wednesday = only(3)
    # Wednesday's 23:00 entry does not carry over midnight, and Thursday's 06:00 one has not started.
    assert _settings(_at_end([entry("23:00", 55), entry("06:00", 50, days=thursday)], end)) == DEFAULTS
    assert _settings(_at_end([entry("00:10", 50, days=wednesday)], end)) == DEFAULTS
    event = _at_end([entry("23:00", 55), entry("00:10", 50, days=thursday)], end)
    assert _settings(event) == (50.0, None, None, thursday)
    assert event is not None
    assert event.at == end


def test_a_timer_end_reports_actions_an_entry_leaves_out_as_unknown_and_keeps_the_first_of_a_tie() -> None:
    end = datetime(2026, 11, 11, 22, 0, tzinfo=UTC)
    # Only a source: target and switch-over stay as they were, so they are unknown.
    assert _settings(_at_end([entry("21:00", source=2)], end)) == (None, 2, None, EVERY_DAY)
    # A tie keeps the first listed, whatever their order otherwise.
    tie = [entry("21:00", 45), entry("20:00", 60), entry("21:00", 55)]
    settings = _settings(_at_end(tie, end))
    assert settings is not None
    assert settings[0] == 45.0
    # Heating off by schedule.
    settings = _settings(_at_end([entry("21:00", 0)], end))
    assert settings is not None
    assert settings[0] == 0.0


def test_an_entry_starting_in_the_ends_minute_applies_and_a_tie_there_keeps_the_first() -> None:
    end = datetime(2026, 11, 11, 21, 45, 59, tzinfo=UTC)
    assert _settings(_at_end([entry("21:45", 45), entry("21:45", 55)], end)) == (45.0, None, None, EVERY_DAY)
    # Disabled entries and other weekdays do not count.
    assert _settings(_at_end([entry("21:00", 45, enabled=False), entry("21:00", 55, days=only(1))], end)) == DEFAULTS


def test_a_timer_end_is_unknown_with_the_clock_off_or_a_schedule_that_cannot_be_read() -> None:
    end = datetime(2026, 11, 11, 22, 0, tzinfo=UTC)
    assert next_event([], CLOCK + 180, NOW, end.replace(tzinfo=None)) is None
    assert next_event([], 0, NOW, end.replace(tzinfo=None)) is None
    assert _at_end([entry("21:00", 50), entry("21:00", days=None)], end) is None
    assert _at_end([entry("21:00", 50), entry(None)], end) is None


def test_preset_end_is_the_timers_expiry_only_when_it_agrees_with_remaining() -> None:
    expiry = CLOCK + 29 * 60 + 13
    assert preset_end(expiry, 29, CLOCK) == datetime(2026, 11, 11, 20, 29, 13)
    # `remaining` stays 1 under a minute, and agrees within two minutes either way.
    assert preset_end(CLOCK + 20, 1, CLOCK) == datetime(2026, 11, 11, 20, 0, 20)
    assert preset_end(CLOCK + 29 * 60 + 120, 29, CLOCK) is not None
    assert preset_end(CLOCK + 29 * 60 + 121, 29, CLOCK) is None
    assert preset_end(CLOCK + 26 * 60, 29, CLOCK) is None
    # Missing, 0, no timer, or no device clock.
    assert preset_end(None, 29, CLOCK) is None
    assert preset_end(0, 29, CLOCK) is None
    assert preset_end(expiry, 0, CLOCK) is None
    assert preset_end(expiry, None, CLOCK) is None
    assert preset_end(expiry, 29, 0) is None
    assert preset_end(expiry, 29, None) is None
    # An expiry more than 7 days ahead (`timer` 0) is still the end.
    far = CLOCK + 8 * 86400
    assert preset_end(far, 8 * 1440, CLOCK) == datetime(2026, 11, 19, 20, 0)


def test_estimated_timer_end_is_the_device_clock_plus_remaining_minutes() -> None:
    assert estimated_timer_end(CLOCK, 29) == datetime(2026, 11, 11, 20, 29)
    assert estimated_timer_end(CLOCK, 1) == datetime(2026, 11, 11, 20, 1)
    assert estimated_timer_end(CLOCK, 0) is None
    assert estimated_timer_end(CLOCK, -1) is None
    assert estimated_timer_end(CLOCK, None) is None
    assert estimated_timer_end(0, 29) is None
    assert estimated_timer_end(None, 29) is None
    # It feeds `next_event` like an exact end.
    event = next_event([entry("20:15", 50)], CLOCK, NOW, estimated_timer_end(CLOCK, 29))
    assert event == NextEvent(
        at=datetime(2026, 11, 11, 20, 29, tzinfo=UTC), target_temp=50.0, weekdays=EVERY_DAY, timer_end=True
    )


# The entry in force (Android's NextScheduleCalculator.inForce). Tuesday 2026-11-10 12:00 on the device.
def _in_force(schedules: list[Schedule], at: datetime = datetime(2026, 11, 10, 12)) -> str | None:
    schedule = schedule_in_force(schedules, encode(at))
    return None if schedule is None else schedule.id


def test_the_latest_entry_started_today_is_in_force() -> None:
    schedules = [entry("06:00", id="a"), entry("11:30", id="b"), entry("18:30", id="c")]
    assert _in_force(schedules) == "b"
    assert _in_force(list(reversed(schedules))) == "b"


def test_an_entry_starting_this_minute_is_already_in_force() -> None:
    assert _in_force([entry("12:00", id="a")], datetime(2026, 11, 10, 12, 0, 30)) == "a"
    assert _in_force([entry("12:01", id="a")], datetime(2026, 11, 10, 12, 0, 59)) is None


def test_yesterdays_last_entry_is_not_carried_over_midnight() -> None:
    assert _in_force([entry("18:30", id="a")], datetime(2026, 11, 10, 5, 0)) is None


def test_disabled_entries_and_other_weekdays_are_never_in_force() -> None:
    assert _in_force([entry("06:00", id="off", enabled=False), entry("07:00", id="monday", days=only(1))]) is None
    assert _in_force([entry("06:00", id="tuesday", days=only(2))]) == "tuesday"
    assert _in_force([entry("06:00", id="none", days=NO_DAY)]) is None
    assert _in_force([]) is None


def test_a_tie_keeps_the_entry_listed_first_and_no_clock_means_none() -> None:
    assert _in_force([entry("09:00", id="a"), entry("09:00", id="b")]) == "a"
    assert schedule_in_force([entry("09:00", id="a")], 0) is None
    assert schedule_in_force([entry("09:00", id="a")], None) is None


def test_nothing_is_in_force_while_an_entry_cannot_be_interpreted() -> None:
    # Unlike the Android app, which skips such an entry: it could be the one in force.
    good = entry("09:00", id="a")
    assert _in_force([good, entry(None, id="unknown")]) is None
    assert _in_force([good, entry("10:00", id="days", days=None)]) is None
    assert _in_force([good, entry("10:00", id="flag", enabled=None)]) is None
    assert _in_force([good, Schedule(id="off", enabled=False)]) == "a"
