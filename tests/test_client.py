"""The client against a fake geyser on 127.0.0.1: requests, replies, limits, the limiter and `.local` resolution."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
import json
import socket
from typing import Any, cast
from urllib.parse import parse_qs

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer
from conftest import fixture_bytes, load_fixture
import pytest
from yarl import URL

from pyezgeyser.client import GeyserClient, RequestLimiter, default_limiter
from pyezgeyser.const import MAX_BODY_BYTES, PASSWORD_KEY, READ_PATHS
from pyezgeyser.errors import GeyserCommandError, GeyserConnectionError, GeyserResponseError, RequestRefused
from pyezgeyser.models import (
    CloudStatus,
    Diagnostics,
    HeatingMode,
    Identity,
    LiveData,
    NetworkInfo,
    QuickStatus,
    Schedule,
    TimerRequest,
    WifiScanResult,
    WifiStatus,
)

LOCAL_NAME = "ezgeyser-70041d123456.local"
FIXTURE_OF_PATH = {
    "/quickStatus": "quick_status",
    "/liveData": "live_data",
    "/data": "data",
    "/api/schedules": "schedules",
    "/wifiStatus": "wifi_status",
    "/wifiData": "wifi_data",
    "/cloudStatus": "cloud_status",
    "/wifiScanResult": "wifi_scan_result",
}
FORM = "application/x-www-form-urlencoded"

type Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]


@dataclass
class Seen:
    method: str
    path: str
    query: str
    headers: dict[str, str]
    body: bytes


@dataclass
class FakeGeyser:
    """Answers the eight reads from the fixtures and the four controls like firmware 1.4.0, and records requests."""

    port: int = 0
    seen: list[Seen] = field(default_factory=list)
    routes: dict[tuple[str, str], Handler] = field(default_factory=dict)
    delay: float = 0.0
    in_flight: int = 0
    max_in_flight: int = 0

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", self._handle)
        return app

    def reply(self, method: str, path: str, handler: Handler) -> None:
        self.routes[(method, path)] = handler

    def body(self, method: str, path: str, body: bytes | str, *, status: int = 200, content_type: str = "") -> None:
        data = body.encode() if isinstance(body, str) else body

        async def handler(_request: web.Request) -> web.Response:
            return web.Response(status=status, body=data, content_type=content_type or "application/json")

        self.reply(method, path, handler)

    async def _handle(self, request: web.Request) -> web.StreamResponse:
        self.seen.append(
            Seen(request.method, request.path, request.query_string, dict(request.headers), await request.read())
        )
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            if self.delay:
                await asyncio.sleep(self.delay)
            handler = self.routes.get((request.method, request.path))
            if handler is not None:
                return await handler(request)
            if request.method == "GET" and request.path in FIXTURE_OF_PATH:
                return web.Response(body=fixture_bytes(FIXTURE_OF_PATH[request.path]), content_type="application/json")
            return await self._control(request)
        finally:
            self.in_flight -= 1

    async def _control(self, request: web.Request) -> web.Response:
        form = await request.post()
        if (request.method, request.path) == ("POST", "/setBoost") and form.get("state") in ("0", "1"):
            return web.json_response({"boostMode": form["state"] == "1"})
        if (request.method, request.path) == ("POST", "/setVacation") and form.get("state") in ("0", "1"):
            return web.Response(text=str(form["state"]), content_type="text/plain")
        if (request.method, request.path) == ("POST", "/setPresetTimer"):
            return web.Response(text="Timer configured successfully", content_type="text/plain")
        if (request.method, request.path) == ("POST", "/resetPresetTimer"):
            return web.Response(text="Timer reset successfully", content_type="text/plain")
        if request.method == "POST" and request.path in ("/setBoost", "/setVacation"):
            return web.Response(status=400, text="Invalid state", content_type="text/plain")
        return web.Response(status=404, text="Not found", content_type="text/plain")


@pytest.fixture
async def geyser(aiohttp_server: Callable[..., Awaitable[TestServer]]) -> FakeGeyser:
    fake = FakeGeyser()
    server = await aiohttp_server(fake.app())
    fake.port = cast(int, server.port)
    return fake


@pytest.fixture
async def client(geyser: FakeGeyser) -> AsyncIterator[GeyserClient]:
    async with GeyserClient("127.0.0.1", port=geyser.port) as geyser_client:
        yield geyser_client


# Reads.


@pytest.mark.parametrize(
    ("method", "path", "model"),
    [
        ("quick_status", "/quickStatus", QuickStatus),
        ("live_data", "/liveData", LiveData),
        ("diagnostics", "/data", Diagnostics),
        ("identity", "/data", Identity),
        ("wifi_status", "/wifiStatus", WifiStatus),
        ("network_info", "/wifiData", NetworkInfo),
        ("cloud_status", "/cloudStatus", CloudStatus),
        ("wifi_scan_result", "/wifiScanResult", WifiScanResult),
    ],
)
async def test_each_read_sends_one_plain_get_and_parses_the_reply(
    client: GeyserClient, geyser: FakeGeyser, method: str, path: str, model: type
) -> None:
    result = await getattr(client, method)()

    assert isinstance(result, model)
    assert len(geyser.seen) == 1
    seen = geyser.seen[0]
    assert (seen.method, seen.path, seen.query, seen.body) == ("GET", path, "", b"")
    assert seen.headers["Accept"] == "application/json"
    assert seen.headers["Accept-Encoding"] == "identity"
    assert seen.headers["Connection"].lower() == "close"
    assert seen.headers["Host"] == f"127.0.0.1:{geyser.port}"


async def test_quick_status_reads_the_fixture(client: GeyserClient) -> None:
    status = await client.quick_status()

    assert (status.top, status.bottom, status.source_code, status.boost) == (43.1, 40.7, 1, False)


async def test_schedules_reads_the_entries(client: GeyserClient, geyser: FakeGeyser) -> None:
    schedules = await client.schedules()

    assert len(schedules) == 1
    assert isinstance(schedules[0], Schedule)
    assert schedules[0].target_temp == 50
    assert geyser.seen[0].path == "/api/schedules"


async def test_identity_names_the_geyser(client: GeyserClient) -> None:
    identity = await client.identity()

    assert (identity.mac, identity.hostname) == ("70:04:1d:12:34:56", "ezgeyser-70041D123456")


async def test_probe_asks_cloud_status_then_data(client: GeyserClient, geyser: FakeGeyser) -> None:
    identity = await client.probe()

    assert identity.mac == "70:04:1d:12:34:56"
    assert [seen.path for seen in geyser.seen] == ["/cloudStatus", "/data"]


async def test_probe_of_a_stranger_costs_one_request(client: GeyserClient, geyser: FakeGeyser) -> None:
    geyser.body("GET", "/cloudStatus", "<html>printer</html>", content_type="text/html")

    with pytest.raises(GeyserResponseError):
        await client.probe()

    assert [seen.path for seen in geyser.seen] == ["/cloudStatus"]


@pytest.mark.parametrize("path", sorted(READ_PATHS))
async def test_get_json_returns_the_decoded_body(client: GeyserClient, path: str) -> None:
    assert await client.get_json(path) == load_fixture(FIXTURE_OF_PATH[path])


async def test_get_json_removes_the_password(client: GeyserClient, geyser: FakeGeyser) -> None:
    geyser.body("GET", "/wifiData", json.dumps({**load_fixture("wifi_data"), PASSWORD_KEY: "not-a-real-password"}))

    body = await client.get_json("/wifiData")

    assert PASSWORD_KEY not in body
    assert body["localSsid"] == "HomeWiFi"


async def test_network_info_never_keeps_the_password(client: GeyserClient, geyser: FakeGeyser) -> None:
    geyser.body("GET", "/wifiData", json.dumps({**load_fixture("wifi_data"), PASSWORD_KEY: "not-a-real-password"}))

    info = await client.network_info()

    assert PASSWORD_KEY not in info.raw
    assert "not-a-real-password" not in repr(info)


@pytest.mark.parametrize("path", ["/setBoost", "/notAnEndpoint", "/quickStatus?x=1", "quickStatus", ""])
async def test_get_json_refuses_other_paths_before_sending(client: GeyserClient, geyser: FakeGeyser, path: str) -> None:
    with pytest.raises(RequestRefused):
        await client.get_json(path)

    assert geyser.seen == []


async def test_get_json_of_a_body_that_is_not_json_fails(client: GeyserClient, geyser: FakeGeyser) -> None:
    geyser.body("GET", "/data", "<html>secret page</html>", content_type="text/html")

    with pytest.raises(GeyserResponseError) as caught:
        await client.get_json("/data")

    assert "secret" not in str(caught.value)


@pytest.mark.parametrize("status", [301, 302, 400, 404, 500, 503])
async def test_a_non_2xx_read_fails_with_its_status_and_no_body(
    client: GeyserClient, geyser: FakeGeyser, status: int
) -> None:
    async def handler(_request: web.Request) -> web.Response:
        return web.Response(status=status, text="secret body", headers={"Location": "/data"})

    geyser.reply("GET", "/quickStatus", handler)

    with pytest.raises(GeyserResponseError) as caught:
        await client.quick_status()

    assert caught.value.status == status
    assert str(caught.value) == f"HTTP {status}"
    assert [seen.path for seen in geyser.seen] == ["/quickStatus"]  # no redirect followed


async def test_a_204_read_is_unparsable(client: GeyserClient, geyser: FakeGeyser) -> None:
    async def handler(_request: web.Request) -> web.Response:
        return web.Response(status=204)

    geyser.reply("GET", "/quickStatus", handler)

    with pytest.raises(GeyserResponseError):
        await client.quick_status()


# The body cap.


async def test_a_body_of_exactly_the_cap_is_read(client: GeyserClient, geyser: FakeGeyser) -> None:
    text = '"' + "a" * (MAX_BODY_BYTES - 2) + '"'
    geyser.body("GET", "/data", text)

    assert await client.get_json("/data") == text[1:-1]


async def test_a_body_over_the_cap_is_refused(client: GeyserClient, geyser: FakeGeyser) -> None:
    geyser.body("GET", "/data", '"' + "a" * (MAX_BODY_BYTES - 1) + '"')

    with pytest.raises(GeyserResponseError, match="too large"):
        await client.get_json("/data")


def _chunked(total: int, chunk: int) -> Handler:
    async def handler(request: web.Request) -> web.StreamResponse:
        response = web.StreamResponse(headers={"Content-Type": "application/json"})
        response.enable_chunked_encoding()
        await response.prepare(request)
        body = ('"' + "a" * (total - 2) + '"').encode()
        for start in range(0, len(body), chunk):
            await response.write(body[start : start + chunk])
            await asyncio.sleep(0)
        await response.write_eof()
        return response

    return handler


async def test_a_chunked_body_over_the_cap_is_refused(client: GeyserClient, geyser: FakeGeyser) -> None:
    geyser.reply("GET", "/data", _chunked(MAX_BODY_BYTES + 1, 4096))

    with pytest.raises(GeyserResponseError, match="too large"):
        await client.get_json("/data")


async def test_a_body_in_many_chunks_is_read_whole(client: GeyserClient, geyser: FakeGeyser) -> None:
    geyser.reply("GET", "/data", _chunked(MAX_BODY_BYTES, 1000))

    assert len(await client.get_json("/data")) == MAX_BODY_BYTES - 2


async def test_a_control_reply_over_the_cap_is_refused(client: GeyserClient, geyser: FakeGeyser) -> None:
    geyser.body("POST", "/setVacation", "1" + " " * MAX_BODY_BYTES, content_type="text/plain")

    with pytest.raises(GeyserResponseError, match="too large"):
        await client.set_vacation(True)


# Connection failures.


async def test_a_slow_geyser_times_out(geyser: FakeGeyser) -> None:
    geyser.delay = 1.0

    async with GeyserClient("127.0.0.1", port=geyser.port, timeout=0.1) as slow:
        with pytest.raises(GeyserConnectionError, match=r"^TimeoutError$"):
            await slow.quick_status()


async def test_a_slow_control_times_out(geyser: FakeGeyser) -> None:
    geyser.delay = 1.0

    async with GeyserClient("127.0.0.1", port=geyser.port, timeout=0.1) as slow:
        with pytest.raises(GeyserConnectionError, match=r"^TimeoutError$"):
            await slow.set_boost(True)


def _closed_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return cast(int, probe.getsockname()[1])


async def test_a_refused_connection_is_a_connection_error() -> None:
    async with GeyserClient("127.0.0.1", port=_closed_port()) as nobody:
        with pytest.raises(GeyserConnectionError) as caught:
            await nobody.quick_status()

    assert issubclass(getattr(aiohttp, str(caught.value)), aiohttp.ClientError)
    assert caught.value.__cause__ is None


# Controls.


@pytest.mark.parametrize(("on", "state"), [(True, "1"), (False, "0")])
async def test_set_boost_posts_the_state_form_and_reads_the_reply(
    client: GeyserClient, geyser: FakeGeyser, on: bool, state: str
) -> None:
    assert await client.set_boost(on) is on

    seen = geyser.seen[0]
    assert (seen.method, seen.path, seen.query) == ("POST", "/setBoost", "")
    assert seen.headers["Content-Type"] == FORM
    assert seen.body == f"state={state}".encode()
    assert seen.headers["Accept"] == "application/json"
    assert seen.headers["Connection"].lower() == "close"


@pytest.mark.parametrize(("reply", "state"), [('{"boostMode":1}', True), ('{"boostMode":0}', False)])
async def test_set_boost_accepts_a_numeric_flag(
    client: GeyserClient, geyser: FakeGeyser, reply: str, state: bool
) -> None:
    geyser.body("POST", "/setBoost", reply)

    assert await client.set_boost(True) is state


@pytest.mark.parametrize("reply", ["", "ok", "[]", '{"boostMode":2}', '{"boostMode":"1"}', "{}", '{"boost":true}'])
async def test_set_boost_with_an_unreadable_reply_fails(client: GeyserClient, geyser: FakeGeyser, reply: str) -> None:
    geyser.body("POST", "/setBoost", reply)

    with pytest.raises(GeyserResponseError) as caught:
        await client.set_boost(True)

    assert not isinstance(caught.value, GeyserCommandError)


@pytest.mark.parametrize(("on", "state"), [(True, "1"), (False, "0")])
async def test_set_vacation_posts_the_state_form_and_reads_the_reply(
    client: GeyserClient, geyser: FakeGeyser, on: bool, state: str
) -> None:
    assert await client.set_vacation(on) is on

    seen = geyser.seen[0]
    assert (seen.method, seen.path, seen.query) == ("POST", "/setVacation", "")
    assert seen.headers["Content-Type"] == FORM
    assert seen.body == f"state={state}".encode()


@pytest.mark.parametrize(("reply", "state"), [("1\n", True), (" 0 \r\n", False), ("0", False)])
async def test_set_vacation_returns_the_state_the_geyser_reports(
    client: GeyserClient, geyser: FakeGeyser, reply: str, state: bool
) -> None:
    geyser.body("POST", "/setVacation", reply, content_type="text/plain")

    assert await client.set_vacation(True) is state


@pytest.mark.parametrize("reply", ["", "on", "true", "10", "2", '{"vacationMode":1}'])
async def test_set_vacation_with_an_unreadable_reply_fails(
    client: GeyserClient, geyser: FakeGeyser, reply: str
) -> None:
    geyser.body("POST", "/setVacation", reply, content_type="text/plain")

    with pytest.raises(GeyserResponseError):
        await client.set_vacation(False)


@pytest.mark.parametrize(
    ("request_", "form"),
    [
        (TimerRequest(45, 60, HeatingMode.GAS_WITH_BACKUP), ("45", "60", "1", "1")),
        (TimerRequest(30, 180, HeatingMode.ELECTRIC_ONLY), ("30", "180", "2", "0")),
        (TimerRequest(55, 90, HeatingMode.ELECTRIC_WITH_BACKUP), ("55", "90", "2", "1")),
        (TimerRequest(0, 30, HeatingMode.HYBRID), ("0", "30", "3", "0")),
    ],
)
async def test_start_timer_posts_all_four_fields(
    client: GeyserClient, geyser: FakeGeyser, request_: TimerRequest, form: tuple[str, str, str, str]
) -> None:
    await client.start_timer(request_)

    seen = geyser.seen[0]
    assert (seen.method, seen.path, seen.query) == ("POST", "/setPresetTimer", "")
    assert seen.headers["Content-Type"] == FORM
    fields = parse_qs(seen.body.decode(), strict_parsing=True)
    assert fields == {key: [value] for key, value in zip(("temp", "timer", "source", "switchover"), form, strict=True)}
    assert list(fields) == ["temp", "timer", "source", "switchover"]


async def test_reset_timer_posts_no_body(client: GeyserClient, geyser: FakeGeyser) -> None:
    await client.reset_timer()

    seen = geyser.seen[0]
    assert (seen.method, seen.path, seen.query, seen.body) == ("POST", "/resetPresetTimer", "", b"")
    assert "Content-Type" not in seen.headers


@pytest.mark.parametrize(
    ("call", "path"),
    [
        (lambda c: c.set_boost(True), "/setBoost"),
        (lambda c: c.set_vacation(True), "/setVacation"),
        (lambda c: c.start_timer(TimerRequest(45, 60, HeatingMode.GAS_ONLY)), "/setPresetTimer"),
        (lambda c: c.reset_timer(), "/resetPresetTimer"),
    ],
)
@pytest.mark.parametrize("status", [400, 404, 500])
async def test_a_refused_control_raises_a_command_error_without_the_body(
    client: GeyserClient,
    geyser: FakeGeyser,
    call: Callable[[GeyserClient], Awaitable[Any]],
    path: str,
    status: int,
) -> None:
    geyser.body("POST", path, "Invalid timer configuration values", status=status, content_type="text/plain")

    with pytest.raises(GeyserCommandError) as caught:
        await call(client)

    assert caught.value.status == status
    assert str(caught.value) == f"HTTP {status}"


async def test_the_firmware_400_for_a_bad_state_is_a_command_error(client: GeyserClient, geyser: FakeGeyser) -> None:
    geyser.body("POST", "/setBoost", "Invalid state", status=400, content_type="text/plain")

    with pytest.raises(GeyserCommandError, match=r"^HTTP 400$"):
        await client.set_boost(True)


async def test_a_read_only_client_refuses_every_control_before_sending(geyser: FakeGeyser) -> None:
    async with GeyserClient("127.0.0.1", port=geyser.port, read_only=True) as read_only:
        assert read_only.read_only
        for call in (
            read_only.set_boost(True),
            read_only.set_vacation(False),
            read_only.start_timer(TimerRequest(45, 60, HeatingMode.GAS_ONLY)),
            read_only.reset_timer(),
        ):
            with pytest.raises(RequestRefused, match="read-only"):
                await call
        assert geyser.seen == []

        await read_only.quick_status()

    assert [seen.path for seen in geyser.seen] == ["/quickStatus"]


# Construction and sessions.


@pytest.mark.parametrize("host", ["8.8.8.8", "example.com", "localhost", "::1", "[::1]", "192.168.1.50:80", ""])
def test_a_host_off_the_local_network_is_refused(host: str) -> None:
    with pytest.raises(RequestRefused):
        GeyserClient(host)


def test_the_host_is_normalised() -> None:
    assert GeyserClient(" EZGEYSER-70041D123456.local ").host == LOCAL_NAME
    assert GeyserClient("192.168.1.50").port == 80


@pytest.mark.parametrize("host", ["192.168.1.50", LOCAL_NAME])
def test_other_ports_are_for_loopback_only(host: str) -> None:
    with pytest.raises(RequestRefused, match="port 80"):
        GeyserClient(host, port=8080)


@pytest.mark.parametrize("port", [0, -1, 65536, True])
def test_a_bad_port_is_a_value_error(port: int) -> None:
    with pytest.raises(ValueError, match="port"):
        GeyserClient("127.0.0.1", port=port)


@pytest.mark.parametrize("timeout", [0, -1.0, float("nan")])
def test_a_bad_timeout_is_a_value_error(timeout: float) -> None:
    with pytest.raises(ValueError, match="timeout"):
        GeyserClient("192.168.1.50", timeout=timeout)


async def test_an_injected_session_is_used_and_never_closed(geyser: FakeGeyser) -> None:
    async with aiohttp.ClientSession() as session:
        async with GeyserClient("127.0.0.1", port=geyser.port, session=session) as injected:
            await injected.quick_status()
        await injected.close()

        assert not session.closed
        assert len(geyser.seen) == 1


async def test_the_own_session_is_safe_and_closed_on_exit(geyser: FakeGeyser) -> None:
    async with GeyserClient("127.0.0.1", port=geyser.port) as own:
        await own.quick_status()
        session = own._session
        assert session is not None
        assert session.trust_env is False
        assert session.auto_decompress is False

    assert session.closed


async def test_a_closed_client_opens_a_new_session_on_next_use(geyser: FakeGeyser) -> None:
    own = GeyserClient("127.0.0.1", port=geyser.port)
    await own.close()  # nothing to close yet
    await own.quick_status()
    await own.close()
    await own.quick_status()
    await own.close()

    assert len(geyser.seen) == 2


# The limiter.


async def test_the_default_limiter_is_one_lock_per_loop() -> None:
    assert default_limiter() is default_limiter()
    assert isinstance(default_limiter(), RequestLimiter)


async def test_two_clients_never_overlap_on_the_wire(geyser: FakeGeyser) -> None:
    geyser.delay = 0.05
    async with (
        GeyserClient("127.0.0.1", port=geyser.port) as first,
        GeyserClient("127.0.0.1", port=geyser.port) as second,
    ):
        await asyncio.gather(first.quick_status(), second.quick_status(), first.set_boost(True), second.live_data())

    assert len(geyser.seen) == 4
    assert geyser.max_in_flight == 1


async def test_a_shared_limiter_holds_requests_back(geyser: FakeGeyser) -> None:
    lock = asyncio.Lock()
    async with GeyserClient("127.0.0.1", port=geyser.port, limiter=lock) as shared:
        await lock.acquire()
        task = asyncio.create_task(shared.quick_status())
        await asyncio.sleep(0.05)
        assert geyser.seen == []
        lock.release()
        await task

    assert len(geyser.seen) == 1


async def test_a_timeout_does_not_count_the_wait_for_the_limiter(geyser: FakeGeyser) -> None:
    lock = asyncio.Lock()
    async with GeyserClient("127.0.0.1", port=geyser.port, limiter=lock, timeout=0.1) as shared:
        await lock.acquire()
        task = asyncio.create_task(shared.quick_status())
        await asyncio.sleep(0.2)
        lock.release()
        assert isinstance(await task, QuickStatus)


# `.local` names.


@dataclass
class FakeResponse:
    status: int = 200
    body: bytes = b""

    @property
    def headers(self) -> dict[str, str]:
        return {"Content-Length": str(len(self.body))}

    @property
    def content(self) -> "FakeResponse":
        return self

    async def read(self, n: int = -1) -> bytes:
        chunk, self.body = (self.body, b"") if n < 0 else (self.body[:n], self.body[n:])
        return chunk


@dataclass
class FakeSession:
    """Records what the client would send, so `.local` handling can be checked without a geyser on port 80."""

    body: bytes = field(default_factory=lambda: fixture_bytes("quick_status"))
    calls: list[tuple[str, URL, dict[str, Any]]] = field(default_factory=list)
    closed: bool = False

    def request(self, method: str, url: URL, **kwargs: Any) -> "FakeSession":
        self.calls.append((method, url, kwargs))
        return self

    async def __aenter__(self) -> FakeResponse:
        return FakeResponse(body=self.body)

    async def __aexit__(self, *_exc: object) -> None:
        return None


def _answers(*addresses: str) -> list[tuple[Any, ...]]:
    result: list[tuple[Any, ...]] = []
    for address in addresses:
        if ":" in address:
            host, _, scope = address.partition("%")
            result.append((socket.AF_INET6, socket.SOCK_STREAM, 6, "", (host, 80, 0, int(scope or 0))))
        else:
            result.append((socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 80)))
    return result


def _resolve_to(monkeypatch: pytest.MonkeyPatch, *addresses: str) -> list[str]:
    asked: list[str] = []

    async def getaddrinfo(host: str, port: int, **_kwargs: Any) -> list[tuple[Any, ...]]:
        asked.append(host)
        return _answers(*addresses)

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", getaddrinfo)
    return asked


async def test_a_local_name_is_sent_to_its_private_address_with_the_name_as_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked = _resolve_to(monkeypatch, "8.8.8.8", "2001:db8::1", "192.168.1.50", "10.0.0.9")
    session = FakeSession()
    geyser_client = GeyserClient(LOCAL_NAME.upper(), session=cast(aiohttp.ClientSession, session))

    status = await geyser_client.quick_status()

    assert status.top == 43.1
    assert asked == [LOCAL_NAME]
    [(method, url, kwargs)] = session.calls
    assert (method, str(url)) == ("GET", "http://192.168.1.50/quickStatus")
    assert kwargs["headers"]["Host"] == LOCAL_NAME
    assert kwargs["allow_redirects"] is False


async def test_a_local_name_prefers_ipv4_and_falls_back_to_local_ipv6(monkeypatch: pytest.MonkeyPatch) -> None:
    _resolve_to(monkeypatch, "2001:db8::1", "fe80::1%4", "fd00::5")
    session = FakeSession()
    geyser_client = GeyserClient(LOCAL_NAME, session=cast(aiohttp.ClientSession, session))

    await geyser_client.quick_status()

    [(_method, url, kwargs)] = session.calls
    assert url.host == "fe80::1%4"
    assert url.path == "/quickStatus"
    assert kwargs["headers"]["Host"] == LOCAL_NAME


@pytest.mark.parametrize("addresses", [(), ("8.8.8.8",), ("8.8.8.8", "2001:db8::1", "fec0::1", "0.0.0.0")])
async def test_a_local_name_without_a_local_address_is_not_contacted(
    monkeypatch: pytest.MonkeyPatch, addresses: tuple[str, ...]
) -> None:
    _resolve_to(monkeypatch, *addresses)
    session = FakeSession()
    geyser_client = GeyserClient(LOCAL_NAME, session=cast(aiohttp.ClientSession, session))

    with pytest.raises(GeyserConnectionError, match="local-network address"):
        await geyser_client.quick_status()

    assert session.calls == []


async def test_a_name_that_does_not_resolve_is_a_connection_error(monkeypatch: pytest.MonkeyPatch) -> None:
    async def getaddrinfo(*_args: Any, **_kwargs: Any) -> list[tuple[Any, ...]]:
        raise socket.gaierror(socket.EAI_NONAME, "nodename nor servname provided")

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", getaddrinfo)
    session = FakeSession()
    geyser_client = GeyserClient(LOCAL_NAME, session=cast(aiohttp.ClientSession, session))

    with pytest.raises(GeyserConnectionError, match=r"^gaierror$"):
        await geyser_client.quick_status()

    assert session.calls == []


async def test_an_ipv4_host_is_used_directly(monkeypatch: pytest.MonkeyPatch) -> None:
    asked = _resolve_to(monkeypatch, "10.0.0.9")
    session = FakeSession()
    geyser_client = GeyserClient("192.168.1.50", session=cast(aiohttp.ClientSession, session))

    await geyser_client.quick_status()

    [(_method, url, kwargs)] = session.calls
    assert str(url) == "http://192.168.1.50/quickStatus"
    assert "Host" not in kwargs["headers"]
    assert asked == []


# `reads` and `resolver`.


async def test_reads_narrow_the_read_endpoints() -> None:
    from pyezgeyser.const import CLOUD_STATUS_PATH, QUICK_STATUS_PATH

    client = GeyserClient("192.168.1.50", reads={QUICK_STATUS_PATH, CLOUD_STATUS_PATH}, read_only=True)
    with pytest.raises(RequestRefused):
        await client.network_info()
    with pytest.raises(RequestRefused):
        await client.get_json("/wifiData")
    with pytest.raises(ValueError, match="read paths"):
        GeyserClient("192.168.1.50", reads={"/notAnEndpoint"})


async def test_a_resolver_replaces_the_system_resolver() -> None:
    session = FakeSession(body=b'{"state":"registered"}')
    asked: list[str] = []

    async def resolve(name: str) -> list[str]:
        asked.append(name)
        return ["8.8.8.8", "fe80::1", "192.168.1.50"]

    client = GeyserClient(LOCAL_NAME, session=session, resolver=resolve)  # type: ignore[arg-type]
    assert (await client.cloud_status()).registered
    assert asked == [LOCAL_NAME]
    _method, url, kwargs = session.calls[0]
    assert url.host == "192.168.1.50"
    assert kwargs["headers"]["Host"] == LOCAL_NAME


async def test_a_resolver_with_only_public_answers_sends_nothing() -> None:
    session = FakeSession(body=b"{}")

    async def resolve(name: str) -> list[str]:
        return ["8.8.8.8"]

    client = GeyserClient(LOCAL_NAME, session=session, resolver=resolve)  # type: ignore[arg-type]
    with pytest.raises(GeyserConnectionError):
        await client.cloud_status()
    assert session.calls == []


# Review findings.


@pytest.mark.parametrize(
    "answer",
    ["fe80::1%x]@[2001:db8::1", "fe80::1%en0/x", "fe80::1%", "192.168.1.50%en0", "2001:db8::1", "8.8.8.8"],
)
async def test_a_resolver_answer_that_could_change_the_url_is_not_used(answer: str) -> None:
    session = FakeSession(body=b"{}")

    async def resolve(name: str) -> list[str]:
        return [answer]

    client = GeyserClient(LOCAL_NAME, session=session, resolver=resolve)  # type: ignore[arg-type]
    with pytest.raises(GeyserConnectionError):
        await client.cloud_status()
    assert session.calls == []


async def test_a_resolver_answer_is_sent_in_canonical_form() -> None:
    session = FakeSession(body=b'{"state":"registered"}')

    async def resolve(name: str) -> list[str]:
        return ["fe80:0:0:0:0:0:0:1%en0"]

    client = GeyserClient(LOCAL_NAME, session=session, resolver=resolve)  # type: ignore[arg-type]
    await client.cloud_status()
    _method, url, _kwargs = session.calls[0]
    assert url.raw_host == "fe80::1%en0"


async def test_a_dropped_connection_is_not_retried(aiohttp_raw_server: Any) -> None:
    from aiohttp.test_utils import RawTestServer

    hits = 0

    async def drop(request: web.BaseRequest) -> web.StreamResponse:
        nonlocal hits
        hits += 1
        assert request.transport is not None
        request.transport.close()
        raise ConnectionResetError

    server: RawTestServer = await aiohttp_raw_server(drop)
    assert server.port is not None
    async with GeyserClient("127.0.0.1", port=server.port) as client:
        with pytest.raises(GeyserConnectionError):
            await client.quick_status()
    assert hits == 1


@pytest.mark.parametrize("options", [{"trust_env": True}, {"proxy": "http://127.0.0.1:3128"}])
async def test_a_session_with_a_proxy_is_refused(options: dict[str, Any]) -> None:
    async with aiohttp.ClientSession(**options) as session:
        with pytest.raises(ValueError, match="proxy"):
            GeyserClient("192.168.1.50", session=session)


async def test_get_json_never_chains_the_body(aiohttp_server: Any) -> None:
    app = web.Application()

    async def broken(_request: web.Request) -> web.Response:
        return web.Response(body=b'{"localSsid":"HomeWiFi","localPassword":"pa"ss"}')

    app.router.add_get("/wifiData", broken)
    server = await aiohttp_server(app)
    async with GeyserClient("127.0.0.1", port=server.port) as client:
        with pytest.raises(GeyserResponseError) as caught:
            await client.get_json("/wifiData")
    assert caught.value.__context__ is None
    assert caught.value.__cause__ is None
    assert "pa" not in str(caught.value)
