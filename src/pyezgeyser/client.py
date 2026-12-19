"""The async client for one geyser, and the limiter that keeps one request in flight across the process.

Every request is checked by `pyezgeyser.guard` before it is built, waits for the shared limiter, and is sent with the
device's needs in mind: plain HTTP, `Connection: close`, `Accept-Encoding: identity`, no redirects followed, a short
timeout, no retries and a capped body. A `.local` name is resolved here and only a local-network answer is used, so a
name can never lead the client to a public address. No error message ever carries a response body.
"""

import asyncio
from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping
import json
import socket
import time
from types import TracebackType
from typing import Any, Final, Self
import weakref

import aiohttp
from aiohttp import hdrs
from yarl import URL

from .const import (
    CLOUD_STATUS_PATH,
    DATA_PATH,
    HTTP_PORT,
    LIVE_DATA_PATH,
    MAX_BODY_BYTES,
    QUICK_STATUS_PATH,
    READ_PATHS,
    REQUEST_TIMEOUT,
    RESET_PRESET_TIMER_PATH,
    SCHEDULES_PATH,
    SET_BOOST_PATH,
    SET_PRESET_TIMER_PATH,
    SET_VACATION_PATH,
    WIFI_DATA_PATH,
    WIFI_SCAN_RESULT_PATH,
    WIFI_STATUS_PATH,
)
from .errors import GeyserCommandError, GeyserConnectionError, GeyserResponseError, RequestRefused
from .guard import check_request, is_loopback, lan_host, local_address
from .models import (
    CloudStatus,
    Diagnostics,
    Identity,
    LiveData,
    NetworkInfo,
    QuickStatus,
    Schedule,
    TimerRequest,
    WifiScanResult,
    WifiStatus,
)
from .parsing import (
    _decode,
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
from .smoothing import GeyserSmoother, Smoothing

RequestLimiter = asyncio.Lock
"""The limiter type: an `asyncio.Lock` held for the whole of each request. Share one across every geyser client."""

type Resolver = Callable[[str], Awaitable[Iterable[str]]]
"""Resolves a `.local` name to IP address strings (for example over Home Assistant's own zeroconf instance)."""

_JSON: Final = "application/json"
_ANY: Final = "*/*"
_MDNS_SUFFIX: Final = ".local"

_LIMITERS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = weakref.WeakKeyDictionary()


def default_limiter() -> asyncio.Lock:
    """The process-wide limiter of the running event loop, created on first use.

    Every `GeyserClient` without an explicit `limiter` uses it, so two geysers are never asked at the same time. A
    caller with its own process-wide lock (Home Assistant keeps one per instance) passes that one instead. Must be
    called from a coroutine: each event loop gets its own lock, because an `asyncio.Lock` belongs to one loop.
    """
    loop = asyncio.get_running_loop()
    limiter = _LIMITERS.get(loop)
    if limiter is None:
        limiter = _LIMITERS[loop] = asyncio.Lock()
    return limiter


class GeyserClient:
    """Talks to the geyser at `host` over its local HTTP API (firmware 1.4.0).

    `host` is a private, link-local or loopback IPv4 address or a `.local` name (see `pyezgeyser.guard.lan_host`);
    anything else raises `RequestRefused` here. `port` other than 80 is allowed for loopback hosts only (tests).

    `session` is an `aiohttp.ClientSession` to send through; it is never closed by this client. A session with a
    proxy (or `trust_env=True`, which takes one from the environment) is refused with `ValueError`, since the proxy, not
    the geyser, would get the request. Note that an aiohttp session resends an idempotent request once when the
    connection drops; the client's own session does not. Without one the client
    creates its own on first use (no proxy from the environment, no automatic decompression) and `close()`, or leaving
    `async with`, closes it. `limiter` is the lock that keeps one request in flight; by default the running loop's
    `default_limiter()`. `timeout` (seconds) bounds each request from the moment it holds the limiter. With
    `read_only=True` the four controls raise `RequestRefused` before anything is sent, and `reads` (a subset of
    `pyezgeyser.const.READ_PATHS`) narrows the read endpoints the client may request; any other read is refused the
    same way. `resolver` resolves a `.local` name instead of the system resolver (which often cannot do mDNS); only
    local-network answers are used either way. With `smoothing`, the client owns a `GeyserSmoother` (`smoother`) and
    `quick_status()`, `live_data()`, `diagnostics()`, `wifi_status()` and `network_info()` return smoothed readings;
    each model's `raw` keeps the device's own. A caller that needs both the raw and the smoothed values leaves
    `smoothing` unset and passes the reads through its own `GeyserSmoother`.

    Errors: `GeyserConnectionError` when nothing usable answered (timeout, refused, DNS, no local address for a
    `.local` name), `GeyserResponseError` for a non-2xx read, an oversized or unparsable body, and `GeyserCommandError`
    (with `status`) when the geyser refuses a control.
    """

    def __init__(
        self,
        host: str,
        *,
        session: aiohttp.ClientSession | None = None,
        limiter: asyncio.Lock | None = None,
        port: int = HTTP_PORT,
        timeout: float = REQUEST_TIMEOUT,
        read_only: bool = False,
        reads: Collection[str] | None = None,
        resolver: Resolver | None = None,
        smoothing: Smoothing | None = None,
    ) -> None:
        normalized = lan_host(host)
        if normalized is None:
            raise RequestRefused("host is not a local-network address")
        if isinstance(port, bool) or not isinstance(port, int) or not 0 < port < 65536:
            raise ValueError("port must be a TCP port number")
        if port != HTTP_PORT and not is_loopback(normalized):
            raise RequestRefused("only port 80 is allowed")
        if not timeout > 0:
            raise ValueError("timeout must be positive")
        if reads is not None and not set(reads) <= READ_PATHS:
            raise ValueError("reads must be read paths from pyezgeyser.const.READ_PATHS")
        self._reads = frozenset(READ_PATHS if reads is None else reads)
        self._resolver = resolver
        self._smoother = GeyserSmoother(smoothing) if smoothing is not None else None
        if session is not None and (getattr(session, "trust_env", False) or getattr(session, "_default_proxy", None)):
            raise ValueError("a session with a proxy (or trust_env=True) cannot reach the geyser directly")
        self._host = normalized
        self._port = port
        self._timeout = float(timeout)
        self._read_only = read_only
        self._limiter = limiter
        self._session = session
        self._owns_session = session is None
        self._authority = normalized if port == HTTP_PORT else f"{normalized}:{port}"

    @property
    def host(self) -> str:
        """The geyser's host, trimmed and lowercased."""
        return self._host

    @property
    def port(self) -> int:
        """The geyser's port (80 except in tests)."""
        return self._port

    @property
    def read_only(self) -> bool:
        """Whether the controls are refused."""
        return self._read_only

    @property
    def smoother(self) -> GeyserSmoother | None:
        """The filters the reads go through when the client was given `smoothing`, otherwise None."""
        return self._smoother

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.close()

    async def close(self) -> None:
        """Close the session this client created, if any. An injected session is left open."""
        if self._owns_session and self._session is not None:
            session, self._session = self._session, None
            await session.close()

    # Reads.

    async def quick_status(self) -> QuickStatus:
        """`GET /quickStatus`: temperatures, heating flags and modes, the dashboard feed."""
        reading = parse_quick_status(await self._read(QUICK_STATUS_PATH))
        return reading if self._smoother is None else self._smoother.quick_status(reading, time.monotonic())

    async def live_data(self) -> LiveData:
        """`GET /liveData`: the Timer page's state, including the running preset timer."""
        reading = parse_live_data(await self._read(LIVE_DATA_PATH))
        return reading if self._smoother is None else self._smoother.live_data(reading, time.monotonic())

    async def diagnostics(self) -> Diagnostics:
        """`GET /data`: full diagnostics."""
        reading = parse_diagnostics(await self._read(DATA_PATH))
        return reading if self._smoother is None else self._smoother.diagnostics(reading, time.monotonic())

    async def identity(self) -> Identity:
        """`GET /data`, read for who answers: MAC, hostname and versions."""
        return parse_identity(await self._read(DATA_PATH))

    async def schedules(self) -> tuple[Schedule, ...]:
        """`GET /api/schedules`: the schedule entries (read only)."""
        return parse_schedules(await self._read(SCHEDULES_PATH))

    async def wifi_status(self) -> WifiStatus:
        """`GET /wifiStatus`: the Wi-Fi link."""
        reading = parse_wifi_status(await self._read(WIFI_STATUS_PATH))
        return reading if self._smoother is None else self._smoother.wifi_status(reading, time.monotonic())

    async def network_info(self) -> NetworkInfo:
        """`GET /wifiData`: network details. The stored password is removed by the parser and never kept."""
        reading = parse_network_info(await self._read(WIFI_DATA_PATH))
        return reading if self._smoother is None else self._smoother.network_info(reading, time.monotonic())

    async def cloud_status(self) -> CloudStatus:
        """`GET /cloudStatus`: registration with the vendor cloud."""
        return parse_cloud_status(await self._read(CLOUD_STATUS_PATH))

    async def wifi_scan_result(self) -> WifiScanResult:
        """`GET /wifiScanResult`: the last Wi-Fi scan's result (`failed` when none ran)."""
        return parse_wifi_scan_result(await self._read(WIFI_SCAN_RESULT_PATH))

    async def probe(self) -> Identity:
        """Identify the geyser the way the Android app does: `/cloudStatus` must parse, then `/data` must name one.

        A stranger on the network gets one request: `/data` is asked for only once `/cloudStatus` parsed.
        """
        await self.cloud_status()
        return await self.identity()

    async def get_json(self, path: str) -> Any:
        """Any allowed read path's body as decoded JSON, with a top-level `localPassword` removed.

        `path` must be one of `pyezgeyser.const.READ_PATHS`; anything else raises `RequestRefused` before anything is
        sent. A body that is not JSON raises `GeyserResponseError`.
        """
        if path not in self._reads:
            raise RequestRefused("request is not on the allow-list")
        # Strict JSON, the password removed at any depth, and no error chained to the decoder's (which holds the body).
        return _decode(path, await self._read(path))

    # Controls.

    async def set_boost(self, on: bool) -> bool:
        """Switch boost on or off (`POST /setBoost`); returns the boost state the geyser reports.

        The geyser keeps the setting across restarts. Boost runs heating element 2 beside element 1.
        """
        body = await self._control(SET_BOOST_PATH, {"state": _state(on)}, accept=_JSON)
        try:
            reply = json.loads(body)
        except ValueError:
            reply = None
        value = reply.get("boostMode") if isinstance(reply, dict) else None
        if isinstance(value, bool):
            return value
        if type(value) is int and value in (0, 1):
            return value == 1
        raise GeyserResponseError("unexpected reply to the boost control")

    async def set_vacation(self, on: bool) -> bool:
        """Switch vacation mode on or off (`POST /setVacation`); returns the vacation state the geyser reports.

        While on, the geyser does not heat unless a preset timer runs. It keeps the setting across restarts.
        """
        body = await self._control(SET_VACATION_PATH, {"state": _state(on)}, accept=_ANY)
        text = body.strip()
        if text in (b"0", b"1"):
            return text == b"1"
        raise GeyserResponseError("unexpected reply to the vacation control")

    async def start_timer(self, request: TimerRequest) -> None:
        """Start a preset timer (`POST /setPresetTimer`): heat to `request.temperature` for `request.minutes`.

        The timer replaces any running one and overrides vacation mode while it runs.
        """
        await self._control(SET_PRESET_TIMER_PATH, request.form(), accept=_ANY)

    async def reset_timer(self) -> None:
        """End the running preset timer (`POST /resetPresetTimer`, no body); the schedule applies again."""
        await self._control(RESET_PRESET_TIMER_PATH, None, accept=_ANY)

    # The exchange.

    async def _read(self, path: str) -> bytes:
        status, body = await self._exchange("GET", path, data=None, accept=_JSON)
        if not 200 <= status < 300:
            raise GeyserResponseError(f"HTTP {status}", status=status)
        return body

    async def _control(self, path: str, data: Mapping[str, str] | None, *, accept: str) -> bytes:
        status, body = await self._exchange("POST", path, data=data, accept=accept)
        if not 200 <= status < 300:
            raise GeyserCommandError(f"HTTP {status}", status=status)
        return body

    async def _exchange(
        self, method: str, path: str, *, data: Mapping[str, str] | None, accept: str
    ) -> tuple[int, bytes]:
        """Send one guarded request and return its status and body (the body only for a 2xx answer)."""
        check_request(method, f"http://{self._authority}{path}", allow_controls=not self._read_only)
        if method == "GET" and path not in self._reads:
            raise RequestRefused("read is not on this client's list")
        limiter = self._limiter if self._limiter is not None else default_limiter()
        async with limiter:
            try:
                async with asyncio.timeout(self._timeout):
                    return await self._send(method, path, data=data, accept=accept)
            except (aiohttp.ClientError, TimeoutError, OSError) as error:
                # Every timeout (ours, or one of aiohttp's TimeoutError subclasses) reads the same: `TimeoutError`.
                name = TimeoutError.__name__ if isinstance(error, TimeoutError) else type(error).__name__
                raise GeyserConnectionError(name) from None

    async def _send(self, method: str, path: str, *, data: Mapping[str, str] | None, accept: str) -> tuple[int, bytes]:
        address = await self._address()
        headers = {"Accept": accept, "Accept-Encoding": "identity", "Connection": "close"}
        if address != self._host:
            headers["Host"] = self._authority
        url = URL.build(scheme="http", host=address, port=None if self._port == HTTP_PORT else self._port, path=path)
        if url.raw_host != address or url.user is not None or url.raw_path != path or url.query_string:
            raise RequestRefused("the request URL is not the one checked")
        session = self._session_for_request()
        async with session.request(
            method,
            url,
            headers=headers,
            data=dict(data) if data is not None else None,
            # A body-less POST goes out like the firmware's own page sends it: no made-up `Content-Type`.
            skip_auto_headers=("Content-Type",) if data is None else None,
            allow_redirects=False,
            timeout=aiohttp.ClientTimeout(total=self._timeout),
        ) as response:
            status = response.status
            if not 200 <= status < 300:
                return status, b""
            length = response.headers.get(hdrs.CONTENT_LENGTH, "")
            if length.isdigit() and int(length) > MAX_BODY_BYTES:
                raise GeyserResponseError("response too large", status=status)
            body = await _read_capped(response)
        return status, body

    async def _address(self) -> str:
        """The IP address to connect to: the host itself, or a local-network answer for a `.local` name."""
        if not self._host.endswith(_MDNS_SUFFIX):
            return self._host
        if self._resolver is not None:
            found = [found for answer in await self._resolver(self._host) if (found := local_address(str(answer)))]
            if not found:
                raise GeyserConnectionError("no local-network address for the host")
            # IPv4 first (the geyser's own stack), otherwise in the resolver's order.
            return next((address for address in found if ":" not in address), found[0])
        answers = await asyncio.get_running_loop().getaddrinfo(
            self._host, self._port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP
        )
        local: list[tuple[int, str]] = []
        for family, _type, _proto, _canonname, sockaddr in answers:
            address = sockaddr[0]
            if not isinstance(address, str):
                continue
            if family == socket.AF_INET6 and len(sockaddr) >= 4 and sockaddr[3] and "%" not in address:
                address = f"{address}%{sockaddr[3]}"
            if family in (socket.AF_INET, socket.AF_INET6) and (canonical := local_address(address)) is not None:
                local.append((0 if family == socket.AF_INET else 1, canonical))
        if not local:
            raise GeyserConnectionError("no local-network address for the host")
        # IPv4 first (the geyser's own stack), otherwise in the resolver's order.
        return min(local, key=lambda answer: answer[0])[1]

    def _session_for_request(self) -> aiohttp.ClientSession:
        if self._session is None or (self._owns_session and self._session.closed):
            session = aiohttp.ClientSession(
                trust_env=False,
                auto_decompress=False,
                connector=aiohttp.TCPConnector(force_close=True),
            )
            # No retries: aiohttp would otherwise resend a GET once when the geyser drops the connection.
            if hasattr(session, "_retry_connection"):
                session._retry_connection = False
            self._session = session
            self._owns_session = True
        return self._session


async def _read_capped(response: aiohttp.ClientResponse) -> bytes:
    """The whole body, or `GeyserResponseError` once it grows past `MAX_BODY_BYTES`."""
    body = bytearray()
    # One stream for the whole body: some test doubles hand out a new stream on every `content` access.
    stream = response.content
    while len(body) <= MAX_BODY_BYTES:
        chunk = await stream.read(MAX_BODY_BYTES + 1 - len(body))
        if not chunk:
            return bytes(body)
        body += chunk
    raise GeyserResponseError("response too large", status=response.status)


def _state(on: bool) -> str:
    return "1" if on else "0"
