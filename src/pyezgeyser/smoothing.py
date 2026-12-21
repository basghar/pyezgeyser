"""Steadies the 1-second tank temperatures and rounds Wi-Fi RSSI, so a reading changes only when the geyser does.

A geyser's temperatures scatter about 0.2 °C around the real value, with single-second jumps of over 1 °C. Each reading
goes through a median that drops one-off jumps, then an average weighted by the time between readings, and the
smoothed value moves only once that average is `deadband` away from it, rounded to 0.1 °C. RSSI is rounded to `step`
dBm, held through `hysteresis` dBm of boundary noise. A missing reading (an invalid sensor, no RSSI) is unknown at once,
and a filter starts over after `stale_after` seconds without a reading.

`GeyserSmoother` applies the filters to the models; `GeyserClient(smoothing=...)` applies them to every read.
"""

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, replace
import logging
import math
import statistics
import time

from .anomalies import FilterObservation, IncidentDetector, TemperatureAnomaly, TemperatureMonitoring
from .models import Diagnostics, LiveData, NetworkInfo, QuickStatus, TankSensor, WifiStatus


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


@dataclass(frozen=True, slots=True, kw_only=True)
class OutlierFilter:
    """Settings for rejecting short excursions before smoothing each temperature."""

    window_seconds: float = 30.0
    min_deviation: float = 2.0
    sigma_threshold: float = 3.0
    confirmation_samples: int = 5
    dropout_tolerance: float = 3.0

    def __post_init__(self) -> None:
        for name, value in (
            ("window_seconds", self.window_seconds),
            ("min_deviation", self.min_deviation),
            ("sigma_threshold", self.sigma_threshold),
        ):
            if not _is_number(value) or not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be finite and positive")
        if not _is_int(self.confirmation_samples) or self.confirmation_samples < 2:
            raise ValueError("confirmation_samples must be a whole number of at least 2")
        tolerance = self.dropout_tolerance
        if not _is_number(tolerance) or not math.isfinite(tolerance) or tolerance < 0:
            raise ValueError("dropout_tolerance must be finite and nonnegative")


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
    outlier_filter: OutlierFilter | None = None
    """Optional trailing Hampel test and persistence check, applied before the median."""
    smooth: bool = True
    """Disable to pass accepted readings through without a median, average, deadband or rounding."""

    def __post_init__(self) -> None:
        if self.outlier_filter is not None and not isinstance(self.outlier_filter, OutlierFilter):
            raise ValueError("outlier_filter must be an OutlierFilter or None")
        if not isinstance(self.smooth, bool):
            raise ValueError("smooth must be a boolean")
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


class _OutlierWindow:
    """Keep unconfirmed jumps out of both the reference window and the downstream average."""

    def __init__(self, settings: OutlierFilter) -> None:
        self.settings = settings
        self.history: deque[tuple[float, float]] = deque()
        self.pending: list[tuple[float, float]] = []
        self._pending_direction = 0
        self.rejected = 0

    def _direction(self, reading: float) -> int:
        # A steady ramp can move well away from the median without a sudden jump.
        if len(self.history) < 5 or abs(reading - self.history[-1][1]) < self.settings.min_deviation:
            return 0
        values = [value for _, value in self.history]
        center = statistics.median(values)
        mad = statistics.median(abs(value - center) for value in values)
        # Quantized readings often have zero MAD. Always require the absolute floor.
        limit = max(self.settings.min_deviation, self.settings.sigma_threshold * 1.4826 * mad)
        if abs(reading - center) < limit:
            return 0
        return 1 if reading > center else -1

    def accept(self, reading: float, at: float) -> list[tuple[float, float]]:
        """Return accepted samples in time order, including a newly confirmed step."""
        while self.history and at - self.history[0][0] > self.settings.window_seconds:
            self.history.popleft()
        direction = self._direction(reading)
        if direction:
            if self._pending_direction != direction:
                self.rejected += len(self.pending)
                self.pending.clear()
                self._pending_direction = direction
            if not self.pending or at > self.pending[-1][0]:
                self.pending.append((at, reading))
            if len(self.pending) < self.settings.confirmation_samples:
                return []
            accepted = self.pending
        else:
            self.rejected += len(self.pending)
            accepted = [(at, reading)]
        self.pending = []
        self.history.extend(accepted)
        return accepted


def _temperature_mode(settings: TemperatureSmoothing) -> str:
    if not settings.smooth:
        return "outlier_only" if settings.outlier_filter else "off"
    if not settings.outlier_filter:
        return "standard"
    if settings.outlier_filter == OutlierFilter(min_deviation=1.5, confirmation_samples=8):
        return "aggressive"
    return "enhanced" if settings.outlier_filter == OutlierFilter() else "custom"


class TemperatureFilter:
    """One temperature's smoothed value. `value` is the latest, None before a reading or after a missing one."""

    def __init__(self, settings: TemperatureSmoothing = TemperatureSmoothing()) -> None:
        self._settings = settings
        self._mode = _temperature_mode(settings)
        self._window = _OutlierWindow(settings.outlier_filter) if settings.outlier_filter else None
        self._recent: deque[float] = deque(maxlen=settings.spike_window)
        self._median: float | None = None
        self._confirmed = False
        self._average: float | None = None
        self._published: float | None = None
        self._at = 0.0
        self.value: float | None = None

    def update(self, reading: float | None, at: float) -> float | None:
        """Add the reading taken at `at` (seconds, monotonic). `None` means the sensor is not OK: unknown at once."""
        elapsed = at - self._at
        window = self._window
        self._confirmed = False
        if window is not None:
            window.rejected = len(window.pending) if reading is None else 0
        if elapsed > self._settings.stale_after or (
            (reading is None or self.value is None) and (window is None or elapsed > window.settings.dropout_tolerance)
        ):
            self.reset()
        if reading is None:
            if window is not None:
                window.pending.clear()
            self.value = None
            return None
        # Hold the last accepted display value while a valid jump awaits confirmation.
        # A missing reading still reports None, even when its private history survives.
        if window is None:
            self._accept(reading, at)
        else:
            accepted = window.accept(reading, at)
            self._confirmed = len(accepted) > 1
            for timestamp, sample in accepted:
                self._accept(sample, timestamp)
        self.value = self._published
        return self.value

    def _accept(self, reading: float, at: float) -> None:
        settings = self._settings
        if not settings.smooth:
            self._at = at
            self._published = reading
            return
        self._recent.append(reading)
        median = self._median = statistics.median(self._recent)
        if self._average is None:
            self._average = median
        else:
            weight = 1 - math.exp(-max(at - self._at, 0.0) / settings.time_constant)
            self._average += weight * (median - self._average)
        self._at = at
        if self._published is None or abs(self._average - self._published) >= settings.deadband:
            self._published = round(self._average, 1)

    def reset(self) -> None:
        """Forget the readings: the next one shows as it is."""
        self._recent.clear()
        if self._window is not None:
            self._window.history.clear()
            self._window.pending.clear()
        self._median = self._average = self._published = self.value = None

    def _observation(self) -> FilterObservation:
        window = self._window
        return FilterObservation(
            self._mode,
            self.value,
            self._median,
            bool(window and window.pending),
            self._confirmed,
            window.rejected if window else 0,
        )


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
    invalid one keeps the value sent and reports unknown), `current_temp` and `master_temp` take the smoothed
    value of the sensor they copy, `LiveData.temperature` has its own filter, and every model's RSSI shares one.
    Nothing else changes.
    """

    def __init__(self, smoothing: Smoothing = Smoothing(), *, monitoring: TemperatureMonitoring | None = None) -> None:
        self._monitoring = monitoring or TemperatureMonitoring()
        self._listeners: list[Callable[[TemperatureAnomaly], None]] = []
        self._detectors: dict[TankSensor, IncidentDetector] = {}
        self._equipment: dict[str, bool] = {}
        self._epoch: float | None = None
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

    def add_anomaly_listener(self, listener: Callable[[TemperatureAnomaly], None]) -> Callable[[], None]:
        """Observe per-sensor incidents synchronously. Call the returned function to unsubscribe."""
        if not self._listeners:
            self._detectors = {sensor: IncidentDetector(sensor, self._monitoring) for sensor in TankSensor}
        self._listeners.append(listener)

        def remove() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)
            if not self._listeners:
                self._detectors.clear()
                self._equipment.clear()
                self._epoch = None

        return remove

    def _notify(self, event: TemperatureAnomaly) -> None:
        for listener in tuple(self._listeners):
            try:
                listener(event)
            except Exception:
                logging.getLogger(__name__).exception("Temperature anomaly listener failed")

    def _temperatures(
        self, top: float | None, bottom: float | None, at: float, status: QuickStatus | Diagnostics
    ) -> tuple[float | None, float | None]:
        readings = {TankSensor.TOP: top, TankSensor.BOTTOM: bottom}
        changes: tuple[str, ...] = ()
        if self._listeners:
            if self._epoch is None:
                self._epoch = time.time() - at
            equipment = {key: getattr(status, key) for key in ("element1", "element2", "burner1", "burner2")}
            changes = tuple(
                f"{key}_{'on' if value else 'off'}"
                for key, value in equipment.items()
                if key in self._equipment and value != self._equipment[key]
            )
            self._equipment = equipment
        for sensor, temperature in ((TankSensor.TOP, self._top), (TankSensor.BOTTOM, self._bottom)):
            raw = readings[sensor]
            if temperature:
                readings[sensor] = temperature.update(raw, at)
            if self._epoch is not None and sensor in self._detectors:
                observation = (
                    temperature._observation() if temperature else FilterObservation("off", raw, None, False, False, 0)
                )
                for event in self._detectors[sensor].observe(self._epoch + at, raw, observation, changes):
                    self._notify(event)
        return readings[TankSensor.TOP], readings[TankSensor.BOTTOM]

    def quick_status(self, status: QuickStatus, at: float | None = None) -> QuickStatus:
        """`status` with `top`, `bottom`, `current_temp` and `rssi` smoothed."""
        at = _now(at)
        rssi = self._rssi.update(status.rssi, at) if self._rssi is not None else status.rssi
        top, bottom = self._temperatures(status.top_temperature, status.bottom_temperature, at, status)
        if self._top is None:
            return replace(status, rssi=rssi)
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
        top, bottom = self._temperatures(
            data.top_temp if data.top_valid else None, data.bottom_temp if data.bottom_valid else None, at, data
        )
        if self._top is None:
            return replace(data, rssi=rssi)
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
        for detector in tuple(self._detectors.values()):
            if event := detector.reset():
                self._notify(event)
        self._epoch = None
        self._equipment.clear()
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
