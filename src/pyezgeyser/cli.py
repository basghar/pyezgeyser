"""The `pyezgeyser` command: read a geyser, change its four controls, or find geysers on the local network.

`pyezgeyser [options] HOST COMMAND` talks to one geyser; `pyezgeyser [options] discover` browses mDNS and lists the
candidates that answer like a geyser. Every change asks for confirmation unless `--yes` is given, and is refused
without it when there is no terminal to ask on. Errors go to stderr with exit code 1; usage errors exit with 2.
"""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import fields, is_dataclass
from datetime import date, datetime, time
from enum import Enum
import json
import sys
from typing import Any, Final

from . import __version__, discovery
from .client import GeyserClient
from .clock import clock_off, device_wall_clock
from .const import (
    CLOCK_TOLERANCE,
    HTTP_PORT,
    PASSWORD_KEY,
    REQUEST_TIMEOUT,
    TIMER_MINUTES,
    TIMER_OFF_TEMPERATURE,
    TIMER_TEMPERATURES,
)
from .errors import GeyserCommandError, GeyserConnectionError, GeyserError, GeyserResponseError, RequestRefused
from .models import (
    CloudStatus,
    Diagnostics,
    HeatingMode,
    HeatingSource,
    LiveData,
    NextEvent,
    QuickStatus,
    Schedule,
    TankSensor,
    TimerRequest,
    WifiStatus,
)
from .schedule import estimated_timer_end, next_event, preset_end

PROG = "pyezgeyser"
DISCOVER = "discover"

_Read = Callable[[GeyserClient], Awaitable[Any]]

_READS: dict[str, tuple[str, _Read]] = {
    "status": ("temperatures, heating, timer, Wi-Fi and cloud at a glance", lambda client: client.quick_status()),
    "live": ("the Timer page's state: mode, preset timer, device time", lambda client: client.live_data()),
    "diagnostics": ("full diagnostics", lambda client: client.diagnostics()),
    "identity": ("MAC, hostname, model and firmware", lambda client: client.identity()),
    "schedules": ("the schedule entries, as a table", lambda client: client.schedules()),
    "wifi": ("the Wi-Fi link", lambda client: client.wifi_status()),
    "network": ("network details (the stored password is never shown)", lambda client: client.network_info()),
    "cloud": ("registration with the vendor cloud", lambda client: client.cloud_status()),
    "scan-result": ("the last Wi-Fi scan result", lambda client: client.wifi_scan_result()),
}

# Read-only properties added to a model's fields in the output, per model type.
_DERIVED: dict[type, tuple[str, ...]] = {
    QuickStatus: (
        "top_temperature",
        "bottom_temperature",
        "source",
        "activity",
        "load_shedding",
        "wifi_level",
        "device_time",
    ),
    LiveData: ("mode", "preset_mode", "preset_end", "device_time"),
    Diagnostics: ("source", "firmware_supported", "preset_end"),
    WifiStatus: ("wifi_level",),
    CloudStatus: ("registered",),
    Schedule: ("mode",),
    NextEvent: ("mode", "heating_off"),
}

_VALUE_OPTIONS = frozenset({"--timeout", "--port"})
_WEEKDAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


class _NotConfirmedError(Exception):
    """A change was not confirmed; `code` is the exit code."""

    def __init__(self, message: str, code: int) -> None:
        super().__init__(message)
        self.code = code


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command line in `argv` (default `sys.argv[1:]`) and return the exit code."""
    try:
        args = parse_args(argv)
    except SystemExit as err:  # argparse: usage errors (2), --help and --version (0)
        return err.code if isinstance(err.code, int) else (0 if err.code is None else 2)
    try:
        return asyncio.run(run(args))
    except KeyboardInterrupt:
        print("Interrupted.", file=sys.stderr)
        return 130


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse a command line; `discover` takes no host, every other command takes one before it."""
    tokens = list(sys.argv[1:] if argv is None else argv)
    if _first_positional(tokens) == DISCOVER:
        args = _discover_parser().parse_args(tokens)
        args.host = None
    else:
        args = _host_parser().parse_args(tokens)
    if args.raw:
        args.json = True
    return args


async def run(args: argparse.Namespace) -> int:
    """Run parsed arguments (from `parse_args`) and return the exit code."""
    try:
        if args.command == DISCOVER:
            result: Any = await _discover(args)
        elif args.command in _READS:
            async with _client(args, read_only=True) as client:
                result = await _READS[args.command][1](client)
        elif args.command == "next":
            async with _client(args, read_only=True) as client:
                result = await _next(client)
        else:
            result = await _change(args)
    except _NotConfirmedError as err:
        print(f"{PROG}: {err}", file=sys.stderr)
        return err.code
    except GeyserError as err:
        print(f"{PROG}: {_error_text(err, args.host)}", file=sys.stderr)
        return 1
    except ImportError as err:
        print(f"{PROG}: {err}", file=sys.stderr)
        return 1
    _print(args, result)
    return 0


# Commands.


async def _next(client: GeyserClient) -> _NextReport:
    live = await client.live_data()
    schedules = await client.schedules()
    now = _now()
    timer_end = None
    if live.remaining > 0:
        timer_end = preset_end(live.preset_timer, live.remaining, live.device_clock) or estimated_timer_end(
            live.device_clock, live.remaining
        )
    event = next_event(schedules, live.device_clock, now, timer_end)
    return _NextReport(event, live.device_clock, now)


class _NextReport:
    """The `next` command's result: the event, or why there is none."""

    def __init__(self, event: NextEvent | None, device_clock: int | None, now: datetime) -> None:
        self.event = event
        self.now = now
        self.reason: str | None = None
        if event is None:
            if device_wall_clock(device_clock) is None:
                self.reason = "the device clock is not set"
            elif clock_off(device_clock, now):
                minutes = int(CLOCK_TOLERANCE.total_seconds() // 60)
                self.reason = f"the device clock is more than {minutes} minutes from this computer's clock"
            else:
                self.reason = "no upcoming change (no enabled entry, or an entry that cannot be read)"


async def _change(args: argparse.Namespace) -> dict[str, Any]:
    client = _client(args)  # checks the host before anything is asked
    if args.command in ("boost", "vacation"):
        on = args.state == "on"
        name = "boost" if args.command == "boost" else "vacation mode"
        await _confirm(args, f"Turn {name} {args.state} at {client.host}?")
        async with client:
            state = await (client.set_boost(on) if args.command == "boost" else client.set_vacation(on))
        return {args.command: state}
    if args.timer_command == "set":
        request = TimerRequest(args.temp, args.minutes, HeatingMode(args.mode))
        await _confirm(args, f"Start a timer at {client.host}: {_timer_text(request)}?")
        async with client:
            await client.start_timer(request)
        return {"timer": request}
    await _confirm(args, f"Reset (cancel) the timer at {client.host}?")
    async with client:
        await client.reset_timer()
    return {"timer": None}


async def _discover(args: argparse.Namespace) -> list[Any]:
    candidates = await discovery.discover_mdns(args.browse_seconds)
    return await discovery.scan(candidates, timeout=args.timeout, port=args.port)


async def _confirm(args: argparse.Namespace, question: str) -> None:
    """Return when the change is confirmed; raise `_NotConfirmedError` otherwise."""
    if args.yes:
        return
    if not sys.stdin.isatty():
        raise _NotConfirmedError("not changing the geyser without confirmation: no terminal to ask on, pass --yes", 2)
    try:
        # Asked directly, not in a thread: a thread blocked on stdin would hold up exit after Ctrl-C.
        answer = input(f"{question} [y/N] ")  # noqa: ASYNC250 - nothing else runs while the user is asked
    except EOFError:
        answer = ""
    if answer.strip().lower() not in ("y", "yes"):
        raise _NotConfirmedError("cancelled, nothing was sent", 1)


def _client(args: argparse.Namespace, *, read_only: bool = False) -> GeyserClient:
    return GeyserClient(args.host, port=args.port, timeout=args.timeout, read_only=read_only)


def _now() -> datetime:
    """The local time of the computer running the command, aware."""
    return datetime.now().astimezone()


# Output.


def _error_text(err: GeyserError, host: str | None) -> str:
    where = host or "a candidate"
    if isinstance(err, RequestRefused):
        return f"not sent: {err}"
    if isinstance(err, GeyserConnectionError):
        return f"no answer from {where} ({err})"
    if isinstance(err, GeyserCommandError):
        return f"{where} refused the change ({err})"
    if isinstance(err, GeyserResponseError):
        return f"unexpected answer from {where} ({err})"
    return str(err)


def _print(args: argparse.Namespace, result: Any) -> None:
    if args.json:
        print(json.dumps(_json_result(result, raw=args.raw), indent=2, ensure_ascii=False))
    else:
        print(_text(args, result))


def _json_result(result: Any, *, raw: bool) -> Any:
    if isinstance(result, _NextReport):
        return {"next_event": _jsonable(result.event, raw=raw), "reason": result.reason}
    return _jsonable(result, raw=raw)


def _jsonable(value: Any, *, raw: bool) -> Any:
    """`value` as JSON-ready data: dataclasses as objects (no `raw` unless asked), enums as values, times as ISO."""
    if is_dataclass(value) and not isinstance(value, type):
        out = {f.name: _jsonable(getattr(value, f.name), raw=raw) for f in fields(value) if raw or f.name != "raw"}
        out.update({name: _jsonable(getattr(value, name), raw=raw) for name in _DERIVED.get(type(value), ())})
        return out
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime | date | time):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item, raw=raw) for key, item in value.items() if key != PASSWORD_KEY}
    if isinstance(value, list | tuple):
        return [_jsonable(item, raw=raw) for item in value]
    return value


def _text(args: argparse.Namespace, result: Any) -> str:
    if args.command == DISCOVER:
        return _discover_text(result)
    if isinstance(result, QuickStatus):
        return _status_text(result)
    if args.command == "schedules":
        return _schedules_text(result)
    if isinstance(result, _NextReport):
        return _next_text(result)
    if args.command in ("boost", "vacation"):
        name = "Boost" if args.command == "boost" else "Vacation mode"
        return f"{name} is {'on' if result[args.command] else 'off'}."
    if args.command == "timer":
        timer = result["timer"]
        return "Timer reset." if timer is None else f"Timer started: {_timer_text(timer)}."
    return _table(_model_rows(result))


def _status_text(status: QuickStatus) -> str:
    rows = [
        ("Top", _sensor(status.top_temperature, shown=status.main_sensor == TankSensor.TOP)),
        ("Bottom", _sensor(status.bottom_temperature, "control sensor", shown=status.main_sensor == TankSensor.BOTTOM)),
        ("Target", _target(status.target_temp)),
        ("Activity", status.activity.value.replace("_", " ")),
        ("Source", _source(status.source, status.source_code)),
        ("Boost", _on_off(status.boost)),
        ("Vacation", _on_off(status.vacation)),
        ("Timer", _timer_state(status)),
        ("Wi-Fi", _wifi(status)),
        ("Cloud", _yes_no(status.cloud_connected, "connected", "not connected")),
        ("Load shedding", _load_shedding(status)),
        ("Device time", _device_time(status.device_clock)),
    ]
    return _table(rows)


def _sensor(celsius: float | None, *notes: str, shown: bool) -> str:
    """A reading with its notes, for example `40.7 °C (control sensor, shown)`."""
    notes = (*notes, "shown") if shown and celsius is not None else notes
    text = "sensor not valid" if celsius is None else f"{celsius:.1f} °C"
    return f"{text} ({', '.join(notes)})" if notes else text


def _target(celsius: float | None) -> str:
    if celsius is None:
        return "—"
    return "off (no heat demand)" if celsius <= 0 else f"{celsius:g} °C"


def _source(source: HeatingSource | None, code: int | None) -> str:
    if source is not None:
        return source.name.lower()
    return "—" if code is None else f"unknown ({code})"


def _timer_state(status: QuickStatus) -> str:
    if status.remaining is None and status.timer_active is None:
        return "unknown"
    if status.timer_active or (status.remaining or 0) > 0:
        return f"{status.remaining} min left" if status.remaining else "running"
    return "none"


def _wifi(status: QuickStatus) -> str:
    level = status.wifi_level
    return "no reading" if level is None else f"{level.value.replace('_', ' ')} ({status.rssi} dBm)"


def _load_shedding(status: QuickStatus) -> str:
    shedding = status.load_shedding
    if shedding is None:
        return "unknown"
    if not shedding:
        return "no"
    minutes = status.load_shedding_minutes
    return "yes, gas retry in " + (f"{minutes} min" if minutes is not None else "a few minutes")


def _device_time(device_clock: int | None) -> str:
    wall_time = device_wall_clock(device_clock)
    if wall_time is None:
        return "not set"
    note = " (more than 2 min from this computer's clock)" if clock_off(device_clock, _now()) else ""
    return f"{wall_time:%Y-%m-%d %H:%M:%S}{note}"


def _schedules_text(schedules: Sequence[Schedule]) -> str:
    if not schedules:
        return "No schedules."
    header = ("ID", "ENABLED", "DAYS", "START", "TARGET", "MODE")
    rows = [
        (
            entry.id or "—",
            _yes_no(entry.enabled, "yes", "no"),
            _days(entry.weekdays),
            "—" if entry.start is None else f"{entry.start:%H:%M}",
            "—" if entry.target_temp is None else ("off" if entry.target_temp <= 0 else f"{entry.target_temp:g} °C"),
            _mode(entry.mode),
        )
        for entry in schedules
    ]
    widths = [max(len(row[i]) for row in (header, *rows)) for i in range(len(header))]
    return "\n".join(
        "  ".join(cell.ljust(width) for cell, width in zip(row, widths, strict=True)).rstrip()
        for row in (header, *rows)
    )


def _days(weekdays: tuple[bool, ...] | None) -> str:
    """Sunday-first flags shown Monday first."""
    if weekdays is None:
        return "—"
    monday_first = (*weekdays[1:], weekdays[0])
    if all(monday_first):
        return "every day"
    if not any(monday_first):
        return "never"
    return ",".join(name for name, on in zip(_WEEKDAY_NAMES, monday_first, strict=True) if on)


def _next_text(report: _NextReport) -> str:
    event = report.event
    if event is None:
        return f"No prediction: {report.reason}."
    local = event.at.astimezone(report.now.tzinfo)
    minutes = max(0, round((event.at - report.now).total_seconds() / 60))
    when = f"{local:%Y-%m-%d %H:%M} (in {_duration(minutes)})"
    what = _target(event.target_temp)
    if event.mode is not None:
        what += f", {_mode(event.mode)}"
    if event.timer_end:
        return f"Timer ends {when}, then: {what}"
    return f"Next change {when}: {what}"


def _duration(minutes: int) -> str:
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes} min" if hours else f"{minutes} min"


def _discover_text(found: Sequence[Any]) -> str:
    if not found:
        return "No geysers found."
    rows = [
        (
            geyser.host,
            geyser.identity.hostname,
            geyser.identity.mac,
            geyser.identity.sw_version or "—",
            geyser.identity.model or "—",
        )
        for geyser in found
    ]
    widths = [max(len(row[i]) for row in rows) for i in range(5)]
    return "\n".join("  ".join(c.ljust(w) for c, w in zip(row, widths, strict=True)).rstrip() for row in rows)


def _model_rows(model: Any) -> list[tuple[str, str]]:
    names = [f.name for f in fields(model) if f.name != "raw"] + list(_DERIVED.get(type(model), ()))
    return [(name.replace("_", " "), _value(getattr(model, name))) for name in names]


def _value(value: Any) -> str:
    if value is None or value == "":
        return "—"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, Enum):
        return str(value.value).replace("_", " ")
    if isinstance(value, datetime):
        return f"{value:%Y-%m-%d %H:%M:%S}"
    return str(value)


def _table(rows: Sequence[tuple[str, str]]) -> str:
    width = max(len(label) for label, _ in rows)
    return "\n".join(f"{label.ljust(width)}  {value}" for label, value in rows)


def _on_off(flag: bool | None) -> str:
    return _yes_no(flag, "on", "off")


def _yes_no(flag: bool | None, yes: str, no: str) -> str:
    return "unknown" if flag is None else (yes if flag else no)


_MODE_LABELS: Final = {
    HeatingMode.GAS_ONLY: "gas only",
    HeatingMode.GAS_WITH_BACKUP: "gas with backup",
    HeatingMode.ELECTRIC_ONLY: "electric only",
    HeatingMode.ELECTRIC_WITH_BACKUP: "electric with backup",
    HeatingMode.HYBRID: "both together",
}


def _mode(mode: HeatingMode | None) -> str:
    return "—" if mode is None else _MODE_LABELS[mode]


def _timer_text(request: TimerRequest) -> str:
    return f"{_target(request.temperature)} for {request.minutes} min, {_mode(request.mode)}"


# Parsers.


def _first_positional(tokens: Sequence[str]) -> str | None:
    """The first token that is not an option or an option's value (parsers use no abbreviations, so this is exact)."""
    skip = False
    for token in tokens:
        if skip:
            skip = False
        elif token == "--":
            return None
        elif token in _VALUE_OPTIONS:
            skip = True
        elif not token.startswith("-"):
            return token
    return None


def _host_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=PROG,
        usage=f"{PROG} [options] HOST COMMAND ...\n       {PROG} [options] {DISCOVER} [--browse-seconds S]",
        description="Read an ezGeyser water heater over the local network, or change its four controls.",
        epilog=f"`{PROG} {DISCOVER}` lists the mDNS candidates on this network that answer like a geyser "
        "(needs the discovery extra: pip install pyezgeyser[discovery]).",
        allow_abbrev=False,
    )
    _add_options(parser)
    parser.add_argument("host", metavar="HOST", help="the geyser's local IPv4 address or .local name")
    commands = parser.add_subparsers(dest="command", metavar="COMMAND", required=True)
    for name, (summary, _) in _READS.items():
        _add_options(_subparser(commands, name, summary), suppress=True)
    _add_options(_subparser(commands, "next", "the next schedule change, or the running timer's end"), suppress=True)
    for name, summary in (("boost", "turn boost on or off"), ("vacation", "turn vacation mode on or off")):
        command = _subparser(commands, name, summary)
        command.add_argument("state", choices=("on", "off"))
        _add_options(command, suppress=True)
    timer = _subparser(commands, "timer", "start or reset the preset timer")
    _add_options(timer, suppress=True)
    timer_commands = timer.add_subparsers(dest="timer_command", metavar="ACTION", required=True)
    start = _subparser(timer_commands, "set", "heat to a temperature for a time, overriding schedules and vacation")
    start.add_argument(
        "--temp",
        type=int,
        required=True,
        choices=(TIMER_OFF_TEMPERATURE, *TIMER_TEMPERATURES),
        metavar="°C",
        help=f"target, one of {', '.join(map(str, TIMER_TEMPERATURES))}, or 0 to hold heating off",
    )
    start.add_argument(
        "--minutes",
        type=int,
        required=True,
        choices=TIMER_MINUTES,
        metavar="MIN",
        help=f"duration, one of {', '.join(map(str, TIMER_MINUTES))}",
    )
    start.add_argument("--mode", required=True, choices=[mode.value for mode in HeatingMode], help="heating mode")
    _add_options(start, suppress=True)
    _add_options(_subparser(timer_commands, "reset", "cancel the running timer"), suppress=True)
    return parser


def _discover_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=PROG, description="Find ezGeysers on the local network over mDNS.", allow_abbrev=False
    )
    _add_options(parser, scan=True)
    commands = parser.add_subparsers(dest="command", metavar="COMMAND", required=True)
    discover = _subparser(commands, DISCOVER, "list the mDNS candidates that answer like a geyser")
    discover.add_argument(
        "--browse-seconds",
        type=_positive_float,
        default=discovery.BROWSE_SECONDS,
        metavar="S",
        help=f"how long to listen for mDNS (default {discovery.BROWSE_SECONDS:g})",
    )
    _add_options(discover, suppress=True, scan=True)
    return parser


def _subparser(commands: Any, name: str, summary: str) -> argparse.ArgumentParser:
    parser: argparse.ArgumentParser = commands.add_parser(name, help=summary, description=summary, allow_abbrev=False)
    return parser


def _add_options(parser: argparse.ArgumentParser, *, suppress: bool = False, scan: bool = False) -> None:
    """The global options; on subcommands they default to SUPPRESS so they do not overwrite earlier values.

    For `discover` (`scan`), `--timeout` bounds the whole scan instead of each request, and there is no `--yes`.
    """

    def default(value: Any) -> Any:
        return argparse.SUPPRESS if suppress else value

    parser.add_argument("--json", action="store_true", default=default(False), help="print JSON")
    parser.add_argument(
        "--raw",
        action="store_true",
        default=default(False),
        help="with JSON, include the decoded body (implies --json)",
    )
    if not scan:
        parser.add_argument(
            "-y", "--yes", action="store_true", default=default(False), help="change the geyser without asking"
        )
    timeout = discovery.SCAN_TIMEOUT if scan else REQUEST_TIMEOUT
    timeout_help = "seconds for the whole scan" if scan else "seconds per request"
    parser.add_argument(
        "--timeout",
        type=_positive_float,
        default=default(timeout),
        metavar="S",
        help=f"{timeout_help} (default {timeout:g})",
    )
    parser.add_argument("--port", type=_port, default=default(HTTP_PORT), help=argparse.SUPPRESS)
    if not suppress:
        parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")


def _positive_float(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {text!r}") from None
    if not value > 0 or value == float("inf"):
        raise argparse.ArgumentTypeError(f"must be a positive number of seconds: {text!r}")
    return value


def _port(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a port: {text!r}") from None
    if not 0 < value < 65536:
        raise argparse.ArgumentTypeError(f"not a port: {text!r}")
    return value
