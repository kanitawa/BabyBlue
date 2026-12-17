"""Interactive PTY session control for `bluetoothctl --agent NoInputNoOutput`."""

from __future__ import annotations

import errno
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Callable, Protocol

from babyblue.bt_system import (
    CommandRunner,
    ProgressCallback,
    SleepFn,
    check_sudo_nopasswd,
    default_command_runner,
    read_recent_dmesg,
    restart_bluetooth_service,
    set_secure_connections,
)
from babyblue.models import AdapterState, DeviceInfo, OperationResult, ScanEvent
from babyblue.parsers import (
    detect_dmesg_bt_error,
    parse_bluetoothctl_devices,
    parse_bluetoothctl_info,
    parse_scan_line,
    strip_ansi,
)

_PROMPT_END_RE = re.compile(r"\[[^\]]+\][#>]\s*$")
_MAC_LIKE_RE = re.compile(r"^[0-9A-Fa-f]{2}(?:[:-][0-9A-Fa-f]{2}){5}$")
_FAILED_ERROR_RE = re.compile(r"org\.bluez\.Error\.([A-Za-z0-9_]+)")
_YES_NO_PROMPT_RE = re.compile(
    r"(?:authorize service|confirm passkey|request confirmation).*\(yes/no\)",
    re.IGNORECASE,
)

DEFAULT_TRACE_LOG = Path("/tmp/babyblue-last.log")


def _write_trace(log_path: Path | None, message: str) -> None:
    if log_path is None:
        return
    try:
        ts = time.strftime("%H:%M:%S")
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(f"[{ts}] {message}\n")
    except OSError:
        pass


def _reset_trace(log_path: Path | None, header: str) -> None:
    if log_path is None:
        return
    try:
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        log_path.write_text(f"=== {ts} {header} ===\n", encoding="utf-8")
    except OSError:
        pass


class PtyTransport(Protocol):
    """Abstract transport for an interactive bluetoothctl PTY process."""

    def start(self) -> None: ...
    def write_line(self, command: str) -> None: ...
    def read_available(self, timeout: float) -> str: ...
    def is_alive(self) -> bool: ...
    def close(self) -> None: ...


class LinuxPtyTransport:
    """Real Linux PTY transport launching `bluetoothctl --agent NoInputNoOutput`."""

    def __init__(self, command: list[str] | None = None) -> None:
        self._command = command or ["bluetoothctl", "--agent", "NoInputNoOutput"]
        self._master_fd: int | None = None
        self._proc: subprocess.Popen[bytes] | None = None

    def start(self) -> None:
        if self._proc is not None and self.is_alive():
            return

        import pty  # Linux-only stdlib module; imported lazily for Windows testability.

        master_fd, slave_fd = pty.openpty()
        env = os.environ.copy()
        env["TERM"] = "dumb"
        env["LANG"] = "C.UTF-8"
        env["LC_ALL"] = "C.UTF-8"

        try:
            self._proc = subprocess.Popen(
                self._command,
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                close_fds=True,
                env=env,
            )
        except Exception:
            os.close(master_fd)
            os.close(slave_fd)
            raise
        finally:
            try:
                os.close(slave_fd)
            except OSError:
                pass

        self._master_fd = master_fd

    def write_line(self, command: str) -> None:
        if self._master_fd is None:
            raise RuntimeError("PTY transport is not started")
        payload = (command + "\n").encode("utf-8")
        os.write(self._master_fd, payload)

    def read_available(self, timeout: float) -> str:
        if self._master_fd is None:
            return ""

        import select

        chunks: list[bytes] = []
        wait = max(0.0, timeout)
        while True:
            try:
                rlist, _, _ = select.select([self._master_fd], [], [], wait)
            except (OSError, ValueError):
                break
            if not rlist:
                break
            try:
                data = os.read(self._master_fd, 4096)
            except OSError as exc:
                if exc.errno == errno.EIO:
                    break
                raise
            if not data:
                break
            chunks.append(data)
            # Drain immediately available bytes without waiting again.
            wait = 0.0

        return b"".join(chunks).decode("utf-8", errors="replace")

    def is_alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def close(self) -> None:
        if self._master_fd is not None:
            try:
                if self.is_alive():
                    os.write(self._master_fd, b"quit\n")
            except OSError:
                pass

        if self._proc is not None:
            try:
                self._proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                self._proc.terminate()
                try:
                    self._proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    self._proc.kill()
                    self._proc.wait(timeout=1.0)
            self._proc = None

        if self._master_fd is not None:
            try:
                os.close(self._master_fd)
            except OSError:
                pass
            self._master_fd = None


def _extract_error_code(text: str) -> str | None:
    match = _FAILED_ERROR_RE.search(text)
    if match:
        return match.group(1)
    low = text.lower()
    if "not available" in low:
        return "NotAvailable"
    if "page timeout" in low:
        return "PageTimeout"
    if "connection timeout" in low:
        return "ConnectionTimeout"
    if "authentication" in low and ("fail" in low or "cancel" in low or "timeout" in low):
        return "AuthenticationFailed"
    return None


def _is_meaningful_name(name: str) -> bool:
    cleaned = name.strip()
    if not cleaned:
        return False
    return _MAC_LIKE_RE.match(cleaned) is None


class BluetoothSession:
    """Single-session interactive controller for `bluetoothctl --agent NoInputNoOutput`."""

    def __init__(
        self,
        adapter_mac: str = "",
        *,
        transport_factory: Callable[[], PtyTransport] = LinuxPtyTransport,
        sleep_fn: SleepFn = time.sleep,
        clock_fn: Callable[[], float] = time.monotonic,
        trace_log_path: Path | None = None,
    ) -> None:
        self.adapter_mac = adapter_mac.strip().upper()
        self._transport_factory = transport_factory
        self._sleep = sleep_fn
        self._clock = clock_fn
        self.trace_log_path = trace_log_path
        self._transport: PtyTransport | None = None
        self._rx_buffer = ""
        self._pending_scan_events: list[ScanEvent] = []
        self._opened = False
        self._scanning = False

    @property
    def is_open(self) -> bool:
        return self._opened and self._transport is not None and self._transport.is_alive()

    def open(self, timeout: float = 6.0) -> bool:
        """Start `bluetoothctl --agent NoInputNoOutput`, wait for Agent registered, and set default-agent."""
        if self.is_open:
            return True

        self.close()
        transport = self._transport_factory()
        transport.start()
        self._transport = transport
        self._rx_buffer = ""
        self._scanning = False

        lines = self._wait_until(
            lambda line, _buf: (
                "agent registered" in line.lower()
                or "failed to register agent" in line.lower()
            ),
            timeout=timeout,
        )
        joined = "\n".join(lines).lower()
        if "failed to register agent" in joined or "agent registered" not in joined:
            self.close()
            return False

        self._opened = True
        self._send("default-agent")
        self._wait_until(
            lambda line, _buf: (
                "default agent request successful" in line.lower()
                or "failed" in line.lower()
            ),
            timeout=3.0,
        )

        if self.adapter_mac:
            self.select_controller(self.adapter_mac)

        return True

    def close(self) -> None:
        """Close the underlying PTY session cleanly."""
        self._opened = False
        self._scanning = False
        self._rx_buffer = ""
        self._pending_scan_events.clear()
        if self._transport is not None:
            try:
                self._transport.close()
            finally:
                self._transport = None

    def __enter__(self) -> BluetoothSession:
        self.open()
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    def _ensure_open(self) -> None:
        if not self.is_open:
            if not self.open():
                raise RuntimeError("Failed to start bluetoothctl --agent NoInputNoOutput")

    def _send(self, command: str) -> None:
        if self._transport is None:
            raise RuntimeError("Session is not open")
        _write_trace(self.trace_log_path, f"TX> {command}")
        self._transport.write_line(command)

    def _drain_pending(self, timeout: float = 0.02) -> list[str]:
        return self._read_lines(timeout=timeout)

    def _read_lines(self, timeout: float = 0.05) -> list[str]:
        if self._transport is None:
            return []
        chunk = self._transport.read_available(timeout)
        if chunk:
            self._rx_buffer += strip_ansi(chunk)

        lines: list[str] = []
        while "\n" in self._rx_buffer:
            line, self._rx_buffer = self._rx_buffer.split("\n", 1)
            cleaned = line.strip()
            if cleaned:
                _write_trace(self.trace_log_path, f"RX< {cleaned}")
                lines.append(cleaned)
        return lines

    def _wait_until(
        self,
        predicate: Callable[[str, str], bool],
        *,
        timeout: float,
        poll_interval: float = 0.05,
        idle_after_match: float = 0.0,
        auto_authorize: bool = False,
    ) -> list[str]:
        """Collect lines until `predicate(line, tail_buffer)` returns True or timeout expires."""
        collected: list[str] = []
        deadline = self._clock() + max(0.0, timeout)

        while True:
            remaining = deadline - self._clock()
            if remaining <= 0:
                break
            new_lines = self._read_lines(timeout=min(poll_interval, remaining))
            matched = False
            for line in new_lines:
                collected.append(line)
                if auto_authorize and _YES_NO_PROMPT_RE.search(line):
                    self._send("yes")
                if predicate(line, self._rx_buffer):
                    matched = True
            if auto_authorize and self._rx_buffer and _YES_NO_PROMPT_RE.search(self._rx_buffer):
                _write_trace(self.trace_log_path, f"RX(tail)< {self._rx_buffer.strip()}")
                self._rx_buffer = ""
                self._send("yes")
            if not matched and predicate("", self._rx_buffer):
                matched = True
            if matched:
                if idle_after_match > 0:
                    collected.extend(self._read_lines(timeout=idle_after_match))
                break
            if self._transport is not None and not self._transport.is_alive():
                break

        tail = self._rx_buffer.strip()
        if tail and _PROMPT_END_RE.search(tail):
            self._rx_buffer = ""
        return collected

    def select_controller(self, adapter_mac: str | None = None) -> bool:
        """Explicitly select the target local controller via `select <adapter_mac>`."""
        self._ensure_open()
        target = (adapter_mac if adapter_mac is not None else self.adapter_mac).strip().upper()
        if not target:
            return True
        self.adapter_mac = target
        self._drain_pending()
        self._send(f"select {target}")
        lines = self._wait_until(
            lambda line, buf: (
                f"controller {target.lower()}" in line.lower()
                or "not available" in line.lower()
                or _PROMPT_END_RE.search(buf) is not None
            ),
            timeout=2.5,
        )
        text = "\n".join(lines).lower()
        return "not available" not in text

    def list_devices(self, adapter_mac: str | None = None) -> list[DeviceInfo]:
        """Return detailed DeviceInfo entries for all known devices on the selected controller."""
        self._ensure_open()
        self.select_controller(adapter_mac)
        self._drain_pending()
        self._send("devices")
        lines = self._collect_command_output(command_prefix="devices", timeout=2.5, idle_timeout=0.2)
        pairs = parse_bluetoothctl_devices("\n".join(lines))
        result: list[DeviceInfo] = []
        for mac, fallback_name in pairs:
            info = self.get_device_info(mac, select_first=False)
            if info.name == info.mac and fallback_name:
                info.name = fallback_name
            result.append(info)
        return result

    def list_paired_devices(self, adapter_mac: str | None = None) -> list[DeviceInfo]:
        """Return paired or currently connected devices sorted by connection state and name."""
        all_devs = self.list_devices(adapter_mac=adapter_mac)
        filtered = [d for d in all_devs if d.paired or d.connected]
        filtered.sort(key=lambda d: (not d.connected, d.name.lower(), d.mac))
        return filtered

    def get_device_info(
        self,
        mac: str,
        *,
        adapter_mac: str | None = None,
        select_first: bool = True,
    ) -> DeviceInfo:
        """Fetch and parse `info <MAC>` for a single Bluetooth device."""
        self._ensure_open()
        if select_first:
            self.select_controller(adapter_mac)
        norm_mac = mac.strip().upper()
        self._drain_pending()
        self._send(f"info {norm_mac}")
        lines = self._collect_command_output(command_prefix=f"info {norm_mac}", timeout=2.5, idle_timeout=0.2)
        return parse_bluetoothctl_info(norm_mac, "\n".join(lines))

    def _collect_command_output(
        self,
        *,
        command_prefix: str,
        timeout: float,
        idle_timeout: float = 0.2,
    ) -> list[str]:
        """Collect synchronous command output until prompt re-appears or output becomes idle."""
        collected: list[str] = []
        deadline = self._clock() + timeout
        last_rx = self._clock()
        seen_payload = False
        prefix_low = command_prefix.lower()

        while self._clock() < deadline:
            remaining = deadline - self._clock()
            new_lines = self._read_lines(timeout=min(0.05, max(0.01, remaining)))
            if new_lines:
                last_rx = self._clock()
                for line in new_lines:
                    low_line = line.lower()
                    if (
                        low_line == prefix_low
                        or low_line.endswith(f"# {prefix_low}")
                        or low_line.endswith(f"> {prefix_low}")
                    ):
                        continue
                    collected.append(line)
                    seen_payload = True
                    if "not available" in line.lower():
                        return collected

            if _PROMPT_END_RE.search(self._rx_buffer) and (seen_payload or (self._clock() - last_rx) >= 0.05):
                self._rx_buffer = ""
                break

            if seen_payload and (self._clock() - last_rx) >= idle_timeout:
                break

            if self._transport is not None and not self._transport.is_alive():
                break

        return collected

    def start_scan(self, mode: str = "le", adapter_mac: str | None = None) -> tuple[bool, str]:
        """Start `scan le` (default) or `scan on` (auto) discovery."""
        self._ensure_open()
        self.select_controller(adapter_mac)
        self._drain_pending()
        self._pending_scan_events.clear()
        cmd = "scan le" if mode.strip().lower() == "le" else "scan on"
        self._send(cmd)
        lines = self._wait_until(
            lambda line, _buf: (
                "discovery started" in line.lower()
                or "discovering: yes" in line.lower()
                or "failed to start discovery" in line.lower()
            ),
            timeout=3.0,
        )
        for line in lines:
            ev = parse_scan_line(line)
            if ev is not None:
                self._pending_scan_events.append(ev)
        text = "\n".join(lines)
        low = text.lower()
        if "failed to start discovery" in low:
            if "inprogress" in low:
                self._scanning = True
                return False, "Scan error: InProgress (HCI hang?)"
            code = _extract_error_code(text) or "ScanFailed"
            return False, f"Scan failed: {code}"
        self._scanning = True
        return True, f"Scanning ({'LE' if cmd == 'scan le' else 'Auto'})"

    def poll_scan(self, timeout: float = 0.08) -> list[ScanEvent]:
        """Non-blockingly read and parse new scan events from bluetoothctl."""
        if not self.is_open:
            return []
        events: list[ScanEvent] = []
        if self._pending_scan_events:
            events.extend(self._pending_scan_events)
            self._pending_scan_events.clear()
        lines = self._read_lines(timeout=timeout)
        for line in lines:
            ev = parse_scan_line(line)
            if ev is not None:
                events.append(ev)
        return events

    def stop_scan(self, settle_seconds: float = 0.8) -> bool:
        """Stop discovery, wait for `Discovering: no`, and sleep briefly to stabilize HCI."""
        if not self.is_open:
            self._scanning = False
            return True

        self._send("scan off")
        lines = self._wait_until(
            lambda line, _buf: (
                "discovering: no" in line.lower()
                or "failed to stop discovery" in line.lower()
            ),
            timeout=4.0,
        )
        self._scanning = False
        self._pending_scan_events.clear()
        text = "\n".join(lines).lower()
        stopped = (
            "discovering: no" in text
            or "failed to stop discovery" in text
        )
        if settle_seconds > 0:
            self._sleep(settle_seconds)
        return stopped

    def _find_in_cached_devices(self, target_mac: str, target_name: str) -> str | None:
        self._drain_pending()
        self._send("devices")
        lines = self._collect_command_output(command_prefix="devices", timeout=2.0, idle_timeout=0.15)
        for mac, name in parse_bluetoothctl_devices("\n".join(lines)):
            if mac == target_mac:
                return mac
            if target_name and name.strip().lower() == target_name:
                return mac
        return None

    def rescan_for_target(
        self,
        mac: str,
        *,
        device_name: str = "",
        mode: str = "le",
        timeout: float = 8.0,
        settle_seconds: float = 0.8,
        adapter_mac: str | None = None,
    ) -> str | None:
        """Briefly scan to recapture a target by exact MAC or matching device name (variable-MAC support)."""
        target_mac = mac.strip().upper()
        target_name = device_name.strip().lower() if _is_meaningful_name(device_name) else ""

        ok, msg = self.start_scan(mode=mode, adapter_mac=adapter_mac)
        if not ok:
            if "inprogress" in msg.lower():
                self.stop_scan(settle_seconds=settle_seconds)
            elif settle_seconds > 0:
                self._sleep(settle_seconds)
            self.start_scan(mode=mode, adapter_mac=adapter_mac)

        found_mac: str | None = None
        deadline = self._clock() + max(0.5, timeout)

        try:
            while self._clock() < deadline:
                events = self.poll_scan(timeout=0.1)
                for ev in events:
                    if ev.action == "DEL":
                        continue
                    if ev.mac == target_mac:
                        found_mac = ev.mac
                        break
                    if target_name and ev.name and ev.name.strip().lower() == target_name:
                        found_mac = ev.mac
                        break
                if found_mac is not None:
                    break
        finally:
            self.stop_scan(settle_seconds=settle_seconds)

        if found_mac is None:
            found_mac = self._find_in_cached_devices(target_mac, target_name)

        return found_mac

    def pair_single(
        self,
        mac: str,
        *,
        device_name: str = "",
        scan_mode: str = "le",
        timeout: float = 15.0,
        allow_rescan: bool = True,
        settle_seconds: float = 0.8,
        adapter_mac: str | None = None,
    ) -> tuple[OperationResult, str]:
        """Run `pair <MAC>` once, with optional short rescan recovery when cache expired (`not available`)."""
        self._ensure_open()
        self.select_controller(adapter_mac)
        target_mac = mac.strip().upper()
        self._drain_pending()
        self._send(f"pair {target_mac}")

        lines = self._wait_until(
            lambda line, _buf: (
                "pairing successful" in line.lower()
                or "already exists" in line.lower()
                or "failed to pair" in line.lower()
                or "not available" in line.lower()
            ),
            timeout=timeout,
            auto_authorize=True,
        )
        text = "\n".join(lines)
        low = text.lower()

        if "pairing successful" in low or "already exists" in low:
            return OperationResult(ok=True, message="Pairing successful"), target_mac

        if "not available" in low and allow_rescan:
            refound = self.rescan_for_target(
                target_mac,
                device_name=device_name,
                mode=scan_mode,
                timeout=8.0,
                settle_seconds=settle_seconds,
                adapter_mac=adapter_mac,
            )
            if refound is None:
                return (
                    OperationResult(
                        ok=False,
                        message="Device not available after rescan",
                        error_code="NotAvailable",
                    ),
                    target_mac,
                )
            return self.pair_single(
                refound,
                device_name=device_name,
                scan_mode=scan_mode,
                timeout=timeout,
                allow_rescan=False,
                settle_seconds=settle_seconds,
                adapter_mac=adapter_mac,
            )

        if "failed to pair" in low or "not available" in low:
            code = _extract_error_code(text) or "PairFailed"
            return (
                OperationResult(ok=False, message=f"Pair failed: {code}", error_code=code),
                target_mac,
            )

        # Timeout or ambiguous output: double-check BlueZ state via `info`.
        info = self.get_device_info(target_mac, select_first=True)
        if info.paired:
            return OperationResult(ok=True, message="Pairing confirmed"), target_mac

        return (
            OperationResult(ok=False, message="Pair timed out", error_code="Timeout"),
            target_mac,
        )

    def trust(self, mac: str, *, adapter_mac: str | None = None, timeout: float = 8.0) -> OperationResult:
        """Mark an already-paired device as trusted."""
        self._ensure_open()
        self.select_controller(adapter_mac)
        norm_mac = mac.strip().upper()
        self._drain_pending()
        self._send(f"trust {norm_mac}")
        lines = self._wait_until(
            lambda line, _buf: (
                "trust succeeded" in line.lower()
                or "failed to" in line.lower()
                or "not available" in line.lower()
            ),
            timeout=timeout,
        )
        text = "\n".join(lines)
        low = text.lower()
        if "trust succeeded" in low:
            return OperationResult(ok=True, message="Trusted: yes")
        code = _extract_error_code(text) or "TrustFailed"
        return OperationResult(ok=False, message=f"Trust failed: {code}", error_code=code)

    def connect(self, mac: str, *, adapter_mac: str | None = None, timeout: float = 15.0) -> OperationResult:
        """Connect to a paired Bluetooth device."""
        self._ensure_open()
        self.select_controller(adapter_mac)
        norm_mac = mac.strip().upper()
        self._drain_pending()
        self._send(f"connect {norm_mac}")
        lines = self._wait_until(
            lambda line, _buf: (
                "connection successful" in line.lower()
                or "failed to connect" in line.lower()
                or "not available" in line.lower()
            ),
            timeout=timeout,
            auto_authorize=True,
        )
        text = "\n".join(lines)
        low = text.lower()
        if "connection successful" in low or "alreadyconnected" in low:
            return OperationResult(ok=True, message="Connected")
        code = _extract_error_code(text) or "ConnectFailed"
        return OperationResult(ok=False, message=f"Connect failed: {code}", error_code=code)

    def disconnect(self, mac: str, *, adapter_mac: str | None = None, timeout: float = 10.0) -> OperationResult:
        """Disconnect a currently connected Bluetooth device."""
        self._ensure_open()
        self.select_controller(adapter_mac)
        norm_mac = mac.strip().upper()
        self._drain_pending()
        self._send(f"disconnect {norm_mac}")
        norm_low = norm_mac.lower()
        lines = self._wait_until(
            lambda line, _buf: (
                "successful disconnected" in line.lower()
                or f"device {norm_low} connected: no" in line.lower()
                or "failed to disconnect" in line.lower()
                or "not available" in line.lower()
            ),
            timeout=timeout,
        )
        text = "\n".join(lines)
        low = text.lower()
        if (
            "successful disconnected" in low
            or f"device {norm_low} connected: no" in low
            or "notconnected" in low
        ):
            return OperationResult(ok=True, message="Disconnected")
        code = _extract_error_code(text) or "DisconnectFailed"
        return OperationResult(ok=False, message=f"Disconnect failed: {code}", error_code=code)

    def remove(self, mac: str, *, adapter_mac: str | None = None, timeout: float = 8.0) -> OperationResult:
        """Remove a registered Bluetooth device from BlueZ."""
        self._ensure_open()
        self.select_controller(adapter_mac)
        norm_mac = mac.strip().upper()
        self._drain_pending()
        self._send(f"remove {norm_mac}")
        lines = self._wait_until(
            lambda line, _buf: (
                "device has been removed" in line.lower()
                or "failed to remove" in line.lower()
                or "not available" in line.lower()
            ),
            timeout=timeout,
        )
        text = "\n".join(lines)
        low = text.lower()
        if "device has been removed" in low:
            return OperationResult(ok=True, message="Device removed")
        code = _extract_error_code(text) or "RemoveFailed"
        return OperationResult(ok=False, message=f"Remove failed: {code}", error_code=code)


def pair_and_connect_with_fallback(
    adapter: AdapterState,
    mac: str,
    device_name: str = "",
    *,
    scan_mode: str = "le",
    session: BluetoothSession | None = None,
    progress_cb: ProgressCallback | None = None,
    session_factory: Callable[[str], BluetoothSession] | None = None,
    runner: CommandRunner = default_command_runner,
    sleep_fn: SleepFn = time.sleep,
    pair_timeout: float = 15.0,
    rescan_timeout: float = 10.0,
    settle_seconds: float = 0.8,
    trace_log_path: Path | None = None,
) -> OperationResult:
    """Execute Standard Pair (SC:ON) first, then automatically fall back to KB Safe Pair (SC:OFF -> SC:ON).

    Guarantees:
    - `trust` is NEVER executed before `pair` succeeds.
    - Only one `bluetoothctl` PTY session exists at any time (Phase A session is closed before Phase B).
    - If SC:OFF fallback is entered, `SC:ON` is ALWAYS restored in a `finally` block.
    """
    _reset_trace(trace_log_path, f"pair_and_connect target={mac} name={device_name!r} adapter={adapter.name}")

    def notify(msg: str) -> None:
        _write_trace(trace_log_path, f"STEP: {msg}")
        if progress_cb is not None:
            progress_cb(msg)

    def make_session(addr: str) -> BluetoothSession:
        if session_factory is not None:
            sess = session_factory(addr)
            if trace_log_path is not None and sess.trace_log_path is None:
                sess.trace_log_path = trace_log_path
            return sess
        return BluetoothSession(adapter_mac=addr, sleep_fn=sleep_fn, trace_log_path=trace_log_path)

    owns_session = session is None
    active_session = session if session is not None else make_session(adapter.address)
    if trace_log_path is not None:
        active_session.trace_log_path = trace_log_path

    try:
        if not active_session.is_open:
            if not active_session.open():
                return OperationResult(
                    ok=False,
                    message="bluetoothctl agent start failed",
                    error_code="AgentFailed",
                )

        if active_session._scanning:
            active_session.stop_scan(settle_seconds=settle_seconds)

        # Phase A: Standard Pair (keep SC:ON), retrying transient ConnectionAttemptFailed (e.g. BLE 0x3e)
        notify("[1/3] Standard Pair (SC:ON)...")
        max_conn_retries = 2
        pair_res = OperationResult(ok=False, message="Pair not attempted", error_code="NotAttempted")
        target_mac = mac.strip().upper()
        for attempt in range(max_conn_retries + 1):
            if attempt > 0:
                notify(f"[1/3] Retry Pair ({attempt}/{max_conn_retries})...")
                if settle_seconds > 0:
                    sleep_fn(settle_seconds)
            pair_res, target_mac = active_session.pair_single(
                target_mac,
                device_name=device_name,
                scan_mode=scan_mode,
                timeout=pair_timeout,
                allow_rescan=True,
                settle_seconds=settle_seconds,
                adapter_mac=adapter.address,
            )
            _write_trace(
                trace_log_path,
                f"Phase A attempt {attempt + 1} result: ok={pair_res.ok} msg={pair_res.message!r} code={pair_res.error_code!r}",
            )
            if pair_res.ok or pair_res.error_code != "ConnectionAttemptFailed":
                break
        if pair_res.ok:
            notify("[2/3] Trusting device...")
            trust_res = active_session.trust(target_mac, adapter_mac=adapter.address)
            notify("[3/3] Connecting (press key)...")
            conn_res = active_session.connect(target_mac, adapter_mac=adapter.address)
            if conn_res.ok:
                msg = "Paired & Connected" if trust_res.ok else "Paired & Connected (trust warn)"
                return OperationResult(ok=True, message=msg, used_sc_fallback=False)
            info = active_session.get_device_info(target_mac, adapter_mac=adapter.address)
            if info.connected:
                return OperationResult(ok=True, message="Paired & Connected", used_sc_fallback=False)
            return OperationResult(
                ok=True,
                message="Paired (press key to connect)",
                error_code=conn_res.error_code,
                used_sc_fallback=False,
            )
    finally:
        if owns_session:
            active_session.close()

    # Phase A failed without pairing: evaluate fallback to KB Safe Pair (SC:OFF).
    dmesg_hint = detect_dmesg_bt_error(read_recent_dmesg(runner=runner))
    _write_trace(trace_log_path, f"Phase A failed; dmesg_hint={dmesg_hint!r}")
    if not adapter.secure_conn:
        return OperationResult(
            ok=False,
            message=dmesg_hint or pair_res.message,
            error_code=pair_res.error_code,
            used_sc_fallback=False,
        )

    if not check_sudo_nopasswd(runner=runner):
        return OperationResult(
            ok=False,
            message="Pair failed (no sudo for SC:OFF)",
            error_code="NO_SUDO",
            used_sc_fallback=False,
        )

    # Close Phase A session before power-cycling adapter so only one bluetoothctl agent exists.
    active_session.close()

    # Phase B: KB Safe Pair (SC:OFF -> fresh PTY LE rescan -> pair -> trust -> guaranteed SC:ON -> bluetoothd sync)
    sc_changed = False
    paired_mac: str | None = None
    fb_result = OperationResult(
        ok=False,
        message=pair_res.message,
        error_code=pair_res.error_code,
        used_sc_fallback=True,
    )
    restore_ok = True
    restore_msg = ""

    try:
        notify("[Fallback 1/4] SC:OFF...")
        ok_off, msg_off = set_secure_connections(
            False,
            index=adapter.index,
            runner=runner,
            sleep_fn=sleep_fn,
            settle_seconds=settle_seconds,
        )
        _write_trace(trace_log_path, f"SC:OFF -> ok={ok_off} msg={msg_off!r}")
        if not ok_off:
            return OperationResult(
                ok=False,
                message=f"SC:OFF failed: {msg_off}",
                error_code="SC_OFF_FAILED",
                used_sc_fallback=True,
            )
        sc_changed = True

        fb_session = make_session(adapter.address)
        try:
            if not fb_session.open():
                fb_result = OperationResult(
                    ok=False,
                    message="Fallback agent start failed",
                    error_code="AgentFailed",
                    used_sc_fallback=True,
                )
            else:
                notify("[Fallback 2/4] Rescanning (LE)...")
                found_mac = fb_session.rescan_for_target(
                    mac,
                    device_name=device_name,
                    mode="le",
                    timeout=rescan_timeout,
                    settle_seconds=settle_seconds,
                    adapter_mac=adapter.address,
                )
                _write_trace(trace_log_path, f"Phase B rescan -> found_mac={found_mac!r}")
                if found_mac is None:
                    fb_result = OperationResult(
                        ok=False,
                        message="Device not found on SC:OFF scan",
                        error_code="NotAvailable",
                        used_sc_fallback=True,
                    )
                else:
                    notify("[Fallback 3/4] Safe Pair (SC:OFF)...")
                    fb_pair, fb_mac = fb_session.pair_single(
                        found_mac,
                        device_name=device_name,
                        scan_mode="le",
                        timeout=pair_timeout,
                        allow_rescan=False,
                        settle_seconds=settle_seconds,
                        adapter_mac=adapter.address,
                    )
                    _write_trace(trace_log_path, f"Phase B pair -> ok={fb_pair.ok} msg={fb_pair.message!r}")
                    if fb_pair.ok:
                        fb_trust = fb_session.trust(fb_mac, adapter_mac=adapter.address)
                        _write_trace(trace_log_path, f"Phase B trust -> ok={fb_trust.ok} msg={fb_trust.message!r}")
                        paired_mac = fb_mac
                        fb_result = OperationResult(
                            ok=True,
                            message="Paired (SC:OFF->SC:ON)",
                            used_sc_fallback=True,
                        )
                    else:
                        fb_result = OperationResult(
                            ok=False,
                            message=fb_pair.message,
                            error_code=fb_pair.error_code,
                            used_sc_fallback=True,
                        )
        finally:
            fb_session.close()
    finally:
        if sc_changed:
            notify("[Fallback 4/4] Restoring SC:ON...")
            restore_ok, restore_msg = set_secure_connections(
                True,
                index=adapter.index,
                runner=runner,
                sleep_fn=sleep_fn,
                settle_seconds=settle_seconds,
            )
            _write_trace(trace_log_path, f"SC:ON restore -> ok={restore_ok} msg={restore_msg!r}")

    if fb_result.ok and not restore_ok:
        return OperationResult(
            ok=True,
            message=f"Paired; SC:ON warn: {restore_msg}",
            error_code="SC_RESTORE_FAILED",
            used_sc_fallback=True,
        )

    if paired_mac is not None and restore_ok:
        # Restart bluetoothd so input-hog profile resyncs cleanly after btmgmt power cycling.
        notify("[Fallback 4/4] Sync & Conn (press key)")
        sync_settle = 0.0 if settle_seconds == 0 else 1.5
        sync_ok, sync_msg = restart_bluetooth_service(
            runner=runner,
            sleep_fn=sleep_fn,
            settle_seconds=sync_settle,
        )
        _write_trace(trace_log_path, f"bluetoothd sync -> ok={sync_ok} msg={sync_msg!r}")
        if sync_ok:
            post_session = make_session(adapter.address)
            try:
                if post_session.open(timeout=5.0):
                    post_conn = post_session.connect(
                        paired_mac,
                        adapter_mac=adapter.address,
                        timeout=6.0,
                    )
                    _write_trace(
                        trace_log_path,
                        f"Post-sync connect -> ok={post_conn.ok} msg={post_conn.message!r}",
                    )
                    if post_conn.ok:
                        return OperationResult(
                            ok=True,
                            message="Paired & Connected (SC:ON)",
                            used_sc_fallback=True,
                        )
                    info = post_session.get_device_info(paired_mac, adapter_mac=adapter.address)
                    if info.connected:
                        return OperationResult(
                            ok=True,
                            message="Paired & Connected (SC:ON)",
                            used_sc_fallback=True,
                        )
            finally:
                post_session.close()
        return OperationResult(
            ok=True,
            message="Paired (press key to use)",
            used_sc_fallback=True,
        )

    return fb_result
