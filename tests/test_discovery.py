"""Discovery: candidate order and limits, end-to-end probes against a local test server, and mDNS without a network."""

import asyncio
from collections.abc import Callable
from pathlib import Path
import sys
import types
from typing import Any

from aiohttp import web
import pytest
from pytest_aiohttp import AiohttpServer

from pyezgeyser import discovery
from pyezgeyser.discovery import FoundGeyser, discover_mdns, probe, scan
from pyezgeyser.errors import GeyserConnectionError, GeyserResponseError, RequestRefused
from pyezgeyser.models import Identity

FIXTURES = Path(__file__).parent / "fixtures"

MAC = "70:04:1d:12:34:56"


def fixture_bytes(name: str) -> bytes:
    return (FIXTURES / f"{name}.json").read_bytes()


def identity(mac: str = MAC, hostname: str = "ezgeyser-70041D123456") -> Identity:
    return Identity(mac=mac, hostname=hostname, model="Hybrid geyser · v2", sw_version="1.4.0", hw_version="v2")


class FakeProbe:
    """Stands in for `discovery.probe`: answers per host, records the order it was called in."""

    def __init__(self, answers: dict[str, Identity | Exception], delay: float = 0.0) -> None:
        self.answers = answers
        self.delay = delay
        self.calls: list[str] = []
        self.in_flight = 0
        self.max_in_flight = 0

    async def __call__(self, host: str, **kwargs: Any) -> Identity:
        self.calls.append(host)
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            if self.delay:
                await asyncio.sleep(self.delay)
            answer = self.answers.get(host, GeyserConnectionError("refused"))
            if isinstance(answer, Exception):
                raise answer
            return answer
        finally:
            self.in_flight -= 1


InstallProbe = Callable[..., "FakeProbe"]


@pytest.fixture
def fake_probe(monkeypatch: pytest.MonkeyPatch) -> InstallProbe:
    def install(answers: dict[str, Identity | Exception], delay: float = 0.0) -> FakeProbe:
        fake = FakeProbe(answers, delay)
        monkeypatch.setattr(discovery, "probe", fake)
        return fake

    return install


async def test_named_candidates_first_otherwise_in_order(fake_probe: InstallProbe) -> None:
    fake = fake_probe({"192.168.1.50": identity()})
    candidates = [
        ("printer._http._tcp.local.", "192.168.1.20"),
        ("router._http._tcp.local.", "192.168.1.1"),
        ("ezgeyser-70041D123456._http._tcp.local.", "192.168.1.50"),
        ("nas._http._tcp.local.", "10.0.0.5"),
    ]
    found = await scan(candidates)
    assert fake.calls == ["192.168.1.50", "192.168.1.20", "192.168.1.1", "10.0.0.5"]
    assert found == [FoundGeyser("192.168.1.50", identity())]


async def test_plain_host_strings_and_local_names(fake_probe: InstallProbe) -> None:
    fake = fake_probe({"ezgeyser-70041d123456.local": identity()})
    found = await scan(["192.168.1.20", " EZGEYSER-70041D123456.local ", "192.168.1.20"])
    assert fake.calls == ["ezgeyser-70041d123456.local", "192.168.1.20"]
    assert [geyser.host for geyser in found] == ["ezgeyser-70041d123456.local"]


async def test_only_local_network_hosts_each_once(fake_probe: InstallProbe) -> None:
    fake = fake_probe({})
    candidates = [
        ("a", "8.8.8.8"),
        ("b", "example.com"),
        ("c", "192.168.001.5"),
        ("d", "fe80::1"),
        ("e", "169.254.10.10"),
        ("f", "192.168.1.9"),
        ("g", "192.168.1.9"),
        ("h", "127.0.0.1"),
    ]
    assert await scan(candidates) == []
    assert fake.calls == ["169.254.10.10", "192.168.1.9", "127.0.0.1"]


async def test_a_duplicate_keeps_its_first_position_and_any_name(fake_probe: InstallProbe) -> None:
    fake = fake_probe({})
    await scan([("printer", "192.168.1.20"), ("x", "192.168.1.30"), ("ezgeyser", "192.168.1.20")])
    assert fake.calls == ["192.168.1.20", "192.168.1.30"]


async def test_stops_at_max_probes(fake_probe: InstallProbe) -> None:
    fake = fake_probe({f"192.168.1.{n}": identity(mac=f"70:04:1d:00:00:{n:02x}") for n in range(1, 20)})
    found = await scan([f"192.168.1.{n}" for n in range(1, 20)], max_probes=3)
    assert fake.calls == ["192.168.1.1", "192.168.1.2", "192.168.1.3"]
    assert len(found) == 3


async def test_default_probe_budget_is_eight(fake_probe: InstallProbe) -> None:
    fake = fake_probe({})
    await scan([f"192.168.1.{n}" for n in range(1, 20)])
    assert len(fake.calls) == 8


async def test_timeout_returns_what_was_found(fake_probe: InstallProbe) -> None:
    hosts = [f"192.168.1.{n}" for n in range(1, 6)]
    fake = fake_probe({host: identity(mac=f"70:04:1d:00:00:0{i}") for i, host in enumerate(hosts)}, delay=0.04)
    found = await scan(hosts, timeout=0.1)
    assert 1 <= len(found) < len(hosts)
    assert [geyser.host for geyser in found] == hosts[: len(found)]
    assert fake.in_flight == 0


async def test_probes_one_at_a_time(fake_probe: InstallProbe) -> None:
    fake = fake_probe({}, delay=0.001)
    await scan([f"192.168.1.{n}" for n in range(1, 6)])
    assert fake.max_in_flight == 1


async def test_skip_hosts_get_no_request_and_do_not_use_budget(fake_probe: InstallProbe) -> None:
    fake = fake_probe({"192.168.1.3": identity()})
    found = await scan(
        ["192.168.1.1", "192.168.1.2", "192.168.1.3"], max_probes=1, skip_hosts={"192.168.1.1", " 192.168.1.2 "}
    )
    assert fake.calls == ["192.168.1.3"]
    assert [geyser.host for geyser in found] == ["192.168.1.3"]


async def test_each_mac_once_and_skip_macs(fake_probe: InstallProbe) -> None:
    other = "70:04:1d:ab:cd:ef"
    fake = fake_probe(
        {
            "192.168.1.50": identity(),
            "ezgeyser.local": identity(),
            "192.168.1.60": identity(mac=other),
            "192.168.1.70": identity(mac="70:04:1d:00:00:01"),
        }
    )
    found = await scan(["ezgeyser.local", "192.168.1.50", "192.168.1.60", "192.168.1.70"], skip_macs={"70041D000001"})
    assert fake.calls == ["ezgeyser.local", "192.168.1.50", "192.168.1.60", "192.168.1.70"]
    assert [(geyser.host, geyser.identity.mac) for geyser in found] == [
        ("ezgeyser.local", MAC),
        ("192.168.1.60", other),
    ]


async def test_a_failed_candidate_is_skipped(fake_probe: InstallProbe) -> None:
    fake = fake_probe({"192.168.1.1": GeyserResponseError("HTTP 404", status=404), "192.168.1.2": identity()})
    found = await scan(["192.168.1.1", "192.168.1.2"])
    assert fake.calls == ["192.168.1.1", "192.168.1.2"]
    assert [geyser.host for geyser in found] == ["192.168.1.2"]


async def test_no_candidates() -> None:
    assert await scan([]) == []


# End to end, against a test server on 127.0.0.1 (loopback ports are allowed by the guard).


def geyser_app(requests: list[tuple[str, str]], *, data: bytes | None = None) -> web.Application:
    async def cloud_status(request: web.Request) -> web.Response:
        requests.append((request.method, request.path))
        return web.Response(body=fixture_bytes("cloud_status"), content_type="application/json")

    async def data_handler(request: web.Request) -> web.Response:
        requests.append((request.method, request.path))
        return web.Response(body=data or fixture_bytes("data"), content_type="application/json")

    app = web.Application()
    app.router.add_get("/cloudStatus", cloud_status)
    app.router.add_get("/data", data_handler)
    return app


def stranger_app(requests: list[tuple[str, str]]) -> web.Application:
    async def anything(request: web.Request) -> web.Response:
        requests.append((request.method, request.path))
        return web.Response(status=404, text="not here")

    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", anything)
    return app


async def test_probe_end_to_end(aiohttp_server: AiohttpServer) -> None:
    requests: list[tuple[str, str]] = []
    server = await aiohttp_server(geyser_app(requests))
    assert server.port is not None
    found = await probe("127.0.0.1", port=server.port)
    assert found.mac == MAC
    assert found.hostname == "ezgeyser-70041D123456"
    assert found.sw_version == "1.4.0"
    assert requests == [("GET", "/cloudStatus"), ("GET", "/data")]


async def test_scan_end_to_end_a_stranger_gets_one_request(aiohttp_server: AiohttpServer) -> None:
    requests: list[tuple[str, str]] = []
    server = await aiohttp_server(stranger_app(requests))
    assert server.port is not None
    assert await scan(["127.0.0.1"], port=server.port) == []
    assert requests == [("GET", "/cloudStatus")]


async def test_scan_end_to_end_finds_the_geyser(aiohttp_server: AiohttpServer) -> None:
    requests: list[tuple[str, str]] = []
    server = await aiohttp_server(geyser_app(requests))
    assert server.port is not None
    found = await scan([("ezgeyser-70041D123456._http._tcp.local.", "127.0.0.1")], port=server.port)
    assert found == [FoundGeyser("127.0.0.1", identity())]


async def test_probe_refuses_a_public_host_without_a_request() -> None:
    with pytest.raises(RequestRefused, match="local-network"):
        await probe("8.8.8.8")


# mDNS, with zeroconf replaced: no packet is sent.


def test_discover_mdns_without_zeroconf(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "zeroconf", None)
    monkeypatch.setitem(sys.modules, "zeroconf.asyncio", None)
    with pytest.raises(ImportError, match=r"pip install pyezgeyser\[discovery\]"):
        asyncio.run(discover_mdns(0))


class FakeZeroconfModules:
    """A stand-in `zeroconf` package: a browser that reports fixed services and resolvers with fixed addresses."""

    def __init__(self, services: dict[str, list[str]], removed: tuple[str, ...] = ()) -> None:
        self.services = services
        self.removed = removed
        self.events: list[str] = []
        fake = self

        class IPVersion:
            V4Only = "v4"

        class ServiceStateChange:
            Added = "added"
            Removed = "removed"

        class AsyncZeroconf:
            def __init__(self, ip_version: Any = None) -> None:
                fake.events.append(f"zeroconf {ip_version}")
                self.zeroconf = object()

            async def async_close(self) -> None:
                fake.events.append("close")

        class AsyncServiceBrowser:
            def __init__(self, zc: Any, service_type: str, handlers: list[Any]) -> None:
                fake.events.append(f"browse {service_type}")
                for name in fake.services:
                    for handler in handlers:
                        handler(zeroconf=zc, service_type=service_type, name=name, state_change="added")
                for name in fake.removed:
                    for handler in handlers:
                        handler(zeroconf=zc, service_type=service_type, name=name, state_change="removed")

            async def async_cancel(self) -> None:
                fake.events.append("cancel")

        class AsyncServiceInfo:
            def __init__(self, service_type: str, name: str) -> None:
                self.name = name

            def load_from_cache(self, zc: Any) -> bool:
                return False

            async def async_request(self, zc: Any, timeout_ms: int) -> bool:
                fake.events.append(f"resolve {self.name}")
                return True

            def parsed_addresses(self, version: Any) -> list[str]:
                assert version == "v4"
                return fake.services.get(self.name, [])

        self.root = types.ModuleType("zeroconf")
        self.root.IPVersion = IPVersion  # type: ignore[attr-defined]
        self.root.ServiceStateChange = ServiceStateChange  # type: ignore[attr-defined]
        self.root.Zeroconf = object  # type: ignore[attr-defined]
        self.asyncio = types.ModuleType("zeroconf.asyncio")
        self.asyncio.AsyncZeroconf = AsyncZeroconf  # type: ignore[attr-defined]
        self.asyncio.AsyncServiceBrowser = AsyncServiceBrowser  # type: ignore[attr-defined]
        self.asyncio.AsyncServiceInfo = AsyncServiceInfo  # type: ignore[attr-defined]

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setitem(sys.modules, "zeroconf", self.root)
        monkeypatch.setitem(sys.modules, "zeroconf.asyncio", self.asyncio)


async def test_discover_mdns_with_a_fake_zeroconf(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeZeroconfModules(
        {
            "printer._http._tcp.local.": ["192.168.1.20"],
            "ezgeyser-70041D123456._http._tcp.local.": ["192.168.1.50"],
            "nas._http._tcp.local.": ["192.168.1.99"],
        }
    )
    fake.install(monkeypatch)
    candidates = await discover_mdns(0)
    assert candidates == [
        ("ezgeyser-70041D123456._http._tcp.local.", "192.168.1.50"),
        ("printer._http._tcp.local.", "192.168.1.20"),
        ("nas._http._tcp.local.", "192.168.1.99"),
    ]
    assert fake.events[:3] == ["zeroconf v4", "browse _http._tcp.local.", "cancel"]
    assert fake.events[-1] == "close"


async def test_discover_mdns_ignores_removed_services(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeZeroconfModules({}, removed=("gone._http._tcp.local.",))
    fake.install(monkeypatch)
    assert await discover_mdns(0) == []
    assert not any(event.startswith("resolve") for event in fake.events)
