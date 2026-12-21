"""Per-probe temperature incidents and a rolling history of compact summaries."""

from __future__ import annotations

from collections import Counter, deque
from collections.abc import Iterable
from dataclasses import asdict, dataclass, replace
from heapq import nlargest
import math
from statistics import median
import time
from typing import Any
from uuid import uuid4

from .models import TankSensor


@dataclass(frozen=True, slots=True, kw_only=True)
class TemperatureMonitoring:
    """Detection settings in seconds and °C. Noise is the scaled MAD after removing the local trend."""

    window_seconds: float = 60
    threshold: float = 2
    noise_threshold: float = 0.5
    noise_duration: float = 5

    def __post_init__(self) -> None:
        for name, value in asdict(self).items():
            if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be finite and positive")


@dataclass(frozen=True, slots=True, kw_only=True)
class TemperatureAnomaly:
    """One immutable incident snapshot. Times are Unix seconds, temperatures and differences are °C."""

    incident_id: str
    sensor: TankSensor
    phase: str
    flags: tuple[str, ...]
    started: float
    updated: float
    baseline: float | None
    ending: float | None
    minimum: float | None
    maximum: float | None
    minimum_at: float | None
    maximum_at: float | None
    sequence: tuple[float, ...]
    samples: int
    filter_mode: str
    decision: str
    rejected_samples: int
    display_before: float | None
    display_after: float | None
    effect: str
    equipment_changes: tuple[str, ...]
    resolution: str | None = None

    @property
    def variation(self) -> float | None:
        """Peak-to-peak range of the incident's largest swing."""
        if self.maximum is None or self.minimum is None:
            return None
        return round(self.maximum - self.minimum, 6)

    @property
    def deviation(self) -> float | None:
        """Furthest signed departure from the pre-incident reading."""
        if self.baseline is None or self.minimum is None or self.maximum is None:
            return None
        deviations = (self.minimum - self.baseline, self.maximum - self.baseline)
        furthest = max(deviations, key=abs)
        return round(furthest, 6)

    @property
    def seconds_between_extremes(self) -> float | None:
        """Elapsed time between the minimum and maximum in either order."""
        if self.maximum_at is None or self.minimum_at is None:
            return None
        return round(abs(self.maximum_at - self.minimum_at), 3)

    @property
    def duration_seconds(self) -> float:
        """Time from detection to the latest observation or resolution."""
        return round(self.updated - self.started, 3)

    def interrupted(self) -> TemperatureAnomaly:
        """Close an unfinished incident when observations stop."""
        decision = "unknown" if self.decision == "pending" else self.decision
        return replace(self, phase="resolved", resolution="interrupted", decision=decision)


@dataclass(frozen=True, slots=True)
class TemperatureSummary:
    """Current counts and ranked incidents for one sensor or the whole geyser."""

    total_incidents: int
    rejected_samples: int
    counts: dict[str, int]
    last_incident: float | None
    top_swings: tuple[TemperatureAnomaly, ...]


class TemperatureAnomalyTracker:
    """Record listener snapshots by ID, retaining each incident until its end plus retention_hours."""

    def __init__(
        self, *, retention_hours: float = 24, top_count: int = 3, threshold: float = 2, window_seconds: float = 60
    ) -> None:
        if (
            not isinstance(retention_hours, int | float)
            or isinstance(retention_hours, bool)
            or not math.isfinite(retention_hours)
            or retention_hours <= 0
        ):
            raise ValueError("retention_hours must be finite and positive")
        if isinstance(top_count, bool) or not isinstance(top_count, int) or top_count < 1:
            raise ValueError("top_count must be a positive integer")
        self.monitoring = TemperatureMonitoring(threshold=threshold, window_seconds=window_seconds)
        self.retention_hours = retention_hours
        self.top_count = top_count
        self._records: dict[str, TemperatureAnomaly] = {}
        self._next_expiry = math.inf
        self.revision = 0

    def record(self, event: TemperatureAnomaly) -> None:
        """Add or update a single incident. Repeated notifications count once."""
        self.expire()
        previous = self._records.get(event.incident_id)
        if previous and (previous.phase == "resolved" or previous.updated > event.updated or previous == event):
            return
        self._records[event.incident_id] = event
        self._next_expiry = min(self._next_expiry, event.updated + self.retention_hours * 3600)
        self.revision += 1

    def expire(self, now: float | None = None) -> None:
        """Prune old records, including when the sensor is quiet."""
        now = time.time() if now is None else now
        if now < self._next_expiry:
            return
        self._next_expiry = math.inf
        for key, event in list(self._records.items()):
            expiry = event.updated + self.retention_hours * 3600
            if expiry <= now:
                del self._records[key]
                self.revision += 1
            else:
                self._next_expiry = min(self._next_expiry, expiry)

    def summary(self, sensor: TankSensor | None = None, *, now: float | None = None) -> TemperatureSummary:
        """Count distinct incidents, including dropouts and rejections below the ranking threshold."""
        self.expire(now)
        events = [e for e in self._records.values() if sensor is None or e.sensor == sensor]
        qualifying = (e for e in events if e.variation is not None and e.variation >= self.monitoring.threshold)
        ranked = nlargest(self.top_count, qualifying, key=lambda e: (e.variation or 0, e.started))
        return TemperatureSummary(
            len(events),
            sum(e.rejected_samples for e in events),
            dict(Counter(flag for e in events for flag in e.flags)),
            max((e.started for e in events), default=None),
            tuple(ranked),
        )

    @property
    def total_incidents(self) -> int:
        """Total distinct incidents across both sensors."""
        self.expire()
        return len(self._records)

    @property
    def rejected_samples(self) -> int:
        """Total discarded outlier samples across both sensors."""
        return self.summary().rejected_samples

    @property
    def top_swings(self) -> tuple[TemperatureAnomaly, ...]:
        """Largest qualifying swings across both sensors."""
        return self.summary().top_swings

    def snapshot(self) -> list[dict[str, Any]]:
        """Return JSON-compatible summaries for persistence, excluding raw windows."""
        self.expire()
        return [asdict(event) for event in self._records.values()]

    def restore(self, records: Iterable[dict[str, Any]]) -> None:
        """Restore persisted incidents, closing interrupted ones and skipping damaged records."""
        for data in records:
            try:
                event = TemperatureAnomaly(**data)
                event = replace(
                    event,
                    sensor=TankSensor(event.sensor),
                    flags=tuple(event.flags),
                    sequence=tuple(event.sequence),
                    equipment_changes=tuple(event.equipment_changes),
                )
                numeric = (
                    event.minimum,
                    event.maximum,
                    event.minimum_at,
                    event.maximum_at,
                    event.baseline,
                    event.ending,
                    event.display_before,
                    event.display_after,
                    *event.sequence,
                )
                if any(value is not None and not math.isfinite(value) for value in numeric):
                    continue
                if not all(isinstance(flag, str) for flag in (*event.flags, *event.equipment_changes)):
                    continue
                if not isinstance(event.rejected_samples, int) or not isinstance(event.samples, int):
                    continue
                if not math.isfinite(event.updated) or not math.isfinite(event.started):
                    continue
                self.record(event if event.phase == "resolved" else event.interrupted())
            except (TypeError, ValueError):
                continue
        self.expire()


@dataclass(frozen=True, slots=True)
class FilterObservation:
    """Decision made by the filter on the current poll."""

    mode: str
    displayed: float | None
    median: float | None
    pending: bool
    confirmed: bool
    rejected: int


type Point = tuple[float, float]


def _noise(points: deque[Point]) -> float:
    # Fit a robust slope through the centers of the two halves. A steady ramp has zero residual spread.
    if len(points) < 10 or points[-1][0] - points[0][0] < 9:
        return 0
    times = [t for t, _ in points]
    values = [v for _, v in points]
    half = len(points) // 2
    span = median(times[-half:]) - median(times[:half])
    if span <= 0:
        return 0
    slope = (median(values[-half:]) - median(values[:half])) / span
    residuals = [value - slope * (at - times[0]) for at, value in points]
    center = median(residuals)
    return 1.4826 * median(abs(x - center) for x in residuals)


class IncidentDetector:
    """Track one probe's current disturbance independently of its display filter."""

    def __init__(self, sensor: TankSensor, settings: TemperatureMonitoring) -> None:
        self.sensor = sensor
        self.settings = settings
        self.active: TemperatureAnomaly | None = None
        self._recent: deque[Point] = deque()
        self._points: deque[Point] = deque()
        self._noisy_since: float | None = None
        self._previous_display: float | None = None
        self._previous_median: float | None = None
        self._last_poll: float | None = None

    def reset(self) -> TemperatureAnomaly | None:
        """Discard stale observations and close any interrupted incident."""
        event = self.active
        self.active = None
        self._recent.clear()
        self._points.clear()
        self._previous_display = self._previous_median = None
        self._noisy_since = self._last_poll = None
        return event.interrupted() if event else None

    def observe(
        self, at: float, reading: float | None, result: FilterObservation, changes: tuple[str, ...]
    ) -> list[TemperatureAnomaly]:
        """Return changes to the incident at this timestamp."""
        events = []
        if (
            self._last_poll is not None
            and (at < self._last_poll or at - self._last_poll > 30)
            and (interrupted := self.reset())
        ):
            events.append(interrupted)
        self._last_poll = at
        previous = self.active
        event = self._update(at, reading, result, changes)
        if event and (previous is None or event.phase == "resolved" or self._changed(previous, event)):
            events.append(event)
        if reading is not None:
            self._previous_display = result.displayed
            self._previous_median = result.median
        return events

    @staticmethod
    def _changed(previous: TemperatureAnomaly, event: TemperatureAnomaly) -> bool:
        # Coalesce repeated faults and long, noisy runs while preserving the final sample count.
        return (
            previous.flags != event.flags
            or previous.minimum != event.minimum
            or previous.maximum != event.maximum
            or previous.decision != event.decision
            or previous.rejected_samples != event.rejected_samples
            or previous.equipment_changes != event.equipment_changes
            or event.samples <= 10
            or event.samples % 60 == 0
        )

    def _update(
        self, at: float, reading: float | None, result: FilterObservation, changes: tuple[str, ...]
    ) -> TemperatureAnomaly | None:
        settings = self.settings
        while self._recent and at - self._recent[0][0] > min(30, settings.window_seconds):
            self._recent.popleft()
        previous = self._recent[-1] if self._recent else None
        event = self.active
        noisy = False
        if reading is not None:
            # A step between two stable levels must not look like sustained random noise.
            if previous and abs(reading - previous[1]) >= settings.threshold:
                self._recent.clear()
            self._recent.append((at, reading))
            if _noise(self._recent) >= settings.noise_threshold:
                if self._noisy_since is None:
                    self._noisy_since = at
                noisy = at - self._noisy_since >= settings.noise_duration
            else:
                self._noisy_since = None
        else:
            self._noisy_since = None

        baseline = previous[1] if previous else None
        if event:
            baseline = event.baseline
        delta = round(reading - baseline, 6) if reading is not None and baseline is not None else 0
        abrupt = abs(delta) >= settings.threshold or result.pending
        if event is None:
            if reading is not None and not abrupt and not noisy:
                return None
            self._points.clear()
            if noisy:
                self._points.extend(list(self._recent)[:-1])
            elif previous and reading is not None:
                self._points.append(previous)
            event = TemperatureAnomaly(
                incident_id=uuid4().hex,
                sensor=self.sensor,
                phase="detected",
                flags=(),
                started=at,
                updated=at,
                baseline=baseline,
                ending=None,
                minimum=None,
                maximum=None,
                minimum_at=None,
                maximum_at=None,
                sequence=(),
                samples=0,
                filter_mode=result.mode,
                decision="none",
                rejected_samples=0,
                display_before=self._previous_display,
                display_after=None,
                effect="unknown",
                equipment_changes=(),
            )
        flags = list(event.flags)
        decision = event.decision
        resolution = None
        if reading is None:
            self._points.clear()
            flags.append("dropout")
            decision = "invalid"
        else:
            if "dropout" in flags and event.ending is None:
                if previous and at - previous[0] <= 3:
                    self._points.append(previous)
                else:
                    event = replace(event, baseline=None)
                    abrupt = False
            if abrupt and delta != 0:
                flags.append("spike" if delta > 0 else "dip")
            if noisy:
                flags.append("excessive_noise")
            if result.pending:
                decision = "pending"
            elif result.confirmed:
                decision = "confirmed"
            elif result.rejected:
                decision = "rejected"
            elif result.mode == "off":
                decision = "unfiltered"
            elif decision == "invalid":
                decision = "none"
            if not result.pending and not noisy:
                if abs(delta) <= settings.threshold / 2 or event.baseline is None or result.rejected:
                    resolution = "recovered"
                elif at - event.started >= min(10, settings.window_seconds):
                    resolution = "sustained"
            self._points.append((at, reading))
            while self._points and at - self._points[0][0] > settings.window_seconds:
                self._points.popleft()
            event = self._range(event)

        phase = "updated" if self.active else "detected"
        updated = replace(
            event,
            phase="resolved" if resolution else phase,
            flags=tuple(dict.fromkeys(flags)),
            updated=at,
            ending=reading,
            decision=decision,
            samples=event.samples + int(resolution != "recovered"),
            resolution=resolution,
            rejected_samples=event.rejected_samples + result.rejected,
            display_after=result.displayed,
            effect=self._effect(event, reading, result, decision),
            equipment_changes=tuple(dict.fromkeys((*event.equipment_changes, *changes))),
        )
        self.active = None if resolution else updated
        return updated

    def _effect(
        self, event: TemperatureAnomaly, reading: float | None, result: FilterObservation, decision: str
    ) -> str:
        if reading is None:
            return "invalid"
        if result.mode == "off":
            return "unfiltered"
        if decision in ("pending", "rejected") and result.displayed == event.display_before:
            return "held"
        if event.effect == "attenuated":
            return "attenuated"
        if result.displayed != event.display_before:
            return "passed" if result.displayed == reading else "attenuated"
        if result.median == self._previous_median and event.effect != "smoothed":
            return "median_suppressed"
        return "smoothed"

    def _range(self, event: TemperatureAnomaly) -> TemperatureAnomaly:
        low = min(self._points, key=lambda p: p[1])
        high = max(self._points, key=lambda p: p[1])
        variation = round(high[1] - low[1], 6)
        if event.variation is not None and variation < event.variation:
            return event
        # Keep only the starting point, extremes in order and latest reading.
        points = [self._points[0], *sorted((low, high)), self._points[-1]]
        sequence: list[float] = []
        for _, value in points:
            if not sequence or value != sequence[-1]:
                sequence.append(value)
        return replace(
            event, minimum=low[1], minimum_at=low[0], maximum=high[1], maximum_at=high[0], sequence=tuple(sequence)
        )
