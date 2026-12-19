"""Steadies the 1-second tank temperatures and rounds Wi-Fi RSSI, so a reading changes only when the geyser does.

A geyser's temperatures scatter about 0.2 °C around the real value, with single-second jumps of over 1 °C. Each reading
goes through a median that drops one-off jumps, then an average weighted by the time between readings, and the
smoothed value moves only once that average is `deadband` away from it, rounded to 0.1 °C. RSSI is rounded to `step`
dBm, held through `hysteresis` dBm of boundary noise. A missing reading (an invalid sensor, no RSSI) is unknown at once,
and a filter starts over after `stale_after` seconds without a reading.

`GeyserSmoother` applies the filters to the models; `GeyserClient(smoothing=...)` applies them to every read.
"""

from collections import deque
from dataclasses import dataclass, replace
import math
import statistics
import time

from .models import Diagnostics, LiveData, NetworkInfo, QuickStatus, TankSensor, WifiStatus


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


@dataclass(frozen=True, slots=True, kw_only=True)
class TemperatureSmoothing:
    """How tank temperatures are smoothed. The defaults are the Home Assistant integration's."""

    spike_window: int = 5
    """Readings in the median that drops one-off jumps; 1 keeps every reading."""
    time_constant: float = 10.0
    """Seconds; the average follows a change about this slowly."""
    deadband: float = 0.2
    """°C the average must move away from the smoothed value before it changes; 0 follows the average."""
    stale_after: float = 30.0
    """Seconds without a reading after which the filter starts over, instead of mixing in old readings."""

    def __post_init__(self) -> None:
        if not _is_int(self.spike_window) or self.spike_window < 1:
            raise ValueError("spike_window must be a whole number of at least 1")
        if not _is_number(self.time_constant) or not self.time_constant > 0:
            raise ValueError("time_constant must be positive")
        if not _is_number(self.deadband) or not self.deadband >= 0:
            raise ValueError("deadband must be 0 or more")
        if not _is_number(self.stale_after) or not self.stale_after > 0:
            raise ValueError("stale_after must be positive")


@dataclass(frozen=True, slots=True, kw_only=True)
class RssiSmoothing:
    """How Wi-Fi RSSI is rounded. The defaults are the Home Assistant integration's."""

    step: int = 5
    """dBm; RSSI is rounded to multiples of this."""
    hysteresis: int = 1
    """dBm beyond each midpoint between steps a reading must reach before the rounded value moves."""
    stale_after: float = 30.0
    """Seconds without a reading after which the rounding starts with the next reading."""

    def __post_init__(self) -> None:
        if not _is_int(self.step) or self.step < 1:
            raise ValueError("step must be a whole number of at least 1")
        if not _is_int(self.hysteresis) or self.hysteresis < 0:
            raise ValueError("hysteresis must be a whole number of 0 or more")
        if not _is_number(self.stale_after) or not self.stale_after > 0:
            raise ValueError("stale_after must be positive")


@dataclass(frozen=True, slots=True, kw_only=True)
class Smoothing:
    """Which readings are smoothed, and how. None for either leaves those readings as the geyser sends them."""

    temperature: TemperatureSmoothing | None = TemperatureSmoothing()
    """The tank temperatures (`top`, `bottom`, `current_temp`, `LiveData.temperature` and their `/data` fields)."""
    rssi: RssiSmoothing | None = RssiSmoothing()
    """Wi-Fi RSSI, in every model that reports it."""


class TemperatureFilter:
    """One temperature's smoothed value. `value` is the latest, None before a reading or after a missing one."""

    def __init__(self, settings: TemperatureSmoothing = TemperatureSmoothing()) -> None:
        self._settings = settings
        self._recent: deque[float] = deque(maxlen=settings.spike_window)
        self._average: float | None = None
        self._at = 0.0
        self.value: float | None = None

    def update(self, reading: float | None, at: float) -> float | None:
        """Add the reading taken at `at` (seconds, monotonic). `None` means the sensor is not OK: unknown at once."""
        settings = self._settings
        if reading is None or at - self._at > settings.stale_after:
            self.reset()
        if reading is None:
            return None
        self._recent.append(reading)
        median = statistics.median(self._recent)
        if self._average is None:
            self._average = median
        else:
            weight = 1 - math.exp(-max(at - self._at, 0.0) / settings.time_constant)
            self._average += weight * (median - self._average)
        self._at = at
        if self.value is None or abs(self._average - self.value) >= settings.deadband:
            self.value = round(self._average, 1)
        return self.value

    def reset(self) -> None:
        """Forget the readings: the next one shows as it is."""
        self._recent.clear()
        self._average = self.value = None


class RssiFilter:
    """Wi-Fi RSSI rounded to `step` dBm, held through small fluctuations at a step's boundary."""

    def __init__(self, settings: RssiSmoothing = RssiSmoothing()) -> None:
        self._settings = settings
        self._at = 0.0
        self.value: int | None = None

    def update(self, reading: int | None, at: float) -> int | None:
        """Add the reading taken at `at` (seconds, monotonic). `None` is unknown at once; after a gap, start over."""
        settings = self._settings
        if reading is None or at - self._at > settings.stale_after:
            self.value = None
        if reading is None:
            return None
        self._at = at
        if self.value is None or abs(reading - self.value) >= settings.step / 2 + settings.hysteresis:
            self.value = round(reading / settings.step) * settings.step
        return self.value

    def reset(self) -> None:
        """Forget the value: the next reading is rounded afresh."""
        self.value = None


class GeyserSmoother:
    """One geyser's filters, shared by every read that reports the same quantity.

    Feed it every read of one geyser, each with the time it was taken (`at`, monotonic seconds; `time.monotonic()` by
    default). Each method returns a copy with the readings smoothed; `raw` stays the device's unsmoothed body. The top
    and bottom temperatures of `/quickStatus` and `/data` share a filter each (fed only while the sensor is valid; an
    invalid one keeps the value sent and starts its filter over), `current_temp` and `master_temp` take the smoothed
    value of the sensor they copy, `LiveData.temperature` has its own filter, and every model's RSSI shares one.
    Nothing else changes.
    """

    def __init__(self, smoothing: Smoothing = Smoothing()) -> None:
        self._smoothing = smoothing
        temperature, rssi = smoothing.temperature, smoothing.rssi
        self._top = TemperatureFilter(temperature) if temperature is not None else None
        self._bottom = TemperatureFilter(temperature) if temperature is not None else None
        self._live = TemperatureFilter(temperature) if temperature is not None else None
        self._rssi = RssiFilter(rssi) if rssi is not None else None

    @property
    def smoothing(self) -> Smoothing:
        """The settings the filters use."""
        return self._smoothing

    def quick_status(self, status: QuickStatus, at: float | None = None) -> QuickStatus:
        """`status` with `top`, `bottom`, `current_temp` and `rssi` smoothed."""
        at = _now(at)
        rssi = self._rssi.update(status.rssi, at) if self._rssi is not None else status.rssi
        if self._top is None or self._bottom is None:
            return replace(status, rssi=rssi)
        top = self._top.update(status.top if status.top_ok else None, at)
        bottom = self._bottom.update(status.bottom if status.bottom_ok else None, at)
        current = status.current_temp
        if current is not None:
            follows_top = status.main_sensor is TankSensor.TOP or (status.main_sensor is None and status.top_ok)
            current = _copied(current, top if follows_top else None, bottom)
        return replace(
            status,
            top=status.top if top is None else top,
            bottom=status.bottom if bottom is None else bottom,
            current_temp=current,
            rssi=rssi,
        )

    def live_data(self, data: LiveData, at: float | None = None) -> LiveData:
        """`data` with `temperature` smoothed."""
        if self._live is None:
            return replace(data)
        temperature = self._live.update(data.temperature, _now(at))
        return replace(data, temperature=data.temperature if temperature is None else temperature)

    def diagnostics(self, data: Diagnostics, at: float | None = None) -> Diagnostics:
        """`data` with `top_temp`, `bottom_temp`, `master_temp` and `rssi` smoothed."""
        at = _now(at)
        rssi = self._rssi.update(data.rssi, at) if self._rssi is not None else data.rssi
        if self._top is None or self._bottom is None:
            return replace(data, rssi=rssi)
        top = self._top.update(data.top_temp if data.top_valid else None, at)
        bottom = self._bottom.update(data.bottom_temp if data.bottom_valid else None, at)
        return replace(
            data,
            top_temp=data.top_temp if top is None else top,
            bottom_temp=data.bottom_temp if bottom is None else bottom,
            master_temp=_copied(data.master_temp, top, bottom),
            rssi=rssi,
        )

    def wifi_status(self, status: WifiStatus, at: float | None = None) -> WifiStatus:
        """`status` with `rssi` smoothed."""
        return replace(status, rssi=self._rssi.update(status.rssi, _now(at)) if self._rssi is not None else status.rssi)

    def network_info(self, info: NetworkInfo, at: float | None = None) -> NetworkInfo:
        """`info` with `rssi` smoothed."""
        return replace(info, rssi=self._rssi.update(info.rssi, _now(at)) if self._rssi is not None else info.rssi)

    def reset(self) -> None:
        """Start every filter over, for example after the geyser restarted or was replaced."""
        for temperature in (self._top, self._bottom, self._live):
            if temperature is not None:
                temperature.reset()
        if self._rssi is not None:
            self._rssi.reset()


def _now(at: float | None) -> float:
    return time.monotonic() if at is None else at


def _copied(sent: float, top: float | None, bottom: float | None) -> float:
    """The smoothed value of the sensor a display temperature copies: top while it is valid, else bottom."""
    if top is not None:
        return top
    return sent if bottom is None else bottom
