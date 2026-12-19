"""What the geyser reports, as typed, immutable values, and the controls' request type.

Field names are this library's own; each docstring names the firmware key. Every model keeps the decoded JSON body in
`raw` (excluded from comparison and repr) so fields this library does not model are still reachable, except the
`/wifiData` password, which is removed before any model is built.

Parsing lives in `pyezgeyser.parsing`; these classes do no I/O.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, time
from enum import IntEnum, StrEnum
from typing import Any, Self

from .clock import device_wall_clock
from .const import KNOWN_FIRMWARE, TIMER_MINUTES, TIMER_OFF_TEMPERATURE, TIMER_TEMPERATURES


def _raw() -> Any:
    return field(default_factory=dict, compare=False, repr=False)


class HeatingSource(IntEnum):
    """The firmware's source code: what the control loops follow. Any other code switches both loops off."""

    GAS = 1
    ELECTRIC = 2
    HYBRID = 3
    """Gas and electric together ("Both together" in the apps)."""

    @classmethod
    def from_code(cls, code: int | None) -> HeatingSource | None:
        """The source for `code`, or None for a code (or no code) this library does not know."""
        try:
            return None if code is None else cls(code)
        except ValueError:
            return None


class HeatingMode(StrEnum):
    """The source and the switch-over flag as the one choice they are: five distinct behaviours.

    - `GAS_WITH_BACKUP` heats with gas and moves to electric while ignition has failed and mains is present.
    - `ELECTRIC_WITH_BACKUP` heats with electric and moves to gas while mains is absent.
    - `HYBRID` runs both loops together; switch-over never acts on it, so it is written off.
    """

    GAS_ONLY = "gas_only"
    GAS_WITH_BACKUP = "gas_backup"
    ELECTRIC_ONLY = "electric_only"
    ELECTRIC_WITH_BACKUP = "electric_backup"
    HYBRID = "hybrid"

    @property
    def source(self) -> HeatingSource:
        """The source code this mode writes."""
        return _MODE_SOURCE[self]

    @property
    def switch_over(self) -> bool:
        """The switch-over flag this mode writes."""
        return self in (HeatingMode.GAS_WITH_BACKUP, HeatingMode.ELECTRIC_WITH_BACKUP)

    @classmethod
    def of(cls, source: int | None, switch_over: bool | None) -> HeatingMode | None:
        """The mode a configured source and switch-over pair stands for; None for an unknown source.

        Use it for configured pairs (a schedule entry, the preset timer, `/liveData`'s selection). A live `source`
        (`/quickStatus`, `/data`) is the effective one, which switch-over may have replaced. An unlisted switch-over
        (None) reads as off, like the firmware's defaults.
        """
        match HeatingSource.from_code(source):
            case HeatingSource.GAS:
                return cls.GAS_WITH_BACKUP if switch_over else cls.GAS_ONLY
            case HeatingSource.ELECTRIC:
                return cls.ELECTRIC_WITH_BACKUP if switch_over else cls.ELECTRIC_ONLY
            case HeatingSource.HYBRID:
                return cls.HYBRID
            case _:
                return None


_MODE_SOURCE: dict[HeatingMode, HeatingSource] = {
    HeatingMode.GAS_ONLY: HeatingSource.GAS,
    HeatingMode.GAS_WITH_BACKUP: HeatingSource.GAS,
    HeatingMode.ELECTRIC_ONLY: HeatingSource.ELECTRIC,
    HeatingMode.ELECTRIC_WITH_BACKUP: HeatingSource.ELECTRIC,
    HeatingMode.HYBRID: HeatingSource.HYBRID,
}


class TemperaturePreset(IntEnum):
    """The firmware's timer targets in °C. The names are the apps' own; the firmware stores numbers only."""

    LUKEWARM = 30
    WARM = 35
    COMFORTABLE = 40
    HOT = 45
    VERY_HOT = 50
    MAXIMUM = 55

    @classmethod
    def of(cls, celsius: float | None) -> TemperaturePreset | None:
        """The preset of exactly `celsius`, or None (0, other values, no value)."""
        if celsius is None or not float(celsius).is_integer():
            return None
        try:
            return cls(int(celsius))
        except ValueError:
            return None


class TankSensor(StrEnum):
    """Which tank sensor the firmware copies into `currentTemp` (`/quickStatus.main`)."""

    TOP = "top"
    BOTTOM = "bottom"


class HeatingActivity(StrEnum):
    """What the four reported flags show. A display rule, not valve feedback.

    Heating: both flame inputs, or either element. Flame detected: exactly one flame input, no element. Idle: none.
    """

    HEATING = "heating"
    FLAME_DETECTED = "flame_detected"
    IDLE = "idle"


class WifiLevel(StrEnum):
    """The apps' Wi-Fi bands: Excellent ≥ -50 dBm, Good to -60, Fair to -70, Weak to -80, Very weak below."""

    EXCELLENT = "excellent"
    GOOD = "good"
    FAIR = "fair"
    WEAK = "weak"
    VERY_WEAK = "very_weak"

    @classmethod
    def of(cls, rssi: int | None) -> WifiLevel | None:
        """The band of `rssi` dBm; None for no reading (None, or 0 and above: the firmware sends 0 when unjoined)."""
        if rssi is None or rssi >= 0:
            return None
        if rssi >= -50:
            return cls.EXCELLENT
        if rssi >= -60:
            return cls.GOOD
        if rssi >= -70:
            return cls.FAIR
        if rssi >= -80:
            return cls.WEAK
        return cls.VERY_WEAK


def heating_activity(burner1: bool, burner2: bool, element1: bool, element2: bool) -> HeatingActivity:
    """The display rule shared by the Android app and the Home Assistant card."""
    if (burner1 and burner2) or element1 or element2:
        return HeatingActivity.HEATING
    if burner1 or burner2:
        return HeatingActivity.FLAME_DETECTED
    return HeatingActivity.IDLE


@dataclass(frozen=True, slots=True, kw_only=True)
class QuickStatus:
    """`GET /quickStatus`: the dashboard feed, about 300 bytes. The firmware sends flags as 0/1 here.

    Required by the parser (their absence means "not a geyser"): `top`, `topOk`, `bottom`, `bottomOk`, `targetTemp`,
    the four burner and element flags, `source`, `boostMode`. The rest are None when a firmware leaves them out.
    """

    top: float
    """`top`, °C. NTC 2; it can only stop heating (at target + 5 °C). -273.0 while `top_ok` is false."""
    top_ok: bool
    """`topOk`."""
    bottom: float
    """`bottom`, °C. NTC 1, the control sensor: heating starts and stops on it."""
    bottom_ok: bool
    """`bottomOk`. While false the geyser does not heat."""
    target_temp: float
    """`targetTemp`, °C: from the running timer, today's latest schedule entry, or 0. At 0 or below, no demand."""
    burner1: bool
    """`burner1Status`: flame input 1 (left). A reported flag, not flame supervision."""
    burner2: bool
    """`burner2Status`: flame input 2 (right)."""
    element1: bool
    """`heatingElement1`, as commanded."""
    element2: bool
    """`heatingElement2`, as commanded; on only with element 1 and boost."""
    source_code: int
    """`source`: the effective source (see `source`)."""
    boost: bool
    """`boostMode`."""
    vacation: bool | None = None
    """`vacationMode`: heating inhibited unless a timer runs."""
    current_temp: float | None = None
    """`currentTemp`, °C: the top reading while valid, else the bottom one. A display value."""
    main_sensor: TankSensor | None = None
    """`main`: the sensor `current_temp` copies."""
    timer_active: bool | None = None
    """`timer`: 1 while a preset timer runs (not a duration)."""
    remaining: int | None = None
    """`remaining`: whole minutes to the timer's end (1 under a minute), 0 without one."""
    rssi: int | None = None
    """`rssi` dBm; None when unsent or 0 and above (station not joined)."""
    cloud_connected: bool | None = None
    """`mqtt`: the vendor cloud link is up."""
    gas: bool | None = None
    """`gas`: false from a failed ignition until the 10-minute retry (load shedding). Never a gas detector."""
    load_shedding_minutes: int | None = None
    """`lsMin`: minutes left of that wait, rounded up; 0 while `gas` is true."""
    hardware: str | None = None
    """`hw`: the pin descriptor, `v1` or `v2`."""
    device_clock: int | None = None
    """`now`: device wall clock as epoch seconds (see `pyezgeyser.clock`); None when unsent or 0."""
    raw: Mapping[str, Any] = _raw()

    @property
    def source(self) -> HeatingSource | None:
        """The effective source, or None for an unknown code (kept in `source_code`)."""
        return HeatingSource.from_code(self.source_code)

    @property
    def top_temperature(self) -> float | None:
        """`top` while the sensor is valid."""
        return self.top if self.top_ok else None

    @property
    def bottom_temperature(self) -> float | None:
        """`bottom` while the sensor is valid."""
        return self.bottom if self.bottom_ok else None

    @property
    def activity(self) -> HeatingActivity:
        """Heating, flame detected or idle, from the four flags."""
        return heating_activity(self.burner1, self.burner2, self.element1, self.element2)

    @property
    def heating(self) -> bool:
        """Whether `activity` is heating."""
        return self.activity is HeatingActivity.HEATING

    @property
    def load_shedding(self) -> bool | None:
        """Whether the geyser is waiting to retry gas after a failed ignition; None when `gas` is unsent."""
        return None if self.gas is None else not self.gas

    @property
    def wifi_level(self) -> WifiLevel | None:
        """The Wi-Fi band of `rssi`."""
        return WifiLevel.of(self.rssi)

    @property
    def device_time(self) -> datetime | None:
        """`device_clock` as a naive local wall time."""
        return device_wall_clock(self.device_clock)


@dataclass(frozen=True, slots=True, kw_only=True)
class LiveData:
    """`GET /liveData`: the Timer page's state. The firmware sends booleans here. Every field has a default."""

    temperature: float = 0.0
    """`temperature`, °C: same rule as `QuickStatus.current_temp`."""
    target_temp: float = 0.0
    """`targetTemp`, °C."""
    boost: bool = False
    """`boostMode`."""
    vacation: bool = False
    """`vacationMode`."""
    source_code: int = 0
    """`sourceSelection`: the effective source code."""
    switch_over: bool = False
    """`switchOverEnabled`."""
    preset_source_code: int = 0
    """`presetSource`: the timer's source; the firmware sets 3 when a timer ends or is reset."""
    preset_switch_over: bool = False
    """`presetSwitchOver`."""
    preset_temperature: float = 0.0
    """`presetTemperature`, °C."""
    preset_timer: int = 0
    """`presetTimer`: the timer's end in device-clock seconds, 0 without one."""
    remaining: int = 0
    """`remainingTime`: minutes left on the timer."""
    device_clock: int | None = None
    """`currentUnixTime`: device wall clock (see `pyezgeyser.clock`); None when unsent or 0."""
    raw: Mapping[str, Any] = _raw()

    @property
    def mode(self) -> HeatingMode | None:
        """The mode `source_code` and `switch_over` stand for (caveat in `HeatingMode.of`)."""
        return HeatingMode.of(self.source_code, self.switch_over)

    @property
    def preset_mode(self) -> HeatingMode | None:
        """The running timer's mode; None without a timer."""
        return HeatingMode.of(self.preset_source_code, self.preset_switch_over) if self.remaining > 0 else None

    @property
    def preset_end(self) -> datetime | None:
        """`preset_timer` as a naive device wall time; None without a timer."""
        return device_wall_clock(self.preset_timer)

    @property
    def device_time(self) -> datetime | None:
        """`device_clock` as a naive local wall time."""
        return device_wall_clock(self.device_clock)


@dataclass(frozen=True, slots=True, kw_only=True)
class Identity:
    """Who answers at an address, from `GET /data`."""

    mac: str
    """Lower case, colon separated, for example `70:04:1d:12:34:56`."""
    hostname: str
    """`host`, for example `ezgeyser-70041D123456`."""
    model: str | None = None
    """`device`, for example `Hybrid geyser · v2`."""
    sw_version: str | None = None
    """`ver`, the firmware version."""
    hw_version: str | None = None
    """`hw`."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Diagnostics:
    """`GET /data`: full diagnostics, about 60 fields mixing numbers with preformatted strings.

    Every field has a default, so a key a firmware leaves out reads as zero or blank (check `firmware_supported`).
    """

    model: str = ""
    """`device`."""
    hardware: str = ""
    """`hw`."""
    firmware_version: str = ""
    """`ver`."""
    hostname: str = ""
    """`host`."""
    ip: str = ""
    """`ip`."""
    mac: str = ""
    """`mac`, as sent."""
    rssi: int | None = None
    """`rssi` dBm; None for 0 and above."""
    bottom_temp: float = 0.0
    """`ntc1`, °C (`QuickStatus.bottom`)."""
    bottom_valid: bool = False
    """`ntc1v`."""
    bottom_error: bool = False
    """`ntc1e`: set exactly when the sensor is not valid."""
    top_temp: float = 0.0
    """`ntc2`, °C (`QuickStatus.top`)."""
    top_valid: bool = False
    """`ntc2v`."""
    top_error: bool = False
    """`ntc2e`."""
    master_temp: float = 0.0
    """`tMaster`, °C: the reported temperature."""
    target_temp: float = 0.0
    """`tTarget`, °C."""
    burner1: bool = False
    """`b1`."""
    burner1_raw: int = 0
    """`b1raw`: ADC reading; below 1500 is flame."""
    burner2: bool = False
    """`b2`."""
    burner2_raw: int = 0
    """`b2raw`."""
    element1: bool = False
    """`e1`."""
    element2: bool = False
    """`e2`."""
    boost: bool = False
    """`boost`."""
    heat_demand: bool = False
    """`heatDemand`: the thermostat wants heat."""
    reheat: bool = False
    """`reheat`: the thermostat's reheat latch."""
    gas: bool = True
    """`gas` (see `QuickStatus.gas`)."""
    valve_hold: int = 0
    """`valveHold`."""
    valve_hold_errors: int = 0
    """`valveHoldErr`: meaning unverified, kept raw."""
    valve_pull_errors: int = 0
    """`valvePullErr`: meaning unverified, kept raw."""
    mains: bool = False
    """`mains`: mains power present."""
    battery: int = 0
    """`battery`."""
    battery_alarm: bool = False
    """`batteryAlarm`."""
    source_code: int = 0
    """`source`: the effective source code."""
    switch_over: bool = False
    """`switchover`."""
    vacation: bool = False
    """`vacation`."""
    preset_timer: int = 0
    """`presetTimer`: the timer's end in device-clock seconds, 0 without one."""
    preset_temp: float = 0.0
    """`presetTemp`, °C."""
    preset_expiry: str = ""
    """`presetExpiry`, preformatted, for example `Not Set`."""
    remaining: int | None = None
    """`remaining`: minutes left on the timer; None when unsent."""
    load_shedding_remaining: str = ""
    """`lsRemain`, `MM:SS` of the wait after a failed ignition."""
    schedule_count: int = 0
    """`schedules`."""
    target_state: int = 0
    """`targetState`: the inverse of vacation."""
    reset_count: int = 0
    """`rstTotal`."""
    reset_reason: str = ""
    """`rstReason`, for example `POWERON (power or EN pin)`."""
    heap_free: int = 0
    """`heap`, bytes."""
    heap_min_free: int = 0
    """`heapMin`, bytes: the lowest free heap since boot."""
    heap_largest_block: int = 0
    """`heapBlock`, bytes."""
    nvs_used: int = 0
    """`nvsU`: NVS entries used."""
    nvs_total: int = 0
    """`nvsT`."""
    time_text: str = ""
    """`time`, preformatted device time, for example `Tue, 2026-11-10 04:50:36 PM`."""
    uptime_text: str = ""
    """`up`, for example `0d 5h 10m 15s`."""
    wifi_drops: int = 0
    """`wifiDrops`."""
    gateway_age_text: str = ""
    """`gwAge`, preformatted; format unverified."""
    raw: Mapping[str, Any] = _raw()

    @property
    def source(self) -> HeatingSource | None:
        """The effective source, or None for an unknown code."""
        return HeatingSource.from_code(self.source_code)

    @property
    def firmware_supported(self) -> bool:
        """Whether `firmware_version` is one this library was tested against."""
        return self.firmware_version in KNOWN_FIRMWARE

    @property
    def preset_end(self) -> datetime | None:
        """`preset_timer` as a naive device wall time; None without a timer."""
        return device_wall_clock(self.preset_timer)


@dataclass(frozen=True, slots=True, kw_only=True)
class WifiStatus:
    """`GET /wifiStatus`: the Wi-Fi link, and any Wi-Fi change the device is trying (read only)."""

    connected: bool
    """`isConnected`."""
    mode: str
    """`mode`, `sta` when joined to a network."""
    ssid: str
    """`ssid`."""
    rssi: int | None = None
    """`rssi` dBm; None for 0 and above."""
    hostname: str = ""
    """`hostname`."""
    local_ip: str = ""
    """`localIp`."""
    ap_minutes_left: int = 0
    """`apMinutesLeft`: minutes until the setup access point shuts down; 0 when it is not running."""
    trial_pending: bool = False
    """`trialPending`: a Wi-Fi change is on its 30 s trial."""
    trial_ssid: str = ""
    """`trialSsid`."""
    rolled_back: bool = False
    """`rolledBack`: the last change was rolled back."""
    restored_ssid: str = ""
    """`restoredSsid`."""
    fallback_ssid: str = ""
    """`fallbackSsid`."""
    raw: Mapping[str, Any] = _raw()

    @property
    def wifi_level(self) -> WifiLevel | None:
        """The Wi-Fi band of `rssi`."""
        return WifiLevel.of(self.rssi)


@dataclass(frozen=True, slots=True, kw_only=True)
class NetworkInfo:
    """`GET /wifiData`: network details. The body's `localPassword` is removed and never stored, not even in `raw`."""

    connected: bool = False
    """`isConnected`."""
    connected_ssid: str = ""
    """`connectedSsid`."""
    local_ssid: str = ""
    """`localSsid`: the stored network."""
    local_ip: str = ""
    """`localIp`."""
    ap_ssid: str = ""
    """`apSsid`: the setup access point."""
    ap_ip: str = ""
    """`apIp`."""
    cloud_connected: bool = False
    """`mqttConnected`."""
    cloud_loop: bool = False
    """`mqttLoop`."""
    rssi: int | None = None
    """`signalStrength` dBm; None for 0 and above."""
    raw: Mapping[str, Any] = _raw()


@dataclass(frozen=True, slots=True, kw_only=True)
class CloudStatus:
    """`GET /cloudStatus`: registration with the vendor cloud."""

    state: str
    """`state`, for example `registered`."""
    ago: int = -1
    """`ago`."""
    left: int = 0
    """`left`."""
    raw: Mapping[str, Any] = _raw()

    @property
    def registered(self) -> bool:
        """Whether `state` is `registered`."""
        return self.state == "registered"


@dataclass(frozen=True, slots=True, kw_only=True)
class WifiScanResult:
    """`GET /wifiScanResult`: `{"status":"failed"}` when no scan ran. A successful result's shape is unverified."""

    status: str
    raw: Mapping[str, Any] = _raw()


@dataclass(frozen=True, slots=True, kw_only=True)
class Schedule:
    """One entry of `GET /api/schedules`. Read only: schedules are edited in the vendor app, over the cloud.

    Parsed leniently: a field that is missing or of the wrong kind is None, and `pyezgeyser.schedule.next_event` refuses
    to guess when an enabled entry cannot be interpreted.
    """

    id: str = ""
    enabled: bool | None = None
    """`isEnabled`."""
    repeats: bool | None = None
    """`repetitionIsEnabled`. The firmware's executor ignores it: an entry runs on its flagged weekdays only."""
    repetition_period: str = ""
    """`repetitionPeriod`, for example `weekly`."""
    start: time | None = None
    """`start` (`HH:mm`), on the device's wall clock."""
    weekdays: tuple[bool, bool, bool, bool, bool, bool, bool] | None = None
    """`weekdays`, **Sunday first**; None unless exactly seven booleans. An entry with no day set never runs."""
    target_temp: float | None = None
    """The `temperatureTarget` variable, °C; 0 turns heating off. Cloud targets are any whole degree."""
    source_code: int | None = None
    """The `source` variable."""
    switch_over: bool | None = None
    """The `switchOver` variable."""
    raw: Mapping[str, Any] = _raw()

    @property
    def mode(self) -> HeatingMode | None:
        """The heating mode the entry sets."""
        return HeatingMode.of(self.source_code, self.switch_over)

    def runs_on(self, day: date) -> bool:
        """Whether the entry is flagged for `day`'s weekday (False when `weekdays` is unknown)."""
        return self.weekdays is not None and self.weekdays[(day.weekday() + 1) % 7]


@dataclass(frozen=True, slots=True, kw_only=True)
class NextEvent:
    """When the next schedule change happens and what it sets; a field is None when the entry does not name it.

    `at` is an aware instant. With `timer_end`, it is a running timer's end and what the executor applies then: the
    latest entry flagged for that day at or before it, or the firmware's defaults (which have no `weekdays`).
    """

    at: datetime
    target_temp: float | None
    source_code: int | None = None
    switch_over: bool | None = None
    weekdays: tuple[bool, ...] | None = None
    timer_end: bool = False

    @property
    def mode(self) -> HeatingMode | None:
        """The heating mode that applies at `at`."""
        return HeatingMode.of(self.source_code, self.switch_over)

    @property
    def heating_off(self) -> bool | None:
        """Whether the event turns heating off (target 0 or below); None when the entry names no target."""
        return None if self.target_temp is None else self.target_temp <= 0


@dataclass(frozen=True, slots=True)
class TimerRequest:
    """A preset timer: heat to `temperature` °C for `minutes` in `mode`.

    Only the firmware's grid is accepted (it answers 400 to anything else): `temperature` 30 to 55 in steps of 5, or 0
    (a timer that holds heating off); `minutes` 30 to 180 in steps of 30. Anything else raises ValueError here, before
    a request is built. A timer overrides vacation mode while it runs.
    """

    temperature: int
    minutes: int
    mode: HeatingMode

    TEMPERATURES = TIMER_TEMPERATURES
    MINUTES = TIMER_MINUTES

    def __post_init__(self) -> None:
        if type(self.temperature) is not int or (
            self.temperature not in TIMER_TEMPERATURES and self.temperature != TIMER_OFF_TEMPERATURE
        ):
            raise ValueError(f"temperature must be 0 or one of {TIMER_TEMPERATURES} °C")
        if type(self.minutes) is not int or self.minutes not in TIMER_MINUTES:
            raise ValueError(f"minutes must be one of {TIMER_MINUTES}")
        if not isinstance(self.mode, HeatingMode):
            raise ValueError("mode must be a HeatingMode")

    @classmethod
    def preset(cls, preset: TemperaturePreset, minutes: int, mode: HeatingMode) -> Self:
        """A timer at a named preset."""
        return cls(int(preset), minutes, mode)

    def form(self) -> dict[str, str]:
        """The form fields `/setPresetTimer` takes: all four are required."""
        return {
            "temp": str(self.temperature),
            "timer": str(self.minutes),
            "source": str(int(self.mode.source)),
            "switchover": "1" if self.mode.switch_over else "0",
        }
