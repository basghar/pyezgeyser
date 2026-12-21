"""Incident classification, real filter decisions and rolling retention."""

import json
from typing import Any

from conftest import load_fixture
import pytest

from pyezgeyser import (
    GeyserSmoother,
    OutlierFilter,
    Smoothing,
    TankSensor,
    TemperatureAnomaly,
    TemperatureAnomalyTracker,
    TemperatureMonitoring,
    TemperatureSmoothing,
)
from pyezgeyser.parsing import parse_diagnostics, parse_quick_status


def feed(smoother: GeyserSmoother, at: float, top: float | None, **changes: Any) -> float | None:
    raw = {**load_fixture("quick_status"), "top": top if top is not None else -273, "topOk": int(top is not None)}
    return smoother.quick_status(parse_quick_status({**raw, **changes}), at).top_temperature


@pytest.mark.parametrize(
    ("settings", "decision", "effect", "rejected"),
    [
        (None, "unfiltered", "unfiltered", 0),
        (TemperatureSmoothing(), "none", "median_suppressed", 0),
        (TemperatureSmoothing(outlier_filter=OutlierFilter()), "rejected", "held", 2),
    ],
)
def test_same_excursion_different_filter_outcomes(
    settings: TemperatureSmoothing | None, decision: str, effect: str, rejected: int
) -> None:
    smoother = GeyserSmoother(Smoothing(temperature=settings))
    tracker = TemperatureAnomalyTracker()
    events: list[TemperatureAnomaly] = []
    smoother.add_anomaly_listener(tracker.record)
    unsubscribe = smoother.add_anomaly_listener(events.append)
    for at in range(10):
        feed(smoother, at, 55, heatingElement1=0)
    for at, raw in enumerate([61, 61, 55], 10):
        feed(smoother, at, raw, heatingElement1=1)
    assert [e.phase for e in events] == ["detected", "updated", "resolved"]
    assert len({e.incident_id for e in events}) == 1
    event = events[-1]
    assert event.flags == ("spike",)
    assert event.sequence == (55, 61, 55)
    assert event.equipment_changes == ("element1_on",)
    assert event.variation == event.deviation == 6
    assert event.samples == 2
    assert (event.decision, event.effect, event.rejected_samples) == (decision, effect, rejected)
    assert tracker.summary(TankSensor.BOTTOM).total_incidents == 0
    assert tracker.total_incidents == 1
    assert tracker.rejected_samples == rejected
    unsubscribe()
    feed(smoother, 13, 50)
    assert len(events) == 3
    assert tracker.total_incidents == 2


def test_aggressive_small_rejection_and_confirmation() -> None:
    outliers = OutlierFilter(min_deviation=1.5, confirmation_samples=8)
    smoother = GeyserSmoother(Smoothing(temperature=TemperatureSmoothing(outlier_filter=outliers)))
    tracker = TemperatureAnomalyTracker()
    smoother.add_anomaly_listener(tracker.record)
    for at, raw in enumerate([55] * 10 + [56.7, 55]):
        feed(smoother, at, raw)
    assert tracker.rejected_samples == 1
    assert not tracker.top_swings
    for at in range(12, 20):
        feed(smoother, at, 61)
    event = tracker.top_swings[0]
    assert event.filter_mode == "aggressive"
    assert event.decision == "confirmed"
    assert event.effect == "attenuated"
    assert event.rejected_samples == 0
    assert tracker.total_incidents == 2


def test_dropout_and_abnormal_recovery_count_once() -> None:
    smoother = GeyserSmoother(Smoothing(temperature=TemperatureSmoothing(outlier_filter=OutlierFilter())))
    tracker = TemperatureAnomalyTracker()
    smoother.add_anomaly_listener(tracker.record)
    for at, value in enumerate([55] * 10 + [None, None, 61, 55]):
        feed(smoother, at, value)
    summary = tracker.summary(TankSensor.TOP)
    assert summary.counts == {"dropout": 1, "spike": 1}
    assert summary.total_incidents == summary.rejected_samples == 1
    assert summary.top_swings[0].minimum == 55
    assert summary.top_swings[0].seconds_between_extremes == 3
    for at in range(14, 21):
        feed(smoother, at, None)
    feed(smoother, 21, 34)
    assert tracker.total_incidents == 2
    assert len(tracker.top_swings) == 1


def test_ranking_expiry_and_restart() -> None:
    smoother = GeyserSmoother()
    tracker = TemperatureAnomalyTracker()
    smoother.add_anomaly_listener(tracker.record)
    for at, value in enumerate([33, 24, 33, 38, 33, 26, 33, 29, 30.8]):
        feed(smoother, at, value)
    assert [e.variation for e in tracker.top_swings] == [9, 7, 5]
    restored = TemperatureAnomalyTracker()
    restored.restore(json.loads(json.dumps(tracker.snapshot())))
    assert restored.total_incidents == 4
    assert restored.top_swings == tracker.top_swings
    expired = restored.top_swings[0].updated + 86400
    summary = restored.summary(now=expired)
    assert [e.variation for e in summary.top_swings] == [7, 5, 4]
    dip = summary.top_swings[-1]
    assert dip.resolution == "interrupted"
    assert dip.deviation == -4
    assert dip.sequence == (33, 29, 30.8)
    assert restored.summary(now=expired + 60).total_incidents == 0


def test_reset_gap_and_off_diagnostics() -> None:
    tracker = TemperatureAnomalyTracker()
    smoother = GeyserSmoother(Smoothing(temperature=None))
    smoother.add_anomaly_listener(tracker.record)
    for t, value in ((1, 40), (40, 50), (41, 44)):
        body = {**load_fixture("data"), "ntc2": value}
        smoother.diagnostics(parse_diagnostics(body), t)
    smoother.reset()
    assert tracker.total_incidents == 1
    assert tracker.top_swings[0].resolution == "interrupted"
    assert tracker.top_swings[0].variation == 6


def test_noise_and_gradual_ramp() -> None:
    tracker = TemperatureAnomalyTracker()
    smoother = GeyserSmoother()
    smoother.add_anomaly_listener(tracker.record)
    for at in range(100):
        feed(smoother, at, 45 + at * 0.1)
    assert tracker.total_incidents == 0
    for at in range(100, 160):
        feed(smoother, at, 55.8 if at % 2 else 54.2)
    assert tracker.summary().counts == {"excessive_noise": 1}
    assert not tracker.top_swings


def test_configurable_window_and_listener_failure(caplog: pytest.LogCaptureFixture) -> None:
    tracker = TemperatureAnomalyTracker(window_seconds=3, threshold=1)
    smoother = GeyserSmoother(monitoring=tracker.monitoring)

    def broken(event: TemperatureAnomaly) -> None:
        raise RuntimeError("listener")

    remove = smoother.add_anomaly_listener(broken)
    smoother.add_anomaly_listener(tracker.record)
    feed(smoother, 0, 20)
    feed(smoother, 4, 30)
    assert tracker.total_incidents == 0
    feed(smoother, 5, 31.1)
    remove()
    assert "Temperature anomaly listener failed" in caplog.text
    assert tracker.top_swings[0].variation == 1.1


@pytest.mark.parametrize("invalid", [0, -1, float("inf"), float("nan"), True])
def test_invalid_settings(invalid: float) -> None:
    with pytest.raises(ValueError, match="threshold"):
        TemperatureMonitoring(threshold=invalid)
    with pytest.raises(ValueError, match="retention_hours"):
        TemperatureAnomalyTracker(retention_hours=invalid)
