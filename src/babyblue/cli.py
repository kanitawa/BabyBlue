"""CLI entrypoint for BabyBlue TUI on CardputerZero APPLaunch (UISTPage 45x10)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Callable

from babyblue import bt_system
from babyblue.tui import RST, BabyBlueApp, LiveBluetoothBackend, format_screen_buffer

CPZ_EXTKB_STATUS_PATH = Path("/run/cpz-extkb/status.json")

_ESC_SEQ_MAP: dict[bytes, tuple[str, str]] = {
    b"\x1b[A": ("UP", "ESC[A"),
    b"\x1b[B": ("DOWN", "ESC[B"),
    b"\x1b[C": ("RIGHT", "ESC[C"),
    b"\x1b[D": ("LEFT", "ESC[D"),
    b"\x1bOA": ("UP", "ESCOA"),
    b"\x1bOB": ("DOWN", "ESCOB"),
    b"\x1bOC": ("RIGHT", "ESCOC"),
    b"\x1bOD": ("LEFT", "ESCOD"),
    b"\x1b[3~": ("DEL", "ESC[3~"),
    b"\x1b[H": ("HOME", "ESC[H"),
    b"\x1b[F": ("END", "ESC[F"),
    b"\x1b[1~": ("HOME", "ESC[1~"),
    b"\x1b[4~": ("END", "ESC[4~"),
    b"\x1b[5~": ("PGUP", "ESC[5~"),
    b"\x1b[6~": ("PGDN", "ESC[6~"),
}


def write_screen(lines: list[str], stream: object | None = None) -> None:
    """Write a complete 45x10 screen frame without causing row-10 scroll."""
    out = stream if stream is not None else sys.stdout
    out.write(format_screen_buffer(lines))  # type: ignore[attr-defined]
    out.flush()  # type: ignore[attr-defined]


class RawKeyReader:
    """Raw terminal key reader with 1-byte pushback so fast Esc repeats never corrupt CSI parsing."""

    def __init__(
        self,
        fd: int,
        *,
        read_byte_fn: Callable[[float], bytes] | None = None,
    ) -> None:
        self._fd = fd
        self._pushback = bytearray()
        self._read_byte_fn = read_byte_fn

    def _read_one(self, timeout: float) -> bytes:
        if self._pushback:
            b = bytes([self._pushback.pop(0)])
            return b
        if self._read_byte_fn is not None:
            return self._read_byte_fn(timeout)

        import select

        r, _, _ = select.select([self._fd], [], [], max(0.0, timeout))
        if not r:
            return b""
        return os.read(self._fd, 1)

    def read_key(self, timeout: float = 0.25) -> tuple[str, str]:
        """Read a single key or ANSI escape sequence."""
        b0 = self._read_one(timeout)
        if not b0:
            return ("NONE", "")
        ch = b0[0]

        if ch == 0x1B:
            nxt = self._read_one(0.035)
            if not nxt:
                return ("ESC", "ESC")
            if nxt[0] not in (ord("["), ord("O")):
                # Not a CSI/SS3 sequence (e.g. fast Esc key-repeat): push back and emit ESC.
                self._pushback.insert(0, nxt[0])
                return ("ESC", "ESC")

            seq = bytearray(b0)
            seq.extend(nxt)
            for _ in range(6):
                more = self._read_one(0.035)
                if not more:
                    break
                seq.extend(more)
                if 0x40 <= seq[-1] <= 0x7E:
                    break

            raw = bytes(seq)
            if raw in _ESC_SEQ_MAP:
                return _ESC_SEQ_MAP[raw]
            shown = raw.decode("ascii", errors="replace").replace("\x1b", "ESC")
            return ("SEQ", shown)

        if ch in (0x0D, 0x0A):
            return ("ENTER", "0x0d")
        if ch in (0x7F, 0x08):
            return ("BS", f"0x{ch:02x}")
        if ch == 0x09:
            return ("TAB", "0x09")
        if ch == 0x03:
            return ("CTRL+C", "0x03")
        if 0x01 <= ch <= 0x1A:
            letter = chr(ord("A") + ch - 1)
            return (f"CTRL+{letter}", f"0x{ch:02x}")
        if 0x20 <= ch <= 0x7E:
            return ("CHAR", chr(ch))
        return ("RAW", f"0x{ch:02x}")


def notify_cpz_extkb_exit(status_path: Path = CPZ_EXTKB_STATUS_PATH) -> bool:
    """Optionally signal a running CpZ_ExtKB bridge (SIGUSR1) to auto-dismiss UISTPage exit prompt."""
    if not status_path.exists():
        return False
    try:
        data = json.loads(status_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False

    pid = data.get("pid")
    if not isinstance(pid, int) or pid <= 0:
        return False
    if not os.path.exists(f"/proc/{pid}"):
        return False

    try:
        res = subprocess.run(
            ["sudo", "-n", "kill", "-USR1", str(pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=1.0,
            check=False,
        )
        return res.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def main() -> int:
    """Run the interactive BabyBlue TUI application."""
    import termios
    import tty

    guard_msg = bt_system.ensure_sc_on_guard()
    backend = LiveBluetoothBackend()
    app = BabyBlueApp(
        backend,
        on_render=write_screen,
        initial_status=guard_msg or "Ready",
    )
    app.refresh(preserve_status=bool(guard_msg))

    fd = sys.stdin.fileno()
    old_term = termios.tcgetattr(fd)
    reader = RawKeyReader(fd)

    try:
        tty.setraw(fd)
        sys.stdout.write("\x1b[?25l\x1b[2J")
        sys.stdout.flush()

        while not app.should_exit:
            write_screen(app.render_lines())
            if app.screen == "SCAN":
                app.poll_scan_events(timeout=0.05)
                kind, val = reader.read_key(timeout=0.10)
            else:
                kind, val = reader.read_key(timeout=0.25)

            if kind != "NONE":
                app.handle_key(kind, val)
    finally:
        try:
            if app.screen == "SCAN" and app.scanning:
                backend.stop_scan()
        except Exception:
            pass
        backend.close()
        termios.tcsetattr(fd, termios.TCSADRAIN, old_term)
        sys.stdout.write(RST + "\x1b[?25h\x1b[2J\x1b[H")
        sys.stdout.flush()
        try:
            bt_system.ensure_sc_on_guard()
        except Exception:
            pass
        notify_cpz_extkb_exit()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
