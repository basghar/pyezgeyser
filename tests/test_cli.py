"""The command line, against a test geyser on 127.0.0.1 serving the captured fixtures."""

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import sys
from typing import Any

from aiohttp import web
import pytest
from pytest_aiohttp import AiohttpServer

from pyezgeyser import cli, discovery
from pyezgeyser.cli import main, parse_args, run

FIXTURES = Path(__file__).parent / "fixtures"
SECRET = "Hunter2-not-a-real-password"
# The fixtures' device clock, 1794329436: 2026-11-10 16:50:36 on the device's wall clock.
DEVICE_NOW = datetime(2026, 11, 10, 16, 50, 36, tzinfo=timezone(timedelta(hours=5)))


def fixture(name: str) -> bytes:
    return (FIXTURES / f"{name}.json").read_bytes()


READS = {
    "/quickStatus": "quick_status",
    "/liveData": "live_data",
    "/data": "data",
    "/api/schedules": "schedules",
    "/wifiStatus": "wifi_status",
    "/wifiData": "wifi_data",
    "/cloudStatus": "cloud_status",
    "/wifiScanResult": "wifi_scan_result",
}


@dataclass
class Geyser:
    """A test server's state: the bodies it serves, the replies to controls, and every request it received."""

    port: int = 0
    bodies: dict[str, bytes] = field(default_factory=lambda: {path: fixture(name) for path, name in READS.items()})
    replies: dict[str, tuple[int, str, str]] = field(
        default_factory=lambda: {
            "/setBoost": (200, "application/json", '{"boostMode":true}'),
            "/setVacation": (200, "text/plain", "0"),
            "/setPresetTimer": (200, "text/plain", "Timer configured successfully"),
            "/resetPresetTimer": (200, "text/plain", "Timer reset successfully"),
        }
    )
    requests: list[tuple[str, str, dict[str, str]]] = field(default_factory=list)

    def argv(self, *args: str) -> list[str]:
        return ["--port", str(self.port), "127.0.0.1", *args]


@pytest.fixture
async def geyser(aiohttp_server: AiohttpServer) -> Geyser:
    state = Geyser()

    async def read(request: web.Request) -> web.Response:
        state.requests.append((request.method, request.path, {}))
        return web.Response(body=state.bodies[request.path], content_type="application/json")

    async def control(request: web.Request) -> web.Response:
        form = {key: str(value) for key, value in (await request.post()).items()}
        state.requests.append((request.method, request.path, form))
        status, content_type, text = state.replies[request.path]
        return web.Response(status=status, text=text, content_type=content_type)

    app = web.Application()
    for path in READS:
        app.router.add_get(path, read)
    for path in ("/setBoost", "/setVacation", "/setPresetTimer", "/resetPresetTimer"):
        app.router.add_post(path, control)
    server = await aiohttp_server(app)
    assert server.port is not None
    state.port = server.port
    return state


@pytest.fixture(autouse=True)
def device_now(monkeypatch: pytest.MonkeyPatch) -> None:
    """This computer's clock agrees with the fixtures' device clock."""
    monkeypatch.setattr(cli, "_now", lambda: DEVICE_NOW)


class Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


async def cli_run(*argv: str) -> int:
    return await run(parse_args(list(argv)))


# Reads.


async def test_status_summary(geyser: Geyser, capsys: pytest.CaptureFixture[str]) -> None:
    assert await cli_run(*geyser.argv("status")) == 0
    out = capsys.readouterr().out
    lines = {line.split("  ", 1)[0]: line.split("  ", 1)[1].strip() for line in out.splitlines()}
    assert lines["Top"] == "43.1 °C (shown)"
    assert lines["Bottom"] == "40.7 °C (control sensor)"
    assert lines["Target"] == "off (no heat demand)"
    assert lines["Activity"] == "idle"
    assert lines["Source"] == "gas"
    assert lines["Boost"] == "off"
    assert lines["Vacation"] == "off"
    assert lines["Timer"] == "none"
    assert lines["Wi-Fi"] == "fair (-64 dBm)"
    assert lines["Cloud"] == "connected"
    assert lines["Load shedding"] == "no"
    assert lines["Device time"] == "2026-11-10 16:50:36"
    assert geyser.requests == [("GET", "/quickStatus", {})]


async def test_status_with_an_invalid_sensor_a_timer_and_load_shedding(
    geyser: Geyser, capsys: pytest.CaptureFixture[str]
) -> None:
    body = json.loads(fixture("quick_status"))
    body.update(
        topOk=0, top=-273.0, main="bottom", timer=1, remaining=25, gas=0, lsMin=7, targetTemp=45, burner1Status=1
    )
    geyser.bodies["/quickStatus"] = json.dumps(body).encode()
    assert await cli_run(*geyser.argv("status")) == 0
    out = capsys.readouterr().out
    assert "sensor not valid" in out
    assert "40.7 °C (control sensor, shown)" in out
    assert "25 min left" in out
    assert "yes, gas retry in 7 min" in out
    assert "45 °C" in out
    assert "flame detected" in out


async def test_status_notes_a_device_clock_that_is_off(
    geyser: Geyser, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "_now", lambda: DEVICE_NOW + timedelta(minutes=10))
    assert await cli_run(*geyser.argv("status")) == 0
    assert "(more than 2 min from this computer's clock)" in capsys.readouterr().out


async def test_status_json(geyser: Geyser, capsys: pytest.CaptureFixture[str]) -> None:
    assert await cli_run("--json", *geyser.argv("status")) == 0
    data = json.loads(capsys.readouterr().out)
    assert "raw" not in data
    assert data["top"] == 43.1
    assert data["main_sensor"] == "top"
    assert data["activity"] == "idle"
    assert data["source"] == 1
    assert data["wifi_level"] == "fair"
    assert data["device_time"] == "2026-11-10T16:50:36"
    assert data["load_shedding"] is False


async def test_options_after_the_command(geyser: Geyser, capsys: pytest.CaptureFixture[str]) -> None:
    assert await cli_run("127.0.0.1", "status", "--json", "--port", str(geyser.port)) == 0
    assert json.loads(capsys.readouterr().out)["boost"] is False


async def test_raw_adds_the_body_and_implies_json(geyser: Geyser, capsys: pytest.CaptureFixture[str]) -> None:
    assert await cli_run("--raw", *geyser.argv("cloud")) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["raw"] == {"ago": -1, "left": 0, "state": "registered"}
    assert data["registered"] is True


@pytest.mark.parametrize(
    ("command", "path", "expected"),
    [
        ("live", "/liveData", "temperature"),
        ("diagnostics", "/data", "firmware version"),
        ("identity", "/data", "70:04:1d:12:34:56"),
        ("wifi", "/wifiStatus", "HomeWiFi"),
        ("network", "/wifiData", "HomeWiFi"),
        ("cloud", "/cloudStatus", "registered"),
        ("scan-result", "/wifiScanResult", "failed"),
    ],
)
async def test_reads(
    geyser: Geyser, capsys: pytest.CaptureFixture[str], command: str, path: str, expected: str
) -> None:
    assert await cli_run(*geyser.argv(command)) == 0
    assert expected in capsys.readouterr().out
    assert geyser.requests == [("GET", path, {})]


@pytest.mark.parametrize("command", ["live", "diagnostics", "identity", "wifi", "network", "cloud", "scan-result"])
async def test_reads_json(geyser: Geyser, capsys: pytest.CaptureFixture[str], command: str) -> None:
    assert await cli_run("--json", *geyser.argv(command)) == 0
    data = json.loads(capsys.readouterr().out)
    assert isinstance(data, dict)
    assert "raw" not in data


async def test_schedules_table(geyser: Geyser, capsys: pytest.CaptureFixture[str]) -> None:
    entries = json.loads(fixture("schedules"))
    second = json.loads(json.dumps(entries[0]))
    second.update(id="2b3c", isEnabled=False, start="18:00", weekdays=[False, True, False, True, False, False, True])
    second["targetVariables"] = [
        {"targetVariableId": "temperatureTarget", "value": 0},
        {"targetVariableId": "source", "value": 2},
        {"targetVariableId": "switchOver", "value": 1},
    ]
    geyser.bodies["/api/schedules"] = json.dumps([entries[0], second]).encode()
    assert await cli_run(*geyser.argv("schedules")) == 0
    header, first, last = capsys.readouterr().out.splitlines()
    assert header.split() == ["ID", "ENABLED", "DAYS", "START", "TARGET", "MODE"]
    assert first.split() == ["1a2b3c4d5e6f7", "yes", "every", "day", "04:30", "50", "°C", "gas", "only"]
    # Sunday-first flags [Sun, Mon, Tue, Wed, Thu, Fri, Sat], shown Monday first.
    assert last.split() == ["2b3c", "no", "Mon,Wed,Sat", "18:00", "off", "electric", "with", "backup"]


async def test_schedules_empty_and_json(geyser: Geyser, capsys: pytest.CaptureFixture[str]) -> None:
    geyser.bodies["/api/schedules"] = b"[]"
    assert await cli_run(*geyser.argv("schedules")) == 0
    assert capsys.readouterr().out.strip() == "No schedules."
    geyser.bodies["/api/schedules"] = fixture("schedules")
    assert await cli_run("--json", *geyser.argv("schedules")) == 0
    [entry] = json.loads(capsys.readouterr().out)
    assert entry["start"] == "04:30:00"
    assert entry["mode"] == "gas_only"
    assert entry["weekdays"] == [True] * 7


async def test_next_schedule_change(geyser: Geyser, capsys: pytest.CaptureFixture[str]) -> None:
    assert await cli_run(*geyser.argv("next")) == 0
    assert capsys.readouterr().out.strip() == "Next change 2026-11-11 04:30 (in 11 h 39 min): 50 °C, gas only"
    assert [path for _, path, _ in geyser.requests] == ["/liveData", "/api/schedules"]


async def test_next_with_a_running_timer(geyser: Geyser, capsys: pytest.CaptureFixture[str]) -> None:
    live = json.loads(fixture("live_data"))
    live.update(remainingTime=30, presetTimer=live["currentUnixTime"] + 30 * 60, presetSource=2, presetTemperature=45)
    geyser.bodies["/liveData"] = json.dumps(live).encode()
    assert await cli_run(*geyser.argv("next")) == 0
    assert capsys.readouterr().out.strip() == "Timer ends 2026-11-10 17:20 (in 30 min), then: 50 °C, gas only"
    assert await cli_run("--json", *geyser.argv("next")) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["reason"] is None
    assert data["next_event"]["timer_end"] is True
    assert data["next_event"]["at"] == "2026-11-10T12:20:36+00:00"


async def test_next_with_the_device_clock_off(
    geyser: Geyser, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "_now", lambda: DEVICE_NOW + timedelta(hours=1))
    assert await cli_run(*geyser.argv("next")) == 0
    assert "device clock is more than 2 minutes" in capsys.readouterr().out
    assert await cli_run("--json", *geyser.argv("next")) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["next_event"] is None
    assert "device clock" in data["reason"]


@pytest.mark.parametrize("raw", [[], ["--json"], ["--raw"]])
async def test_network_never_prints_the_password(
    geyser: Geyser, capsys: pytest.CaptureFixture[str], raw: list[str]
) -> None:
    body = json.loads(fixture("wifi_data"))
    body["localPassword"] = SECRET
    geyser.bodies["/wifiData"] = json.dumps(body).encode()
    assert await cli_run(*raw, *geyser.argv("network")) == 0
    captured = capsys.readouterr()
    assert "HomeWiFi" in captured.out
    assert SECRET not in captured.out + captured.err
    assert "localPassword" not in captured.out + captured.err


# Writes.


async def test_boost_on(geyser: Geyser, capsys: pytest.CaptureFixture[str]) -> None:
    assert await cli_run("--yes", *geyser.argv("boost", "on")) == 0
    assert capsys.readouterr().out.strip() == "Boost is on."
    assert geyser.requests == [("POST", "/setBoost", {"state": "1"})]


async def test_vacation_off_json(geyser: Geyser, capsys: pytest.CaptureFixture[str]) -> None:
    assert await cli_run("--json", "-y", *geyser.argv("vacation", "off")) == 0
    assert json.loads(capsys.readouterr().out) == {"vacation": False}
    assert geyser.requests == [("POST", "/setVacation", {"state": "0"})]


async def test_timer_set(geyser: Geyser, capsys: pytest.CaptureFixture[str]) -> None:
    argv = geyser.argv("timer", "set", "--temp", "45", "--minutes", "60", "--mode", "gas_backup", "--yes")
    assert await cli_run(*argv) == 0
    assert capsys.readouterr().out.strip() == "Timer started: 45 °C for 60 min, gas with backup."
    assert geyser.requests == [
        ("POST", "/setPresetTimer", {"temp": "45", "timer": "60", "source": "1", "switchover": "1"})
    ]


async def test_timer_set_json(geyser: Geyser, capsys: pytest.CaptureFixture[str]) -> None:
    argv = geyser.argv("timer", "set", "--temp", "0", "--minutes", "30", "--mode", "hybrid")
    assert await cli_run("--yes", "--json", *argv) == 0
    assert json.loads(capsys.readouterr().out) == {"timer": {"temperature": 0, "minutes": 30, "mode": "hybrid"}}
    assert geyser.requests[0][2] == {"temp": "0", "timer": "30", "source": "3", "switchover": "0"}


async def test_timer_reset(geyser: Geyser, capsys: pytest.CaptureFixture[str]) -> None:
    assert await cli_run("--yes", *geyser.argv("timer", "reset")) == 0
    assert capsys.readouterr().out.strip() == "Timer reset."
    assert geyser.requests == [("POST", "/resetPresetTimer", {})]


async def test_a_write_without_a_terminal_is_refused(
    geyser: Geyser, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))
    assert await cli_run(*geyser.argv("boost", "on")) == 2
    assert "--yes" in capsys.readouterr().err
    assert geyser.requests == []


@pytest.mark.parametrize(
    ("answer", "code", "sent"), [("y", 0, True), ("YES", 0, True), ("n", 1, False), ("", 1, False)]
)
async def test_a_write_asks_first(
    geyser: Geyser,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    answer: str,
    code: int,
    sent: bool,
) -> None:
    prompts: list[str] = []

    def fake_input(prompt: str) -> str:
        prompts.append(prompt)
        return answer

    monkeypatch.setattr(sys, "stdin", Terminal())
    monkeypatch.setattr("builtins.input", fake_input)
    assert await cli_run(*geyser.argv("vacation", "off")) == code
    assert prompts == ["Turn vacation mode off at 127.0.0.1? [y/N] "]
    assert bool(geyser.requests) is sent
    if not sent:
        assert "cancelled" in capsys.readouterr().err


async def test_end_of_input_cancels(geyser: Geyser, monkeypatch: pytest.MonkeyPatch) -> None:
    def no_input(prompt: str) -> str:
        raise EOFError

    monkeypatch.setattr(sys, "stdin", Terminal())
    monkeypatch.setattr("builtins.input", no_input)
    assert await cli_run(*geyser.argv("timer", "reset")) == 1
    assert geyser.requests == []


async def test_reads_never_ask(geyser: Geyser, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO())
    assert await cli_run(*geyser.argv("status")) == 0


# Errors.


async def test_a_refused_control_exits_1_without_a_traceback(
    geyser: Geyser, capsys: pytest.CaptureFixture[str]
) -> None:
    geyser.replies["/setBoost"] = (400, "text/plain", "Invalid state")
    assert await cli_run("--yes", *geyser.argv("boost", "off")) == 1
    captured = capsys.readouterr()
    assert captured.err.strip() == "pyezgeyser: 127.0.0.1 refused the change (HTTP 400)"
    assert "Traceback" not in captured.err
    assert captured.out == ""


async def test_an_unparsable_read_exits_1(geyser: Geyser, capsys: pytest.CaptureFixture[str]) -> None:
    geyser.bodies["/quickStatus"] = b"<html>not a geyser</html>"
    assert await cli_run(*geyser.argv("status")) == 1
    assert "unexpected answer from 127.0.0.1" in capsys.readouterr().err


async def test_no_answer_exits_1(unused_tcp_port: int, capsys: pytest.CaptureFixture[str]) -> None:
    assert await cli_run("--port", str(unused_tcp_port), "--timeout", "1", "127.0.0.1", "status") == 1
    assert "no answer from 127.0.0.1" in capsys.readouterr().err


async def test_a_public_host_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    assert await cli_run("8.8.8.8", "status") == 1
    assert "not sent: host is not a local-network address" in capsys.readouterr().err


async def test_a_public_host_is_refused_before_asking(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_prompt(prompt: str) -> str:
        raise AssertionError("asked")

    monkeypatch.setattr(sys, "stdin", Terminal())
    monkeypatch.setattr("builtins.input", no_prompt)
    assert await cli_run("example.com", "boost", "on") == 1
    assert "not sent" in capsys.readouterr().err


def test_usage_errors_exit_2(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 2
    assert main(["127.0.0.1"]) == 2
    assert main(["127.0.0.1", "boost", "maybe"]) == 2
    assert main(["127.0.0.1", "timer", "set", "--temp", "42", "--minutes", "60", "--mode", "gas_only"]) == 2
    assert main(["127.0.0.1", "timer", "set", "--temp", "45", "--minutes", "45", "--mode", "gas_only"]) == 2
    assert main(["127.0.0.1", "timer", "set", "--temp", "45", "--minutes", "60", "--mode", "steam"]) == 2
    assert main(["--timeout", "0", "127.0.0.1", "status"]) == 2
    capsys.readouterr()


def test_help_and_version(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--help"]) == 0
    assert "discover" in capsys.readouterr().out
    assert main(["--version"]) == 0
    assert capsys.readouterr().out.startswith("pyezgeyser ")


async def test_main_end_to_end(geyser: Geyser, capsys: pytest.CaptureFixture[str]) -> None:
    assert await asyncio.to_thread(main, ["--json", *geyser.argv("identity")]) == 0
    assert json.loads(capsys.readouterr().out)["mac"] == "70:04:1d:12:34:56"


# Discover.


def test_discover_takes_no_host() -> None:
    args = parse_args(["--timeout", "5", "discover", "--browse-seconds", "1"])
    assert (args.command, args.host, args.timeout, args.browse_seconds) == ("discover", None, 5.0, 1.0)
    assert parse_args(["discover"]).timeout == 8.0
    assert main(["discover", "--yes"]) == 2
    assert parse_args(["127.0.0.1", "status"]).host == "127.0.0.1"


async def test_discover_lists_the_geysers_that_answer(
    geyser: Geyser, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake_mdns(browse_seconds: float) -> list[tuple[str, str]]:
        return [("printer._http._tcp.local.", "8.8.8.8"), ("ezgeyser-70041D123456._http._tcp.local.", "127.0.0.1")]

    monkeypatch.setattr(discovery, "discover_mdns", fake_mdns)
    assert await cli_run("--port", str(geyser.port), "discover") == 0
    assert capsys.readouterr().out.split() == [
        "127.0.0.1",
        "ezgeyser-70041D123456",
        "70:04:1d:12:34:56",
        "1.4.0",
        "Hybrid",
        "geyser",
        "·",
        "v2",
    ]
    assert [path for _, path, _ in geyser.requests] == ["/cloudStatus", "/data"]
    assert await cli_run("--json", "--port", str(geyser.port), "discover") == 0
    [found] = json.loads(capsys.readouterr().out)
    assert found["host"] == "127.0.0.1"
    assert found["identity"]["mac"] == "70:04:1d:12:34:56"


async def test_discover_finds_nothing(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_mdns(browse_seconds: float) -> list[tuple[str, str]]:
        return []

    monkeypatch.setattr(discovery, "discover_mdns", fake_mdns)
    assert await cli_run("discover") == 0
    assert capsys.readouterr().out.strip() == "No geysers found."


async def test_discover_without_zeroconf(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    async def missing(browse_seconds: float) -> Any:
        raise ImportError("mDNS discovery needs the optional zeroconf package: pip install pyezgeyser[discovery]")

    monkeypatch.setattr(discovery, "discover_mdns", missing)
    assert await cli_run("discover") == 1
    assert "pip install pyezgeyser[discovery]" in capsys.readouterr().err
