# ezGeyser local API, as pyezgeyser uses it

Firmware 1.4.0 (Hybrid geyser, `hw` `v2`). The device answers plain HTTP on port 80, with no TLS, no authentication
and `Connection: close` on every answer. Its heap is small (13 KB was the lowest free amount seen). Its own web page
polls `/quickStatus` about once a second. It is reachable by its IP address, for example `192.168.1.50`, and as
`ezgeyser-<MAC>.local`, for example `ezgeyser-70041D123456.local`.

pyezgeyser sends exactly these 12 requests and nothing else:

| Request | Client method | Model |
|---|---|---|
| `GET /quickStatus` | `quick_status()` | [`QuickStatus`](#get-quickstatus) |
| `GET /liveData` | `live_data()` | [`LiveData`](#get-livedata) |
| `GET /data` | `diagnostics()`, `identity()` | [`Diagnostics`, `Identity`](#get-data) |
| `GET /api/schedules` | `schedules()` | [`tuple[Schedule, ...]`](#get-apischedules) |
| `GET /wifiStatus` | `wifi_status()` | [`WifiStatus`](#get-wifistatus) |
| `GET /wifiData` | `network_info()` | [`NetworkInfo`](#get-wifidata) |
| `GET /cloudStatus` | `cloud_status()` | [`CloudStatus`](#get-cloudstatus) |
| `GET /wifiScanResult` | `wifi_scan_result()` | [`WifiScanResult`](#get-wifiscanresult) |
| `POST /setPresetTimer` | `start_timer(request)` | [Controls](#controls) |
| `POST /resetPresetTimer` | `reset_timer()` | |
| `POST /setVacation` | `set_vacation(on)` | |
| `POST /setBoost` | `set_boost(on)` | |

Reads have no query and answer JSON. Controls are form-encoded and have no query.

## Format quirks

- **Flags:** `/quickStatus` and `/data` send `0`/`1`; `/liveData` sends `true`/`false`; `/wifiStatus` and `/wifiData`
  send `0`/`1`. The parser accepts either: in `/quickStatus` a flag must be `true`, `false`, 0 or 1, elsewhere any
  non-zero number is true. A boolean is never read as a number.
- **Source codes** (`source`, `sourceSelection`, `presetSource`, the schedule's `source`): `1` gas, `2` electric, `3`
  hybrid (both together), as `HeatingSource`. Any other code switches both control loops off; models keep it in
  `source_code` and their `source` property is None. The live `source` is the **effective** source, which switch-over
  may have replaced for a while; the chosen source is not reported.
- **Temperatures** are °C. `/data.ntc1` is `/quickStatus.bottom` (the control sensor: heating starts and stops on it)
  and `ntc2` is `top` (it can only stop heating, at target + 5 °C). An invalid sensor reads `-273.0`. `currentTemp`,
  `/data.tMaster` and `/liveData.temperature` are the top reading while it is valid, else the bottom one. Readings
  scatter about 0.2 °C, with one-second jumps of over 1 °C (see Smoothing in the README).
- **Timer:** `/quickStatus.timer` is 1 while a timer runs, not a duration. `remaining`, `remainingTime` and
  `/data.remaining` are whole minutes left (`/quickStatus` says 1 under a minute). `presetTimer` is the end in
  device-clock seconds, 0 without a timer. The firmware sets `presetSource` to 3 when a timer ends or is reset.
- **Wi-Fi signal:** `rssi` and `signalStrength` are dBm and 0 while the station is not joined; the models give None
  for 0 and above.
- **MAC:** `/data.mac` arrives upper case with colons; `Identity.mac` is lower case, colon separated.
- **Preformatted strings:** `/data` mixes numbers with display strings (`time`, `up`, `presetExpiry`, `lsRemain`).
- **Required fields:** `/quickStatus` must have `top`, `topOk`, `bottom`, `bottomOk`, `targetTemp`, the four burner
  and element flags, `source` and `boostMode`, or it is not a geyser's answer (`GeyserResponseError`). `/wifiStatus`
  needs `isConnected`, `mode`, `ssid` and `rssi`, `/cloudStatus` its `state` and `/wifiScanResult` its `status`. Other
  fields default to zero, blank or None when missing; a field of the wrong kind refuses the body. Floats must be
  finite.

## The device clock

`/quickStatus.now`, `/liveData.currentUnixTime` and `presetTimer` are the geyser's **local wall time written as if it
were UTC epoch seconds**, not a true instant. `/data.time` formats the same value with no time zone. Decode them with
UTC calendar fields and no conversion (`pyezgeyser.clock.device_wall_clock`, or a model's `device_time`); treating `now`
as an instant in Pakistan would add five hours. A value of 0 means unsent and reads as None.

`clock_off(device_seconds, now)` is true when the device clock is more than 2 minutes (`const.CLOCK_TOLERANCE`) from
your local `now`. `pyezgeyser.schedule` gives no next event while it is.

## Reads

### `GET /quickStatus`

The dashboard feed, about 300 bytes. Sample:

```json
{"boostMode":0,"bottom":40.7,"bottomOk":1,"burner1Status":0,"burner2Status":0,
 "currentTemp":43.06,"gas":1,"heatingElement1":0,"heatingElement2":0,"hw":"v2",
 "lsMin":0,"main":"top","mqtt":1,"now":1794329436,"remaining":0,"rssi":-64,
 "source":1,"targetTemp":0,"timer":0,"top":43.1,"topOk":1,"vacationMode":0}
```

| Key | `QuickStatus` | Meaning |
|---|---|---|
| `top` | `top` | Top sensor (NTC 2), 1 decimal. `top_temperature` is None while it is invalid. |
| `topOk` | `top_ok` | 1 while the top sensor is valid. |
| `bottom` | `bottom` | Bottom sensor (NTC 1), the control sensor. `bottom_temperature` is None while it is invalid. |
| `bottomOk` | `bottom_ok` | 1 while valid. While 0 the geyser does not heat. |
| `currentTemp` | `current_temp` | Display temperature, 2 decimals (see [quirks](#format-quirks)). |
| `main` | `main_sensor` | `top` or `bottom`: the sensor `currentTemp` copies (`TankSensor`). |
| `targetTemp` | `target_temp` | Effective target: the running timer's, today's latest schedule entry's, or 0. At 0 or below there is no demand. |
| `burner1Status` | `burner1` | Flame input 1. A reported flag, not flame supervision. |
| `burner2Status` | `burner2` | Flame input 2. |
| `heatingElement1` | `element1` | Element 1 as commanded, not measured. |
| `heatingElement2` | `element2` | Element 2 as commanded; on only with element 1 and boost. |
| `source` | `source_code`, `source` | Effective source. |
| `boostMode` | `boost` | Boost: element 2 runs alongside element 1. |
| `vacationMode` | `vacation` | Heating inhibited unless a timer runs. |
| `timer` | `timer_active` | 1 while a timer runs. |
| `remaining` | `remaining` | Minutes to the timer's end, 0 without one. |
| `gas` | `gas`, `load_shedding` | 0 from a failed ignition until the retry 10 minutes later (load shedding). Never a gas detector. |
| `lsMin` | `load_shedding_minutes` | Minutes left of that wait, rounded up; 0 while `gas` is 1. |
| `mqtt` | `cloud_connected` | 1 while the vendor cloud link is up. |
| `rssi` | `rssi`, `wifi_level` | Station signal, dBm. |
| `hw` | `hardware` | Pin descriptor, `v1` or `v2`. |
| `now` | `device_clock`, `device_time` | [Device clock](#the-device-clock). |

`activity` derives `HEATING` (both flame inputs, or either element), `FLAME_DETECTED` (one flame input, no element) or
`IDLE` from the four flags; `heating` is true for `HEATING`. This is a display rule, not confirmation from the gas control.

### `GET /liveData`

The Timer page's state; booleans are sent as `true`/`false`.

| Key | `LiveData` | Meaning |
|---|---|---|
| `temperature` | `temperature` | Display temperature. |
| `targetTemp` | `target_temp` | Effective target. |
| `boostMode` | `boost` | |
| `vacationMode` | `vacation` | |
| `sourceSelection` | `source_code` | Effective source. With `switchOverEnabled`, `mode` gives the `HeatingMode`. |
| `switchOverEnabled` | `switch_over` | |
| `presetSource` | `preset_source_code` | The timer's source; 3 after a timer ends or is reset. |
| `presetSwitchOver` | `preset_switch_over` | With `presetSource`, `preset_mode` gives the running timer's mode (None without a timer). |
| `presetTemperature` | `preset_temperature` | The timer's target, °C. |
| `presetTimer` | `preset_timer`, `preset_end` | The timer's end, device-clock seconds; 0 without one. |
| `remainingTime` | `remaining` | Minutes left. |
| `currentUnixTime` | `device_clock`, `device_time` | Device clock. |

### `GET /data`

Full diagnostics, about 60 fields and a few KB. `identity()` reads the same body into `Identity`: `mac` (formatted),
`host` → `hostname`, `device` → `model`, `ver` → `sw_version`, `hw` → `hw_version`.

| Key | `Diagnostics` | Meaning |
|---|---|---|
| `device` | `model` | For example `Hybrid geyser · v2`. |
| `hw` | `hardware` | `v1` or `v2`. |
| `ver` | `firmware_version` | `firmware_supported` is true for a tested version. |
| `host` | `hostname` | For example `ezgeyser-70041D123456`. |
| `ip` | `ip` | |
| `mac` | `mac` | As sent. |
| `rssi` | `rssi` | dBm. |
| `ntc1`, `ntc1v`, `ntc1e` | `bottom_temp`, `bottom_valid`, `bottom_error` | Bottom sensor; `ntc1e` is set exactly when it is not valid. |
| `ntc2`, `ntc2v`, `ntc2e` | `top_temp`, `top_valid`, `top_error` | Top sensor. |
| `tMaster` | `master_temp` | Display temperature, 1 decimal. |
| `tTarget` | `target_temp` | Effective target, 1 decimal. |
| `b1`, `b1raw` | `burner1`, `burner1_raw` | Flame input 1 and its ADC reading (below 1500 is flame). |
| `b2`, `b2raw` | `burner2`, `burner2_raw` | Flame input 2. |
| `e1`, `e2` | `element1`, `element2` | Elements as commanded. |
| `boost` | `boost` | |
| `heatDemand` | `heat_demand` | The thermostat wants heat. |
| `reheat` | `reheat` | The thermostat's reheat latch. |
| `gas` | `gas` | As `/quickStatus.gas`. |
| `valveHold`, `valveHoldErr`, `valvePullErr` | `valve_hold`, `valve_hold_errors`, `valve_pull_errors` | Kept raw; meaning unverified. |
| `mains` | `mains` | Mains power present. |
| `battery`, `batteryAlarm` | `battery`, `battery_alarm` | |
| `source` | `source_code`, `source` | Effective source. |
| `switchover` | `switch_over` | |
| `vacation` | `vacation` | |
| `targetState` | `target_state` | The inverse of `vacation`. |
| `presetTimer` | `preset_timer`, `preset_end` | The timer's end, device-clock seconds. |
| `presetTemp` | `preset_temp` | |
| `presetExpiry` | `preset_expiry` | Preformatted, for example `Not Set`. |
| `remaining` | `remaining` | Minutes left on the timer, rounded down; None when unsent. |
| `lsRemain` | `load_shedding_remaining` | The load shedding wait as `MM:SS`. |
| `schedules` | `schedule_count` | Number of schedule entries. |
| `rstTotal`, `rstReason` | `reset_count`, `reset_reason` | Restarts, and the last one's cause, for example `POWERON (power or EN pin)`. |
| `heap`, `heapMin`, `heapBlock` | `heap_free`, `heap_min_free`, `heap_largest_block` | Bytes: free now, lowest since boot, largest block. |
| `nvsU`, `nvsT` | `nvs_used`, `nvs_total` | NVS entries. |
| `time` | `time_text` | Device time, for example `Tue, 2026-11-10 04:50:36 PM`. |
| `up` | `uptime_text` | For example `0d 5h 10m 15s`. |
| `wifiDrops` | `wifi_drops` | |
| `gwAge` | `gateway_age_text` | Preformatted; format unverified. |

### `GET /api/schedules`

A list of entries, read only (they are created and edited in the official app, over the vendor cloud). Parsed
leniently: a field that is missing or of the wrong kind is None, but a body that is not a list, or an entry that is not
an object, fails.

```json
[{"id":"1a2b3c4d5e6f7","isEnabled":true,"repetitionIsEnabled":true,"repetitionPeriod":"weekly",
  "start":"04:30","weekdays":[true,true,true,true,true,true,true],
  "targetVariables":[{"id":"1a2b3c4d5e6f7","targetVariableId":"temperatureTarget","value":50},
                     {"id":"1a2b3c4d5e6f7","targetVariableId":"source","value":1},
                     {"id":"1a2b3c4d5e6f7","targetVariableId":"switchOver","value":0}]}]
```

| Key | `Schedule` | Meaning |
|---|---|---|
| `id` | `id` | |
| `isEnabled` | `enabled` | |
| `repetitionIsEnabled` | `repeats` | Ignored by the firmware's executor. |
| `repetitionPeriod` | `repetition_period` | For example `weekly`. |
| `start` | `start` | `HH:mm` on the device clock. |
| `weekdays` | `weekdays`, `runs_on(day)` | Seven flags, **Sunday first**. An entry runs on its flagged days only; one with none never runs. |
| `targetVariables` `temperatureTarget` | `target_temp` | °C, any whole degree; 0 turns heating off. |
| `targetVariables` `source` | `source_code` | With `switchOver`, `mode` gives the `HeatingMode`. |
| `targetVariables` `switchOver` | `switch_over` | |

On each day the executor applies the latest enabled entry flagged for that day that has started; nothing carries over
past midnight. While a timer runs it applies none. When the timer ends (or is reset) it applies the latest entry of
that day at or before the end, or its defaults: target 0, gas, no switch-over.

### `GET /wifiStatus`

| Key | `WifiStatus` | Meaning |
|---|---|---|
| `isConnected` | `connected` | |
| `mode` | `mode` | `sta` when joined to a network. |
| `ssid` | `ssid` | |
| `rssi` | `rssi`, `wifi_level` | dBm. |
| `hostname` | `hostname` | |
| `localIp` | `local_ip` | |
| `apMinutesLeft` | `ap_minutes_left` | Minutes until the setup access point shuts down; 0 when it is off. |
| `trialPending`, `trialSsid` | `trial_pending`, `trial_ssid` | A new network is on its 30-second trial. |
| `rolledBack`, `restoredSsid` | `rolled_back`, `restored_ssid` | The last trial failed and the previous network was restored. |
| `fallbackSsid` | `fallback_ssid` | |

### `GET /wifiData`

The body also carries the stored Wi-Fi password, `localPassword`. The parser removes it before anything else sees the
body; it is never returned, stored, logged or kept in `raw`.

| Key | `NetworkInfo` | Meaning |
|---|---|---|
| `isConnected` | `connected` | |
| `connectedSsid` | `connected_ssid` | |
| `localSsid` | `local_ssid` | The stored network. |
| `localIp` | `local_ip` | |
| `apSsid`, `apIp` | `ap_ssid`, `ap_ip` | The setup access point. |
| `mqttConnected` | `cloud_connected` | Vendor cloud link up. |
| `mqttLoop` | `cloud_loop` | |
| `signalStrength` | `rssi` | dBm. |

### `GET /cloudStatus`

`{"ago":-1,"left":0,"state":"registered"}`

| Key | `CloudStatus` | Meaning |
|---|---|---|
| `state` | `state`, `registered` | For example `registered`. Required: `probe()` uses this read to tell a geyser from a stranger. |
| `ago` | `ago` | As sent. |
| `left` | `left` | As sent. |

### `GET /wifiScanResult`

`{"status":"failed"}` when the device holds no scan result, mapped to `WifiScanResult.status`. The shape of any other
answer is unverified; it is in `raw`.

## Controls

Form-encoded `POST`s with no query, exactly as the geyser's own Timer page sends them. Values and replies are those of
the firmware 1.4.0 handlers. A 4xx or 5xx raises `GeyserCommandError` with `status` set; the body is not included.

| Request | Fields (accepted values) | Reply | Client returns |
|---|---|---|---|
| `/setPresetTimer` | `temp` 30 to 55 in steps of 5, or 0; `timer` 30 to 180 in steps of 30 (minutes); `source` 1, 2 or 3; `switchover` 0 or 1. All four are required. | `200 text/plain` "Timer configured successfully"; `400` "Missing timer configuration parameters" or "Invalid timer configuration values" | None |
| `/resetPresetTimer` | none | `200 text/plain` "Timer reset successfully" | None |
| `/setVacation` | `state` 1 or 0 | `200 text/plain` `1` or `0`, the new state; `400` "Invalid state" | the new state |
| `/setBoost` | `state` 1 or 0 | `200 application/json` `{"boostMode":true}` or `false`; `400` "Invalid state" | the new state |

`TimerRequest` refuses values off the grid with `ValueError` before anything is sent, and `TimerRequest.form()` builds
the four fields. Its `mode` writes `source` and `switchover` together:

| `HeatingMode` | `source` | `switchover` | Behaviour |
|---|---|---|---|
| `GAS_ONLY` | 1 | 0 | Gas. |
| `GAS_WITH_BACKUP` | 1 | 1 | Gas; electric while ignition has failed and mains is present. |
| `ELECTRIC_ONLY` | 2 | 0 | Electric. |
| `ELECTRIC_WITH_BACKUP` | 2 | 1 | Electric; gas while mains is absent. |
| `HYBRID` | 3 | 0 | Both loops together; switch-over never acts on it. |

A timer ends at the device clock plus `timer` × 60 s and overrides vacation mode while it runs. Resetting it re-applies
the schedule, or the defaults when no entry has started today. A timer at 0 °C holds heating off for its duration.

## How pyezgeyser sends requests

- **Allow-list:** the guard (`pyezgeyser.guard`) accepts exactly the 12 method and path pairs above, with no query and
  no credentials in the URL, and refuses anything else with `RequestRefused` before it is sent. A `read_only` client
  refuses the controls too.
- **Hosts:** RFC 1918 private, link-local or loopback IPv4 addresses, and `.local` names. A `.local` name is resolved by
  the client and only private, link-local or loopback answers are used (IPv4, and IPv6 `::1`, `fe80::/10`,
  `fc00::/7`); the request goes to that address with the original `Host` header. Port 80 only, except on loopback.
- **One request in flight** across every client sharing a limiter (`default_limiter()` when none is given), because of
  the device's small heap.
- **Transport:** 3-second timeout, no retries, no redirects followed, no proxy, `Accept-Encoding: identity`,
  `Connection: close`. A body over 64 KiB (`const.MAX_BODY_BYTES`) is refused; the largest real answer, `/data`, is a
  few KB.
- **Errors** never contain a response body. `GeyserConnectionError` means no answer (timeout, refused, DNS),
  `GeyserResponseError` a non-2xx read or a body that is too large or not a geyser's.
