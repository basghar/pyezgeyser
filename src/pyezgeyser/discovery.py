"""Finding geysers on the local network without sweeping it.

The strategy of the Android app and the Home Assistant integration: take the hosts that advertised themselves (mDNS
`_http._tcp`, or any list the caller has, such as DHCP leases), keep only local-network ones, put `ezgeyser`-named ones
first, and probe them **one at a time** (`/cloudStatus`, then `/data`), at most `max_probes` of them and for at most
`timeout` seconds in all. A stranger's device costs one request; each geyser is reported once.

Nothing here sweeps a subnet: a device gets a request only if it is a candidate.
"""

from __future__ import annotations

import asyncio
from collections.abc import Collection, Iterable
from dataclasses import dataclass
import re
from typing import TYPE_CHECKING

from .client import GeyserClient, RequestLimiter, Resolver
from .const import HTTP_PORT
from .errors import GeyserError
from .guard import lan_host
from .models import Identity

if TYPE_CHECKING:
    import aiohttp

HTTP_SERVICE = "_http._tcp.local."
"""The mDNS service type browsed for candidates."""
NAME_PREFIX = "ezgeyser"
"""Candidates whose name starts with this are probed first."""
MAX_PROBES = 8
"""The most candidates probed in one scan."""
SCAN_TIMEOUT = 8.0
"""The longest a scan runs, seconds, probe in flight included."""
BROWSE_SECONDS = 2.0
"""How long `discover_mdns` listens for advertisements, seconds."""

_RESOLVE_TIMEOUT_MS = 1000
_MAC_DIGITS = re.compile(r"[0-9a-f]{12}")


@dataclass(frozen=True, slots=True)
class FoundGeyser:
    """A geyser that answered a probe: the host it answered at and who it is."""

    host: str
    identity: Identity


async def probe(
    host: str,
    *,
    session: aiohttp.ClientSession | None = None,
    limiter: RequestLimiter | None = None,
    port: int = HTTP_PORT,
    reads: Collection[str] | None = None,
    resolver: Resolver | None = None,
) -> Identity:
    """Who answers at `host`, if it is a geyser; raises a `GeyserError` otherwise.

    `/cloudStatus` must parse, then `/data` must name a host and a MAC, so a stranger gets one request. Read only.
    `port` other than 80 is accepted for loopback hosts only (tests).
    """
    async with GeyserClient(
        host, session=session, limiter=limiter, port=port, read_only=True, reads=reads, resolver=resolver
    ) as client:
        return await client.probe()


async def scan(
    candidates: Iterable[tuple[str, str]] | Iterable[str],
    *,
    max_probes: int = MAX_PROBES,
    timeout: float = SCAN_TIMEOUT,  # noqa: ASYNC109 - the scan's whole budget, part of the public signature
    skip_hosts: Collection[str] = (),
    skip_macs: Collection[str] = (),
    session: aiohttp.ClientSession | None = None,
    limiter: RequestLimiter | None = None,
    port: int = HTTP_PORT,
    reads: Collection[str] | None = None,
    resolver: Resolver | None = None,
) -> list[FoundGeyser]:
    """The geysers among `candidates` that answer, in the order probed.

    `candidates` are host strings or `(name, host)` pairs, for example from `discover_mdns`. Only local-network hosts
    (`guard.lan_host`) are kept, each once; `ezgeyser`-named ones come first, the rest keep their order. Hosts in
    `skip_hosts` get no request. Candidates are probed one at a time, at most `max_probes` of them, and the scan stops
    after `timeout` seconds with what it found so far. A candidate that does not answer like a geyser is skipped, and
    a geyser (by MAC) already found or in `skip_macs` is not reported again.
    """
    found: list[FoundGeyser] = []
    skipped = {host for text in skip_hosts if (host := lan_host(text)) is not None}
    seen_macs = {_normal_mac(mac) for mac in skip_macs}
    hosts = [host for host in _ordered_hosts(candidates) if host not in skipped][: max(max_probes, 0)]
    deadline = asyncio.timeout(timeout)
    try:
        async with deadline:
            for host in hosts:
                try:
                    identity = await probe(
                        host, session=session, limiter=limiter, port=port, reads=reads, resolver=resolver
                    )
                except GeyserError:
                    continue
                mac = _normal_mac(identity.mac)
                if mac not in seen_macs:
                    seen_macs.add(mac)
                    found.append(FoundGeyser(host, identity))
    except TimeoutError:
        if not deadline.expired():
            raise
    return found


async def discover_mdns(browse_seconds: float = BROWSE_SECONDS) -> list[tuple[str, str]]:
    """`(service name, IPv4 address)` pairs advertised as `_http._tcp` on the local network.

    Listens for `browse_seconds`, then resolves each service (about a second at most each), `ezgeyser`-named ones
    first. Sends only mDNS queries, no HTTP; pass the result to `scan`. Needs the `discovery` extra (`zeroconf`).
    """
    try:
        from zeroconf import IPVersion, ServiceStateChange, Zeroconf
        from zeroconf.asyncio import AsyncServiceBrowser, AsyncServiceInfo, AsyncZeroconf
    except ImportError as err:
        raise ImportError(
            "mDNS discovery needs the optional zeroconf package: pip install pyezgeyser[discovery]"
        ) from err

    names: list[str] = []

    def on_change(zeroconf: Zeroconf, service_type: str, name: str, state_change: ServiceStateChange) -> None:
        if state_change is not ServiceStateChange.Removed and name not in names:
            names.append(name)

    aiozc = AsyncZeroconf(ip_version=IPVersion.V4Only)
    try:
        browser = AsyncServiceBrowser(aiozc.zeroconf, HTTP_SERVICE, handlers=[on_change])
        try:
            await asyncio.sleep(browse_seconds)
        finally:
            await browser.async_cancel()
        candidates: list[tuple[str, str]] = []
        for name in sorted(names, key=lambda name: not _named(name)):
            info = AsyncServiceInfo(HTTP_SERVICE, name)
            if not info.load_from_cache(aiozc.zeroconf):
                await info.async_request(aiozc.zeroconf, _RESOLVE_TIMEOUT_MS)
            candidates.extend((name, address) for address in info.parsed_addresses(IPVersion.V4Only))
        return candidates
    finally:
        await aiozc.async_close()


def _ordered_hosts(candidates: Iterable[tuple[str, str]] | Iterable[str]) -> list[str]:
    """The local-network hosts of `candidates`, each once, `ezgeyser`-named ones first, otherwise in order."""
    named_by_host: dict[str, bool] = {}
    for candidate in candidates:
        name, address = (candidate, candidate) if isinstance(candidate, str) else candidate
        host = lan_host(address)
        if host is not None:
            named_by_host[host] = named_by_host.get(host, False) or _named(name) or _named(host)
    return sorted(named_by_host, key=lambda host: not named_by_host[host])


def _named(name: str) -> bool:
    return name.strip().lower().startswith(NAME_PREFIX)


def _normal_mac(mac: str) -> str:
    """`mac` lower case and colon separated when it is 12 hex digits (with or without `:`/`-`), else lower case."""
    text = mac.strip().lower()
    digits = text.replace(":", "").replace("-", "")
    if _MAC_DIGITS.fullmatch(digits):
        return ":".join(digits[i : i + 2] for i in range(0, 12, 2))
    return text
