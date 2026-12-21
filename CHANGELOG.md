# Changelog

All notable changes to this project are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.4.0] - 2026-12-21

### Added

- Optional temperature anomaly listeners for top and bottom readings in all smoothing modes.
- `TemperatureAnomalyTracker` groups incidents by ID, counts rejected samples, ranks the three largest
  one-minute swings per probe over 24 hours and supports JSON snapshots for restart recovery.

## [0.3.0] - 2026-12-20

### Added

- Optional per-sensor temperature outlier rejection before smoothing, with a trailing Hampel test, confirmation of
  sustained changes and brief dropout recovery. Use `TemperatureSmoothing(outlier_filter=OutlierFilter())` to enable
  it or add `smooth=False` for outlier rejection alone. Existing defaults are unchanged.

## [0.2.1] - 2026-12-19

### Changed

- The PyPI package, import path and CLI are now `pyezgeyser` (repository `basghar/pyezgeyser`). v0.1.0 and v0.2.0 shipped as
  `pygeyser`; use `pyezgeyser` from here on.

## [0.2.0] - 2026-12-19

### Added

- Configurable reading smoothing, the Home Assistant integration's filters by default: `GeyserSmoother` smooths the
  tank temperatures and RSSI of successive reads, and `GeyserClient(smoothing=Smoothing())` applies it to every read.

## [0.1.0] - 2026-12-19

### Added

- Initial release: an async client for the ezGeyser firmware's local HTTP API (firmware 1.4.0), on aiohttp.
- Eight reads with typed, immutable models: `/quickStatus`, `/liveData`, `/data`, `/api/schedules`, `/wifiStatus`,
  `/wifiData`, `/cloudStatus` and `/wifiScanResult`.
- Four controls: preset timer start and reset, boost and vacation mode.
- A guard that sends only those 12 requests, and only to local-network hosts; one request in flight per limiter, no
  retries; the stored Wi-Fi password is never returned.
- Next scheduled event and timer end, following the firmware's schedule executor and its device clock.
- Gas load shedding tracker.
- Discovery: `probe`, `scan` of given candidates, and mDNS candidates with the `discovery` extra.
- `pyezgeyser` command line tool.

[Unreleased]: https://github.com/basghar/pyezgeyser/compare/v0.4.0...HEAD
[0.4.0]: https://github.com/basghar/pyezgeyser/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/basghar/pyezgeyser/compare/v0.2.1...v0.3.0
[0.2.1]: https://github.com/basghar/pyezgeyser/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/basghar/pyezgeyser/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/basghar/pyezgeyser/releases/tag/v0.1.0
