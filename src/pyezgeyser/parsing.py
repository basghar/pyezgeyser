"""Parsers for the firmware's JSON answers: bytes or text in, a model from `pyezgeyser.models` out.

Every parser takes the body as `bytes`/`str` (JSON text) or as already decoded JSON (a mapping, or a list for
`/api/schedules`), and raises `GeyserResponseError` for anything not shaped like the device's answer. No message ever
contains the body, and no error is chained to the decoder's exception (which would carry it).

`/wifiData`'s `localPassword` (`const.PASSWORD_KEY`) is removed from every decoded object, at any depth and by every
parser, before anything else sees it. Each model's `raw` is a read-only view of a private deep copy of the decoded
object (a schedule entry's `raw` is its own object). Use `dict(model.raw)` to serialise it.

Value rules, shared by all parsers:

- JSON text must be strict: `NaN`, `Infinity` and `-Infinity` refuse the body.
- A boolean is never a number. A number must be finite; a whole-number field takes an integer or an integral float.
- A flag is `true`/`false` or a number, non-zero being true (`/liveData` sends booleans, the others 0/1). In
  `/quickStatus` a flag must be a boolean, 0 or 1, as the Home Assistant integration requires.
- Strings are kept as sent, except that `/quickStatus.hw` and the `Identity` texts are trimmed, blank being None.
- `rssi` (and `/wifiData.signalStrength`) of 0 or more is no reading: None. A device clock of 0 or less is None.

Strictness per endpoint:

- `/quickStatus`: the fields `QuickStatus` lists as required must be present and well typed (they tell a geyser from a
  stranger). The others are None when missing or null and refuse the body when sent with the wrong kind of value. A
  `main` other than `top`/`bottom` is None.
- `/liveData`, `/data`, `/wifiStatus`, `/wifiData`, `/cloudStatus`, `/wifiScanResult`: like the Android app's DTOs, a
  missing or null field takes its default, but a field of the wrong kind refuses the body (the Android app fails the
  same way, though it also reads quoted numbers, which this library does not). Required: `/wifiStatus`'s
  `isConnected`, `mode`, `ssid` and `rssi`; `/cloudStatus`'s `state`; `/wifiScanResult`'s `status`.
- `/data` as an `Identity` (`parse_identity`): only a non-blank `host` and a MAC that formats to 12 hex digits are
  required; `device`, `ver` and `hw` are None when blank or not text.
- `/api/schedules`: the body must be a list of objects. Within an entry every field is lenient: missing or of the
  wrong kind, it is None (or blank), so `pyezgeyser.schedule` can refuse to guess.
"""

from __future__ import annotations

from collections.abc import Mapping
import contextlib
from datetime import time
import json
import math
import re
from types import MappingProxyType
from typing import Any, Final, NoReturn

from .const import (
    CLOUD_STATUS_PATH,
    DATA_PATH,
    LIVE_DATA_PATH,
    PASSWORD_KEY,
    QUICK_STATUS_PATH,
    SCHEDULES_PATH,
    WIFI_DATA_PATH,
    WIFI_SCAN_RESULT_PATH,
    WIFI_STATUS_PATH,
)
from .errors import GeyserResponseError
from .models import (
    CloudStatus,
    Diagnostics,
    Identity,
    LiveData,
    NetworkInfo,
    QuickStatus,
    Schedule,
    TankSensor,
    WifiScanResult,
    WifiStatus,
)

__all__ = [
    "JsonBody",
    "format_mac",
    "parse_cloud_status",
    "parse_diagnostics",
    "parse_identity",
    "parse_live_data",
    "parse_network_info",
    "parse_preset_timer",
    "parse_quick_status",
    "parse_schedules",
    "parse_wifi_scan_result",
    "parse_wifi_status",
]

type JsonBody = bytes | bytearray | str | Mapping[str, Any] | list[Any]
"""A response body: JSON text (`bytes` or `str`), or JSON already decoded."""

_MAC: Final = re.compile(r"[0-9a-f]{2}(?::[0-9a-f]{2}){5}")
_START: Final = re.compile(r"([0-9]{2}):([0-9]{2})(?::([0-9]{2}))?")
_INVALID: Final = object()

_TEMPERATURE_TARGET: Final = "temperatureTarget"
_SOURCE: Final = "source"
_SWITCH_OVER: Final = "switchOver"


# Decoding


def _without_password(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    return {key: value for key, value in pairs if key != PASSWORD_KEY}


def _refuse_constant(_constant: str) -> NoReturn:
    raise ValueError("not a JSON number")


def _clean(value: Any) -> Any:
    """A deep copy of decoded JSON with every password key removed."""
    if isinstance(value, Mapping):
        return {key: _clean(item) for key, item in value.items() if key != PASSWORD_KEY}
    if isinstance(value, list | tuple):
        return [_clean(item) for item in value]
    return value


def _decode(path: str, body: Any) -> Any:
    """`body` decoded and cleaned. Raised after the decoder's error is gone, so no error carries the body."""
    decoded: Any = _INVALID
    if isinstance(body, bytes | bytearray | memoryview | str):
        text = bytes(body) if isinstance(body, memoryview) else body
        with contextlib.suppress(ValueError, RecursionError):
            decoded = json.loads(text, object_pairs_hook=_without_password, parse_constant=_refuse_constant)
        if decoded is _INVALID:
            raise GeyserResponseError(f"{path}: the response is not valid JSON")
    else:
        decoded = body
    cleaned: Any = _INVALID
    with contextlib.suppress(RecursionError):
        cleaned = _clean(decoded)
    if cleaned is _INVALID:
        raise GeyserResponseError(f"{path}: the response is nested too deeply")
    return cleaned


def _object(path: str, body: Any) -> dict[str, Any]:
    decoded = _decode(path, body)
    if not isinstance(decoded, dict):
        raise GeyserResponseError(f"{path}: the response is not a JSON object")
    return decoded


# Values


def _finite(value: Any) -> float | None:
    """`value` as a finite float; None when it is not a JSON number (a boolean is not one)."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def _whole(value: Any) -> int | None:
    """`value` as an int when it is an integer or an integral float; None otherwise."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        return int(value)
    return None


def _signal(rssi: int | None) -> int | None:
    """No reading for 0 dBm and above: the firmware sends 0 while the station is not joined."""
    return rssi if rssi is not None and rssi < 0 else None


def _clock(seconds: int | None) -> int | None:
    return seconds if seconds is not None and seconds > 0 else None


def _trimmed(value: Any) -> str | None:
    return (value.strip() or None) if isinstance(value, str) else None


class _Fields:
    """Typed reads of one decoded object; a failure names the endpoint and the key, never a value."""

    __slots__ = ("_data", "_path")

    def __init__(self, path: str, data: dict[str, Any]) -> None:
        self._path = path
        self._data = data

    def _wrong(self, key: str) -> NoReturn:
        raise GeyserResponseError(f"{self._path}: unexpected value in field {key}")

    def _required[T](self, key: str, value: T | None) -> T:
        if value is None:
            if key not in self._data:
                raise GeyserResponseError(f"{self._path}: missing field {key}")
            self._wrong(key)
        return value

    def optional_number(self, key: str) -> float | None:
        """A finite number, or None when missing or null."""
        value = self._data.get(key)
        if value is None:
            return None
        number = _finite(value)
        return self._wrong(key) if number is None else number

    def optional_integer(self, key: str) -> int | None:
        """A whole number, or None when missing or null."""
        value = self._data.get(key)
        if value is None:
            return None
        number = _whole(value)
        return self._wrong(key) if number is None else number

    def optional_flag(self, key: str, *, binary: bool = False) -> bool | None:
        """A boolean or a number (non-zero true; only 0 or 1 when `binary`), or None when missing or null."""
        value = self._data.get(key)
        if value is None:
            return None
        if isinstance(value, bool):
            return value
        number = _finite(value)
        if number is None or (binary and number not in (0, 1)):
            self._wrong(key)
        return number != 0

    def optional_text(self, key: str) -> str | None:
        """A string, or None when missing or null."""
        value = self._data.get(key)
        if value is None:
            return None
        return value if isinstance(value, str) else self._wrong(key)

    def number(self, key: str, default: float | None = None) -> float:
        """A required finite number, or `default` when one is given and the field is missing or null."""
        value = self.optional_number(key)
        return default if value is None and default is not None else self._required(key, value)

    def integer(self, key: str, default: int | None = None) -> int:
        """A required whole number, or `default` when one is given and the field is missing or null."""
        value = self.optional_integer(key)
        return default if value is None and default is not None else self._required(key, value)

    def flag(self, key: str, default: bool | None = None, *, binary: bool = False) -> bool:
        """A required flag, or `default` when one is given and the field is missing or null."""
        value = self.optional_flag(key, binary=binary)
        return default if value is None and default is not None else self._required(key, value)

    def text(self, key: str, default: str | None = None) -> str:
        """A required string, or `default` when one is given and the field is missing or null."""
        value = self.optional_text(key)
        return default if value is None and default is not None else self._required(key, value)


def _read_only(data: dict[str, Any]) -> Mapping[str, Any]:
    return MappingProxyType(data)


# Parsers


def parse_quick_status(body: JsonBody) -> QuickStatus:
    """`GET /quickStatus`, strictly: the required fields must be present and every sent field well typed."""
    data = _object(QUICK_STATUS_PATH, body)
    fields = _Fields(QUICK_STATUS_PATH, data)
    main = fields.optional_text("main")
    hardware = fields.optional_text("hw")
    return QuickStatus(
        top=fields.number("top"),
        top_ok=fields.flag("topOk", binary=True),
        bottom=fields.number("bottom"),
        bottom_ok=fields.flag("bottomOk", binary=True),
        target_temp=fields.number("targetTemp"),
        burner1=fields.flag("burner1Status", binary=True),
        burner2=fields.flag("burner2Status", binary=True),
        element1=fields.flag("heatingElement1", binary=True),
        element2=fields.flag("heatingElement2", binary=True),
        source_code=fields.integer("source"),
        boost=fields.flag("boostMode", binary=True),
        vacation=fields.optional_flag("vacationMode", binary=True),
        current_temp=fields.optional_number("currentTemp"),
        main_sensor=_tank_sensor(main),
        timer_active=fields.optional_flag("timer", binary=True),
        remaining=fields.optional_integer("remaining"),
        rssi=_signal(fields.optional_integer("rssi")),
        cloud_connected=fields.optional_flag("mqtt", binary=True),
        gas=fields.optional_flag("gas", binary=True),
        load_shedding_minutes=fields.optional_integer("lsMin"),
        hardware=_trimmed(hardware),
        device_clock=_clock(fields.optional_integer("now")),
        raw=_read_only(data),
    )


def _tank_sensor(main: str | None) -> TankSensor | None:
    match (main or "").strip().lower():
        case "top":
            return TankSensor.TOP
        case "bottom":
            return TankSensor.BOTTOM
        case _:
            return None


def parse_live_data(body: JsonBody) -> LiveData:
    """`GET /liveData`: every field defaults when missing or null; a field of the wrong kind refuses the body."""
    data = _object(LIVE_DATA_PATH, body)
    fields = _Fields(LIVE_DATA_PATH, data)
    return LiveData(
        temperature=fields.number("temperature", 0.0),
        target_temp=fields.number("targetTemp", 0.0),
        boost=fields.flag("boostMode", False),
        vacation=fields.flag("vacationMode", False),
        source_code=fields.integer("sourceSelection", 0),
        switch_over=fields.flag("switchOverEnabled", False),
        preset_source_code=fields.integer("presetSource", 0),
        preset_switch_over=fields.flag("presetSwitchOver", False),
        preset_temperature=fields.number("presetTemperature", 0.0),
        preset_timer=fields.integer("presetTimer", 0),
        remaining=fields.integer("remainingTime", 0),
        device_clock=_clock(fields.optional_integer("currentUnixTime")),
        raw=_read_only(data),
    )


def parse_diagnostics(body: JsonBody) -> Diagnostics:
    """`GET /data`: every field defaults when missing or null; a field of the wrong kind refuses the body."""
    data = _object(DATA_PATH, body)
    fields = _Fields(DATA_PATH, data)
    return Diagnostics(
        model=fields.text("device", ""),
        hardware=fields.text("hw", ""),
        firmware_version=fields.text("ver", ""),
        hostname=fields.text("host", ""),
        ip=fields.text("ip", ""),
        mac=fields.text("mac", ""),
        rssi=_signal(fields.optional_integer("rssi")),
        bottom_temp=fields.number("ntc1", 0.0),
        bottom_valid=fields.flag("ntc1v", False),
        bottom_error=fields.flag("ntc1e", False),
        top_temp=fields.number("ntc2", 0.0),
        top_valid=fields.flag("ntc2v", False),
        top_error=fields.flag("ntc2e", False),
        master_temp=fields.number("tMaster", 0.0),
        target_temp=fields.number("tTarget", 0.0),
        burner1=fields.flag("b1", False),
        burner1_raw=fields.integer("b1raw", 0),
        burner2=fields.flag("b2", False),
        burner2_raw=fields.integer("b2raw", 0),
        element1=fields.flag("e1", False),
        element2=fields.flag("e2", False),
        boost=fields.flag("boost", False),
        heat_demand=fields.flag("heatDemand", False),
        reheat=fields.flag("reheat", False),
        gas=fields.flag("gas", True),
        valve_hold=fields.integer("valveHold", 0),
        valve_hold_errors=fields.integer("valveHoldErr", 0),
        valve_pull_errors=fields.integer("valvePullErr", 0),
        mains=fields.flag("mains", False),
        battery=fields.integer("battery", 0),
        battery_alarm=fields.flag("batteryAlarm", False),
        source_code=fields.integer("source", 0),
        switch_over=fields.flag("switchover", False),
        vacation=fields.flag("vacation", False),
        preset_timer=fields.integer("presetTimer", 0),
        preset_temp=fields.number("presetTemp", 0.0),
        preset_expiry=fields.text("presetExpiry", ""),
        remaining=fields.optional_integer("remaining"),
        load_shedding_remaining=fields.text("lsRemain", ""),
        schedule_count=fields.integer("schedules", 0),
        target_state=fields.integer("targetState", 0),
        reset_count=fields.integer("rstTotal", 0),
        reset_reason=fields.text("rstReason", ""),
        heap_free=fields.integer("heap", 0),
        heap_min_free=fields.integer("heapMin", 0),
        heap_largest_block=fields.integer("heapBlock", 0),
        nvs_used=fields.integer("nvsU", 0),
        nvs_total=fields.integer("nvsT", 0),
        time_text=fields.text("time", ""),
        uptime_text=fields.text("up", ""),
        wifi_drops=fields.integer("wifiDrops", 0),
        gateway_age_text=fields.text("gwAge", ""),
        raw=_read_only(data),
    )


def format_mac(text: str) -> str | None:
    """`text` as a lower-case, colon-separated MAC, or None when it is not 12 hex digits.

    Accepts the forms Home Assistant's `format_mac` does: `70:04:1D:12:34:56`, `70-04-1D-12-34-56`, `7004.1D12.3456`
    and `70041D123456`.
    """
    candidate = text.strip()
    if len(candidate) == 17 and candidate.count(":") == 5:
        formatted = candidate.lower()
    else:
        if len(candidate) == 17 and candidate.count("-") == 5:
            candidate = candidate.replace("-", "")
        elif len(candidate) == 14 and candidate.count(".") == 2:
            candidate = candidate.replace(".", "")
        if len(candidate) != 12:
            return None
        formatted = ":".join(candidate.lower()[index : index + 2] for index in range(0, 12, 2))
    return formatted if _MAC.fullmatch(formatted) else None


def parse_identity(body: JsonBody) -> Identity:
    """`GET /data` as who answers: it must name a host and a MAC; the versions are None when blank."""
    data = _object(DATA_PATH, body)
    hostname = _trimmed(data.get("host"))
    mac_text = data.get("mac")
    mac = format_mac(mac_text) if isinstance(mac_text, str) else None
    if hostname is None or mac is None:
        raise GeyserResponseError(f"{DATA_PATH}: the response names no geyser")
    return Identity(
        mac=mac,
        hostname=hostname,
        model=_trimmed(data.get("device")),
        sw_version=_trimmed(data.get("ver")),
        hw_version=_trimmed(data.get("hw")),
    )


def parse_preset_timer(body: JsonBody) -> int | None:
    """`/data.presetTimer`, leniently: the running timer's end in device-clock seconds (0 without one).

    None when the body is not a JSON object or the field is missing or not a whole number, so a caller that reads one
    `/data` body for both `parse_identity` and the timer's end never loses the identity over this field.
    """
    try:
        value = _object(DATA_PATH, body).get("presetTimer")
    except GeyserResponseError:
        return None
    return value if type(value) is int else None


def parse_schedules(body: JsonBody) -> tuple[Schedule, ...]:
    """`GET /api/schedules`: a list of objects, each read leniently (see `Schedule`)."""
    decoded = _decode(SCHEDULES_PATH, body)
    if not isinstance(decoded, list):
        raise GeyserResponseError(f"{SCHEDULES_PATH}: the response is not a JSON list")
    for index, entry in enumerate(decoded):
        if not isinstance(entry, dict):
            raise GeyserResponseError(f"{SCHEDULES_PATH}: entry {index} is not an object")
    return tuple(_schedule(entry) for entry in decoded)


def _schedule(entry: dict[str, Any]) -> Schedule:
    source = _variable(entry, _SOURCE)
    switch_over = _variable(entry, _SWITCH_OVER)
    return Schedule(
        id=_text_or_blank(entry.get("id")),
        enabled=_lenient_flag(entry.get("isEnabled")),
        repeats=_lenient_flag(entry.get("repetitionIsEnabled")),
        repetition_period=_text_or_blank(entry.get("repetitionPeriod")),
        start=_start(entry.get("start")),
        weekdays=_weekdays(entry.get("weekdays")),
        target_temp=_variable(entry, _TEMPERATURE_TARGET),
        source_code=_whole(source),
        switch_over={0.0: False, 1.0: True}.get(switch_over) if switch_over is not None else None,
        raw=_read_only(entry),
    )


def _text_or_blank(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _lenient_flag(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    number = _finite(value)
    return None if number is None else number != 0


def _start(value: Any) -> time | None:
    """`HH:MM` or `HH:MM:SS` as a `datetime.time`; None for anything else."""
    if not isinstance(value, str) or (match := _START.fullmatch(value)) is None:
        return None
    hour, minute, second = match.groups()
    try:
        return time(int(hour), int(minute), int(second or 0))
    except ValueError:
        return None


def _weekdays(value: Any) -> tuple[bool, bool, bool, bool, bool, bool, bool] | None:
    """Seven day flags, Sunday first; None unless exactly seven JSON booleans."""
    if not isinstance(value, list) or len(value) != 7 or not all(isinstance(day, bool) for day in value):
        return None
    return (value[0], value[1], value[2], value[3], value[4], value[5], value[6])


def _variable(entry: dict[str, Any], name: str) -> float | None:
    """The first `targetVariables` value named `name`; None when it is missing or not a finite number."""
    variables = entry.get("targetVariables")
    if not isinstance(variables, list):
        return None
    for variable in variables:
        if isinstance(variable, dict) and variable.get("targetVariableId") == name:
            return _finite(variable.get("value"))
    return None


def parse_wifi_status(body: JsonBody) -> WifiStatus:
    """`GET /wifiStatus`: `isConnected`, `mode`, `ssid` and `rssi` are required; the rest default."""
    data = _object(WIFI_STATUS_PATH, body)
    fields = _Fields(WIFI_STATUS_PATH, data)
    return WifiStatus(
        connected=fields.flag("isConnected"),
        mode=fields.text("mode"),
        ssid=fields.text("ssid"),
        rssi=_signal(fields.integer("rssi")),
        hostname=fields.text("hostname", ""),
        local_ip=fields.text("localIp", ""),
        ap_minutes_left=fields.integer("apMinutesLeft", 0),
        trial_pending=fields.flag("trialPending", False),
        trial_ssid=fields.text("trialSsid", ""),
        rolled_back=fields.flag("rolledBack", False),
        restored_ssid=fields.text("restoredSsid", ""),
        fallback_ssid=fields.text("fallbackSsid", ""),
        raw=_read_only(data),
    )


def parse_network_info(body: JsonBody) -> NetworkInfo:
    """`GET /wifiData`, without its `localPassword`: every field defaults when missing or null."""
    data = _object(WIFI_DATA_PATH, body)
    fields = _Fields(WIFI_DATA_PATH, data)
    return NetworkInfo(
        connected=fields.flag("isConnected", False),
        connected_ssid=fields.text("connectedSsid", ""),
        local_ssid=fields.text("localSsid", ""),
        local_ip=fields.text("localIp", ""),
        ap_ssid=fields.text("apSsid", ""),
        ap_ip=fields.text("apIp", ""),
        cloud_connected=fields.flag("mqttConnected", False),
        cloud_loop=fields.flag("mqttLoop", False),
        rssi=_signal(fields.optional_integer("signalStrength")),
        raw=_read_only(data),
    )


def parse_cloud_status(body: JsonBody) -> CloudStatus:
    """`GET /cloudStatus`: `state` is required, `ago` and `left` default."""
    data = _object(CLOUD_STATUS_PATH, body)
    fields = _Fields(CLOUD_STATUS_PATH, data)
    return CloudStatus(
        state=fields.text("state"),
        ago=fields.integer("ago", -1),
        left=fields.integer("left", 0),
        raw=_read_only(data),
    )


def parse_wifi_scan_result(body: JsonBody) -> WifiScanResult:
    """`GET /wifiScanResult`: `status` is required; the rest is kept in `raw` only."""
    data = _object(WIFI_SCAN_RESULT_PATH, body)
    return WifiScanResult(status=_Fields(WIFI_SCAN_RESULT_PATH, data).text("status"), raw=_read_only(data))
