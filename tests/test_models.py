"""The models' own logic: enums, derived properties and the timer request's validation."""

import dataclasses
from datetime import UTC, date, datetime
import itertools

import pytest

from pyezgeyser.const import TIMER_MINUTES, TIMER_TEMPERATURES
from pyezgeyser.models import (
    CloudStatus,
    Diagnostics,
    HeatingActivity,
    HeatingMode,
    HeatingSource,
    LiveData,
    NextEvent,
    QuickStatus,
    Schedule,
    TankSensor,
    TemperaturePreset,
    TimerRequest,
    WifiLevel,
    WifiStatus,
    heating_activity,
)

CLOCK = int(datetime(2026, 11, 11, 20, 0, tzinfo=UTC).timestamp())  # Wednesday 20:00 on the device's wall clock


# HeatingSource and HeatingMode


@pytest.mark.parametrize(
    ("code", "expected"),
    [(1, HeatingSource.GAS), (2, HeatingSource.ELECTRIC), (3, HeatingSource.HYBRID), (0, None), (4, None), (-1, None)],
)
def test_heating_source_from_code(code: int, expected: HeatingSource | None) -> None:
    assert HeatingSource.from_code(code) is expected


def test_heating_source_from_no_code() -> None:
    assert HeatingSource.from_code(None) is None


@pytest.mark.parametrize(
    ("source", "switch_over", "expected"),
    [
        (1, False, HeatingMode.GAS_ONLY),
        (1, True, HeatingMode.GAS_WITH_BACKUP),
        (1, None, HeatingMode.GAS_ONLY),
        (2, False, HeatingMode.ELECTRIC_ONLY),
        (2, True, HeatingMode.ELECTRIC_WITH_BACKUP),
        (2, None, HeatingMode.ELECTRIC_ONLY),
        (3, False, HeatingMode.HYBRID),
        (3, True, HeatingMode.HYBRID),
        (3, None, HeatingMode.HYBRID),
        (0, False, None),
        (0, True, None),
        (7, True, None),
        (None, True, None),
        (None, None, None),
    ],
)
def test_heating_mode_of(source: int | None, switch_over: bool | None, expected: HeatingMode | None) -> None:
    assert HeatingMode.of(source, switch_over) is expected


@pytest.mark.parametrize(
    ("mode", "source", "switch_over"),
    [
        (HeatingMode.GAS_ONLY, HeatingSource.GAS, False),
        (HeatingMode.GAS_WITH_BACKUP, HeatingSource.GAS, True),
        (HeatingMode.ELECTRIC_ONLY, HeatingSource.ELECTRIC, False),
        (HeatingMode.ELECTRIC_WITH_BACKUP, HeatingSource.ELECTRIC, True),
        (HeatingMode.HYBRID, HeatingSource.HYBRID, False),
    ],
)
def test_heating_mode_source_and_switch_over_round_trip(
    mode: HeatingMode, source: HeatingSource, switch_over: bool
) -> None:
    assert mode.source is source
    assert mode.switch_over is switch_over
    assert HeatingMode.of(int(mode.source), mode.switch_over) is mode


def test_heating_mode_values_are_stable_strings() -> None:
    assert [mode.value for mode in HeatingMode] == [
        "gas_only",
        "gas_backup",
        "electric_only",
        "electric_backup",
        "hybrid",
    ]
    assert HeatingMode("gas_only") is HeatingMode.GAS_ONLY


# TemperaturePreset


@pytest.mark.parametrize(
    ("celsius", "expected"),
    [
        (30, TemperaturePreset.LUKEWARM),
        (35, TemperaturePreset.WARM),
        (40, TemperaturePreset.COMFORTABLE),
        (45, TemperaturePreset.HOT),
        (50, TemperaturePreset.VERY_HOT),
        (55, TemperaturePreset.MAXIMUM),
        (45.0, TemperaturePreset.HOT),
        (45.5, None),
        (0, None),
        (25, None),
        (60, None),
        (-30, None),
        (float("nan"), None),
        (float("inf"), None),
        (None, None),
    ],
)
def test_temperature_preset_of(celsius: float | None, expected: TemperaturePreset | None) -> None:
    assert TemperaturePreset.of(celsius) is expected


def test_temperature_presets_are_the_timer_grid() -> None:
    assert tuple(int(preset) for preset in TemperaturePreset) == TIMER_TEMPERATURES


# WifiLevel


@pytest.mark.parametrize(
    ("rssi", "expected"),
    [
        (-1, WifiLevel.EXCELLENT),
        (-30, WifiLevel.EXCELLENT),
        (-50, WifiLevel.EXCELLENT),
        (-51, WifiLevel.GOOD),
        (-60, WifiLevel.GOOD),
        (-61, WifiLevel.FAIR),
        (-70, WifiLevel.FAIR),
        (-71, WifiLevel.WEAK),
        (-80, WifiLevel.WEAK),
        (-81, WifiLevel.VERY_WEAK),
        (-100, WifiLevel.VERY_WEAK),
        (0, None),
        (5, None),
        (None, None),
    ],
)
def test_wifi_level_bands(rssi: int | None, expected: WifiLevel | None) -> None:
    assert WifiLevel.of(rssi) is expected


# heating_activity: both flames or either element is heating; exactly one flame and no element is a flame detected.


@pytest.mark.parametrize(
    ("burner1", "burner2", "element1", "element2"), list(itertools.product((False, True), repeat=4))
)
def test_heating_activity_truth_table(burner1: bool, burner2: bool, element1: bool, element2: bool) -> None:
    if element1 or element2 or (burner1 and burner2):
        expected = HeatingActivity.HEATING
    elif burner1 or burner2:
        expected = HeatingActivity.FLAME_DETECTED
    else:
        expected = HeatingActivity.IDLE
    assert heating_activity(burner1, burner2, element1, element2) is expected


def test_heating_activity_named_rows() -> None:
    assert heating_activity(False, False, False, False) is HeatingActivity.IDLE
    assert heating_activity(True, False, False, False) is HeatingActivity.FLAME_DETECTED
    assert heating_activity(False, True, False, False) is HeatingActivity.FLAME_DETECTED
    assert heating_activity(True, True, False, False) is HeatingActivity.HEATING
    assert heating_activity(False, False, True, False) is HeatingActivity.HEATING
    assert heating_activity(False, False, False, True) is HeatingActivity.HEATING
    assert heating_activity(True, False, True, False) is HeatingActivity.HEATING


# TimerRequest


@pytest.mark.parametrize("temperature", [0, *TIMER_TEMPERATURES])
@pytest.mark.parametrize("minutes", TIMER_MINUTES)
def test_timer_request_accepts_the_firmware_grid(temperature: int, minutes: int) -> None:
    request = TimerRequest(temperature, minutes, HeatingMode.GAS_ONLY)
    assert (request.temperature, request.minutes) == (temperature, minutes)


@pytest.mark.parametrize("temperature", [-5, 5, 25, 32, 60, 100, True, False, 45.0, "45", None])
def test_timer_request_refuses_other_temperatures(temperature: object) -> None:
    with pytest.raises(ValueError, match="temperature"):
        TimerRequest(temperature, 60, HeatingMode.GAS_ONLY)  # type: ignore[arg-type]


@pytest.mark.parametrize("minutes", [0, -30, 15, 45, 210, 240, True, 60.0, "60", None])
def test_timer_request_refuses_other_durations(minutes: object) -> None:
    with pytest.raises(ValueError, match="minutes"):
        TimerRequest(45, minutes, HeatingMode.GAS_ONLY)  # type: ignore[arg-type]


@pytest.mark.parametrize("mode", ["gas_only", 1, None, HeatingSource.GAS])
def test_timer_request_refuses_a_mode_that_is_not_a_heating_mode(mode: object) -> None:
    with pytest.raises(ValueError, match="mode"):
        TimerRequest(45, 60, mode)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("mode", "source", "switchover"),
    [
        (HeatingMode.GAS_ONLY, "1", "0"),
        (HeatingMode.GAS_WITH_BACKUP, "1", "1"),
        (HeatingMode.ELECTRIC_ONLY, "2", "0"),
        (HeatingMode.ELECTRIC_WITH_BACKUP, "2", "1"),
        (HeatingMode.HYBRID, "3", "0"),
    ],
)
def test_timer_request_form(mode: HeatingMode, source: str, switchover: str) -> None:
    assert TimerRequest(45, 60, mode).form() == {
        "temp": "45",
        "timer": "60",
        "source": source,
        "switchover": switchover,
    }


def test_timer_request_form_of_an_off_timer_and_a_preset() -> None:
    assert TimerRequest(0, 30, HeatingMode.HYBRID).form() == {
        "temp": "0",
        "timer": "30",
        "source": "3",
        "switchover": "0",
    }
    request = TimerRequest.preset(TemperaturePreset.MAXIMUM, 180, HeatingMode.ELECTRIC_WITH_BACKUP)
    assert request == TimerRequest(55, 180, HeatingMode.ELECTRIC_WITH_BACKUP)
    assert type(request.temperature) is int
    assert request.form()["temp"] == "55"


def test_timer_request_is_frozen_and_lists_its_grid() -> None:
    request = TimerRequest(45, 60, HeatingMode.GAS_ONLY)
    with pytest.raises(dataclasses.FrozenInstanceError):
        request.minutes = 90  # type: ignore[misc]
    assert TimerRequest.TEMPERATURES == TIMER_TEMPERATURES
    assert TimerRequest.MINUTES == TIMER_MINUTES


# QuickStatus


def quick_status(**changes: object) -> QuickStatus:
    fields: dict[str, object] = {
        "top": 48.5,
        "top_ok": True,
        "bottom": 41.0,
        "bottom_ok": True,
        "target_temp": 50.0,
        "burner1": False,
        "burner2": False,
        "element1": False,
        "element2": False,
        "source_code": 1,
        "boost": False,
    }
    return QuickStatus(**{**fields, **changes})  # type: ignore[arg-type]


def test_quick_status_optional_fields_default_to_none() -> None:
    status = quick_status()
    assert (status.vacation, status.current_temp, status.main_sensor, status.timer_active, status.remaining) == (
        None,
        None,
        None,
        None,
        None,
    )
    assert (status.rssi, status.cloud_connected, status.gas, status.load_shedding_minutes) == (None, None, None, None)
    assert (status.hardware, status.device_clock) == (None, None)
    assert status.raw == {}


def test_quick_status_source() -> None:
    assert quick_status(source_code=2).source is HeatingSource.ELECTRIC
    assert quick_status(source_code=9).source is None


def test_quick_status_temperatures_only_while_their_sensor_is_valid() -> None:
    status = quick_status(top=-273.0, top_ok=False, main_sensor=TankSensor.BOTTOM)
    assert (status.top_temperature, status.bottom_temperature) == (None, 41.0)
    status = quick_status(bottom_ok=False)
    assert (status.top_temperature, status.bottom_temperature) == (48.5, None)


def test_quick_status_activity_and_heating() -> None:
    assert quick_status().activity is HeatingActivity.IDLE
    assert quick_status().heating is False
    assert quick_status(burner1=True).activity is HeatingActivity.FLAME_DETECTED
    assert quick_status(burner1=True).heating is False
    assert quick_status(burner1=True, burner2=True).heating is True
    assert quick_status(element1=True).activity is HeatingActivity.HEATING


def test_quick_status_load_shedding_is_the_inverse_of_gas() -> None:
    assert quick_status(gas=False, load_shedding_minutes=7).load_shedding is True
    assert quick_status(gas=True, load_shedding_minutes=0).load_shedding is False
    assert quick_status().load_shedding is None


def test_quick_status_wifi_level_and_device_time() -> None:
    assert quick_status(rssi=-55).wifi_level is WifiLevel.GOOD
    assert quick_status().wifi_level is None
    assert quick_status(device_clock=CLOCK).device_time == datetime(2026, 11, 11, 20, 0)
    assert quick_status().device_time is None
    assert quick_status(device_clock=0).device_time is None


def test_raw_is_kept_but_not_compared_or_shown() -> None:
    with_raw = quick_status(raw={"extra": 1})
    assert with_raw == quick_status()
    assert with_raw.raw["extra"] == 1
    assert "extra" not in repr(with_raw)


# LiveData


def test_live_data_defaults() -> None:
    live = LiveData()
    assert (live.temperature, live.target_temp, live.boost, live.vacation) == (0.0, 0.0, False, False)
    assert (live.source_code, live.preset_timer, live.remaining, live.device_clock) == (0, 0, 0, None)
    assert live.mode is None
    assert live.preset_mode is None
    assert live.preset_end is None
    assert live.device_time is None


def test_live_data_mode_and_preset_mode() -> None:
    live = LiveData(source_code=2, switch_over=True, preset_source_code=1, preset_switch_over=False, remaining=25)
    assert live.mode is HeatingMode.ELECTRIC_WITH_BACKUP
    assert live.preset_mode is HeatingMode.GAS_ONLY
    # Without a timer, the firmware's leftover preset source (3) is no mode.
    assert LiveData(source_code=1, preset_source_code=3, remaining=0).preset_mode is None


def test_live_data_preset_end_and_device_time() -> None:
    live = LiveData(preset_timer=CLOCK + 25 * 60, remaining=25, device_clock=CLOCK)
    assert live.preset_end == datetime(2026, 11, 11, 20, 25)
    assert live.device_time == datetime(2026, 11, 11, 20, 0)


# Diagnostics


def test_diagnostics_derived_properties() -> None:
    diagnostics = Diagnostics(firmware_version="1.4.0", source_code=3, preset_timer=CLOCK)
    assert diagnostics.source is HeatingSource.HYBRID
    assert diagnostics.firmware_supported is True
    assert diagnostics.preset_end == datetime(2026, 11, 11, 20, 0)
    blank = Diagnostics()
    assert (blank.source, blank.firmware_supported, blank.preset_end) == (None, False, None)
    assert blank.gas is True
    assert Diagnostics(firmware_version="1.5.0").firmware_supported is False


# The smaller reads


def test_wifi_status_level_and_cloud_status_registered() -> None:
    assert WifiStatus(connected=True, mode="sta", ssid="HomeWiFi", rssi=-72).wifi_level is WifiLevel.WEAK
    assert WifiStatus(connected=False, mode="ap", ssid="").wifi_level is None
    assert CloudStatus(state="registered").registered is True
    assert CloudStatus(state="unregistered").registered is False


# Schedule and NextEvent


@pytest.mark.parametrize(
    ("index", "day"),
    [
        (0, date(2026, 11, 15)),  # Sunday
        (1, date(2026, 11, 16)),  # Monday
        (2, date(2026, 11, 10)),  # Tuesday
        (3, date(2026, 11, 11)),  # Wednesday
        (4, date(2026, 11, 12)),  # Thursday
        (5, date(2026, 11, 13)),  # Friday
        (6, date(2026, 11, 14)),  # Saturday
    ],
)
def test_schedule_runs_on_is_sunday_first(index: int, day: date) -> None:
    flags = [False] * 7
    flags[index] = True
    schedule = Schedule(weekdays=(flags[0], flags[1], flags[2], flags[3], flags[4], flags[5], flags[6]))
    week = [date(2026, 11, 15 + offset) for offset in range(7)]  # Sunday to Saturday
    assert [schedule.runs_on(other) for other in week] == [other.weekday() == day.weekday() for other in week]
    assert schedule.runs_on(day)


def test_schedule_runs_on_no_day_without_flags() -> None:
    assert Schedule().runs_on(date(2026, 11, 11)) is False
    assert Schedule(weekdays=(False,) * 7).runs_on(date(2026, 11, 11)) is False
    assert Schedule(weekdays=(True,) * 7).runs_on(date(2026, 11, 11)) is True


def test_schedule_mode() -> None:
    assert Schedule(source_code=2, switch_over=True).mode is HeatingMode.ELECTRIC_WITH_BACKUP
    assert Schedule(source_code=1).mode is HeatingMode.GAS_ONLY
    assert Schedule().mode is None


def test_next_event_mode_and_heating_off() -> None:
    at = datetime(2026, 11, 11, 21, tzinfo=UTC)
    assert NextEvent(at=at, target_temp=0.0, source_code=1, switch_over=False).heating_off is True
    assert NextEvent(at=at, target_temp=-1.0).heating_off is True
    assert NextEvent(at=at, target_temp=50.0).heating_off is False
    assert NextEvent(at=at, target_temp=None).heating_off is None
    assert NextEvent(at=at, target_temp=50.0, source_code=3).mode is HeatingMode.HYBRID
    assert NextEvent(at=at, target_temp=50.0).mode is None
    assert NextEvent(at=at, target_temp=50.0).timer_end is False
