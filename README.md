# pyezgeyser

An async Python client for **ezGeyser** water heaters, talking **directly to the geyser over your local network**:
plain HTTP to the device's own web server. It uses no vendor cloud and no MQTT. It is the library behind the Home
Assistant integration [ezGeyser Direct](https://github.com/basghar/home-assistant-ezgeyser).

> [!IMPORTANT]
> **Not affiliated with ezGeyser.** This is an independent project, not endorsed or supported by
> [ezGeyser](https://ezgeyser.com/) or its makers. It uses the same JSON API as the geyser's own local web page and is
> tested against firmware 1.4.0. Every value is what the geyser reports, and **none of the values is a safety
> signal.**

## Install

Requires Python 3.13 or newer.

```sh
pip install pyezgeyser
pip install "pyezgeyser[discovery]"   # adds mDNS discovery (zeroconf)
```

## Quick start

```python
import asyncio

from pyezgeyser import GeyserClient, HeatingMode, TimerRequest


async def main() -> None:
    async with GeyserClient("192.168.1.50") as geyser:
        status = await geyser.quick_status()
        print(status.current_temp, status.target_temp, status.activity)

        await geyser.set_boost(True)
        await geyser.start_timer(TimerRequest(45, 60, HeatingMode.GAS_ONLY))  # 45 °C for 60 minutes
        await geyser.reset_timer()
        await geyser.set_vacation(False)


asyncio.run(main())
```

`host` is an IPv4 address on your local network or an mDNS name such as `ezgeyser-70041D123456.local`. Pass
`read_only=True` to refuse every control, `reads={...}` (paths from `pyezgeyser.const.READ_PATHS`) to narrow the reads
the client may send, `resolver=` to resolve `.local` names your own way (only local-network answers are used), and
`smoothing=` to steady the readings (see [Smoothing](#smoothing)).

## Reads

Each read is one `GET` and returns an immutable model. Every model except `Identity` keeps the decoded body in `raw`
for fields this library does not model. Every field, its firmware key and its quirks are in
[`docs/API.md`](https://github.com/basghar/pyezgeyser/blob/main/docs/API.md).

| Method | Endpoint | Returns |
|---|---|---|
| `quick_status()` | `/quickStatus` | `QuickStatus`: temperatures, flags, source, timer, load shedding, device clock |
| `live_data()` | `/liveData` | `LiveData`: the Timer page's state, including the running timer's mode and end |
| `diagnostics()` | `/data` | `Diagnostics`: about 60 fields, including firmware version and heap |
| `identity()` | `/data` | `Identity`: MAC, host name, model, firmware and hardware versions |
| `schedules()` | `/api/schedules` | `tuple[Schedule, ...]` |
| `wifi_status()` | `/wifiStatus` | `WifiStatus` |
| `network_info()` | `/wifiData` | `NetworkInfo` (the stored Wi-Fi password is removed, see [Safety](#safety)) |
| `cloud_status()` | `/cloudStatus` | `CloudStatus`: registration with the vendor cloud |
| `wifi_scan_result()` | `/wifiScanResult` | `WifiScanResult` |
| `probe()` | `/cloudStatus`, then `/data` | `Identity`; `GeyserResponseError` when the host is not a geyser |

`get_json(path)` returns the decoded body of any of these paths. `Diagnostics.firmware_supported` says whether the
firmware is one this library was tested against.

## Controls

The controls change real heating. Each is a form `POST`, sent exactly as the geyser's own Timer page sends it.

| Method | Endpoint | Effect |
|---|---|---|
| `set_boost(on)` | `/setBoost` | Boost on or off; returns the state the geyser reports. |
| `set_vacation(on)` | `/setVacation` | Vacation mode on or off; returns the state the geyser reports. |
| `start_timer(request)` | `/setPresetTimer` | Heats to `request.temperature` °C for `request.minutes` in `request.mode`. |
| `reset_timer()` | `/resetPresetTimer` | Ends the timer; the geyser re-applies today's schedule. |

`TimerRequest(temperature, minutes, mode)` accepts only the firmware's grid and raises `ValueError` before anything is
sent: 30 to 55 °C in steps of 5, or 0 for a timer that holds heating off, for 30 to 180 minutes in steps of 30.
`TimerRequest.preset(TemperaturePreset.HOT, 60, mode)` uses the apps' named temperatures. `HeatingMode` is one of
`GAS_ONLY`, `GAS_WITH_BACKUP`, `ELECTRIC_ONLY`, `ELECTRIC_WITH_BACKUP` and `HYBRID` (values `gas_only`, `gas_backup`,
`electric_only`, `electric_backup`, `hybrid`).

A refused control raises `GeyserCommandError` with its HTTP `status`. Other errors: `GeyserConnectionError` (no
answer), `GeyserResponseError` (an answer that is not a geyser's) and `RequestRefused` (the guard did not send it). All
derive from `GeyserError`, and no message contains a response body.

## Schedules and the next event

Schedules are read-only here. `pyezgeyser.schedule` works out what the geyser will do next, the way its firmware does:

```python
from datetime import datetime

from pyezgeyser.schedule import estimated_timer_end, next_event

status = await geyser.quick_status()
schedules = await geyser.schedules()
timer_end = estimated_timer_end(status.device_clock, status.remaining)  # None without a timer
event = next_event(schedules, status.device_clock, datetime.now().astimezone(), timer_end)
if event:
    print(event.at, event.target_temp, event.mode, event.timer_end)
```

`next_event` returns None when the device clock is more than 2 minutes off, or when an enabled entry cannot be
interpreted. While a timer runs the geyser applies no schedule, so the event is the timer's end and what applies then.
`preset_end(live.preset_timer, live.remaining, status.device_clock)` gives the geyser's own end time when it agrees,
and `schedule_in_force(schedules, device_clock)` the entry setting today's target.

**The device clock** (`device_clock`, `preset_timer`) is the geyser's local wall time written as epoch seconds, not a
true instant. Decode it with `pyezgeyser.clock.device_wall_clock` (or the models' `device_time` property), never with a
time zone conversion; `pyezgeyser.clock.clock_off` compares it with your own clock.

## Gas load shedding

After a failed ignition the geyser waits 10 minutes before it tries gas again (`QuickStatus.load_shedding`).
`LoadSheddingTracker` counts the failures and the time spent waiting from successive readings:

```python
import time
from datetime import datetime

from pyezgeyser.load_shedding import LoadSheddingTracker

tracker = LoadSheddingTracker()
tracker.update_from(status, time.monotonic(), datetime.now().astimezone())
print(tracker.waiting, tracker.retry_at, tracker.failures, tracker.seconds)
```

Feed it every reading; a reading more than 30 seconds after the last one counts as a gap.

## Smoothing

`GeyserSmoother` steadies each tank temperature and Wi-Fi signal reading while keeping the raw data available.
[Compare the smoothing algorithms and configure the filters](https://github.com/basghar/pyezgeyser/blob/main/docs/TEMPERATURE_SMOOTHING.md).

### Temperature incidents

`TemperatureAnomalyTracker` counts incidents and ranks each probe's largest swings, including spikes hidden by smoothing.
[Detect and report temperature anomalies](https://github.com/basghar/pyezgeyser/blob/main/docs/TEMPERATURE_ANOMALIES.md).

## Discovery

```python
from pyezgeyser.discovery import discover_mdns, probe, scan

identity = await probe("192.168.1.50")  # Identity, or an error when it is not a geyser
candidates = await discover_mdns()  # (service name, address) pairs; needs pyezgeyser[discovery]
found = await scan(candidates)  # list[FoundGeyser]
```

`scan` probes the candidates you give it one at a time, `ezgeyser`-named ones first, at most 8 within 8 seconds, and
lists each geyser once; `skip_hosts` and `skip_macs` leave out ones you already have. It never sweeps a subnet.

## Command line

```sh
pyezgeyser 192.168.1.50 status          # also: live, diagnostics, identity, schedules, next, wifi, network, cloud, scan-result
pyezgeyser 192.168.1.50 status --json
pyezgeyser 192.168.1.50 boost on        # boost on|off, vacation on|off
pyezgeyser 192.168.1.50 timer set --temp 45 --minutes 60 --mode gas_only
pyezgeyser 192.168.1.50 timer reset
pyezgeyser discover                     # mDNS candidates that probe as geysers
```

`--raw` adds the decoded body to the JSON. Every control asks for confirmation unless you add `--yes`.

## Using it from Home Assistant

Pass Home Assistant's shared aiohttp session, and one `asyncio.Lock` shared by every geyser of every config entry as
`limiter`, so only one request is in flight across all of them:

```python
import asyncio

from homeassistant.helpers.aiohttp_client import async_get_clientsession
from pyezgeyser import GeyserClient

limiter = hass.data.setdefault("ezgeyser_limiter", asyncio.Lock())
geyser = GeyserClient(host, session=async_get_clientsession(hass), limiter=limiter)
```

Pass the same `limiter` to `discovery.probe` and `scan` (a config flow's scan), so they never run beside the
polling. A client never closes a session it was given, and refuses one with a proxy. An aiohttp session resends an
idempotent request once when the connection drops; a client's own session does not. Home Assistant OS usually cannot resolve `.local` names through the
system resolver, so pass a `resolver` built on Home Assistant's own zeroconf instance. To read one `/data` body for
both the identity and the timer's end, use `get_json("/data")` with `parsing.parse_identity` and the lenient
`parsing.parse_preset_timer`. Poll `/quickStatus` no faster than once a second (the rate of the
geyser's own web page), and back off for a geyser that does not answer: `const.MIN_POLL_INTERVAL` and
`const.FAILURE_BACKOFF` hold the values the integration uses.

## Safety

The firmware has **no authentication**: anyone on the same network can call it. So:

- This library sends only the 12 requests listed above. Its guard, an exact allow-list of method and path, refuses
  everything else before it leaves the process.
- It never returns the stored Wi-Fi password that `/wifiData` carries: the parser removes it before anything else,
  `raw` included, sees the body.
- It talks only to local-network hosts: private, link-local and loopback addresses, and `.local` names that resolve to
  one.
- One request at a time, a 3-second timeout, and no retries, because the geyser has very little memory. The details
  are in [`docs/API.md`](https://github.com/basghar/pyezgeyser/blob/main/docs/API.md#how-pyezgeyser-sends-requests).
- The controls change real heating, and a timer overrides vacation mode while it runs.

## Not covered

- Schedules cannot be created or edited locally; that is done in the official app, over the vendor cloud.
- Remote access from outside your network is not offered.

## Development

```sh
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run mypy
```

Tests run against a local test server with anonymised fixtures in `tests/fixtures/`. Changes are listed in
[`CHANGELOG.md`](https://github.com/basghar/pyezgeyser/blob/main/CHANGELOG.md).

## License

[MIT](https://github.com/basghar/pyezgeyser/blob/main/LICENSE).
