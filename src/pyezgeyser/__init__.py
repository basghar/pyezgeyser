"""Async client for ezGeyser water heaters over the local network: status, schedules and controls."""

from .client import GeyserClient, RequestLimiter, Resolver, default_limiter
from .discovery import FoundGeyser, discover_mdns, probe, scan
from .errors import GeyserCommandError, GeyserConnectionError, GeyserError, GeyserResponseError, RequestRefused
from .load_shedding import LoadSheddingTracker
from .models import (
    CloudStatus,
    Diagnostics,
    HeatingActivity,
    HeatingMode,
    HeatingSource,
    Identity,
    LiveData,
    NetworkInfo,
    NextEvent,
    QuickStatus,
    Schedule,
    TankSensor,
    TemperaturePreset,
    TimerRequest,
    WifiLevel,
    WifiScanResult,
    WifiStatus,
)
from .schedule import estimated_timer_end, next_event, preset_end, schedule_in_force
from .smoothing import (
    GeyserSmoother,
    OutlierFilter,
    RssiFilter,
    RssiSmoothing,
    Smoothing,
    TemperatureFilter,
    TemperatureSmoothing,
)

__version__ = "0.3.0"

__all__ = [
    "CloudStatus",
    "Diagnostics",
    "FoundGeyser",
    "GeyserClient",
    "GeyserCommandError",
    "GeyserConnectionError",
    "GeyserError",
    "GeyserResponseError",
    "GeyserSmoother",
    "HeatingActivity",
    "HeatingMode",
    "HeatingSource",
    "Identity",
    "LiveData",
    "LoadSheddingTracker",
    "NetworkInfo",
    "NextEvent",
    "OutlierFilter",
    "QuickStatus",
    "RequestLimiter",
    "RequestRefused",
    "Resolver",
    "RssiFilter",
    "RssiSmoothing",
    "Schedule",
    "Smoothing",
    "TankSensor",
    "TemperatureFilter",
    "TemperaturePreset",
    "TemperatureSmoothing",
    "TimerRequest",
    "WifiLevel",
    "WifiScanResult",
    "WifiStatus",
    "__version__",
    "default_limiter",
    "discover_mdns",
    "estimated_timer_end",
    "next_event",
    "preset_end",
    "probe",
    "scan",
    "schedule_in_force",
]
