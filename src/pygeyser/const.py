"""Constants of the ezGeyser firmware's local HTTP API (firmware 1.4.0) and of this client."""

from datetime import timedelta
from typing import Final

HTTP_PORT: Final = 80

# Read endpoints: plain `GET`, no query, JSON answers.
QUICK_STATUS_PATH: Final = "/quickStatus"
LIVE_DATA_PATH: Final = "/liveData"
DATA_PATH: Final = "/data"
SCHEDULES_PATH: Final = "/api/schedules"
WIFI_STATUS_PATH: Final = "/wifiStatus"
WIFI_DATA_PATH: Final = "/wifiData"
CLOUD_STATUS_PATH: Final = "/cloudStatus"
WIFI_SCAN_RESULT_PATH: Final = "/wifiScanResult"

READ_PATHS: Final = frozenset(
    {
        QUICK_STATUS_PATH,
        LIVE_DATA_PATH,
        DATA_PATH,
        SCHEDULES_PATH,
        WIFI_STATUS_PATH,
        WIFI_DATA_PATH,
        CLOUD_STATUS_PATH,
        WIFI_SCAN_RESULT_PATH,
    }
)

# Controls: form-encoded `POST`, exactly as the firmware's own Timer page sends them.
SET_PRESET_TIMER_PATH: Final = "/setPresetTimer"
RESET_PRESET_TIMER_PATH: Final = "/resetPresetTimer"
SET_VACATION_PATH: Final = "/setVacation"
SET_BOOST_PATH: Final = "/setBoost"

CONTROL_PATHS: Final = frozenset({SET_PRESET_TIMER_PATH, RESET_PRESET_TIMER_PATH, SET_VACATION_PATH, SET_BOOST_PATH})

# `/wifiData` carries the stored Wi-Fi password under this key. It is removed from every parsed body and never kept.
PASSWORD_KEY: Final = "localPassword"

# Client limits. The device closes every connection and has a small heap, so one request at a time, no retries.
REQUEST_TIMEOUT: Final = 3.0
MAX_BODY_BYTES: Final = 64 * 1024

# Polling guidance (not enforced by the client): the device's own web UI polls `/quickStatus` about every second.
# Poll from one place, one request in flight across all geysers, and back off for a geyser that does not answer.
MIN_POLL_INTERVAL: Final = 1.0
FAILURE_BACKOFF: Final = (2.0, 2.0, 4.0, 8.0, 15.0, 30.0)

# Firmware versions this library was captured from and tested against.
KNOWN_FIRMWARE: Final = frozenset({"1.4.0"})

# The preset timer grid the firmware's web server accepts (`/setPresetTimer` answers 400 to anything else).
TIMER_TEMPERATURES: Final = (30, 35, 40, 45, 50, 55)
TIMER_OFF_TEMPERATURE: Final = 0
TIMER_MINUTES: Final = (30, 60, 90, 120, 150, 180)

# After a failed ignition the firmware waits this long before it tries gas again ("load shedding").
LOAD_SHEDDING_WAIT_MINUTES: Final = 10

# The device clock may be this far from the caller's wall clock before it counts as off.
CLOCK_TOLERANCE: Final = timedelta(minutes=2)

# The firmware's settings when no schedule entry applies on the day: heating off, gas, no switch-over.
DEFAULT_TARGET: Final = 0.0
DEFAULT_SOURCE: Final = 1
