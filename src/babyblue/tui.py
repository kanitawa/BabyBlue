"""45x10 fixed-layout TUI state machine and renderer for BabyBlue."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable, Protocol

from babyblue import bt_system
from babyblue.bt_session import (
    DEFAULT_TRACE_LOG,
    BluetoothSession,
    _is_meaningful_name,
    pair_and_connect_with_fallback,
)
from babyblue.models import AdapterState, DeviceInfo, OperationResult, ScanEvent
from babyblue.parsers import classify_device_kind

WIDTH = 45
HEIGHT = 10
LIST_ROWS = 5

# Calm, high-contrast TERM=st-256color palette (avoids harsh primary colors for non-alert elements)
RST = "\x1b[0m"
BAR_STYLE = "\x1b[48;5;24;97;1m"       # Slate-blue bg, bright white bold
FOOT_STYLE = "\x1b[48;5;24;38;5;195m"  # Slate-blue bg, pale baby-blue text
PANEL_STYLE = "\x1b[47;30m"            # Light gray bg, black text
PANEL_DIM = "\x1b[47;90m"              # Light gray bg, dark gray text
PANEL_ACCENT = "\x1b[47;38;5;24;1m"    # Light gray bg, calm slate-blue bold
PANEL_OK = "\x1b[47;38;5;22;1m"        # Light gray bg, dark green bold
PANEL_WARN = "\x1b[47;38;5;124;1m"     # Light gray bg, muted dark red bold (alerts only)
SEL_STYLE = "\x1b[48;5;18;97;1m"       # Deep navy bg, bright white bold


def to_ascii(text: str) -> str:
    """Force strict printable ASCII to prevent double-width column drift on UISTPage."""
    return "".join(ch if 0x20 <= ord(ch) <= 0x7E else "?" for ch in text)


def fit(text: str, width: int = WIDTH) -> str:
    """Truncate or right-pad an ASCII string to exactly `width` columns."""
    clean = to_ascii(text)
    if len(clean) > width:
        return clean[:width]
    return clean.ljust(width)


def format_screen_buffer(lines: list[str]) -> str:
    """Build the 10-line ANSI screen payload without a trailing newline on row 10."""
    padded = list(lines[:HEIGHT])
    while len(padded) < HEIGHT:
        padded.append(PANEL_STYLE + fit(""))
    buf = ["\x1b[H"]
    for idx, line in enumerate(padded):
        if idx < HEIGHT - 1:
            buf.append(line + RST + "\r\n")
        else:
            buf.append(line + RST)
    return "".join(buf)


def normalize_key(kind: str, val: str = "") -> str:
    """Normalize raw key events with CardputerZero ZXCF cursor aliases.

    Z/X/C/F are strictly reserved for Left/Down/Right/Up navigation.
    """
    if kind in ("UP", "DOWN", "LEFT", "RIGHT", "ENTER", "ESC", "CTRL+C", "NONE"):
        return kind
    if kind == "CHAR" and len(val) == 1:
        low = val.lower()
        if low == "f":
            return "UP"
        if low == "x":
            return "DOWN"
        if low == "z":
            return "LEFT"
        if low == "c":
            return "RIGHT"
        return f"CHAR:{low}"
    return kind


@dataclass
class EscHoldTracker:
    """Tracks continuous Esc key-repeat on the main screen to distinguish short press vs hold."""

    hold_seconds: float = 0.75
    max_gap_seconds: float = 0.55
    min_events: int = 3
    _start_time: float | None = None
    _last_time: float | None = None
    _count: int = 0

    def reset(self) -> None:
        self._start_time = None
        self._last_time = None
        self._count = 0

    def press(self, now: float) -> bool:
        """Record an Esc press/repeat event. Returns True when hold threshold is met."""
        if (
            self._start_time is None
            or self._last_time is None
            or (now - self._last_time) > self.max_gap_seconds
        ):
            self._start_time = now
            self._last_time = now
            self._count = 1
            return False

        self._last_time = now
        self._count += 1
        return (
            self._count >= self.min_events
            and (now - self._start_time) >= self.hold_seconds
        )


@dataclass
class ScannedDevice:
    """Discovered nearby device entry displayed on the Scan screen."""

    mac: str
    name: str
    kind: str = "BT"
    rssi: int | None = None
    icon: str | None = None
    appearance: str | None = None


class BluetoothBackend(Protocol):
    """Backend facade used by BabyBlueApp for testability and clean separation."""

    def list_adapters(self) -> list[AdapterState]: ...
    def list_paired_devices(self, adapter: AdapterState) -> list[DeviceInfo]: ...
    def start_scan(self, adapter: AdapterState, mode: str) -> tuple[bool, str]: ...
    def poll_scan(self, timeout: float = 0.08) -> list[ScanEvent]: ...
    def stop_scan(self) -> bool: ...
    def connect(self, adapter: AdapterState, mac: str) -> OperationResult: ...
    def disconnect(self, adapter: AdapterState, mac: str) -> OperationResult: ...
    def trust(self, adapter: AdapterState, mac: str) -> OperationResult: ...
    def remove(self, adapter: AdapterState, mac: str) -> OperationResult: ...
    def pair_and_connect(
        self,
        adapter: AdapterState,
        mac: str,
        device_name: str,
        scan_mode: str,
        progress_cb: Callable[[str], None] | None = None,
    ) -> OperationResult: ...
    def reset_controller(
        self,
        adapter: AdapterState,
        progress_cb: Callable[[str], None] | None = None,
    ) -> OperationResult: ...
    def close(self) -> None: ...


class LiveBluetoothBackend:
    """Production backend combining bt_system and a managed BluetoothSession."""

    def __init__(self) -> None:
        self._session: BluetoothSession | None = None

    def _get_session(self, adapter: AdapterState) -> BluetoothSession:
        if self._session is None:
            self._session = BluetoothSession(adapter_mac=adapter.address)
        if not self._session.is_open:
            self._session.adapter_mac = adapter.address
            self._session.open()
        return self._session

    def list_adapters(self) -> list[AdapterState]:
        return bt_system.list_adapters()

    def list_paired_devices(self, adapter: AdapterState) -> list[DeviceInfo]:
        if adapter.hung or not adapter.powered:
            return []
        try:
            sess = self._get_session(adapter)
            return sess.list_paired_devices(adapter_mac=adapter.address)
        except Exception:
            return []

    def start_scan(self, adapter: AdapterState, mode: str) -> tuple[bool, str]:
        try:
            sess = self._get_session(adapter)
            return sess.start_scan(mode=mode, adapter_mac=adapter.address)
        except Exception as exc:
            return False, f"Scan err: {str(exc)[:28]}"

    def poll_scan(self, timeout: float = 0.08) -> list[ScanEvent]:
        if self._session is None or not self._session.is_open:
            return []
        return self._session.poll_scan(timeout=timeout)

    def stop_scan(self) -> bool:
        if self._session is None or not self._session.is_open:
            return True
        return self._session.stop_scan()

    def connect(self, adapter: AdapterState, mac: str) -> OperationResult:
        try:
            return self._get_session(adapter).connect(mac, adapter_mac=adapter.address)
        except Exception as exc:
            return OperationResult(ok=False, message=f"Connect err: {str(exc)[:25]}")

    def disconnect(self, adapter: AdapterState, mac: str) -> OperationResult:
        try:
            return self._get_session(adapter).disconnect(mac, adapter_mac=adapter.address)
        except Exception as exc:
            return OperationResult(ok=False, message=f"Disc err: {str(exc)[:28]}")

    def trust(self, adapter: AdapterState, mac: str) -> OperationResult:
        try:
            return self._get_session(adapter).trust(mac, adapter_mac=adapter.address)
        except Exception as exc:
            return OperationResult(ok=False, message=f"Trust err: {str(exc)[:27]}")

    def remove(self, adapter: AdapterState, mac: str) -> OperationResult:
        try:
            return self._get_session(adapter).remove(mac, adapter_mac=adapter.address)
        except Exception as exc:
            return OperationResult(ok=False, message=f"Remove err: {str(exc)[:26]}")

    def pair_and_connect(
        self,
        adapter: AdapterState,
        mac: str,
        device_name: str,
        scan_mode: str,
        progress_cb: Callable[[str], None] | None = None,
    ) -> OperationResult:
        sess = self._get_session(adapter)
        res = pair_and_connect_with_fallback(
            adapter,
            mac,
            device_name=device_name,
            scan_mode=scan_mode,
            session=sess,
            progress_cb=progress_cb,
            trace_log_path=DEFAULT_TRACE_LOG,
        )
        if res.used_sc_fallback or not sess.is_open:
            # Controller power-cycled or Phase A session closed; reopen fresh PTY on next call.
            self.close()
        return res

    def reset_controller(
        self,
        adapter: AdapterState,
        progress_cb: Callable[[str], None] | None = None,
    ) -> OperationResult:
        self.close()
        return bt_system.reset_controller(adapter.bus, progress_cb=progress_cb)

    def close(self) -> None:
        if self._session is not None:
            try:
                self._session.close()
            finally:
                self._session = None


@dataclass
class MainMenuItem:
    kind: str  # "device" | "scan" | "switch_adapter" | "reset"
    label: str
    hint: str
    device: DeviceInfo | None = None


class BabyBlueApp:
    """State machine and 45x10 renderer for the BabyBlue TUI."""

    def __init__(
        self,
        backend: BluetoothBackend,
        *,
        clock_fn: Callable[[], float] = time.monotonic,
        on_render: Callable[[list[str]], None] | None = None,
        initial_status: str = "Ready",
    ) -> None:
        self.backend = backend
        self.clock = clock_fn
        self.on_render = on_render

        self.screen: str = "MAIN"  # MAIN | ACTION | SCAN | PROGRESS | CONFIRM
        self.adapters: list[AdapterState] = []
        self.active_adapter_idx: int = 0
        self.devices: list[DeviceInfo] = []

        self.main_cursor: int = 0
        self.main_scroll: int = 0

        self.action_device: DeviceInfo | None = None
        self.action_cursor: int = 0

        self.scan_mode: str = "le"  # "le" | "auto"
        self.scanning: bool = False
        self.scanned_order: list[str] = []
        self.scanned_map: dict[str, ScannedDevice] = {}
        self.scan_cursor: int = 0
        self.scan_scroll: int = 0

        self.progress_title: str = ""
        self.progress_target: str = ""
        self.progress_lines: list[str] = []

        self.confirm_action: str = ""  # "remove" | "reset"
        self.confirm_return_screen: str = "MAIN"
        self.confirm_title: str = ""
        self.confirm_body1: str = ""
        self.confirm_body2: str = ""

        self.status_msg: str = initial_status
        self.status_ok: bool = True
        self.should_exit: bool = False
        self.esc_tracker = EscHoldTracker()

    @property
    def active_adapter(self) -> AdapterState:
        if not self.adapters:
            return AdapterState(index=0, name="hci0", bus="UART", powered=False, secure_conn=True)
        idx = max(0, min(self.active_adapter_idx, len(self.adapters) - 1))
        return self.adapters[idx]

    def _emit_render(self) -> None:
        if self.on_render is not None:
            self.on_render(self.render_lines())

    def set_status(self, message: str, ok: bool = True) -> None:
        self.status_msg = to_ascii(message)
        self.status_ok = ok

    def refresh(self, preserve_status: bool = False) -> None:
        """Reload adapter status and paired devices for the active controller."""
        prev_name = self.adapters[self.active_adapter_idx].name if self.adapters else None
        self.adapters = self.backend.list_adapters()
        if not self.adapters:
            self.active_adapter_idx = 0
            self.devices = []
            if not preserve_status:
                self.set_status("No BT adapter found", ok=False)
            self._clamp_main_cursor()
            return

        if prev_name is not None:
            for idx, adp in enumerate(self.adapters):
                if adp.name == prev_name:
                    self.active_adapter_idx = idx
                    break
            else:
                self.active_adapter_idx = 0
        else:
            self.active_adapter_idx = min(self.active_adapter_idx, len(self.adapters) - 1)

        adp = self.active_adapter
        self.devices = self.backend.list_paired_devices(adp)
        self._clamp_main_cursor()

        if not preserve_status:
            if adp.error_hint:
                self.set_status(adp.error_hint, ok=False)
            elif not adp.powered:
                self.set_status(f"{adp.name} is powered OFF", ok=False)
            else:
                self.set_status(f"{len(self.devices)} device(s) on {adp.name}", ok=True)

    def build_main_items(self) -> list[MainMenuItem]:
        """Build the ordered item list shown in the MAIN 5-row scrollable list."""
        items: list[MainMenuItem] = []
        for dev in self.devices:
            conn_ch = "*" if dev.connected else "o"
            trust_ch = "T" if dev.trusted else " "
            label = f"{conn_ch} {trust_ch} [{dev.kind}] {dev.name}"
            conn_y = "Y" if dev.connected else "N"
            trust_y = "Y" if dev.trusted else "N"
            hint = f"MAC:{dev.mac} Conn:{conn_y} Trust:{trust_y}"
            items.append(MainMenuItem(kind="device", label=label, hint=hint, device=dev))

        items.append(
            MainMenuItem(
                kind="scan",
                label="[+ Scan / Add Device]",
                hint="Search & pair nearby BLE/BT devices",
            )
        )

        if len(self.adapters) > 1:
            names = "/".join(a.name for a in self.adapters[:2])
            if len(self.adapters) > 2:
                names += "+.."
            items.append(
                MainMenuItem(
                    kind="switch_adapter",
                    label=f"[Switch Adapter ({names})]",
                    hint=f"Active: {self.active_adapter.name} ({self.active_adapter.bus})",
                )
            )

        adp = self.active_adapter
        mod = bt_system.driver_module_for_bus(adp.bus)
        items.append(
            MainMenuItem(
                kind="reset",
                label=f"[! Reset BT ({adp.name})]",
                hint=f"Reload {mod} & restart bluetooth",
            )
        )
        return items

    def _clamp_main_cursor(self) -> None:
        items = self.build_main_items()
        if not items:
            self.main_cursor = 0
            self.main_scroll = 0
            return
        self.main_cursor = max(0, min(self.main_cursor, len(items) - 1))
        if self.main_cursor < self.main_scroll:
            self.main_scroll = self.main_cursor
        elif self.main_cursor >= self.main_scroll + LIST_ROWS:
            self.main_scroll = self.main_cursor - LIST_ROWS + 1

    def _clamp_scan_cursor(self) -> None:
        total = len(self.scanned_order)
        if total == 0:
            self.scan_cursor = 0
            self.scan_scroll = 0
            return
        self.scan_cursor = max(0, min(self.scan_cursor, total - 1))
        if self.scan_cursor < self.scan_scroll:
            self.scan_scroll = self.scan_cursor
        elif self.scan_cursor >= self.scan_scroll + LIST_ROWS:
            self.scan_scroll = self.scan_cursor - LIST_ROWS + 1

    def _action_items(self) -> list[tuple[str, str]]:
        dev = self.action_device
        if dev is None:
            return [("back", "Back")]
        conn_label = "Disconnect" if dev.connected else "Connect"
        conn_key = "disconnect" if dev.connected else "connect"
        trust_label = "Trust (already yes)" if dev.trusted else "Set Trusted"
        return [
            (conn_key, conn_label),
            ("trust", trust_label),
            ("remove", "Remove Device"),
            ("back", "Back"),
        ]

    def enter_scan(self) -> None:
        """Transition to SCAN screen and start discovery."""
        self.esc_tracker.reset()
        self.screen = "SCAN"
        self.scanned_order = []
        self.scanned_map = {}
        self.scan_cursor = 0
        self.scan_scroll = 0
        ok, msg = self.backend.start_scan(self.active_adapter, self.scan_mode)
        self.scanning = ok
        self.set_status(msg, ok=ok)

    def leave_scan(self) -> None:
        """Stop discovery and return to MAIN screen."""
        if self.scanning:
            self.backend.stop_scan()
        self.scanning = False
        self.screen = "MAIN"

    def poll_scan_events(self, timeout: float = 0.08) -> bool:
        """Process live scan events from backend; returns True if display changed."""
        if self.screen != "SCAN":
            return False
        events = self.backend.poll_scan(timeout=timeout)
        if not events:
            return False

        paired_macs = {d.mac for d in self.devices if d.paired}
        changed = False
        for ev in events:
            if ev.mac in paired_macs:
                continue
            if ev.action == "DEL":
                if ev.mac in self.scanned_map:
                    del self.scanned_map[ev.mac]
                    self.scanned_order = [m for m in self.scanned_order if m != ev.mac]
                    changed = True
                continue

            entry = self.scanned_map.get(ev.mac)
            if entry is None:
                entry = ScannedDevice(mac=ev.mac, name=ev.name or ev.mac)
                self.scanned_map[ev.mac] = entry
                self.scanned_order.append(ev.mac)
                changed = True

            if ev.name and ev.name != entry.name:
                entry.name = ev.name
                changed = True
            if _is_meaningful_name(entry.name):
                low_name = entry.name.strip().lower()
                stale_macs = [
                    other_mac
                    for other_mac, other_dev in self.scanned_map.items()
                    if other_mac != ev.mac and other_dev.name.strip().lower() == low_name
                ]
                for stale in stale_macs:
                    del self.scanned_map[stale]
                    self.scanned_order = [m for m in self.scanned_order if m != stale]
                    changed = True
            if ev.rssi is not None and ev.rssi != entry.rssi:
                entry.rssi = ev.rssi
                changed = True
            if ev.icon is not None:
                entry.icon = ev.icon
                entry.kind = classify_device_kind(entry.icon, entry.appearance)
                changed = True
            if ev.appearance is not None:
                entry.appearance = ev.appearance
                entry.kind = classify_device_kind(entry.icon, entry.appearance)
                changed = True

        if changed:
            self._clamp_scan_cursor()
        return changed

    def _run_with_progress(
        self,
        title: str,
        target: str,
        fn: Callable[[Callable[[str], None]], OperationResult],
    ) -> OperationResult:
        self.screen = "PROGRESS"
        self.progress_title = title
        self.progress_target = target
        self.progress_lines = ["Starting..."]
        self._emit_render()

        def on_progress(step_msg: str) -> None:
            self.progress_lines.append(to_ascii(step_msg))
            if len(self.progress_lines) > 4:
                self.progress_lines = self.progress_lines[-4:]
            self._emit_render()

        return fn(on_progress)

    def handle_key(self, kind: str, val: str = "") -> None:
        """Process a single normalized key input event and update state."""
        norm = normalize_key(kind, val)
        if norm == "NONE":
            return

        if norm == "CTRL+C":
            if self.screen == "SCAN":
                self.leave_scan()
            self.should_exit = True
            return

        if self.screen == "MAIN":
            self._handle_main_key(norm)
        elif self.screen == "ACTION":
            self._handle_action_key(norm)
        elif self.screen == "SCAN":
            self._handle_scan_key(norm)
        elif self.screen == "CONFIRM":
            self._handle_confirm_key(norm)

    def _handle_main_key(self, norm: str) -> None:
        if norm != "ESC":
            self.esc_tracker.reset()

        if norm == "ESC":
            if self.esc_tracker.press(self.clock()):
                self.should_exit = True
            else:
                self.set_status("Hold Esc to exit", ok=True)
            return

        if norm == "CHAR:q":
            self.should_exit = True
            return

        if norm == "LEFT":
            # Prevent over-backing out of MAIN screen.
            return

        items = self.build_main_items()
        if norm == "UP" and items:
            self.main_cursor = (self.main_cursor - 1) % len(items)
            self._clamp_main_cursor()
            return
        if norm == "DOWN" and items:
            self.main_cursor = (self.main_cursor + 1) % len(items)
            self._clamp_main_cursor()
            return

        if norm == "CHAR:s":
            self.enter_scan()
            return

        if norm == "CHAR:r":
            self.refresh(preserve_status=False)
            return

        if norm in ("ENTER", "RIGHT") and items:
            item = items[self.main_cursor]
            if item.kind == "device" and item.device is not None:
                self.action_device = item.device
                self.action_cursor = 0
                self.screen = "ACTION"
                return
            if item.kind == "scan":
                self.enter_scan()
                return
            if item.kind == "switch_adapter" and len(self.adapters) > 1:
                self.active_adapter_idx = (self.active_adapter_idx + 1) % len(self.adapters)
                self.main_cursor = 0
                self.main_scroll = 0
                adp = self.active_adapter
                self.devices = self.backend.list_paired_devices(adp)
                self._clamp_main_cursor()
                self.set_status(f"Switched to {adp.name} ({adp.bus})", ok=True)
                return
            if item.kind == "reset":
                adp = self.active_adapter
                mod = bt_system.driver_module_for_bus(adp.bus)
                self.confirm_action = "reset"
                self.confirm_return_screen = "MAIN"
                self.confirm_title = f"Reset BT ({adp.name})"
                self.confirm_body1 = f"Reload {mod} driver and"
                self.confirm_body2 = "restart bluetooth.service?"
                self.screen = "CONFIRM"
                return

    def _handle_action_key(self, norm: str) -> None:
        if norm in ("ESC", "LEFT"):
            self.screen = "MAIN"
            self.action_device = None
            return

        actions = self._action_items()
        if norm == "UP":
            self.action_cursor = (self.action_cursor - 1) % len(actions)
            return
        if norm == "DOWN":
            self.action_cursor = (self.action_cursor + 1) % len(actions)
            return

        if norm in ("ENTER", "RIGHT"):
            dev = self.action_device
            act_key, _ = actions[self.action_cursor]
            if act_key == "back" or dev is None:
                self.screen = "MAIN"
                self.action_device = None
                return

            adp = self.active_adapter
            if act_key == "connect":
                res = self._run_with_progress(
                    "Connecting...",
                    f"{dev.name} ({dev.mac})",
                    lambda cb: (cb(f"Connecting to {dev.mac}..."), self.backend.connect(adp, dev.mac))[1],
                )
                self.screen = "MAIN"
                self.action_device = None
                self.refresh(preserve_status=True)
                self.set_status(res.message, ok=res.ok)
                return

            if act_key == "disconnect":
                res = self.backend.disconnect(adp, dev.mac)
                self.screen = "MAIN"
                self.action_device = None
                self.refresh(preserve_status=True)
                self.set_status(res.message, ok=res.ok)
                return

            if act_key == "trust":
                if dev.trusted:
                    self.set_status("Already Trusted: yes", ok=True)
                    return
                res = self.backend.trust(adp, dev.mac)
                self.screen = "MAIN"
                self.action_device = None
                self.refresh(preserve_status=True)
                self.set_status(res.message, ok=res.ok)
                return

            if act_key == "remove":
                self.confirm_action = "remove"
                self.confirm_return_screen = "ACTION"
                self.confirm_title = "Remove Device"
                self.confirm_body1 = f"Remove {dev.name[:34]}?"
                self.confirm_body2 = f"MAC: {dev.mac}"
                self.screen = "CONFIRM"
                return

    def _handle_scan_key(self, norm: str) -> None:
        if norm in ("ESC", "LEFT"):
            self.leave_scan()
            self.refresh(preserve_status=True)
            self.set_status("Scan stopped", ok=True)
            return

        if norm == "CHAR:m":
            if self.scanning:
                self.backend.stop_scan()
            self.scan_mode = "auto" if self.scan_mode == "le" else "le"
            self.scanned_order = []
            self.scanned_map = {}
            self.scan_cursor = 0
            self.scan_scroll = 0
            ok, msg = self.backend.start_scan(self.active_adapter, self.scan_mode)
            self.scanning = ok
            self.set_status(msg, ok=ok)
            return

        total = len(self.scanned_order)
        if norm == "UP" and total > 0:
            self.scan_cursor = max(0, self.scan_cursor - 1)
            self._clamp_scan_cursor()
            return
        if norm == "DOWN" and total > 0:
            self.scan_cursor = min(total - 1, self.scan_cursor + 1)
            self._clamp_scan_cursor()
            return

        if norm in ("ENTER", "RIGHT") and total > 0:
            mac = self.scanned_order[self.scan_cursor]
            target = self.scanned_map[mac]
            if self.scanning:
                self.backend.stop_scan()
                self.scanning = False
            adp = self.active_adapter
            res = self._run_with_progress(
                "Pairing Device...",
                f"{target.name[:22]} ({target.mac})",
                lambda cb: self.backend.pair_and_connect(
                    adp, target.mac, target.name, self.scan_mode, progress_cb=cb
                ),
            )
            self.screen = "MAIN"
            self.refresh(preserve_status=True)
            self.set_status(res.message, ok=res.ok)

    def _handle_confirm_key(self, norm: str) -> None:
        if norm != "CHAR:y":
            self.screen = self.confirm_return_screen
            self.set_status("Cancelled", ok=True)
            return

        adp = self.active_adapter
        if self.confirm_action == "remove" and self.action_device is not None:
            dev = self.action_device
            res = self.backend.remove(adp, dev.mac)
            self.screen = "MAIN"
            self.action_device = None
            self.refresh(preserve_status=True)
            self.set_status(res.message, ok=res.ok)
            return

        if self.confirm_action == "reset":
            mod = bt_system.driver_module_for_bus(adp.bus)
            res = self._run_with_progress(
                f"Resetting BT ({adp.name})",
                f"Driver: {mod} (Bus: {adp.bus})",
                lambda cb: self.backend.reset_controller(adp, progress_cb=cb),
            )
            self.screen = "MAIN"
            self.refresh(preserve_status=True)
            self.set_status(res.message, ok=res.ok)
            return

        self.screen = "MAIN"

    def _header_badge(self) -> str:
        if not self.adapters:
            return "[NO BT]"
        adp = self.active_adapter
        sc = "SC:ON" if adp.secure_conn else "SC:OFF"
        if len(self.adapters) > 1:
            if adp.hung:
                return f"[{adp.name}:{adp.bus} ERR]"
            if not adp.powered:
                return f"[{adp.name}:{adp.bus} OFF]"
            return f"[{adp.name}:{adp.bus} {sc}]"
        if adp.hung:
            return "[HCI:ERR]"
        if not adp.powered:
            return "[BT:OFF]"
        return f"[BT:ON {sc}]"

    def _render_header(self, title: str, right: str = "") -> str:
        if not right:
            return BAR_STYLE + fit(title)
        gap = max(1, WIDTH - len(title) - len(right))
        trimmed_title = title[: max(1, WIDTH - len(right) - 1)]
        gap = max(1, WIDTH - len(trimmed_title) - len(right))
        return BAR_STYLE + fit(trimmed_title + (" " * gap) + right)

    def _render_status_row(self) -> str:
        style = PANEL_OK if self.status_ok else PANEL_WARN
        return style + fit(self.status_msg)

    def render_lines(self) -> list[str]:
        """Render the current state into exactly 10 styled lines of 45 ASCII columns."""
        if self.screen == "MAIN":
            return self._render_main()
        if self.screen == "ACTION":
            return self._render_action()
        if self.screen == "SCAN":
            return self._render_scan()
        if self.screen == "PROGRESS":
            return self._render_progress()
        return self._render_confirm()

    def _render_main(self) -> list[str]:
        header = self._render_header("BabyBlue", self._header_badge())
        items = self.build_main_items()
        self._clamp_main_cursor()

        rows: list[str] = []
        visible = items[self.main_scroll : self.main_scroll + LIST_ROWS]
        for offset, item in enumerate(visible):
            idx = self.main_scroll + offset
            if idx == self.main_cursor:
                rows.append(SEL_STYLE + fit(f"> {item.label}"))
            else:
                rows.append(PANEL_STYLE + fit(f"  {item.label}"))
        while len(rows) < LIST_ROWS:
            rows.append(PANEL_STYLE + fit(""))

        info_text = items[self.main_cursor].hint if items else ""
        info_row = PANEL_ACCENT + fit(info_text)

        pos_tag = f"[{self.main_cursor + 1}/{len(items)}]" if items else "[0/0]"
        sep_text = f"--- Paired:{len(self.devices)} {pos_tag} "
        sep_row = PANEL_DIM + fit(sep_text + ("-" * max(0, WIDTH - len(sep_text))))

        status_row = self._render_status_row()
        footer = FOOT_STYLE + fit("Up/Dn:Sel Ent:Act s:Scan q:Quit")
        return [header, *rows, info_row, sep_row, status_row, footer]

    def _render_action(self) -> list[str]:
        dev = self.action_device
        kind_badge = f"[{dev.kind}]" if dev else "[BT]"
        header = self._render_header("Device Action", kind_badge)
        if dev is not None:
            r2 = PANEL_ACCENT + fit(f"Name: {dev.name}")
            c_str = "Yes" if dev.connected else "No"
            t_str = "Yes" if dev.trusted else "No"
            r3 = PANEL_STYLE + fit(f"MAC:{dev.mac} C:{c_str} T:{t_str}")
        else:
            r2 = PANEL_STYLE + fit("Name: (none)")
            r3 = PANEL_STYLE + fit("")

        r4 = PANEL_DIM + ("-" * WIDTH)
        actions = self._action_items()
        act_rows: list[str] = []
        for idx, (_, label) in enumerate(actions[:4]):
            if idx == self.action_cursor:
                act_rows.append(SEL_STYLE + fit(f"> {label}"))
            else:
                act_rows.append(PANEL_STYLE + fit(f"  {label}"))
        while len(act_rows) < 4:
            act_rows.append(PANEL_STYLE + fit(""))

        status_row = self._render_status_row()
        footer = FOOT_STYLE + fit("Up/Dn:Sel Ent:Run Esc/Lt:Back")
        return [header, r2, r3, r4, *act_rows, status_row, footer]

    def _render_scan(self) -> list[str]:
        mode_lbl = " LE " if self.scan_mode == "le" else "Auto"
        state_lbl = "(Scanning...)" if self.scanning else "(Stopped)"
        header = self._render_header(f"Scan [Mode:{mode_lbl}]", state_lbl)

        rows: list[str] = []
        if not self.scanned_order:
            rows.append(PANEL_DIM + fit("  Searching... Put device in pair mode."))
            while len(rows) < LIST_ROWS:
                rows.append(PANEL_STYLE + fit(""))
            info_row = PANEL_ACCENT + fit("Press [m] to toggle LE / Auto scan")
        else:
            self._clamp_scan_cursor()
            visible = self.scanned_order[self.scan_scroll : self.scan_scroll + LIST_ROWS]
            for offset, mac in enumerate(visible):
                idx = self.scan_scroll + offset
                dev = self.scanned_map[mac]
                rssi_str = f"{dev.rssi:4d}" if dev.rssi is not None else "    "
                prefix = "> " if idx == self.scan_cursor else "  "
                name_budget = WIDTH - len(prefix) - 5 - 5  # "[KB] " + " -56"
                name_part = to_ascii(dev.name)[:name_budget].ljust(name_budget)
                line_text = f"{prefix}[{dev.kind}] {name_part} {rssi_str}"
                style = SEL_STYLE if idx == self.scan_cursor else PANEL_STYLE
                rows.append(style + fit(line_text))
            while len(rows) < LIST_ROWS:
                rows.append(PANEL_STYLE + fit(""))
            sel_dev = self.scanned_map[self.scanned_order[self.scan_cursor]]
            info_row = PANEL_ACCENT + fit(f"MAC:{sel_dev.mac} Ent:Pair")

        total = len(self.scanned_order)
        if total > 0:
            sep_text = f"--- Found:{total} [{self.scan_cursor + 1}/{total}] "
        else:
            sep_text = "--- Found:0 "
        sep_row = PANEL_DIM + fit(sep_text + ("-" * max(0, WIDTH - len(sep_text))))
        status_row = self._render_status_row()
        footer = FOOT_STYLE + fit("Up/Dn:Sel m:LE/Auto Ent:Pair Esc:Back")
        return [header, *rows, info_row, sep_row, status_row, footer]

    def _render_progress(self) -> list[str]:
        header = self._render_header(self.progress_title or "Working...")
        r2 = PANEL_ACCENT + fit(self.progress_target)
        r3 = PANEL_DIM + ("-" * WIDTH)
        step_rows: list[str] = []
        for idx, line in enumerate(self.progress_lines[:4]):
            is_last = idx == len(self.progress_lines) - 1
            style = PANEL_STYLE if is_last else PANEL_DIM
            prefix = "> " if is_last else "  "
            step_rows.append(style + fit(prefix + line))
        while len(step_rows) < 4:
            step_rows.append(PANEL_STYLE + fit(""))
        r8 = PANEL_STYLE + fit("")
        r9 = PANEL_ACCENT + fit("Please wait...")
        footer = FOOT_STYLE + fit("Operation in progress...")
        return [header, r2, r3, *step_rows, r8, r9, footer]

    def _render_confirm(self) -> list[str]:
        header = self._render_header(f"Confirm: {self.confirm_title}")
        r2 = PANEL_STYLE + fit("")
        r3 = PANEL_WARN + fit(self.confirm_body1)
        r4 = PANEL_STYLE + fit(self.confirm_body2)
        r5 = PANEL_STYLE + fit("")
        r6 = PANEL_STYLE + fit("Press [y] to execute,")
        r7 = PANEL_STYLE + fit("or any other key to cancel.")
        r8 = PANEL_DIM + ("-" * WIDTH)
        r9 = PANEL_WARN + fit("Confirm? [y/N]")
        footer = FOOT_STYLE + fit("y:Confirm  Any other key:Cancel")
        return [header, r2, r3, r4, r5, r6, r7, r8, r9, footer]
