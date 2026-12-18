"""Unit tests for BabyBlue 45x10 TUI state machine, key bindings, and Esc-hold logic."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from babyblue.cli import RawKeyReader, notify_cpz_extkb_exit
from babyblue.models import AdapterState, DeviceInfo, OperationResult, ScanEvent
from babyblue.parsers import strip_ansi
from babyblue.tui import (
    HEIGHT,
    WIDTH,
    BabyBlueApp,
    EscHoldTracker,
    format_screen_buffer,
    normalize_key,
)


class FakeBackend:
    """In-memory backend for deterministic TUI state and rendering tests."""

    def __init__(
        self,
        adapters: list[AdapterState],
        devices_by_adapter: dict[str, list[DeviceInfo]],
    ) -> None:
        self.adapters = adapters
        self.devices_by_adapter = devices_by_adapter
        self.scan_events_queue: list[list[ScanEvent]] = []
        self.calls: list[tuple[str, object]] = []

    def list_adapters(self) -> list[AdapterState]:
        return list(self.adapters)

    def list_paired_devices(self, adapter: AdapterState) -> list[DeviceInfo]:
        self.calls.append(("list_paired_devices", adapter.name))
        return list(self.devices_by_adapter.get(adapter.name, []))

    def start_scan(self, adapter: AdapterState, mode: str) -> tuple[bool, str]:
        self.calls.append(("start_scan", (adapter.name, mode)))
        return True, f"Scanning ({mode.upper()})"

    def poll_scan(self, timeout: float = 0.08) -> list[ScanEvent]:
        if self.scan_events_queue:
            return self.scan_events_queue.pop(0)
        return []

    def stop_scan(self) -> bool:
        self.calls.append(("stop_scan", None))
        return True

    def connect(self, adapter: AdapterState, mac: str) -> OperationResult:
        self.calls.append(("connect", (adapter.name, mac)))
        return OperationResult(ok=True, message="Connected")

    def disconnect(self, adapter: AdapterState, mac: str) -> OperationResult:
        self.calls.append(("disconnect", (adapter.name, mac)))
        return OperationResult(ok=True, message="Disconnected")

    def trust(self, adapter: AdapterState, mac: str) -> OperationResult:
        self.calls.append(("trust", (adapter.name, mac)))
        return OperationResult(ok=True, message="Trusted: yes")

    def remove(self, adapter: AdapterState, mac: str) -> OperationResult:
        self.calls.append(("remove", (adapter.name, mac)))
        devs = self.devices_by_adapter.get(adapter.name, [])
        self.devices_by_adapter[adapter.name] = [d for d in devs if d.mac != mac]
        return OperationResult(ok=True, message="Device removed")

    def pair_and_connect(
        self,
        adapter: AdapterState,
        mac: str,
        device_name: str,
        scan_mode: str,
        progress_cb: Callable[[str], None] | None = None,
    ) -> OperationResult:
        self.calls.append(("pair_and_connect", (adapter.name, mac, device_name, scan_mode)))
        if progress_cb is not None:
            progress_cb("[1/3] Standard Pair (SC:ON)...")
            progress_cb("[Fallback 1/4] SC:OFF...")
            progress_cb("[Fallback 4/4] Restoring SC:ON...")
        return OperationResult(ok=True, message="Paired (SC:OFF->SC:ON)", used_sc_fallback=True)

    def reset_controller(
        self,
        adapter: AdapterState,
        progress_cb: Callable[[str], None] | None = None,
    ) -> OperationResult:
        self.calls.append(("reset_controller", (adapter.name, adapter.bus)))
        if progress_cb is not None:
            progress_cb("[1/4] Unloading hci_uart...")
            progress_cb("[4/4] Checking controller...")
        return OperationResult(ok=True, message="Reset OK (hci_uart)")

    def close(self) -> None:
        self.calls.append(("close", None))


class TestTuiRenderingAndLogic(unittest.TestCase):
    def _assert_45x10(self, lines: list[str]) -> None:
        self.assertEqual(len(lines), HEIGHT)
        for idx, line in enumerate(lines):
            plain = strip_ansi(line)
            self.assertTrue(plain.isascii(), f"Row {idx} is not ASCII: {plain!r}")
            self.assertEqual(len(plain), WIDTH, f"Row {idx} length {len(plain)} != {WIDTH}: {plain!r}")
        buf = format_screen_buffer(lines)
        self.assertEqual(buf.count("\r\n"), HEIGHT - 1)
        self.assertFalse(buf.endswith("\n"))

    def _make_single_app(self) -> tuple[BabyBlueApp, FakeBackend, list[float]]:
        now = [0.0]
        backend = FakeBackend(
            adapters=[
                AdapterState(
                    index=0,
                    name="hci0",
                    bus="UART",
                    powered=True,
                    secure_conn=True,
                    address="02:00:00:AA:BB:01",
                )
            ],
            devices_by_adapter={
                "hci0": [
                    DeviceInfo(
                        mac="02:11:22:33:AA:01",
                        name="Sample BLE Keyboard 日本語テストVeryLongDeviceName",
                        kind="KB",
                        paired=True,
                        bonded=True,
                        trusted=True,
                        connected=True,
                    ),
                    DeviceInfo(
                        mac="02:22:33:44:BB:02",
                        name="Fallback KB",
                        kind="KB",
                        paired=True,
                        bonded=True,
                        trusted=False,
                        connected=False,
                    ),
                ]
            },
        )
        app = BabyBlueApp(backend, clock_fn=lambda: now[0])
        app.refresh()
        return app, backend, now

    def test_all_screens_strictly_45x10_ascii_and_no_row10_newline(self) -> None:
        app, backend, _ = self._make_single_app()
        rendered_frames: list[list[str]] = []
        app.on_render = rendered_frames.append

        # 1. MAIN screen (single adapter: no Switch Adapter item)
        main_lines = app.render_lines()
        self._assert_45x10(main_lines)
        main_plain = "\n".join(strip_ansi(l) for l in main_lines)
        self.assertIn("[BT:ON SC:ON]", main_plain)
        self.assertNotIn("Switch Adapter", main_plain)

        # 2. ACTION screen
        app.handle_key("ENTER")
        self.assertEqual(app.screen, "ACTION")
        self._assert_45x10(app.render_lines())

        # 3. CONFIRM (Remove) screen
        app.handle_key("DOWN")
        app.handle_key("DOWN")
        app.handle_key("ENTER")
        self.assertEqual(app.screen, "CONFIRM")
        self._assert_45x10(app.render_lines())
        # Cancel confirm with non-y key
        app.handle_key("CHAR", "n")
        self.assertEqual(app.screen, "ACTION")
        app.handle_key("ESC")
        self.assertEqual(app.screen, "MAIN")

        # 4. SCAN screen (empty -> populated -> pairing PROGRESS)
        app.handle_key("CHAR", "s")
        self.assertEqual(app.screen, "SCAN")
        self._assert_45x10(app.render_lines())

        backend.scan_events_queue.append(
            [
                ScanEvent(action="NEW", mac="02:33:44:55:CC:01", name="Sample BLE Mouse"),
                ScanEvent(action="CHG", mac="02:33:44:55:CC:01", rssi=-62, icon="input-mouse"),
            ]
        )
        self.assertTrue(app.poll_scan_events())
        scan_lines = app.render_lines()
        self._assert_45x10(scan_lines)
        self.assertIn("Sample BLE Mouse", "\n".join(strip_ansi(l) for l in scan_lines))

        app.handle_key("ENTER")
        # Progress frames were emitted and must each satisfy 45x10
        self.assertGreaterEqual(len(rendered_frames), 3)
        for frame in rendered_frames:
            self._assert_45x10(frame)
        self.assertEqual(app.screen, "MAIN")
        self.assertIn("SC:OFF->SC:ON", app.status_msg)

    def test_zxcf_navigation_and_no_overback_on_main(self) -> None:
        self.assertEqual(normalize_key("CHAR", "F"), "UP")
        self.assertEqual(normalize_key("CHAR", "f"), "UP")
        self.assertEqual(normalize_key("CHAR", "X"), "DOWN")
        self.assertEqual(normalize_key("CHAR", "x"), "DOWN")
        self.assertEqual(normalize_key("CHAR", "Z"), "LEFT")
        self.assertEqual(normalize_key("CHAR", "z"), "LEFT")
        self.assertEqual(normalize_key("CHAR", "C"), "RIGHT")
        self.assertEqual(normalize_key("CHAR", "c"), "RIGHT")

        app, _, _ = self._make_single_app()
        self.assertEqual(app.main_cursor, 0)

        # Pressing Z / LEFT on MAIN must NOT exit or switch screens
        app.handle_key("CHAR", "z")
        app.handle_key("LEFT")
        self.assertEqual(app.screen, "MAIN")
        self.assertFalse(app.should_exit)

        # X moves down, F moves up
        app.handle_key("CHAR", "x")
        self.assertEqual(app.main_cursor, 1)
        app.handle_key("CHAR", "f")
        self.assertEqual(app.main_cursor, 0)

        # C enters Device Action, Z returns to MAIN
        app.handle_key("CHAR", "c")
        self.assertEqual(app.screen, "ACTION")
        app.handle_key("CHAR", "z")
        self.assertEqual(app.screen, "MAIN")

    def test_main_esc_short_press_vs_hold_exit(self) -> None:
        app, _, now = self._make_single_app()

        # Single short press shows hint and does NOT exit
        now[0] = 1.0
        app.handle_key("ESC")
        self.assertFalse(app.should_exit)
        self.assertEqual(app.status_msg, "Hold Esc to exit")

        # Separate short press after gap > 0.55s resets timer and does NOT exit
        now[0] = 2.0
        app.handle_key("ESC")
        self.assertFalse(app.should_exit)

        # Continuous key-repeat hold across >= 0.75s exits cleanly
        for t in (2.35, 2.50, 2.65):
            now[0] = t
            app.handle_key("ESC")
            self.assertFalse(app.should_exit)

        now[0] = 2.80
        app.handle_key("ESC")
        self.assertTrue(app.should_exit)

    def test_esc_hold_tracker_resets_on_other_key(self) -> None:
        tracker = EscHoldTracker(hold_seconds=0.75, max_gap_seconds=0.55, min_events=3)
        self.assertFalse(tracker.press(0.0))
        self.assertFalse(tracker.press(0.4))
        tracker.reset()
        self.assertFalse(tracker.press(0.8))
        self.assertFalse(tracker.press(1.2))
        self.assertTrue(tracker.press(1.6))

    def test_raw_key_reader_handles_fast_esc_repeat_and_arrows(self) -> None:
        stream = list(b"\x1b\x1b\x1b\x1b[A\x1b[Bq")

        def read_byte(timeout: float) -> bytes:
            if not stream:
                return b""
            return bytes([stream.pop(0)])

        reader = RawKeyReader(0, read_byte_fn=read_byte)
        self.assertEqual(reader.read_key(), ("ESC", "ESC"))
        self.assertEqual(reader.read_key(), ("ESC", "ESC"))
        self.assertEqual(reader.read_key(), ("ESC", "ESC"))
        self.assertEqual(reader.read_key(), ("UP", "ESC[A"))
        self.assertEqual(reader.read_key(), ("DOWN", "ESC[B"))
        self.assertEqual(reader.read_key(), ("CHAR", "q"))

    def test_multi_adapter_shows_switch_adapter_and_switches_target(self) -> None:
        backend = FakeBackend(
            adapters=[
                AdapterState(index=0, name="hci0", bus="UART", powered=True, secure_conn=True, address="AA:00:00:00:00:01"),
                AdapterState(index=1, name="hci1", bus="USB", powered=True, secure_conn=True, address="BB:00:00:00:00:02"),
            ],
            devices_by_adapter={
                "hci0": [],
                "hci1": [DeviceInfo(mac="02:22:33:44:BB:02", name="Fallback KB", kind="KB", paired=True)],
            },
        )
        app = BabyBlueApp(backend)
        app.refresh()
        lines = app.render_lines()
        self._assert_45x10(lines)
        self.assertIn("[hci0:UART SC:ON]", strip_ansi(lines[0]))

        items = app.build_main_items()
        kinds = [it.kind for it in items]
        self.assertEqual(kinds, ["scan", "switch_adapter", "reset"])

        # Move to Switch Adapter and press Enter
        app.handle_key("DOWN")
        app.handle_key("ENTER")
        self.assertEqual(app.active_adapter.name, "hci1")
        self.assertEqual(len(app.devices), 1)
        lines2 = app.render_lines()
        self._assert_45x10(lines2)
        self.assertIn("[hci1:USB SC:ON]", strip_ansi(lines2[0]))

    def test_scan_mode_toggle_and_reset_confirm_flow(self) -> None:
        app, backend, _ = self._make_single_app()

        # Toggle LE <-> Auto in SCAN
        app.handle_key("CHAR", "s")
        self.assertEqual(app.scan_mode, "le")
        app.handle_key("CHAR", "m")
        self.assertEqual(app.scan_mode, "auto")
        self.assertIn(("start_scan", ("hci0", "auto")), backend.calls)
        app.handle_key("ESC")
        self.assertEqual(app.screen, "MAIN")

        # Navigate to Reset BT item (last item), open confirm, execute with 'y'
        items = app.build_main_items()
        app.main_cursor = len(items) - 1
        app.handle_key("ENTER")
        self.assertEqual(app.screen, "CONFIRM")
        self.assertEqual(app.confirm_action, "reset")
        app.handle_key("CHAR", "y")
        self.assertEqual(app.screen, "MAIN")
        self.assertIn(("reset_controller", ("hci0", "UART")), backend.calls)

    def test_scan_deduplicates_variable_mac_with_same_device_name(self) -> None:
        app, backend, _ = self._make_single_app()
        app.devices = []
        app.handle_key("CHAR", "s")
        backend.scan_events_queue.append(
            [
                ScanEvent(action="NEW", mac="02:11:22:33:AA:11", name="Sample BLE Keyboard"),
                ScanEvent(action="NEW", mac="02:11:22:33:AA:12", name="Sample BLE Keyboard"),
            ]
        )
        self.assertTrue(app.poll_scan_events())
        self.assertEqual(app.scanned_order, ["02:11:22:33:AA:12"])
        self.assertNotIn("02:11:22:33:AA:11", app.scanned_map)

    def test_scan_list_stops_at_top_and_bottom_and_shows_position(self) -> None:
        app, backend, _ = self._make_single_app()
        app.devices = []
        app.handle_key("CHAR", "s")
        backend.scan_events_queue.append(
            [
                ScanEvent(action="NEW", mac="AA:00:00:00:00:01", name="Dev1"),
                ScanEvent(action="NEW", mac="AA:00:00:00:00:02", name="Dev2"),
                ScanEvent(action="NEW", mac="AA:00:00:00:00:03", name="Dev3"),
            ]
        )
        self.assertTrue(app.poll_scan_events())
        self.assertEqual(app.scan_cursor, 0)

        # Pressing UP at top must NOT wrap around to bottom
        app.handle_key("UP")
        self.assertEqual(app.scan_cursor, 0)

        # Move down to bottom and press DOWN again: must NOT wrap around to top
        app.handle_key("DOWN")
        app.handle_key("DOWN")
        self.assertEqual(app.scan_cursor, 2)
        app.handle_key("DOWN")
        self.assertEqual(app.scan_cursor, 2)

        lines = app.render_lines()
        self._assert_45x10(lines)
        self.assertIn("Found:3 [3/3]", strip_ansi(lines[7]))

    def test_notify_cpz_extkb_exit_skips_cleanly_when_missing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            missing = Path(td) / "status.json"
            self.assertFalse(notify_cpz_extkb_exit(missing))


if __name__ == "__main__":
    unittest.main()
