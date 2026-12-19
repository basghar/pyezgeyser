"""Reading smoothing: the filters (ported from the Home Assistant integration), the smoother and the client."""

from collections.abc import Awaitable, Callable, Sequence
import json
from types import SimpleNamespace
from typing import Any, cast

from aiohttp import web
from aiohttp.test_utils import TestServer
from conftest import fixture_bytes, load_fixture
import pytest

import pyezgeyser
from pyezgeyser import smoothing
from pyezgeyser.client import GeyserClient
from pyezgeyser.models import Diagnostics, LiveData, NetworkInfo, QuickStatus, WifiStatus
from pyezgeyser.parsing import (
    parse_diagnostics,
    parse_live_data,
    parse_network_info,
    parse_quick_status,
    parse_wifi_status,
)
from pyezgeyser.smoothing import (
    GeyserSmoother,
    OutlierFilter,
    RssiFilter,
    RssiSmoothing,
    Smoothing,
    TemperatureFilter,
    TemperatureSmoothing,
)

STALE_AFTER = TemperatureSmoothing().stale_after


def _feed(readings: Sequence[float | None], start: float = 1000.0) -> list[float | None]:
    smoothed = TemperatureFilter()
    return [smoothed.update(reading, start + second) for second, reading in enumerate(readings)]


def quick(**changes: Any) -> QuickStatus:
    return parse_quick_status({**load_fixture("quick_status"), **changes})


def without_main(**changes: Any) -> QuickStatus:
    body = {**load_fixture("quick_status"), **changes}
    del body["main"]
    return parse_quick_status(body)


def diagnostics(**changes: Any) -> Diagnostics:
    return parse_diagnostics({**load_fixture("data"), **changes})


def live(**changes: Any) -> LiveData:
    return parse_live_data({**load_fixture("live_data"), **changes})


def wifi(**changes: Any) -> WifiStatus:
    return parse_wifi_status({**load_fixture("wifi_status"), **changes})


def network(**changes: Any) -> NetworkInfo:
    return parse_network_info({**load_fixture("wifi_data"), **changes})


# The filters, as in the Home Assistant integration.


def test_the_first_reading_shows_as_it_is() -> None:
    assert _feed([43.1]) == [43.1]


def test_scatter_around_the_real_temperature_never_changes_the_value() -> None:
    scatter = [43.1, 43.3, 42.9, 43.2, 43.0, 43.4, 42.8, 43.1, 43.2, 43.0] * 6

    assert set(_feed(scatter)) == {43.1}


def test_a_one_off_jump_is_dropped() -> None:
    assert set(_feed([43.1] * 10 + [44.4] + [43.1] * 10)) == {43.1}


def test_a_real_change_shows_within_half_a_minute_and_settles() -> None:
    values = cast(list[float], _feed([40.0] * 30 + [45.0] * 90))

    assert values[29] == 40.0
    assert values[30 + 25] >= 44.5
    assert values[30 + 30] >= 44.7
    assert abs(values[-1] - 45.0) < 0.2


def test_a_sensor_fault_is_unknown_at_once_and_the_next_reading_shows_as_it_is() -> None:
    assert _feed([43.1, 43.1, None, 47.5]) == [43.1, 43.1, None, 47.5]


def test_after_a_long_gap_the_next_reading_shows_as_it_is() -> None:
    smoothed = TemperatureFilter()
    smoothed.update(43.1, 1000.0)

    assert smoothed.update(47.5, 1000.0 + STALE_AFTER + 1) == 47.5


def test_wifi_rounding_holds_through_boundary_noise_and_follows_a_larger_change() -> None:
    smoothed = RssiFilter()
    readings = [-64, -63, -62, -63, -62, -61, -62, -63, -62, -64, -81]

    assert [smoothed.update(reading, 1000.0 + second) for second, reading in enumerate(readings)] == [
        -65, -65, -65, -65, -65, -60, -60, -60, -60, -65, -80,
    ]  # fmt: skip


def test_wifi_rounding_resets_after_a_missing_reading_or_long_gap() -> None:
    smoothed = RssiFilter()
    assert smoothed.update(-64, 1000.0) == -65
    assert smoothed.update(None, 1001.0) is None
    assert smoothed.update(-62, 1002.0) == -60
    assert smoothed.update(-63, 1002.0 + STALE_AFTER + 1) == -65


# The settings.


def test_the_defaults_are_the_integrations() -> None:
    assert TemperatureSmoothing() == TemperatureSmoothing(
        spike_window=5, time_constant=10.0, deadband=0.2, stale_after=30.0
    )
    assert RssiSmoothing() == RssiSmoothing(step=5, hysteresis=1, stale_after=30.0)
    assert Smoothing() == Smoothing(temperature=TemperatureSmoothing(), rssi=RssiSmoothing())


@pytest.mark.parametrize(
    "changes",
    [
        {"outlier_filter": True},
        {"smooth": 1},
        {"spike_window": 0},
        {"spike_window": 2.0},
        {"spike_window": True},
        {"time_constant": 0},
        {"time_constant": float("nan")},
        {"deadband": -0.1},
        {"stale_after": 0},
    ],
)
def test_temperature_settings_are_checked(changes: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match=next(iter(changes))):
        TemperatureSmoothing(**changes)


@pytest.mark.parametrize(
    "changes", [{"step": 0}, {"step": 2.5}, {"hysteresis": -1}, {"stale_after": 0}, {"stale_after": -1.0}]
)
def test_rssi_settings_are_checked(changes: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match=next(iter(changes))):
        RssiSmoothing(**changes)


def test_settings_are_frozen_keyword_only_values() -> None:
    with pytest.raises(TypeError):
        TemperatureSmoothing(5)  # type: ignore[call-arg]
    with pytest.raises(AttributeError):
        TemperatureSmoothing().deadband = 0.5  # type: ignore[misc]


def test_a_spike_window_of_one_and_no_deadband_follow_every_reading_through_the_average() -> None:
    smoothed = TemperatureFilter(TemperatureSmoothing(spike_window=1, time_constant=0.001, deadband=0.0))

    assert [smoothed.update(reading, 1000.0 + second) for second, reading in enumerate([43.1, 44.4, 43.1])] == [
        43.1,
        44.4,
        43.1,
    ]


def test_a_wider_deadband_holds_the_value_longer() -> None:
    smoothed = TemperatureFilter(TemperatureSmoothing(deadband=1.0, time_constant=0.001))
    values = [smoothed.update(reading, 1000.0 + second) for second, reading in enumerate([40.0] * 5 + [40.9] * 5)]

    assert set(values) == {40.0}


def test_a_shorter_stale_after_starts_over_sooner() -> None:
    smoothed = TemperatureFilter(TemperatureSmoothing(stale_after=5.0))
    smoothed.update(43.1, 1000.0)

    assert smoothed.update(47.5, 1006.0) == 47.5


def test_reset_forgets_the_readings() -> None:
    smoothed = TemperatureFilter()
    smoothed.update(43.1, 1000.0)
    smoothed.reset()

    assert smoothed.value is None
    assert smoothed.update(47.5, 1001.0) == 47.5


def test_rssi_step_and_hysteresis_are_configurable() -> None:
    smoothed = RssiFilter(RssiSmoothing(step=10, hysteresis=0, stale_after=5.0))

    assert smoothed.update(-64, 1000.0) == -60
    assert smoothed.update(-66, 1001.0) == -70
    assert smoothed.update(-66, 1007.0) == -70
    assert smoothed.value == -70


# The smoother.


def test_quick_status_temperatures_and_rssi_are_smoothed_and_raw_is_untouched() -> None:
    smoother = GeyserSmoother()
    smoother.quick_status(quick(), 1000.0)
    spike = quick(top=44.4, bottom=42.0, currentTemp=44.43, rssi=-62)

    smoothed = smoother.quick_status(spike, 1001.0)

    assert (smoothed.top, smoothed.bottom, smoothed.current_temp, smoothed.rssi) == (43.1, 40.7, 43.1, -65)
    assert smoothed.raw == spike.raw
    assert smoothed.raw["top"] == 44.4
    assert smoothed.target_temp == spike.target_temp
    assert smoothed.device_clock == spike.device_clock
    assert (spike.top, spike.current_temp, spike.rssi) == (44.4, 44.43, -62)


def test_the_first_reading_is_rounded_to_a_tenth() -> None:
    smoothed = GeyserSmoother().quick_status(quick(), 1000.0)

    assert (smoothed.top, smoothed.bottom, smoothed.current_temp, smoothed.rssi) == (43.1, 40.7, 43.1, -65)


def test_an_invalid_sensor_keeps_the_value_sent_and_starts_over() -> None:
    smoother = GeyserSmoother()
    smoother.quick_status(quick(), 1000.0)

    faulty = smoother.quick_status(quick(top=-273.0, topOk=0, main="bottom", currentTemp=40.72), 1001.0)
    back = smoother.quick_status(quick(top=47.5), 1002.0)

    assert (faulty.top, faulty.top_temperature, faulty.current_temp) == (-273.0, None, 40.7)
    assert back.top == 47.5


@pytest.mark.parametrize(
    ("changes", "current"),
    [
        ({}, 43.1),
        ({"main": "bottom", "currentTemp": 40.72}, 40.7),
        ({"topOk": 0, "top": -273.0, "currentTemp": 40.72}, 40.7),
        ({"bottomOk": 0, "bottom": -273.0, "topOk": 0, "top": -273.0, "currentTemp": -273.0}, -273.0),
        ({"bottomOk": 0, "bottom": -273.0, "main": "bottom", "currentTemp": -273.0}, -273.0),
    ],
)
def test_current_temp_follows_the_sensor_it_copies(changes: dict[str, Any], current: float) -> None:
    assert GeyserSmoother().quick_status(quick(**changes), 1000.0).current_temp == current


def test_current_temp_without_a_main_sensor_follows_top_while_it_is_valid() -> None:
    smoother = GeyserSmoother()
    with_top = smoother.quick_status(without_main(), 1000.0)
    without_top = smoother.quick_status(without_main(topOk=0, top=-273.0, currentTemp=40.72), 1001.0)

    assert with_top.main_sensor is None
    assert (with_top.current_temp, without_top.current_temp) == (43.1, 40.7)


def test_an_unsent_current_temp_stays_unsent() -> None:
    status = parse_quick_status({k: v for k, v in load_fixture("quick_status").items() if k != "currentTemp"})

    assert GeyserSmoother().quick_status(status, 1000.0).current_temp is None


def test_diagnostics_share_the_quick_status_filters() -> None:
    smoother = GeyserSmoother()
    smoother.quick_status(quick(top=43.1, bottom=40.7, rssi=-64), 1000.0)

    smoothed = smoother.diagnostics(diagnostics(ntc2=44.4, ntc1=42.0, tMaster=44.4, rssi=-62), 1001.0)

    assert (smoothed.top_temp, smoothed.bottom_temp, smoothed.master_temp, smoothed.rssi) == (43.1, 40.7, 43.1, -65)
    assert smoothed.raw["ntc2"] == 44.4


def test_quick_status_shares_the_diagnostics_filters() -> None:
    smoother = GeyserSmoother()
    smoother.diagnostics(diagnostics(ntc2=43.1, ntc1=40.7), 1000.0)

    status = smoother.quick_status(quick(top=44.4, bottom=42.0, currentTemp=44.43), 1001.0)

    assert (status.top, status.bottom, status.current_temp) == (43.1, 40.7, 43.1)


@pytest.mark.parametrize(
    ("changes", "master"),
    [
        ({}, 42.8),
        ({"ntc2v": 0, "ntc2": -273.0, "tMaster": 40.3}, 40.3),
        ({"ntc2v": 0, "ntc2": -273.0, "ntc1v": 0, "ntc1": -273.0, "tMaster": -273.0}, -273.0),
    ],
)
def test_master_temp_follows_top_while_it_is_valid_else_bottom(changes: dict[str, Any], master: float) -> None:
    smoothed = GeyserSmoother().diagnostics(diagnostics(**changes), 1000.0)

    assert smoothed.master_temp == master
    if changes.get("ntc2v") == 0:
        assert smoothed.top_temp == -273.0


def test_live_data_has_its_own_filter() -> None:
    smoother = GeyserSmoother()
    smoother.quick_status(quick(top=50.0, currentTemp=50.0), 1000.0)

    first = smoother.live_data(live(temperature=42.82), 1001.0)
    spike = smoother.live_data(live(temperature=44.4), 1002.0)

    assert (first.temperature, spike.temperature) == (42.8, 42.8)
    assert spike.raw["temperature"] == 44.4
    assert spike.target_temp == 0.0


def test_every_rssi_shares_one_filter() -> None:
    smoother = GeyserSmoother()

    readings = [
        smoother.quick_status(quick(rssi=-64), 1000.0).rssi,
        smoother.wifi_status(wifi(rssi=-62), 1001.0).rssi,
        smoother.network_info(network(signalStrength=-62), 1002.0).rssi,
        smoother.diagnostics(diagnostics(rssi=-61), 1003.0).rssi,
        smoother.wifi_status(wifi(rssi=-62), 1004.0).rssi,
    ]

    assert readings == [-65, -65, -65, -60, -60]


def test_a_missing_rssi_resets_it() -> None:
    smoother = GeyserSmoother()
    smoother.wifi_status(wifi(rssi=-64), 1000.0)

    assert smoother.wifi_status(wifi(rssi=0), 1001.0).rssi is None
    assert smoother.network_info(network(signalStrength=-62), 1002.0).rssi == -60


def test_without_temperature_smoothing_temperatures_pass_through() -> None:
    smoother = GeyserSmoother(Smoothing(temperature=None))
    smoother.quick_status(quick(), 1000.0)

    status = smoother.quick_status(quick(top=44.4, currentTemp=44.43, rssi=-62), 1001.0)
    data = smoother.diagnostics(diagnostics(ntc2=44.4), 1002.0)

    assert (status.top, status.current_temp, status.rssi) == (44.4, 44.43, -65)
    assert (data.top_temp, data.master_temp) == (44.4, 42.8)
    assert smoother.live_data(live(), 1003.0) == live()
    assert smoother.smoothing.temperature is None


def test_without_rssi_smoothing_rssi_passes_through() -> None:
    smoother = GeyserSmoother(Smoothing(rssi=None))

    assert smoother.quick_status(quick(rssi=-64), 1000.0).rssi == -64
    assert smoother.wifi_status(wifi(rssi=-62), 1001.0) == wifi(rssi=-62)
    assert smoother.network_info(network(signalStrength=-63), 1002.0).rssi == -63
    assert smoother.diagnostics(diagnostics(rssi=-61), 1003.0).rssi == -61


def test_reset_starts_every_filter_over() -> None:
    smoother = GeyserSmoother()
    smoother.quick_status(quick(), 1000.0)
    smoother.live_data(live(), 1000.0)
    smoother.reset()

    status = smoother.quick_status(quick(top=44.4, bottom=42.0, rssi=-61), 1001.0)

    assert (status.top, status.bottom, status.rssi) == (44.4, 42.0, -60)
    assert smoother.live_data(live(temperature=44.4), 1001.0).temperature == 44.4


def test_at_defaults_to_the_monotonic_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [1000.0]
    monkeypatch.setattr(smoothing, "time", SimpleNamespace(monotonic=lambda: now[0]))
    smoother = GeyserSmoother()
    smoother.quick_status(quick())
    now[0] += STALE_AFTER + 1

    assert smoother.quick_status(quick(top=47.5)).top == 47.5


def test_the_smoother_is_exported() -> None:
    for name in (
        "GeyserSmoother",
        "OutlierFilter",
        "Smoothing",
        "TemperatureSmoothing",
        "RssiSmoothing",
        "TemperatureFilter",
    ):
        assert name in pyezgeyser.__all__
    assert pyezgeyser.RssiFilter is RssiFilter


# The client.


@pytest.fixture
async def geyser(aiohttp_server: Callable[..., Awaitable[TestServer]]) -> tuple[int, list[dict[str, Any]]]:
    """A geyser on 127.0.0.1 answering the fixtures, and `/quickStatus` with each queued body in turn."""
    queued: list[dict[str, Any]] = []

    async def quick_status(_request: web.Request) -> web.Response:
        body = json.dumps(queued.pop(0)).encode() if queued else fixture_bytes("quick_status")
        return web.Response(body=body, content_type="application/json")

    async def fixture(request: web.Request) -> web.Response:
        name = {"/data": "data", "/liveData": "live_data", "/wifiStatus": "wifi_status", "/wifiData": "wifi_data"}
        return web.Response(body=fixture_bytes(name[request.path]), content_type="application/json")

    app = web.Application()
    app.router.add_get("/quickStatus", quick_status)
    for path in ("/data", "/liveData", "/wifiStatus", "/wifiData"):
        app.router.add_get(path, fixture)
    server = await aiohttp_server(app)
    return cast(int, server.port), queued


async def test_a_smoothing_client_smooths_successive_reads(geyser: tuple[int, list[dict[str, Any]]]) -> None:
    port, queued = geyser
    queued += [load_fixture("quick_status"), {**load_fixture("quick_status"), "top": 44.4, "currentTemp": 44.43}]
    async with GeyserClient("127.0.0.1", port=port, smoothing=Smoothing()) as client:
        first = await client.quick_status()
        spike = await client.quick_status()
        data = await client.diagnostics()
        await client.live_data()
        await client.wifi_status()
        info = await client.network_info()
        identity = await client.identity()
        body = await client.get_json("/data")

    assert isinstance(client.smoother, GeyserSmoother)
    assert client.smoother.smoothing == Smoothing()
    assert (first.top, spike.top, spike.current_temp, spike.rssi) == (43.1, 43.1, 43.1, -65)
    assert spike.raw["top"] == 44.4
    assert data.top_temp != 42.8  # shares the top filter with `/quickStatus`
    assert info.rssi == -65
    assert identity.mac == "70:04:1d:12:34:56"
    assert body["ntc2"] == 42.8


async def test_a_client_without_smoothing_returns_the_readings(geyser: tuple[int, list[dict[str, Any]]]) -> None:
    port, queued = geyser
    queued += [load_fixture("quick_status"), {**load_fixture("quick_status"), "top": 44.4, "currentTemp": 44.43}]
    async with GeyserClient("127.0.0.1", port=port) as client:
        await client.quick_status()
        spike = await client.quick_status()
        data = await client.diagnostics()

    assert client.smoother is None
    assert (spike.top, spike.current_temp, spike.rssi) == (44.4, 44.43, -64)
    assert (data.top_temp, data.rssi) == (42.8, -61)


@pytest.mark.parametrize(
    "changes",
    [
        {"window_seconds": 0},
        {"window_seconds": float("inf")},
        {"min_deviation": False},
        {"min_deviation": -1},
        {"sigma_threshold": float("nan")},
        {"sigma_threshold": 0},
        {"confirmation_samples": 1},
        {"confirmation_samples": 2.5},
        {"confirmation_samples": True},
        {"dropout_tolerance": -1},
        {"dropout_tolerance": float("inf")},
    ],
)
def test_outlier_settings_are_checked(changes: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match=next(iter(changes))):
        OutlierFilter(**changes)


def _steady(*, smooth: bool = True, **changes: Any) -> TemperatureFilter:
    sensor = TemperatureFilter(TemperatureSmoothing(smooth=smooth, outlier_filter=OutlierFilter(**changes)))
    for i in range(20):
        assert sensor.update(54.9, i) == 54.9
    return sensor


@pytest.mark.parametrize("spike", [77.7, 45.6])
@pytest.mark.parametrize("count", [1, 2, 3, 4])
def test_short_excursion_after_sensor_fault_never_enters_average(spike: float, count: int) -> None:
    sensor = _steady()
    assert sensor.update(None, 20) is None
    assert sensor.value is None
    for i in range(21, 21 + count):
        assert sensor.update(spike, i) == 54.9
    for i in range(21 + count, 60):
        assert sensor.update(54.9, i) == 54.9


def test_confirmation_replays_step_at_original_times() -> None:
    sensor = _steady()
    reference = TemperatureFilter()
    for i in range(20):
        reference.update(54.9, i)
    for t in [20, 21.2, 22, 23.8]:
        reference.update(46.0, t)
        assert sensor.update(46.0, t) == 54.9
    for t in [24, 25, 26, 30, 35]:
        assert sensor.update(46.0, t) == reference.update(46.0, t)
        assert sensor.value is not None
        assert sensor.value < 54.9


def test_outlier_only_preserves_precision_and_restarts_confirmation_on_reversal() -> None:
    sensor = _steady(smooth=False, confirmation_samples=3)
    for i, reading in enumerate((60.0, 60.0, 48.0, 48.0), 20):
        assert sensor.update(reading, i) == 54.9
    assert sensor.update(48.123, 24) == 48.123


def test_fault_cancels_pending_and_duplicate_times_do_not_confirm() -> None:
    sensor = _steady(smooth=False, confirmation_samples=2)
    assert sensor.update(60, 20) == 54.9
    assert sensor.update(60, 20) == 54.9
    assert sensor.update(None, 21) is None
    assert sensor.update(60, 22) == 54.9
    assert sensor.update(60, 23) == 60


def test_long_fault_staleness_and_explicit_reset_forget_reference_and_pending() -> None:
    sensor = _steady()
    assert sensor.update(None, 20) is None
    assert sensor.update(77.7, 22.01) == 77.7
    sensor = _steady()
    assert sensor.update(77.7, 20) == 54.9
    assert sensor.update(77.7, 51) == 77.7
    sensor = _steady()
    assert sensor.update(77.7, 20) == 54.9
    sensor.reset()
    assert sensor.update(77.7, 21) == 77.7


def test_window_is_in_seconds_and_needs_five_recent_samples() -> None:
    sensor = _steady(smooth=False, window_seconds=6)
    assert sensor.update(60, 21) == 54.9
    assert sensor.update(60, 21.1) == 60


def test_hampel_uses_scaled_mad_and_absolute_floor() -> None:
    sensor = _steady(smooth=False)
    assert sensor.update(56.8, 20) == 56.8
    for sigma, expected in [(3.0, 53.0), (2.0, 50.0)]:
        sensor = TemperatureFilter(
            TemperatureSmoothing(smooth=False, outlier_filter=OutlierFilter(sigma_threshold=sigma))
        )
        for i, value in enumerate([49, 51, 49, 51, 50]):
            sensor.update(value, i)
        assert sensor.update(53.0, 5) == expected


@pytest.mark.parametrize("slope", [-0.3, 0.3])
def test_gradual_ramps_match_standard_filter(slope: float) -> None:
    sensor = TemperatureFilter(TemperatureSmoothing(outlier_filter=OutlierFilter()))
    reference = TemperatureFilter()
    for i in range(100):
        reading = 50 + i * slope
        assert sensor.update(reading, i) == reference.update(reading, i)


def test_outlier_windows_are_per_sensor_and_leave_raw_readings_untouched() -> None:
    smoother = GeyserSmoother(Smoothing(temperature=TemperatureSmoothing(smooth=False, outlier_filter=OutlierFilter())))
    for i in range(10):
        smoother.quick_status(quick(), i)
    status = smoother.quick_status(quick(top=77.7, bottom=41.2, currentTemp=77.7), 10)
    assert status.raw["top"] == 77.7
    assert (status.top, status.current_temp, status.bottom) == (43.1, 43.1, 41.2)
    assert smoother.live_data(live(temperature=77.7), 10).temperature == 77.7
