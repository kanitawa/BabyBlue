"""Data models for BabyBlue Bluetooth helper."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class AdapterState:
    """State of a local Bluetooth HCI controller."""

    index: int = 0
    name: str = "hci0"
    bus: str = "UNKNOWN"
    powered: bool = False
    secure_conn: bool = True
    hung: bool = False
    address: str = ""
    error_hint: str = ""


@dataclass
class DeviceInfo:
    """Known or discovered Bluetooth device metadata."""

    mac: str
    name: str
    kind: str = "BT"  # "KB" | "MS" | "BT"
    paired: bool = False
    bonded: bool = False
    trusted: bool = False
    connected: bool = False
    rssi: int | None = None


@dataclass
class OperationResult:
    """Outcome of a Bluetooth control or recovery operation."""

    ok: bool
    message: str
    error_code: str | None = None
    used_sc_fallback: bool = False


@dataclass
class ScanEvent:
    """Parsed device event line from bluetoothctl interactive output."""

    action: str  # "NEW" | "CHG" | "DEL"
    mac: str
    name: str | None = None
    rssi: int | None = None
    connected: bool | None = None
    paired: bool | None = None
    trusted: bool | None = None
    icon: str | None = None
    appearance: str | None = None
    raw_detail: str = ""
