"""Parsers for BlueZ CLI (btmgmt, hciconfig, bluetoothctl) and dmesg output."""

from __future__ import annotations

import re

from babyblue.models import AdapterState, DeviceInfo, ScanEvent

_ANSI_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_ANSI_CSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_ANSI_ESC_RE = re.compile(r"\x1b[@-Z\\-_]")
_CONTROL_RE = re.compile(r"[\x01\x02\x07\x08]")

_MAC_PATTERN = r"[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}"

_BTMGMT_HCI_RE = re.compile(r"^\s*(hci(\d+)):\s+(.*)$")
_BTMGMT_ADDR_RE = re.compile(rf"\baddr\s+({_MAC_PATTERN})\b")
_BTMGMT_CURRENT_RE = re.compile(r"^\s*current settings:\s*(.*)$", re.IGNORECASE)

_HCICONFIG_HCI_RE = re.compile(r"^(hci\d+):\s+(.*)$")
_HCICONFIG_BUS_RE = re.compile(r"\bBus:\s*([A-Za-z0-9_-]+)", re.IGNORECASE)

_BTCTL_DEVICE_RE = re.compile(
    rf"(?:^|\][#>]\s*)Device\s+({_MAC_PATTERN})(?:\s+(.*))?$"
)
_BTCTL_SCAN_RE = re.compile(
    rf"\[(NEW|CHG|DEL)\]\s+Device\s+({_MAC_PATTERN})(?:\s+(.*))?$"
)
_BTCTL_KV_RE = re.compile(r"^\s*([A-Za-z0-9_ -]+?):\s*(.*)$")
_RSSI_PAREN_RE = re.compile(r"\((-?\d+)\)")

_DMESG_ERROR_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(r"unexpected SMP command 0x0e", re.IGNORECASE),
        "SMP 0x0e err (Use SC:OFF Safe Pair)",
    ),
    (
        re.compile(
            r"(?:command 0x0408 tx timeout|link tx timeout|"
            r"killing stalled connection|"
            r"Opcode\s+0x[0-9a-fA-F]+\s+failed:\s*-110)",
            re.IGNORECASE,
        ),
        "HCI hang (-110): Run Reset BT",
    ),
    (
        re.compile(r"Connection timed out\s*\(110\)", re.IGNORECASE),
        "BT timeout (110): Try Reset BT",
    ),
    (
        re.compile(r"Page Timeout", re.IGNORECASE),
        "Page Timeout (0x04): Move closer",
    ),
    (
        re.compile(
            r"Authentication\s*(?:Failure|Canceled|Cancelled)",
            re.IGNORECASE,
        ),
        "Auth failed: Retry pairing",
    ),
    (
        re.compile(r"Connection Timeout", re.IGNORECASE),
        "Conn Timeout (0x08): Retry pair",
    ),
]


def strip_ansi(text: str) -> str:
    """Remove ANSI escape sequences and terminal control markers.

    Converts standalone carriage returns (`\\r`, used by bluetoothctl to overwrite
    the prompt line) into newlines so prompt text never merges into event lines.
    """
    cleaned = _ANSI_OSC_RE.sub("", text)
    cleaned = _ANSI_CSI_RE.sub("", cleaned)
    cleaned = _ANSI_ESC_RE.sub("", cleaned)
    cleaned = _CONTROL_RE.sub("", cleaned)
    cleaned = cleaned.replace("\r\n", "\n").replace("\r", "\n")
    return cleaned


def _parse_yes_no(value: str) -> bool | None:
    low = value.strip().lower()
    if low == "yes":
        return True
    if low == "no":
        return False
    return None


def _parse_rssi(value: str) -> int | None:
    text = value.strip()
    if not text:
        return None
    paren = _RSSI_PAREN_RE.search(text)
    if paren:
        try:
            return int(paren.group(1))
        except ValueError:
            return None
    token = text.split()[0]
    try:
        num = int(token, 0)
    except ValueError:
        return None
    if num > 0x7FFFFFFF:
        num -= 0x100000000
    elif 0x7F < num <= 0xFF and token.lower().startswith("0x"):
        num -= 0x100
    return num


def classify_device_kind(icon: str | None, appearance: str | None) -> str:
    """Classify a Bluetooth device as KB, MS, or BT from BlueZ Icon/Appearance."""
    icon_low = (icon or "").strip().lower()
    app_low = (appearance or "").strip().lower()
    if icon_low == "input-keyboard" or "0x03c1" in app_low:
        return "KB"
    if icon_low == "input-mouse" or "0x03c2" in app_low:
        return "MS"
    return "BT"


def parse_btmgmt_info_all(output: str) -> list[AdapterState]:
    """Parse `btmgmt info` output for all available HCI controllers."""
    adapters: list[AdapterState] = []
    by_index: dict[int, AdapterState] = {}
    current: AdapterState | None = None

    for raw_line in strip_ansi(output).splitlines():
        hci_match = _BTMGMT_HCI_RE.match(raw_line)
        if hci_match:
            name = hci_match.group(1)
            index = int(hci_match.group(2))
            heading = hci_match.group(3).strip().lower()
            if "configuration options" in heading:
                # BlueZ emits a secondary `hciX: Configuration options` block; ignore it.
                current = None
                continue
            if index in by_index:
                current = by_index[index]
                continue
            current = AdapterState(
                index=index,
                name=name,
                bus="UNKNOWN",
                powered=False,
                secure_conn=False,
                hung=False,
                address="",
                error_hint="",
            )
            by_index[index] = current
            adapters.append(current)
            continue

        if current is None:
            continue

        addr_match = _BTMGMT_ADDR_RE.search(raw_line)
        if addr_match and not current.address:
            current.address = addr_match.group(1).upper()
            continue

        cur_match = _BTMGMT_CURRENT_RE.match(raw_line)
        if cur_match:
            tokens = {tok.lower() for tok in cur_match.group(1).split()}
            current.powered = "powered" in tokens
            current.secure_conn = "secure-conn" in tokens

    return adapters


def parse_hciconfig_buses(output: str) -> dict[str, str]:
    """Extract controller bus types (`UART`, `USB`, etc.) from `hciconfig -a`."""
    buses: dict[str, str] = {}
    for raw_line in strip_ansi(output).splitlines():
        hci_match = _HCICONFIG_HCI_RE.match(raw_line)
        if not hci_match:
            continue
        name = hci_match.group(1)
        rest = hci_match.group(2)
        bus_match = _HCICONFIG_BUS_RE.search(rest)
        buses[name] = bus_match.group(1).upper() if bus_match else "UNKNOWN"
    return buses


def is_hciconfig_hung(output: str, returncode: int = 0) -> bool:
    """Return True if `hciconfig <hci> pageto` output indicates an HCI timeout hang."""
    text = strip_ansi(output)
    if re.search(r"Connection timed out|\(110\)|Can't read page timeout", text, re.IGNORECASE):
        return True
    if returncode != 0 and re.search(r"timed?\s*out", text, re.IGNORECASE):
        return True
    return False


def parse_bluetoothctl_devices(output: str) -> list[tuple[str, str]]:
    """Parse `bluetoothctl devices` output into a list of `(MAC, Name)` pairs."""
    devices: list[tuple[str, str]] = []
    index_by_mac: dict[str, int] = {}

    for raw_line in strip_ansi(output).splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = _BTCTL_DEVICE_RE.search(line)
        if not match:
            continue
        mac = match.group(1).upper()
        name = (match.group(2) or "").strip() or mac
        if mac in index_by_mac:
            devices[index_by_mac[mac]] = (mac, name)
        else:
            index_by_mac[mac] = len(devices)
            devices.append((mac, name))

    return devices


def parse_bluetoothctl_info(mac: str, output: str) -> DeviceInfo:
    """Parse `bluetoothctl info <MAC>` output into a DeviceInfo object."""
    norm_mac = mac.strip().upper()
    name: str | None = None
    alias: str | None = None
    icon: str | None = None
    appearance: str | None = None
    paired = False
    bonded = False
    trusted = False
    connected = False
    rssi: int | None = None

    for raw_line in strip_ansi(output).splitlines():
        match = _BTCTL_KV_RE.match(raw_line)
        if not match:
            continue
        key = match.group(1).strip().lower()
        val = match.group(2).strip()

        if key == "name" and val:
            name = val
        elif key == "alias" and val:
            alias = val
        elif key == "icon" and val:
            icon = val
        elif key == "appearance" and val:
            appearance = val
        elif key == "paired":
            parsed = _parse_yes_no(val)
            if parsed is not None:
                paired = parsed
        elif key == "bonded":
            parsed = _parse_yes_no(val)
            if parsed is not None:
                bonded = parsed
        elif key == "trusted":
            parsed = _parse_yes_no(val)
            if parsed is not None:
                trusted = parsed
        elif key == "connected":
            parsed = _parse_yes_no(val)
            if parsed is not None:
                connected = parsed
        elif key == "rssi":
            parsed_rssi = _parse_rssi(val)
            if parsed_rssi is not None:
                rssi = parsed_rssi

    display_name = name or alias or norm_mac
    kind = classify_device_kind(icon, appearance)
    return DeviceInfo(
        mac=norm_mac,
        name=display_name,
        kind=kind,
        paired=paired,
        bonded=bonded,
        trusted=trusted,
        connected=connected,
        rssi=rssi,
    )


def parse_scan_line(line: str) -> ScanEvent | None:
    """Parse a `[NEW]` / `[CHG]` / `[DEL]` Device line from bluetoothctl."""
    cleaned = strip_ansi(line).strip()
    if not cleaned:
        return None

    match = _BTCTL_SCAN_RE.search(cleaned)
    if not match:
        return None

    action = match.group(1).upper()
    mac = match.group(2).upper()
    detail = (match.group(3) or "").strip()

    event = ScanEvent(action=action, mac=mac, raw_detail=detail)
    if action in ("NEW", "DEL"):
        event.name = detail or None
        return event

    # action == "CHG"
    kv_match = _BTCTL_KV_RE.match(detail)
    if not kv_match:
        return event

    key = kv_match.group(1).strip().lower()
    val = kv_match.group(2).strip()

    if key in ("name", "alias") and val:
        event.name = val
    elif key == "rssi":
        event.rssi = _parse_rssi(val)
    elif key == "connected":
        event.connected = _parse_yes_no(val)
    elif key == "paired":
        event.paired = _parse_yes_no(val)
    elif key == "trusted":
        event.trusted = _parse_yes_no(val)
    elif key == "icon" and val:
        event.icon = val
    elif key == "appearance" and val:
        event.appearance = val

    return event


_HCI_NAME_RE = re.compile(r"\b(hci\d+)\b", re.IGNORECASE)
_HCI_RESET_BOUNDARY_RE = re.compile(
    r"(?:RTL:\s*fw version|BCM4343A2\s+'|UART\s+4343A2|HCI UART driver ver|registered new interface driver btusb)",
    re.IGNORECASE,
)


def detect_dmesg_bt_error(output: str, *, adapter_name: str | None = None) -> str | None:
    """Detect known low-level Bluetooth errors from dmesg or CLI logs.

    Scans from the newest (bottom) line upward so the most recent failure wins.
    When `adapter_name` (e.g. 'hci0' or 'hci1') is provided:
    - Lines explicitly tagged for a different `hciX` controller are ignored.
    - Scanning stops at controller initialization/reset markers for that adapter
      so stale pre-reset errors do not linger after a successful reset.
    """
    target = adapter_name.strip().lower() if adapter_name else None
    lines = strip_ansi(output).splitlines()
    for raw_line in reversed(lines):
        if target is not None:
            hci_match = _HCI_NAME_RE.search(raw_line)
            if hci_match and hci_match.group(1).lower() != target:
                continue
            if _HCI_RESET_BOUNDARY_RE.search(raw_line):
                if hci_match is None or hci_match.group(1).lower() == target:
                    return None
        for pattern, hint in _DMESG_ERROR_PATTERNS:
            if pattern.search(raw_line):
                return hint
    return None
