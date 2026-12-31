"""Constants for the ONF Light integration."""
from __future__ import annotations

from uuid import UUID

DOMAIN = "onf_light"
CONF_MODEL = "model"
CONF_DEVICE_TYPE = "device_type"

# Nordic UART Service UUIDs
SERVICE_UUID = "6e400001-b5a3-f393-e0a9-e50e24dcca9e"
CHAR_WRITE_UUID = UUID("6e400002-b5a3-f393-e0a9-e50e24dcca9e")
CHAR_NOTIFY_UUID = UUID("6e400003-b5a3-f393-e0a9-e50e24dcca9e")

# BLE device name prefixes
DEVICE_NAME_PREFIXES = ("ONF", "FLAT NANO+", "MIST O+")

DEVICE_TYPE_BY_NAME = {
    "ONF-1S": 0,
    "FLAT NANO+": 1,
    "ONF-1P": 2,
    "ONF-2S": 3,
    "ONF-2P": 4,
    "ONF-1S+": 5,
    "ONF-1P+": 6,
    "ONF-2S+": 7,
    "ONF-2P+": 8,
    "ONF-3S+": 9,
    "ONF-3P+": 10,
    "ONF-4S+": 11,
    "ONF-4P+": 12,
    "FLAT NANO++": 13,
    "FLAT NANO+ S": 14,
    "FLAT NANO+ BW": 15,
    "FLAT NANO+ YW": 16,
    "MIST O+ YW": 17,
    "MIST O+ BW": 18,
    "MIST O+ W": 19,
    "MIST O+ S": 20,
}

BRIGHTNESS_ONLY_TYPES = frozenset({1, 13, 14, 19, 20})
# Blue-white models (ONF Link 2.5.1, DimmerBigFragment): the app labels the CCT
# slider 20500 K -> 6500 K (21000 K -> 7000 K for MIST O+ BW), so device value 0
# is the blue end and 100 the white end.
BLUE_WHITE_TYPES = frozenset({0, 2, 5, 6, 9, 10, 15, 18})
# Yellow-white MIST O+ YW: 2700-7000 K. Every other CCT model: 3000-6500 K.
WARM_RANGE_TYPES = frozenset({17})
BRIGHTNESS_STEP_PERCENT = 5

# Command timeout
CONNECT_MAX_ATTEMPTS = 2  # establish_connection attempts per command (it backs off internally)
CONNECT_TIMEOUT = 90.0  # Upper bound for one connect, including its internal retries
GATT_TIMEOUT = 10.0  # Upper bound for a single write or notification subscription
DISCONNECT_TIMEOUT = 15.0  # Upper bound for closing a connection
DEVICE_APPEAR_TIMEOUT = 10.0  # How long to wait for the light to start advertising again
DEVICE_APPEAR_CHECK_INTERVAL = 0.5
BLE_RESPONSE_TIMEOUT = 5.0
LATE_REPLY_WINDOW = 30.0  # A reply that timed out may still arrive this long; then it counts as lost
BLE_DISCONNECT_DELAY = 0.3
COMMAND_RETRIES = 3

# Connection timing asked for after connecting: the timing a phone uses. With
# Home Assistant's own timing on local adapters (7.5-11.25 ms) MIST O+ YW lights
# were seen to hang up 95 s after every connect.
CONN_TIMING_DELAY = 1.0  # Lets Home Assistant's own timing change finish first
CONN_MIN_INTERVAL = 24  # x 1.25 ms = 30 ms
CONN_MAX_INTERVAL = 40  # x 1.25 ms = 50 ms
CONN_LATENCY = 0
CONN_SUPERVISION_TIMEOUT = 500  # x 10 ms = 5 s

# Connection management
IDLE_DISCONNECT_SECONDS = 30.0  # Disconnect after 30s of inactivity
COMMAND_DEBOUNCE_SECONDS = 0.15  # Debounce rapid slider adjustments
STATE_READBACK_DELAY = 0.06  # 60ms delay before reading state (matches app)
STATE_CONFIRM_RETRIES = 4  # Retry state confirmation before accepting stale data
STATE_CONFIRM_RETRY_DELAY = 0.12  # Delay between confirmation retries

# Polling
UPDATE_INTERVAL_SECONDS = 10  # Poll interval while idle
UNAVAILABLE_TRACK_FAILURES = 3  # Mark unavailable after N consecutive failures
RECONNECT_INTERVAL_SECONDS = 30  # Default retry interval after a lost connection
# No "0 = off": polling pauses while unavailable, so the light would never recover.
MIN_RECONNECT_INTERVAL_SECONDS = 10

# Timer/schedule
MAX_TIMERS = 5
CONF_TIMERS = "timers"

# Options
CONF_POLL_INTERVAL = "poll_interval"
CONF_IDLE_DISCONNECT = "idle_disconnect"
CONF_RECONNECT_INTERVAL = "reconnect_interval"
CONF_TIME_SYNC_INTERVAL = "time_sync_interval"
TIME_SYNC_INTERVAL_MINUTES = 1440  # 24 hours


def kelvin_to_cct_internal(kelvin: int, device_type: int | None) -> int:
    """Convert Kelvin to the device's 0–100 CCT internal value (5-step granularity)."""
    min_k, max_k = kelvin_range_for_type(device_type)
    kelvin = max(min_k, min(max_k, kelvin))
    fraction = (kelvin - min_k) / (max_k - min_k)
    if is_blue_white(device_type):
        fraction = 1 - fraction  # Device value 0 is the blue (highest Kelvin) end.
    internal = round(fraction * 100)
    return round(internal / BRIGHTNESS_STEP_PERCENT) * BRIGHTNESS_STEP_PERCENT


def resolve_device_type(name: str | None) -> int | None:
    """Resolve the device type from the Bluetooth name."""
    if name is None:
        return None
    return DEVICE_TYPE_BY_NAME.get(name)


def is_brightness_only(device_type: int | None) -> bool:
    """Return True when the device supports brightness only."""
    return device_type in BRIGHTNESS_ONLY_TYPES


def is_blue_white(device_type: int | None) -> bool:
    """Return True for blue-white models, whose CCT scale runs blue -> white."""
    return device_type in BLUE_WHITE_TYPES


def kelvin_range_for_type(device_type: int | None) -> tuple[int, int]:
    """Return the Kelvin range the official app shows for the device type."""
    if device_type == 18:  # MIST O+ BW
        return (7000, 21000)
    if device_type in BLUE_WHITE_TYPES:
        return (6500, 20500)
    if device_type in WARM_RANGE_TYPES:
        return (2700, 7000)
    return (3000, 6500)
