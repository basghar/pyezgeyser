"""The only requests pyezgeyser may send to a geyser, and the check that enforces them.

The firmware has no authentication, so the client must never send it anything but the twelve requests in
`ALLOWED_REQUESTS`: the eight reads (`GET`) and the four controls (form `POST`). A request is allowed only if it is
plain HTTP to a local-network host on port 80 (any port on a loopback host, for tests), with no query, fragment or
userinfo, and its exact `(method, path)` pair is on the list. Everything else is refused before it leaves the process.
This is an allow-list: adding a request means changing this module on purpose, together with its tests.

Everything here is pure: no I/O, no name resolution.
"""

import ipaddress
import re
from typing import Final
from urllib.parse import urlsplit

from .const import CONTROL_PATHS, HTTP_PORT, READ_PATHS
from .errors import RequestRefused

MAX_HOST_LENGTH: Final = 253

ALLOWED_REQUESTS: Final[frozenset[tuple[str, str]]] = frozenset(
    {("GET", path) for path in READ_PATHS} | {("POST", path) for path in CONTROL_PATHS}
)
"""The twelve `(method, path)` pairs the client may send, and nothing else."""

_MDNS_NAME = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+local")
_IPV6_LINK_LOCAL = ipaddress.IPv6Network("fe80::/10")
_IPV6_UNIQUE_LOCAL = ipaddress.IPv6Network("fc00::/7")
# An IPv6 zone: an interface name or number, nothing that could change a URL.
_ZONE = re.compile(r"[A-Za-z0-9_.-]{1,64}")


def lan_host(text: str) -> str | None:
    """`text` as a local-network host (trimmed, lowercased), or None if it is not one.

    Accepted: RFC 1918 private, link-local (169.254/16) and loopback (127/8) IPv4 in dotted-quad form without leading
    zeros, and mDNS `.local` names made of plain DNS labels. Refused: public IPv4, IPv6 in any form, ports, schemes,
    paths, userinfo, trailing dots, decimal, octal or hex IPv4 spellings, and any non-ASCII character (so no lookalike
    can turn a foreign string into an accepted one).
    """
    host = text.strip()
    if not host or len(host) > MAX_HOST_LENGTH or not host.isascii():
        return None
    host = host.lower()
    octets = _ipv4_octets(host)
    if octets is not None:
        return host if _is_local_ipv4(octets) else None
    return host if _MDNS_NAME.fullmatch(host) else None


def is_loopback(host: str) -> bool:
    """Whether `host` is a dotted-quad `127.x.x.x` address. A `.local` name such as `127.a.local` is not loopback."""
    octets = _ipv4_octets(host)
    return octets is not None and octets[0] == 127


def is_local_address(address: str) -> bool:
    """Whether a resolved IP address (IPv4 or IPv6 text, an IPv6 zone allowed) is on the local network.

    Kept: IPv4 RFC 1918, link-local and loopback; IPv6 `::1`, link-local `fe80::/10` and unique-local `fc00::/7`.
    An IPv4-mapped IPv6 address is judged by its IPv4 part. Anything that is not an IP address is not local, and
    neither is an IPv6 zone that is not a plain interface name or number.
    """
    return local_address(address) is not None


def local_address(address: str) -> str | None:
    """`address` in canonical form (compressed IPv6, its zone kept) when `is_local_address` holds, else None.

    The client connects only to this form, so nothing in a resolver's answer beyond the address and a plain zone can
    reach the URL.
    """
    if not isinstance(address, str) or not address.isascii():
        return None
    base, separator, zone = address.partition("%")
    if separator and not _ZONE.fullmatch(zone):
        return None
    try:
        ip = ipaddress.ip_address(base)
    except ValueError:
        return None
    if separator and not isinstance(ip, ipaddress.IPv6Address):
        return None
    judged = ip.ipv4_mapped if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None else ip
    if isinstance(judged, ipaddress.IPv4Address):
        local = _is_local_ipv4(tuple(judged.packed))
    else:
        local = judged == ipaddress.IPv6Address("::1") or judged in _IPV6_LINK_LOCAL or judged in _IPV6_UNIQUE_LOCAL
    if not local:
        return None
    return f"{ip.compressed}%{zone}" if separator else ip.compressed


def check_request(method: str, url: str, *, allow_controls: bool = True) -> None:
    """Return normally only for an allowed request; raise `RequestRefused` with the reason otherwise.

    With `allow_controls=False` (a read-only client) the four control `POST`s are refused as well.
    """
    reason = _refusal(method, url, allow_controls=allow_controls)
    if reason is not None:
        raise RequestRefused(reason)


def _refusal(method: str, url: str, *, allow_controls: bool) -> str | None:
    if not url.isascii() or any(ord(char) <= 0x20 or ord(char) == 0x7F for char in url):
        # `urlsplit` silently drops tabs and newlines; refuse them (and every other control character) instead.
        return "not a valid URL"
    if "?" in url or "#" in url:
        return "query parameters and fragments are not allowed"
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return "not a valid URL"
    if parts.scheme != "http":
        return "only plain HTTP to the local network is allowed"
    if "@" in parts.netloc or parts.username is not None or parts.password is not None:
        return "credentials in the URL are not allowed"
    host = parts.hostname
    if host is None or "[" in parts.netloc or lan_host(host) != host:
        return "host is not a local-network address"
    if port not in (None, HTTP_PORT) and not is_loopback(host):
        return "only port 80 is allowed"
    if (method, parts.path) not in ALLOWED_REQUESTS:
        return "request is not on the allow-list"
    if method == "POST" and not allow_controls:
        return "controls are not allowed on a read-only client"
    return None


def _ipv4_octets(host: str) -> tuple[int, ...] | None:
    parts = host.split(".")
    if len(parts) != 4:
        return None
    octets: list[int] = []
    for part in parts:
        if not part.isdigit() or not part.isascii() or (len(part) > 1 and part[0] == "0") or int(part) > 255:
            return None
        octets.append(int(part))
    return tuple(octets)


def _is_local_ipv4(octets: tuple[int, ...]) -> bool:
    first, second = octets[0], octets[1]
    return (
        first in (10, 127)
        or (first == 172 and 16 <= second <= 31)
        or (first == 192 and second == 168)
        or (first == 169 and second == 254)
    )
