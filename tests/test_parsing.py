"""Tests for `pyezgeyser.parsing`, on the captured (anonymised) firmware 1.4.0 bodies in `tests/fixtures/`."""

from collections.abc import Callable
from datetime import time
import json
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest

from pyezgeyser.const import PASSWORD_KEY
from pyezgeyser.errors import GeyserResponseError
from pyezgeyser.models import HeatingMode, TankSensor
from pyezgeyser.parsing import (
    format_mac,
    parse_cloud_status,
    parse_diagnostics,
    parse_identity,
    parse_live_data,
    parse_network_info,
    parse_quick_status,
    parse_schedules,
    parse_wifi_scan_result,
    parse_wifi_status,
)

FIXTURES = Path(__file__).parent / "fixtures"


def _bytes(name: str) -> bytes:
    return (FIXTURES / f"{name}.json").read_bytes()


def _decoded(name: str) -> Any:
    return json.loads(_bytes(name))


def _with(name: str, **changes: Any) -> dict[str, Any]:
    body: dict[str, Any] = _decoded(name)
    body.update(changes)
    return body


def _without(name: str, *keys: str) -> dict[str, Any]:
    body: dict[str, Any] = _decoded(name)
    for key in keys:
        del body[key]
    return body


def _refused(parser: Callable[[Any], object], body: Any) -> GeyserResponseError:
    with pytest.raises(GeyserResponseError) as caught:
        parser(body)
    error = caught.value
    # No message names a body, and no error carries the decoder's exception (which holds the whole document).
    assert error.__cause__ is None
    assert error.__context__ is None
    return error


PARSERS: dict[str, Callable[[Any], object]] = {
    "quick_status": parse_quick_status,
    "live_data": parse_live_data,
    "data": parse_diagnostics,
    "wifi_status": parse_wifi_status,
    "wifi_data": parse_network_info,
    "cloud_status": parse_cloud_status,
    "wifi_scan_result": parse_wifi_scan_result,
}


# Fixtures


def test_quick_status_fixture() -> None:
    status = parse_quick_status(_bytes("quick_status"))

    assert (status.top, status.top_ok, status.bottom, status.bottom_ok, status.target_temp) == (
        43.1,
        True,
        40.7,
        True,
        0.0,
    )
    assert (status.burner1, status.burner2, status.element1, status.element2) == (False, False, False, False)
    assert (status.source_code, status.boost, status.vacation) == (1, False, False)
    assert (status.current_temp, status.main_sensor, status.timer_active, status.remaining) == (
        43.06,
        TankSensor.TOP,
        False,
        0,
    )
    assert (status.rssi, status.cloud_connected, status.gas, status.load_shedding_minutes) == (-64, True, True, 0)
    assert (status.hardware, status.device_clock) == ("v2", 1794329436)
    assert status.raw == _decoded("quick_status")
    assert isinstance(status.top, float)
    assert isinstance(status.target_temp, float)


def test_live_data_fixture() -> None:
    live = parse_live_data(_bytes("live_data"))

    assert (live.temperature, live.target_temp, live.boost, live.vacation) == (42.82, 0.0, False, False)
    assert (live.source_code, live.switch_over, live.preset_source_code, live.preset_switch_over) == (
        1,
        False,
        3,
        False,
    )
    assert (live.preset_temperature, live.preset_timer, live.remaining, live.device_clock) == (0.0, 0, 0, 1794329436)
    assert live.mode is HeatingMode.GAS_ONLY
    assert live.raw == _decoded("live_data")


def test_diagnostics_fixture() -> None:
    diagnostics = parse_diagnostics(_bytes("data"))

    assert (diagnostics.model, diagnostics.hardware, diagnostics.firmware_version) == (
        "Hybrid geyser · v2",
        "v2",
        "1.4.0",
    )
    assert (diagnostics.hostname, diagnostics.ip, diagnostics.mac) == (
        "ezgeyser-70041D123456",
        "192.168.1.50",
        "70:04:1D:12:34:56",
    )
    assert diagnostics.rssi == -61
    assert (diagnostics.bottom_temp, diagnostics.bottom_valid, diagnostics.bottom_error) == (40.3, True, False)
    assert (diagnostics.top_temp, diagnostics.top_valid, diagnostics.top_error) == (42.8, True, False)
    assert (diagnostics.master_temp, diagnostics.target_temp) == (42.8, 0.0)
    assert (diagnostics.burner1, diagnostics.burner1_raw, diagnostics.burner2, diagnostics.burner2_raw) == (
        False,
        2445,
        False,
        2445,
    )
    assert (diagnostics.gas, diagnostics.mains, diagnostics.source_code, diagnostics.switch_over) == (
        True,
        True,
        1,
        False,
    )
    assert (diagnostics.preset_timer, diagnostics.preset_temp, diagnostics.preset_expiry) == (0, 0.0, "Not Set")
    assert diagnostics.remaining is None  # not in the captured body
    assert diagnostics.load_shedding_remaining == ""
    assert (diagnostics.schedule_count, diagnostics.target_state, diagnostics.reset_count) == (7, 1, 2)
    assert diagnostics.reset_reason == "POWERON (power or EN pin)"
    assert (diagnostics.heap_free, diagnostics.heap_min_free, diagnostics.heap_largest_block) == (73928, 13428, 56308)
    assert (diagnostics.nvs_used, diagnostics.nvs_total, diagnostics.wifi_drops) == (172, 630, 0)
    assert (diagnostics.time_text, diagnostics.uptime_text, diagnostics.gateway_age_text) == (
        "Tue, 2026-11-10 04:50:36 PM",
        "0d 5h 10m 15s",
        "",
    )
    assert diagnostics.firmware_supported
    assert diagnostics.raw == _decoded("data")


def test_identity_fixture() -> None:
    identity = parse_identity(_bytes("data"))

    assert (identity.mac, identity.hostname) == ("70:04:1d:12:34:56", "ezgeyser-70041D123456")
    assert (identity.model, identity.sw_version, identity.hw_version) == ("Hybrid geyser · v2", "1.4.0", "v2")


def test_schedules_fixture() -> None:
    (schedule,) = parse_schedules(_bytes("schedules"))

    assert (schedule.id, schedule.enabled, schedule.repeats, schedule.repetition_period) == (
        "1a2b3c4d5e6f7",
        True,
        True,
        "weekly",
    )
    assert schedule.start == time(4, 30)
    assert schedule.weekdays == (True,) * 7
    assert (schedule.target_temp, schedule.source_code, schedule.switch_over) == (50.0, 1, False)
    assert schedule.mode is HeatingMode.GAS_ONLY
    assert schedule.raw == _decoded("schedules")[0]


def test_wifi_status_fixture() -> None:
    wifi = parse_wifi_status(_bytes("wifi_status"))

    assert (wifi.connected, wifi.mode, wifi.ssid, wifi.rssi) == (True, "sta", "HomeWiFi", -64)
    assert (wifi.hostname, wifi.local_ip, wifi.ap_minutes_left) == ("ezgeyser-70041D123456", "192.168.1.50", 0)
    assert (wifi.trial_pending, wifi.trial_ssid, wifi.rolled_back, wifi.restored_ssid, wifi.fallback_ssid) == (
        False,
        "",
        False,
        "",
        "",
    )
    assert wifi.raw == _decoded("wifi_status")


def test_network_info_fixture() -> None:
    network = parse_network_info(_bytes("wifi_data"))

    assert (network.connected, network.connected_ssid, network.local_ssid) == (True, "HomeWiFi", "HomeWiFi")
    assert (network.local_ip, network.ap_ssid, network.ap_ip) == ("192.168.1.50", "", "192.168.4.1")
    assert (network.cloud_connected, network.cloud_loop, network.rssi) == (True, True, -64)
    assert network.raw == _decoded("wifi_data")


def test_cloud_status_fixture() -> None:
    cloud = parse_cloud_status(_bytes("cloud_status"))

    assert (cloud.state, cloud.ago, cloud.left, cloud.registered) == ("registered", -1, 0, True)


def test_wifi_scan_result_fixture() -> None:
    result = parse_wifi_scan_result(_bytes("wifi_scan_result"))

    assert result.status == "failed"
    assert result.raw == {"status": "failed"}


# Input forms and `raw`


@pytest.mark.parametrize("name", [*PARSERS, "schedules"])
def test_bytes_text_and_decoded_bodies_parse_the_same(name: str) -> None:
    parser = parse_schedules if name == "schedules" else PARSERS[name]
    body = _bytes(name)

    expected = parser(body)

    assert parser(body.decode()) == expected
    assert parser(bytearray(body)) == expected
    assert parser(memoryview(body)) == expected  # type: ignore[arg-type]
    assert parser(_decoded(name)) == expected


@pytest.mark.parametrize("name", list(PARSERS))
def test_raw_is_a_read_only_copy(name: str) -> None:
    body = _decoded(name)

    model = PARSERS[name](body)
    raw = model.raw  # type: ignore[attr-defined]

    assert isinstance(raw, MappingProxyType)
    with pytest.raises(TypeError):
        raw["extra"] = 1  # type: ignore[index]
    body["extra"] = 1
    assert "extra" not in raw
    assert " raw=" not in repr(model)


def test_raw_keeps_fields_the_models_do_not_name() -> None:
    status = parse_quick_status(_with("quick_status", futureField=[1, {"a": 2}]))

    assert status.raw["futureField"] == [1, {"a": 2}]


def test_decoded_raw_is_a_deep_copy() -> None:
    body = _decoded("schedules")

    (schedule,) = parse_schedules(body)
    body[0]["targetVariables"].clear()

    assert len(schedule.raw["targetVariables"]) == 3


def test_raw_of_a_parsed_model_parses_again() -> None:
    status = parse_quick_status(_bytes("quick_status"))

    assert parse_quick_status(status.raw) == status


# The password


SECRET = "secret-wifi-password"


def _with_password() -> dict[str, Any]:
    return _with("wifi_data", **{PASSWORD_KEY: SECRET})


@pytest.mark.parametrize("form", ["bytes", "text", "decoded"])
def test_network_info_never_keeps_the_password(form: str) -> None:
    decoded = _with_password()
    text = json.dumps(decoded)
    body: Any = {"bytes": text.encode(), "text": text, "decoded": decoded}[form]

    network = parse_network_info(body)

    assert PASSWORD_KEY not in network.raw
    assert SECRET not in repr(network)
    assert SECRET not in repr(dict(network.raw))
    assert SECRET not in json.dumps(dict(network.raw))
    assert decoded[PASSWORD_KEY] == SECRET  # the caller's object is not changed


@pytest.mark.parametrize("parser", list(PARSERS.values()))
def test_every_parser_removes_the_password(parser: Callable[[Any], object]) -> None:
    name = next(key for key, value in PARSERS.items() if value is parser)
    body = _with(name, **{PASSWORD_KEY: SECRET}, nested={PASSWORD_KEY: SECRET, "list": [{PASSWORD_KEY: SECRET}]})

    model = parser(body)

    assert SECRET not in repr(model)
    assert SECRET not in repr(dict(model.raw))  # type: ignore[attr-defined]


def test_schedules_remove_the_password() -> None:
    body = _decoded("schedules")
    body[0][PASSWORD_KEY] = SECRET

    (schedule,) = parse_schedules(json.dumps(body))

    assert SECRET not in repr(dict(schedule.raw))


@pytest.mark.parametrize(
    "changes",
    [{"isConnected": SECRET}, {"signalStrength": SECRET}, {"localIp": 5}],
)
def test_refusing_network_info_never_names_the_password(changes: dict[str, Any]) -> None:
    body = {**_with_password(), **changes}

    error = _refused(parse_network_info, json.dumps(body).encode())

    assert SECRET not in str(error)
    assert SECRET not in repr(error)


@pytest.mark.parametrize(
    "body",
    [
        '{"localPassword": "secret-wifi-password", "isConnected": ',
        '{"localPassword": "secret-wifi-password"} trailing',
        '["localPassword", "secret-wifi-password"]',
    ],
)
def test_invalid_bodies_never_name_the_password(body: str) -> None:
    error = _refused(parse_network_info, body)

    assert SECRET not in str(error)
    assert SECRET not in repr(error)


# Bodies that are not the device's answer


@pytest.mark.parametrize("parser", list(PARSERS.values()))
@pytest.mark.parametrize(
    "body",
    [b"", b"<html>printer</html>", b"[]", b"null", b"5", b'"text"', b"\xff\xfe\x00", b"{", "[" * 100_000],
)
def test_bodies_that_are_not_an_object_are_refused(parser: Callable[[Any], object], body: Any) -> None:
    error = _refused(parser, body)

    assert "printer" not in str(error)


@pytest.mark.parametrize("parser", list(PARSERS.values()))
@pytest.mark.parametrize("body", [None, 5, "[]", [1], (), True])
def test_decoded_values_that_are_not_an_object_are_refused(parser: Callable[[Any], object], body: Any) -> None:
    _refused(parser, body)


@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
def test_non_standard_json_numbers_are_refused(constant: str) -> None:
    text = _bytes("live_data").decode().replace('"temperature":42.82', f'"temperature":{constant}')

    _refused(parse_live_data, text)


def test_error_messages_never_contain_the_body() -> None:
    marker = "MARKER-7f3a"
    body = _with("quick_status", top=marker, hw=marker)

    error = _refused(parse_quick_status, json.dumps(body))

    assert marker not in str(error)
    assert "top" in str(error)
    assert str(error).startswith("/quickStatus")


# /quickStatus


QUICK_REQUIRED = [
    "top",
    "topOk",
    "bottom",
    "bottomOk",
    "targetTemp",
    "burner1Status",
    "burner2Status",
    "heatingElement1",
    "heatingElement2",
    "source",
    "boostMode",
]
QUICK_OPTIONAL = [
    "vacationMode",
    "currentTemp",
    "main",
    "timer",
    "remaining",
    "rssi",
    "mqtt",
    "gas",
    "lsMin",
    "hw",
    "now",
]


@pytest.mark.parametrize("field", QUICK_REQUIRED)
def test_quick_status_without_a_required_field_is_refused(field: str) -> None:
    assert field in str(_refused(parse_quick_status, _without("quick_status", field)))
    assert field in str(_refused(parse_quick_status, _with("quick_status", **{field: None})))


def test_quick_status_without_the_optional_fields_reads_the_rest() -> None:
    status = parse_quick_status(_without("quick_status", *QUICK_OPTIONAL))

    assert status.top == 43.1
    assert all(getattr(status, name) is None for name in _OPTIONAL_ATTRIBUTES)


_OPTIONAL_ATTRIBUTES = [
    "vacation",
    "current_temp",
    "main_sensor",
    "timer_active",
    "remaining",
    "rssi",
    "cloud_connected",
    "gas",
    "load_shedding_minutes",
    "hardware",
    "device_clock",
]


def test_quick_status_null_optional_fields_are_none() -> None:
    status = parse_quick_status(_with("quick_status", **dict.fromkeys(QUICK_OPTIONAL)))

    assert all(getattr(status, name) is None for name in _OPTIONAL_ATTRIBUTES)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("topOk", 2),
        ("topOk", -1),
        ("topOk", 0.5),
        ("topOk", "1"),
        ("topOk", []),
        ("burner1Status", "true"),
        ("boostMode", "1"),
        ("top", "43.1"),
        ("top", True),
        ("top", {}),
        ("targetTemp", False),
        ("source", 1.5),
        ("source", "1"),
        ("source", True),
        ("vacationMode", 2),
        ("vacationMode", "0"),
        ("currentTemp", "43.06"),
        ("currentTemp", True),
        ("main", 1),
        ("timer", 5),
        ("remaining", "25"),
        ("remaining", False),
        ("remaining", 2.5),
        ("rssi", "-64"),
        ("rssi", -64.5),
        ("rssi", True),
        ("mqtt", 2),
        ("mqtt", "1"),
        ("gas", 2),
        ("lsMin", "10"),
        ("hw", 2),
        ("now", "1794329436"),
        ("now", 1.5),
    ],
)
def test_quick_status_value_of_the_wrong_kind_is_refused(field: str, value: Any) -> None:
    error = _refused(parse_quick_status, _with("quick_status", **{field: value}))

    assert field in str(error)


@pytest.mark.parametrize(("value", "expected"), [(True, True), (False, False), (1, True), (0, False), (1.0, True)])
def test_quick_status_flags_take_booleans_or_zero_and_one(value: Any, expected: bool) -> None:
    status = parse_quick_status(_with("quick_status", topOk=value, mqtt=value))

    assert status.top_ok is expected
    assert status.cloud_connected is expected


def test_quick_status_numbers_are_floats_and_integers() -> None:
    status = parse_quick_status(_with("quick_status", top=43, source=2.0, remaining=25.0, now=1794329436.0))

    assert (status.top, type(status.top)) == (43.0, float)
    assert (status.source_code, type(status.source_code)) == (2, int)
    assert (status.remaining, status.device_clock) == (25, 1794329436)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf"), 10**400])
def test_quick_status_temperatures_must_be_finite(value: Any) -> None:
    _refused(parse_quick_status, _with("quick_status", top=value))
    _refused(parse_quick_status, _with("quick_status", currentTemp=value))


@pytest.mark.parametrize("rssi", [0, 5])
def test_quick_status_reads_a_non_negative_rssi_as_no_reading(rssi: int) -> None:
    assert parse_quick_status(_with("quick_status", rssi=rssi)).rssi is None


@pytest.mark.parametrize("now", [0, -5])
def test_quick_status_unsent_device_clock_is_none(now: int) -> None:
    status = parse_quick_status(_with("quick_status", now=now))

    assert status.device_clock is None
    assert status.device_time is None


@pytest.mark.parametrize(
    ("main", "expected"),
    [
        ("top", TankSensor.TOP),
        ("bottom", TankSensor.BOTTOM),
        (" Bottom ", TankSensor.BOTTOM),
        ("middle", None),
        ("", None),
    ],
)
def test_quick_status_main_sensor(main: str, expected: TankSensor | None) -> None:
    assert parse_quick_status(_with("quick_status", main=main)).main_sensor is expected


@pytest.mark.parametrize(("hw", "expected"), [("v1", "v1"), (" v2 ", "v2"), ("", None), ("  ", None)])
def test_quick_status_hardware_is_trimmed(hw: str, expected: str | None) -> None:
    assert parse_quick_status(_with("quick_status", hw=hw)).hardware == expected


def test_quick_status_unknown_source_code_is_kept() -> None:
    status = parse_quick_status(_with("quick_status", source=9))

    assert (status.source_code, status.source) == (9, None)


def test_quick_status_load_shedding() -> None:
    status = parse_quick_status(_with("quick_status", gas=0, lsMin=7))

    assert (status.gas, status.load_shedding, status.load_shedding_minutes) == (False, True, 7)


# Defaulted models: /liveData, /data, /wifiStatus, /wifiData, /cloudStatus


def test_live_data_defaults_every_field() -> None:
    live = parse_live_data({})

    assert (live.temperature, live.target_temp, live.boost, live.vacation, live.source_code) == (
        0.0,
        0.0,
        False,
        False,
        0,
    )
    assert (live.preset_timer, live.remaining, live.device_clock) == (0, 0, None)


def test_live_data_null_fields_take_their_defaults() -> None:
    live = parse_live_data(dict.fromkeys(_decoded("live_data")))

    assert live == parse_live_data({})


@pytest.mark.parametrize(
    ("value", "expected"), [(True, True), (False, False), (1, True), (0, False), (2, True), (-1, True), (0.0, False)]
)
def test_lenient_flags_take_booleans_or_numbers(value: Any, expected: bool) -> None:
    assert parse_live_data({"boostMode": value}).boost is expected
    assert parse_diagnostics({"ntc1e": value}).bottom_error is expected
    assert parse_network_info({"mqttLoop": value}).cloud_loop is expected


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("boostMode", "true"),
        ("boostMode", float("nan")),
        ("boostMode", []),
        ("temperature", "42.8"),
        ("temperature", True),
        ("temperature", float("inf")),
        ("presetTimer", 1.5),
        ("presetTimer", False),
        ("remainingTime", "5"),
        ("currentUnixTime", "1794329436"),
    ],
)
def test_live_data_value_of_the_wrong_kind_is_refused(field: str, value: Any) -> None:
    assert field in str(_refused(parse_live_data, _with("live_data", **{field: value})))


def test_live_data_unsent_clock_is_none() -> None:
    assert parse_live_data(_with("live_data", currentUnixTime=0)).device_clock is None


def test_diagnostics_defaults_every_field() -> None:
    diagnostics = parse_diagnostics({})

    assert (diagnostics.model, diagnostics.mac, diagnostics.rssi, diagnostics.gas, diagnostics.remaining) == (
        "",
        "",
        None,
        True,
        None,
    )
    assert not diagnostics.firmware_supported


def test_diagnostics_reads_fields_outside_the_captured_body() -> None:
    diagnostics = parse_diagnostics(_with("data", remaining=25, lsRemain="07:30", gwAge="3s", rssi=0))

    assert (diagnostics.remaining, diagnostics.load_shedding_remaining, diagnostics.gateway_age_text) == (
        25,
        "07:30",
        "3s",
    )
    assert diagnostics.rssi is None


@pytest.mark.parametrize(
    ("field", "value"),
    [("ver", 140), ("ntc1", "40.3"), ("ntc1v", "1"), ("heap", 1.5), ("heap", True), ("rssi", "-61")],
)
def test_diagnostics_value_of_the_wrong_kind_is_refused(field: str, value: Any) -> None:
    assert field in str(_refused(parse_diagnostics, _with("data", **{field: value})))


@pytest.mark.parametrize("field", ["isConnected", "mode", "ssid", "rssi"])
def test_wifi_status_without_a_required_field_is_refused(field: str) -> None:
    assert field in str(_refused(parse_wifi_status, _without("wifi_status", field)))
    assert field in str(_refused(parse_wifi_status, _with("wifi_status", **{field: None})))


def test_wifi_status_defaults_the_rest() -> None:
    wifi = parse_wifi_status({"isConnected": False, "mode": "ap", "ssid": "", "rssi": 0})

    assert (wifi.connected, wifi.mode, wifi.ssid, wifi.rssi, wifi.wifi_level) == (False, "ap", "", None, None)
    assert (wifi.hostname, wifi.ap_minutes_left, wifi.trial_pending, wifi.rolled_back) == ("", 0, False, False)


@pytest.mark.parametrize(
    ("field", "value"), [("isConnected", "yes"), ("mode", 1), ("rssi", -64.5), ("trialPending", "0")]
)
def test_wifi_status_value_of_the_wrong_kind_is_refused(field: str, value: Any) -> None:
    assert field in str(_refused(parse_wifi_status, _with("wifi_status", **{field: value})))


def test_network_info_defaults_every_field() -> None:
    network = parse_network_info({})

    assert (network.connected, network.local_ip, network.rssi) == (False, "", None)


@pytest.mark.parametrize("signal", [0, 3])
def test_network_info_non_negative_signal_is_no_reading(signal: int) -> None:
    assert parse_network_info(_with("wifi_data", signalStrength=signal)).rssi is None


def test_cloud_status_requires_a_state() -> None:
    _refused(parse_cloud_status, {"ago": 5})
    _refused(parse_cloud_status, {"state": None})
    _refused(parse_cloud_status, {"state": 1})


def test_cloud_status_defaults_and_states() -> None:
    cloud = parse_cloud_status({"state": "connecting"})

    assert (cloud.state, cloud.ago, cloud.left, cloud.registered) == ("connecting", -1, 0, False)
    _refused(parse_cloud_status, {"state": "registered", "ago": "5"})


def test_wifi_scan_result_requires_a_status() -> None:
    _refused(parse_wifi_scan_result, {})
    _refused(parse_wifi_scan_result, {"status": 0})
    result = parse_wifi_scan_result({"status": "done", "networks": []})
    assert result.raw["networks"] == []


# Identity and MACs


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("70:04:1D:12:34:56", "70:04:1d:12:34:56"),
        ("70-04-1D-12-34-56", "70:04:1d:12:34:56"),
        ("70041D123456", "70:04:1d:12:34:56"),
        ("70041d123456", "70:04:1d:12:34:56"),
        ("7004.1D12.3456", "70:04:1d:12:34:56"),
        (" 70:04:1D:12:34:56 ", "70:04:1d:12:34:56"),
        ("", None),
        ("not-a-mac", None),
        ("70:04:1D:12:34", None),
        ("70:04:1D:12:34:5G", None),
        ("70041D12345G", None),
        ("7:004:1D:12:34:56", None),
        ("70:04-1D:12:34:56", None),
        ("70041D1234567", None),
    ],
)
def test_format_mac(text: str, expected: str | None) -> None:
    assert format_mac(text) == expected


@pytest.mark.parametrize("mac", ["70041D123456", "70-04-1D-12-34-56"])
def test_identity_formats_the_mac(mac: str) -> None:
    assert parse_identity(_with("data", mac=mac)).mac == "70:04:1d:12:34:56"


@pytest.mark.parametrize(
    "changes",
    [{"host": ""}, {"host": "   "}, {"host": None}, {"host": 5}, {"mac": "not-a-mac"}, {"mac": None}, {"mac": 70041}],
)
def test_identity_without_a_host_or_mac_is_refused(changes: dict[str, Any]) -> None:
    _refused(parse_identity, _with("data", **changes))


def test_identity_without_the_versions_reads_none() -> None:
    identity = parse_identity({"host": " ezgeyser-70041D123456 ", "mac": "70:04:1D:12:34:56", "ver": " ", "hw": 2})

    assert identity.hostname == "ezgeyser-70041D123456"
    assert (identity.model, identity.sw_version, identity.hw_version) == (None, None, None)


# Schedules


def _schedule(**changes: Any) -> dict[str, Any]:
    entry: dict[str, Any] = _decoded("schedules")[0]
    entry.update(changes)
    return entry


def _variables(**values: Any) -> list[dict[str, Any]]:
    return [{"targetVariableId": name, "value": value} for name, value in values.items()]


@pytest.mark.parametrize("body", [{}, {"schedules": []}, "{}", "5", "null", 5, None])
def test_schedules_body_that_is_not_a_list_is_refused(body: Any) -> None:
    _refused(parse_schedules, body)


@pytest.mark.parametrize("entry", [None, 5, "entry", [], True])
def test_schedules_entry_that_is_not_an_object_is_refused(entry: Any) -> None:
    _refused(parse_schedules, [_schedule(), entry])


def test_schedules_empty_list() -> None:
    assert parse_schedules(b"[]") == ()


def test_schedule_with_nothing_reads_as_unknown() -> None:
    (schedule,) = parse_schedules([{}])

    assert (schedule.id, schedule.enabled, schedule.repeats, schedule.repetition_period, schedule.start) == (
        "",
        None,
        None,
        "",
        None,
    )
    assert (schedule.weekdays, schedule.target_temp, schedule.source_code, schedule.switch_over) == (
        None,
        None,
        None,
        None,
    )
    assert schedule.raw == {}


def test_schedule_fields_of_the_wrong_kind_read_as_unknown() -> None:
    entry = {
        "id": 5,
        "isEnabled": "yes",
        "repetitionIsEnabled": None,
        "repetitionPeriod": 7,
        "start": 430,
        "weekdays": "all",
        "targetVariables": {"temperatureTarget": 50},
    }

    (schedule,) = parse_schedules([entry])

    assert (schedule.id, schedule.enabled, schedule.repeats, schedule.repetition_period, schedule.start) == (
        "",
        None,
        None,
        "",
        None,
    )
    assert (schedule.weekdays, schedule.target_temp, schedule.source_code, schedule.switch_over) == (
        None,
        None,
        None,
        None,
    )


@pytest.mark.parametrize(
    ("value", "expected"), [(True, True), (False, False), (1, True), (0, False), (float("nan"), None)]
)
def test_schedule_enabled_flag(value: Any, expected: bool | None) -> None:
    (schedule,) = parse_schedules([_schedule(isEnabled=value)])

    assert schedule.enabled is expected


@pytest.mark.parametrize(
    ("start", "expected"),
    [
        ("04:30", time(4, 30)),
        ("00:00", time(0, 0)),
        ("23:59", time(23, 59)),
        ("04:30:15", time(4, 30, 15)),
        ("24:00", None),
        ("12:60", None),
        ("4:30", None),
        ("04:30Z", None),
        ("04:30+05:00", None),
        ("0430", None),
        ("04:30:15.5", None),
        ("", None),
        ("٠٤:٣٠", None),
    ],
)
def test_schedule_start(start: str, expected: time | None) -> None:
    (schedule,) = parse_schedules([_schedule(start=start)])

    assert schedule.start == expected


@pytest.mark.parametrize(
    "weekdays",
    [[True] * 6, [True] * 8, [1, 1, 1, 1, 1, 1, 1], [True, True, True, True, True, True, None], None, "1111111"],
)
def test_schedule_weekdays_need_exactly_seven_booleans(weekdays: Any) -> None:
    (schedule,) = parse_schedules([_schedule(weekdays=weekdays)])

    assert schedule.weekdays is None


def test_schedule_weekdays_are_sunday_first() -> None:
    days = [True, False, False, False, False, False, False]

    (schedule,) = parse_schedules([_schedule(weekdays=days)])

    assert schedule.weekdays == tuple(days)


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ({"temperatureTarget": 45, "source": 2, "switchOver": 1}, (45.0, 2, True)),
        ({"temperatureTarget": 0, "source": 3.0, "switchOver": 0.0}, (0.0, 3, False)),
        ({"temperatureTarget": 42.5, "source": 1.5, "switchOver": 2}, (42.5, None, None)),
        ({"temperatureTarget": True, "source": False, "switchOver": True}, (None, None, None)),
        ({"temperatureTarget": "50", "source": "1", "switchOver": "0"}, (None, None, None)),
        ({"temperatureTarget": float("nan"), "source": None}, (None, None, None)),
    ],
)
def test_schedule_target_variables(values: dict[str, Any], expected: tuple[Any, ...]) -> None:
    (schedule,) = parse_schedules([_schedule(targetVariables=_variables(**values))])

    assert (schedule.target_temp, schedule.source_code, schedule.switch_over) == expected


def test_schedule_target_variables_first_match_wins_and_junk_is_skipped() -> None:
    variables = [5, "x", {"value": 9}, *_variables(temperatureTarget=40), *_variables(temperatureTarget=55)]

    (schedule,) = parse_schedules([_schedule(targetVariables=variables)])

    assert (schedule.target_temp, schedule.source_code, schedule.switch_over) == (40.0, None, None)


def test_schedules_each_entry_keeps_its_own_raw() -> None:
    first = _schedule(id="a")
    second = _schedule(id="b", extra={"x": 1})

    parsed = parse_schedules([first, second])

    assert [schedule.raw["id"] for schedule in parsed] == ["a", "b"]
    assert parsed[1].raw["extra"] == {"x": 1}
    assert all(isinstance(schedule.raw, MappingProxyType) for schedule in parsed)


def test_decoded_body_nested_too_deeply_is_refused() -> None:
    nested: Any = []
    for _ in range(100_000):
        nested = [nested]

    _refused(parse_live_data, {"deep": nested})


def test_parse_preset_timer_is_lenient() -> None:
    from pyezgeyser.parsing import parse_preset_timer

    assert parse_preset_timer(b'{"presetTimer": 1794333036, "host": "x"}') == 1794333036
    assert parse_preset_timer(b'{"presetTimer": 0}') == 0
    assert parse_preset_timer(b'{"presetTimer": "soon"}') is None
    assert parse_preset_timer(b'{"presetTimer": true}') is None
    assert parse_preset_timer(b"{}") is None
    assert parse_preset_timer(b"[1]") is None
    assert parse_preset_timer(b"not json") is None
