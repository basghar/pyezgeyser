# pyezgeyser build spec (internal, for contributors)

`pyezgeyser` is the async Python client for the ezGeyser firmware's local HTTP API (firmware 1.4.0). It is the
library behind the Home Assistant integration `basghar/home-assistant-ezgeyser` and is modelled on the Android app
`basghar/android-ezgeyser` (Kotlin; `data/remote`, `core/network`, `data/controls`, `data/model`).

Already written, and the contract every module builds on (do not change their public names without saying so):
`const.py`, `errors.py`, `clock.py`, `models.py`. Python 3.13+, `aiohttp`, `ruff` and `mypy --strict` clean,
Google-free plain docstrings (ruff `D` rules, see `pyproject.toml`).

## Scope (owner decision 2026-12-19)

- The eight reads (`GET`, no query): `/quickStatus`, `/liveData`, `/data`, `/api/schedules`, `/wifiStatus`,
  `/wifiData`, `/cloudStatus`, `/wifiScanResult`.
- The four controls (form `POST`, no query): `/setPresetTimer` (`temp`, `timer`, `source`, `switchover`, all
  required), `/resetPresetTimer` (no body), `/setVacation` (`state` 1/0), `/setBoost` (`state` 1/0).
- **Nothing else, ever.** The firmware has other endpoints (hardware test, Wi-Fi change, counters, a protected page).
  This library does not implement, declare, name or document them, not even in a deny-list or a test: the guard is an
  exact allow-list of the twelve `(method, path)` pairs above, so naming them is not needed.
- Never log, store, return or print `/wifiData`'s `localPassword` (`const.PASSWORD_KEY`). The parser removes it
  before anything else sees the body, including `raw`.

## Device facts the client must respect

- Plain HTTP, port 80, no auth, no TLS, `Connection: close` on every answer, small heap (13 KB lowest seen).
- **One request in flight across all geysers** of a process: a shared limiter. Never parallel requests.
- 3 s timeout, no retries, no redirects followed, no proxy (`trust_env=False`), `Accept-Encoding: identity`,
  `Connection: close`, body capped at `const.MAX_BODY_BYTES` (read cap + 1 and refuse if larger).
- Hosts: RFC 1918 private, link-local and loopback IPv4 (dotted quad, no leading zeros), and mDNS `.local` names.
  A `.local` name is resolved by the client and only private, link-local or loopback answers are used (IPv4, and IPv6
  `::1`, `fe80::/10`, `fc00::/7`); the request then goes to that address with the original `Host` header. Other
  ports than 80 only for loopback hosts (tests).
- Control replies (firmware 1.4.0): `setPresetTimer` → `200 text/plain` "Timer configured successfully" or `400`;
  `resetPresetTimer` → `200` "Timer reset successfully"; `setVacation` → `200 text/plain` `1` or `0` (new state),
  `400` "Invalid state"; `setBoost` → `200 application/json` `{"boostMode":true|false}`, `400` "Invalid state".

## Modules and owners

| Module | Public API |
|---|---|
| `guard.py` | `lan_host(text) -> str \| None` (trimmed, lowercased; HA's rules), `is_loopback(host) -> bool`, `check_request(method, url, *, allow_controls: bool = True) -> None` raising `RequestRefused` with a reason; `ALLOWED_REQUESTS: frozenset[tuple[str, str]]`. Pure, no I/O. |
| `client.py` | `RequestLimiter` (an `asyncio.Lock` per event loop; `default_limiter()` returns the process-wide one for the running loop); `GeyserClient(host, *, session=None, limiter=None, port=80, timeout=REQUEST_TIMEOUT, read_only=False, smoothing=None)` (with `smoothing`, the temperature and RSSI reads go through its `smoother`), async context manager (`close()` closes only a session it created). Reads: `quick_status()`, `live_data()`, `diagnostics()`, `identity()`, `schedules()`, `wifi_status()`, `network_info()`, `cloud_status()`, `wifi_scan_result()`, `probe() -> Identity` (`/cloudStatus` must parse, then `/data` must name a host and MAC; a stranger gets one request). Raw: `get_json(path) -> Any` for any allowed read path. Controls: `set_boost(on) -> bool`, `set_vacation(on) -> bool` (state the device reports), `start_timer(request: TimerRequest) -> None`, `reset_timer() -> None`; refused with `RequestRefused` when `read_only`. Errors: `GeyserConnectionError` (aiohttp `ClientError`, timeouts, DNS), `GeyserResponseError` (non-2xx on a read, too large, unparsable), `GeyserCommandError` (4xx/5xx on a control; `status` set; message has no body). |
| `parsing.py` | `parse_quick_status`, `parse_live_data`, `parse_diagnostics`, `parse_identity`, `parse_schedules`, `parse_wifi_status`, `parse_network_info`, `parse_cloud_status`, `parse_wifi_scan_result`; each takes `bytes \| str \| Mapping/list` (already decoded JSON accepted) and returns the model or raises `GeyserResponseError`. Flags accept `true/false` or numbers (non-zero true), anything else in a required flag fails. Booleans are never numbers. Floats must be finite. `rssi` ≥ 0 → None. `device_clock` 0 → None. MACs formatted lower-case colon separated (accept `7004 1D…` forms the way HA's `format_mac` does: 12 hex digits with or without `:`/`-`). Schedules: lenient per field, a non-list body or a non-object entry fails. |
| `schedule.py` | Port of HA `schedule.py` onto the `Schedule` model: `next_event(schedules, device_clock, now, timer_end=None) -> NextEvent \| None`, `preset_end(preset_timer, remaining, device_clock) -> datetime \| None` (`TIMER_TOLERANCE` 2 min), `schedule_in_force(schedules, device_clock) -> Schedule \| None` (today's latest enabled entry at or before now, first listed wins ties, none carries past midnight), `estimated_timer_end(device_clock, remaining)`. |
| `load_shedding.py` | Port of HA `LoadSheddingTracker` unchanged in behaviour, plus `update_from(status: QuickStatus, at, now)`. |
| `smoothing.py` | Port of HA `smoothing.py`, configurable: `Smoothing(temperature=TemperatureSmoothing(), rssi=RssiSmoothing())` (None leaves that quantity unsmoothed), `TemperatureFilter(settings)`, `RssiFilter(settings)` with `update(reading, at)`, and `GeyserSmoother(smoothing)` with one method per read model returning a smoothed copy (`raw` untouched); one filter per quantity (top, bottom, `/liveData` temperature, RSSI), shared across endpoints. Defaults behave exactly like HA's. |
| `discovery.py` | `probe(host, *, session=None, limiter=None) -> Identity`; `scan(candidates: Iterable[tuple[str, str]] \| Iterable[str], *, max_probes=8, timeout=8.0, skip_hosts=(), skip_macs=()) -> list[FoundGeyser]` (sequential probes, `ezgeyser`-named first, each geyser once); `discover_mdns(browse_seconds=2.0) -> list[tuple[str, str]]` using the optional `zeroconf` extra (`_http._tcp.local.`), imported lazily with a clear error if missing. Never sweeps a subnet. |
| `cli.py` | `pyezgeyser HOST {status,live,diagnostics,identity,schedules,next,wifi,network,cloud,scan-result,boost,vacation,timer}`; `--json`; writes (`boost on\|off`, `vacation on\|off`, `timer set --temp 45 --minutes 60 --mode gas_only`, `timer reset`) ask for confirmation unless `--yes`. `pyezgeyser discover` lists mDNS candidates that probe as geysers. Never prints a password. |
| `__init__.py` | Re-exports the public API and `__version__`. |

Tests: `pytest` + `pytest-aiohttp` (`aiohttp_server` on 127.0.0.1, loopback ports allowed), fixtures in
`tests/fixtures/` (anonymised: IP 192.168.1.50, MAC 70:04:1D:12:34:56, SSID HomeWiFi; never add real network
details). Run with `uv run --no-sync pytest`, `uv run --no-sync ruff check . && uv run --no-sync ruff format --check .`,
`uv run --no-sync mypy`.
