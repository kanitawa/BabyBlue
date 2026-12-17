"""System-level BlueZ control (btmgmt, hciconfig, modprobe, systemctl, dmesg)."""

from __future__ import annotations

import subprocess
import time
from dataclasses import dataclass
from typing import Callable

from babyblue.models import AdapterState, OperationResult
from babyblue.parsers import (
    detect_dmesg_bt_error,
    is_hciconfig_hung,
    parse_btmgmt_info_all,
    parse_hciconfig_buses,
)


@dataclass
class CommandResult:
    """Result of running an external CLI command."""

    returncode: int
    stdout: str
    stderr: str

    @property
    def combined(self) -> str:
        if self.stdout and self.stderr:
            return f"{self.stdout}\n{self.stderr}"
        return self.stdout or self.stderr


CommandRunner = Callable[[list[str], float], CommandResult]
ProgressCallback = Callable[[str], None]
SleepFn = Callable[[float], None]


def default_command_runner(args: list[str], timeout: float = 10.0) -> CommandResult:
    """Execute a subprocess command without shell interpolation."""
    try:
        proc = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return CommandResult(
            returncode=proc.returncode,
            stdout=proc.stdout or "",
            stderr=proc.stderr or "",
        )
    except FileNotFoundError:
        return CommandResult(returncode=127, stdout="", stderr=f"Command not found: {args[0]}")
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout if isinstance(exc.stdout, str) else (exc.stdout or b"").decode("utf-8", "replace")
        err = exc.stderr if isinstance(exc.stderr, str) else (exc.stderr or b"").decode("utf-8", "replace")
        msg = f"{err}\nConnection timed out (110)".strip()
        return CommandResult(returncode=124, stdout=out, stderr=msg)
    except OSError as exc:
        return CommandResult(returncode=1, stdout="", stderr=str(exc))


def check_sudo_nopasswd(runner: CommandRunner = default_command_runner) -> bool:
    """Verify whether the current user can execute `sudo -n` without a password."""
    res = runner(["sudo", "-n", "true"], 5.0)
    return res.returncode == 0


def read_recent_dmesg(
    lines: int = 80,
    runner: CommandRunner = default_command_runner,
) -> str:
    """Read the tail of kernel dmesg output using unprivileged access."""
    res = runner(["dmesg"], 5.0)
    if res.returncode != 0 and not res.stdout:
        return ""
    all_lines = res.stdout.splitlines()
    if lines > 0 and len(all_lines) > lines:
        all_lines = all_lines[-lines:]
    return "\n".join(all_lines)


def list_adapters(
    runner: CommandRunner = default_command_runner,
    *,
    include_dmesg: bool = True,
) -> list[AdapterState]:
    """Enumerate all local Bluetooth controllers with bus type and hang status."""
    btmgmt_res = runner(["sudo", "-n", "btmgmt", "info"], 5.0)
    if btmgmt_res.returncode != 0 or not btmgmt_res.stdout.strip():
        fallback = runner(["btmgmt", "info"], 5.0)
        if fallback.stdout.strip():
            btmgmt_res = fallback

    adapters = parse_btmgmt_info_all(btmgmt_res.stdout)
    if not adapters:
        return []

    hci_all = runner(["hciconfig", "-a"], 5.0)
    buses = parse_hciconfig_buses(hci_all.stdout)

    raw_dmesg = read_recent_dmesg(runner=runner) if include_dmesg else ""

    for adapter in adapters:
        adapter.bus = buses.get(adapter.name, "UNKNOWN")
        pageto_res = runner(["hciconfig", adapter.name, "pageto"], 3.5)
        if is_hciconfig_hung(pageto_res.combined, pageto_res.returncode):
            adapter.hung = True
            adapter.error_hint = "HCI hang (-110): Run Reset BT"
        elif include_dmesg:
            dmesg_hint = detect_dmesg_bt_error(raw_dmesg, adapter_name=adapter.name)
            if dmesg_hint:
                adapter.error_hint = dmesg_hint

    return adapters


def set_secure_connections(
    enabled: bool,
    index: int = 0,
    runner: CommandRunner = default_command_runner,
    *,
    sleep_fn: SleepFn = time.sleep,
    settle_seconds: float = 0.8,
) -> tuple[bool, str]:
    """Toggle LE Secure Connections on a controller via btmgmt power off -> sc -> power on."""
    if not check_sudo_nopasswd(runner=runner):
        return False, "sudo NOPASSWD required"

    mode = "on" if enabled else "off"
    idx_str = str(index)

    res_off = runner(["sudo", "-n", "btmgmt", "--index", idx_str, "power", "off"], 8.0)
    if res_off.returncode != 0:
        detail = res_off.combined.strip().splitlines()[-1] if res_off.combined.strip() else "power off failed"
        return False, f"power off failed: {detail[:28]}"

    res_sc = runner(["sudo", "-n", "btmgmt", "--index", idx_str, "sc", mode], 8.0)
    res_on = runner(["sudo", "-n", "btmgmt", "--index", idx_str, "power", "on"], 8.0)

    if res_sc.returncode != 0:
        detail = res_sc.combined.strip().splitlines()[-1] if res_sc.combined.strip() else f"sc {mode} failed"
        return False, f"sc {mode} failed: {detail[:28]}"

    if res_on.returncode != 0:
        detail = res_on.combined.strip().splitlines()[-1] if res_on.combined.strip() else "power on failed"
        return False, f"power on failed: {detail[:28]}"

    if settle_seconds > 0:
        sleep_fn(settle_seconds)

    return True, f"SC:{mode.upper()}"


def ensure_sc_on_guard(
    runner: CommandRunner = default_command_runner,
) -> str | None:
    """Restore SC:ON on any non-hung controller left with SC:OFF (startup/exit safety guard)."""
    adapters = list_adapters(runner=runner, include_dmesg=False)
    restored: list[str] = []
    failed: list[str] = []

    for adapter in adapters:
        if adapter.hung or adapter.secure_conn:
            continue
        ok, _ = set_secure_connections(True, index=adapter.index, runner=runner)
        if ok:
            restored.append(adapter.name)
        else:
            failed.append(adapter.name)

    if failed:
        return f"SC:ON restore failed ({','.join(failed)})"
    if restored:
        return f"Restored SC:ON ({','.join(restored)})"
    return None


def restart_bluetooth_service(
    runner: CommandRunner = default_command_runner,
    *,
    sleep_fn: SleepFn = time.sleep,
    settle_seconds: float = 1.5,
) -> tuple[bool, str]:
    """Restart bluetooth.service so bluetoothd (input-hog) resyncs after btmgmt power cycling."""
    if not check_sudo_nopasswd(runner=runner):
        return False, "sudo NOPASSWD required"
    res = runner(["sudo", "-n", "systemctl", "restart", "bluetooth.service"], 15.0)
    if res.returncode != 0:
        detail = res.combined.strip().splitlines()[-1] if res.combined.strip() else "restart failed"
        return False, f"bluetoothd restart failed: {detail[:20]}"
    if settle_seconds > 0:
        sleep_fn(settle_seconds)
    return True, "bluetoothd synced"


def driver_module_for_bus(bus: str) -> str:
    """Map controller bus type to Linux Bluetooth kernel driver module name."""
    norm = (bus or "").strip().upper()
    if norm == "USB":
        return "btusb"
    return "hci_uart"


def reset_controller(
    bus: str,
    progress_cb: ProgressCallback | None = None,
    *,
    runner: CommandRunner = default_command_runner,
    sleep_fn: SleepFn = time.sleep,
) -> OperationResult:
    """Reload Bluetooth controller kernel module and restart bluetooth.service."""
    if not check_sudo_nopasswd(runner=runner):
        return OperationResult(
            ok=False,
            message="sudo NOPASSWD required",
            error_code="NO_SUDO",
        )

    module = driver_module_for_bus(bus)

    def notify(msg: str) -> None:
        if progress_cb is not None:
            progress_cb(msg)

    notify(f"[1/4] Unloading {module}...")
    rm_res = runner(["sudo", "-n", "modprobe", "-r", module], 10.0)
    if rm_res.returncode != 0 and "not currently loaded" not in rm_res.combined.lower():
        return OperationResult(
            ok=False,
            message=f"modprobe -r {module} failed",
            error_code="MODPROBE_REMOVE_FAILED",
        )
    sleep_fn(2.0)

    notify(f"[2/4] Loading {module}...")
    add_res = runner(["sudo", "-n", "modprobe", module], 10.0)
    if add_res.returncode != 0:
        return OperationResult(
            ok=False,
            message=f"modprobe {module} failed",
            error_code="MODPROBE_LOAD_FAILED",
        )
    sleep_fn(3.0)

    notify("[3/4] Restarting bluetooth...")
    svc_res = runner(["sudo", "-n", "systemctl", "restart", "bluetooth.service"], 15.0)
    if svc_res.returncode != 0:
        return OperationResult(
            ok=False,
            message="bluetooth.service restart failed",
            error_code="SERVICE_RESTART_FAILED",
        )
    sleep_fn(2.0)

    notify("[4/4] Checking controller...")
    adapters = list_adapters(runner=runner, include_dmesg=False)
    if not adapters:
        return OperationResult(
            ok=False,
            message="No BT adapter after reset",
            error_code="NO_ADAPTER",
        )
    if all(a.hung for a in adapters):
        return OperationResult(
            ok=False,
            message="Adapter still hung after reset",
            error_code="STILL_HUNG",
        )

    return OperationResult(ok=True, message=f"Reset OK ({module})")
