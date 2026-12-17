"""Unit tests for babyblue.parsers based on real CardputerZero BlueZ/dmesg logs."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from babyblue.parsers import (
    classify_device_kind,
    detect_dmesg_bt_error,
    is_hciconfig_hung,
    parse_bluetoothctl_devices,
    parse_bluetoothctl_info,
    parse_btmgmt_info_all,
    parse_hciconfig_buses,
    parse_scan_line,
    strip_ansi,
)


class TestBtmgmtAndHciconfigParsers(unittest.TestCase):
    def test_parse_btmgmt_single_default_controller(self) -> None:
        sample = """\
Index list with 1 item
hci0:\tPrimary controller
\taddr 2c:cf:67:12:34:56 version 13 manufacturer 15 class 0x6c0000
\tsupported settings: powered connectable fast-connectable discoverable bondable link-security ssp br/edr le advertising secure-conn debug-keys privacy static-addr phy-configuration wide-band-speech
\tcurrent settings: powered bondable ssp br/edr le secure-conn
\tname cardputerzero
\tshort name
"""
        adapters = parse_btmgmt_info_all(sample)
        self.assertEqual(len(adapters), 1)
        a0 = adapters[0]
        self.assertEqual(a0.index, 0)
        self.assertEqual(a0.name, "hci0")
        self.assertEqual(a0.address, "2C:CF:67:12:34:56")
        self.assertTrue(a0.powered)
        self.assertTrue(a0.secure_conn)
        self.assertEqual(a0.bus, "UNKNOWN")
        self.assertFalse(a0.hung)

    def test_parse_btmgmt_sc_off_does_not_confuse_supported_settings(self) -> None:
        sample = """\
Index list with 1 item
hci0:\tPrimary controller
\taddr 2C:CF:67:12:34:56 version 13 manufacturer 15 class 0x6c0000
\tsupported settings: powered bondable ssp br/edr le secure-conn
\tcurrent settings: powered bondable ssp br/edr le
"""
        adapters = parse_btmgmt_info_all(sample)
        self.assertEqual(len(adapters), 1)
        self.assertTrue(adapters[0].powered)
        self.assertFalse(adapters[0].secure_conn)

    def test_parse_btmgmt_multiple_controllers(self) -> None:
        sample = """\
Index list with 2 items
hci0:\tPrimary controller
\taddr 2C:CF:67:12:34:56 version 13 manufacturer 15 class 0x6c0000
\tsupported settings: powered bondable ssp br/edr le secure-conn
\tcurrent settings: bondable ssp br/edr le
hci1:\tPrimary controller
\taddr 00:1A:7D:DA:71:13 version 10 manufacturer 10 class 0x000000
\tsupported settings: powered connectable bondable ssp br/edr le secure-conn
\tcurrent settings: powered connectable bondable ssp br/edr le secure-conn
"""
        adapters = parse_btmgmt_info_all(sample)
        self.assertEqual(len(adapters), 2)
        self.assertEqual(adapters[0].name, "hci0")
        self.assertFalse(adapters[0].powered)
        self.assertFalse(adapters[0].secure_conn)
        self.assertEqual(adapters[1].index, 1)
        self.assertEqual(adapters[1].name, "hci1")
        self.assertEqual(adapters[1].address, "00:1A:7D:DA:71:13")
        self.assertTrue(adapters[1].powered)
        self.assertTrue(adapters[1].secure_conn)

    def test_parse_btmgmt_ignores_configuration_options_section(self) -> None:
        # Exact output observed on CardputerZero (Debian 13 trixie / BlueZ)
        sample = """\
Index list with 1 item
hci0:\tPrimary controller
\taddr F0:40:AF:90:97:F9 version 11 manufacturer 305 class 0x6c0000
\tsupported settings: powered connectable fast-connectable discoverable bondable link-security ssp br/edr le advertising secure-conn debug-keys privacy configuration static-addr phy-configuration 
\tcurrent settings: powered bondable ssp br/edr le secure-conn 
\tname CardputerZero
\tshort name 
hci0:\tConfiguration options
\tsupported options: public-address 
\tmissing options: 
"""
        adapters = parse_btmgmt_info_all(sample)
        self.assertEqual(len(adapters), 1)
        self.assertEqual(adapters[0].name, "hci0")
        self.assertEqual(adapters[0].address, "F0:40:AF:90:97:F9")
        self.assertTrue(adapters[0].powered)
        self.assertTrue(adapters[0].secure_conn)

    def test_parse_btmgmt_empty_output(self) -> None:
        self.assertEqual(parse_btmgmt_info_all(""), [])
        self.assertEqual(parse_btmgmt_info_all("Index list with 0 items\n"), [])

    def test_parse_hciconfig_buses(self) -> None:
        sample = """\
hci0:\tType: Primary  Bus: UART
\tBD Address: 2C:CF:67:12:34:56  ACL MTU: 1021:8  SCO MTU: 64:1
\tUP RUNNING
\tRX bytes:1234 acl:0 sco:0 events:56 errors:0

hci1:\tType: Primary  Bus: USB
\tBD Address: 00:1A:7D:DA:71:13  ACL MTU: 310:10  SCO MTU: 64:8
\tUP RUNNING

hci2:\tType: Primary
\tBD Address: 11:22:33:44:55:66
"""
        buses = parse_hciconfig_buses(sample)
        self.assertEqual(buses, {"hci0": "UART", "hci1": "USB", "hci2": "UNKNOWN"})

    def test_is_hciconfig_hung(self) -> None:
        normal = "hci0:\tType: Primary  Bus: UART\n\tPage timeout: 8192 slots (5120.00 ms)\n"
        self.assertFalse(is_hciconfig_hung(normal, returncode=0))

        hung = "Can't read page timeout on hci0: Connection timed out (110)\n"
        self.assertTrue(is_hciconfig_hung(hung, returncode=1))

        no_dev = "Can't get device info: No such device\n"
        self.assertFalse(is_hciconfig_hung(no_dev, returncode=1))


class TestBluetoothctlParsers(unittest.TestCase):
    def test_strip_ansi_and_controls(self) -> None:
        raw = "\x01\x1b[0;92m\x02[NEW]\x01\x1b[0m\x02 Device c0:ce:78:6c:11:6e Logi K250\r\n"
        self.assertEqual(strip_ansi(raw).strip(), "[NEW] Device c0:ce:78:6c:11:6e Logi K250")

        # Standalone CR prompt overwrite must split into separate lines so info/events never merge
        overwritten = "\x1b[0;94m[bluetoothctl]> \x1b[0m\r          \r\tName: Fintie Keyboard\r\n"
        info = parse_bluetoothctl_info("CB:0D:23:8C:C0:BC", overwritten)
        self.assertEqual(info.name, "Fintie Keyboard")

    def test_parse_bluetoothctl_devices(self) -> None:
        sample = """\
\x1b[0;94m[bluetooth]\x1b[0m# devices
Device c0:ce:78:6c:11:6e Logi K250
Device CB:0D:23:8C:C0:BC Fintie Keyboard
Device 13:08:AC:00:02:3D SC-Mouse1585
Device AA:BB:CC:DD:EE:FF
[CHG] Device CB:0D:23:8C:C0:BC RSSI: -56
[DEL] Device 11:22:33:44:55:66 Gone Device
\x1b[0;94m[bluetooth]\x1b[0m# Device 77:AB:DA:FA:90:36 FS-TWSGKDA03
"""
        parsed = parse_bluetoothctl_devices(sample)
        self.assertEqual(
            parsed,
            [
                ("C0:CE:78:6C:11:6E", "Logi K250"),
                ("CB:0D:23:8C:C0:BC", "Fintie Keyboard"),
                ("13:08:AC:00:02:3D", "SC-Mouse1585"),
                ("AA:BB:CC:DD:EE:FF", "AA:BB:CC:DD:EE:FF"),
                ("77:AB:DA:FA:90:36", "FS-TWSGKDA03"),
            ],
        )

    def test_parse_bluetoothctl_info_fintie_keyboard(self) -> None:
        sample = """\
Device CB:0D:23:8C:C0:BC (random)
\tName: Fintie Keyboard
\tAlias: Fintie Keyboard
\tAppearance: 0x03c1 (961)
\tIcon: input-keyboard
\tPaired: yes
\tBonded: yes
\tTrusted: yes
\tBlocked: no
\tConnected: yes
\tWakeAllowed: yes
\tLegacyPairing: no
\tUUID: Human Interface Device    (00001812-0000-1000-8000-00805f9b34fb)
\tModalias: bluetooth:v0171p0422d0004
\tRSSI: 0xffffffc8 (-56)
"""
        info = parse_bluetoothctl_info("cb:0d:23:8c:c0:bc", sample)
        self.assertEqual(info.mac, "CB:0D:23:8C:C0:BC")
        self.assertEqual(info.name, "Fintie Keyboard")
        self.assertEqual(info.kind, "KB")
        self.assertTrue(info.paired)
        self.assertTrue(info.bonded)
        self.assertTrue(info.trusted)
        self.assertTrue(info.connected)
        self.assertEqual(info.rssi, -56)

    def test_parse_bluetoothctl_info_appearance_only_and_mouse_and_generic(self) -> None:
        kb_by_appearance = """\
Device C0:CE:78:6C:11:6E (random)
\tAlias: Logi K250
\tAppearance: 0x03C1 (961)
\tPaired: yes
\tBonded: yes
\tTrusted: yes
\tConnected: no
"""
        kb = parse_bluetoothctl_info("C0:CE:78:6C:11:6E", kb_by_appearance)
        self.assertEqual(kb.name, "Logi K250")
        self.assertEqual(kb.kind, "KB")
        self.assertTrue(kb.paired)
        self.assertFalse(kb.connected)
        self.assertIsNone(kb.rssi)

        mouse_sample = """\
Device 13:08:AC:00:02:3D (random)
\tName: SC-Mouse1585
\tAppearance: 0x03c2 (962)
\tIcon: input-mouse
\tPaired: yes
\tTrusted: yes
\tConnected: yes
\tRSSI: -64
"""
        ms = parse_bluetoothctl_info("13:08:AC:00:02:3D", mouse_sample)
        self.assertEqual(ms.kind, "MS")
        self.assertEqual(ms.rssi, -64)

        headset_sample = """\
Device AF:C4:15:75:4A:41 (public)
\tName: DAISO_TWS005
\tIcon: audio-headset
\tPaired: yes
\tBonded: yes
\tTrusted: no
\tConnected: yes
"""
        bt = parse_bluetoothctl_info("AF:C4:15:75:4A:41", headset_sample)
        self.assertEqual(bt.kind, "BT")
        self.assertFalse(bt.trusted)

        missing = parse_bluetoothctl_info("11:22:33:44:55:66", "Device 11:22:33:44:55:66 not available\n")
        self.assertEqual(missing.name, "11:22:33:44:55:66")
        self.assertEqual(missing.kind, "BT")
        self.assertFalse(missing.paired)

    def test_classify_device_kind(self) -> None:
        self.assertEqual(classify_device_kind("input-keyboard", None), "KB")
        self.assertEqual(classify_device_kind(None, "0x03c1 (961)"), "KB")
        self.assertEqual(classify_device_kind("input-mouse", None), "MS")
        self.assertEqual(classify_device_kind(None, "0x03c2"), "MS")
        self.assertEqual(classify_device_kind("audio-card", "0x0000"), "BT")

    def test_parse_scan_line_events(self) -> None:
        ev_new = parse_scan_line("\x1b[0;92m[NEW]\x1b[0m Device c0:ce:78:6c:11:6e Logi K250\r")
        self.assertIsNotNone(ev_new)
        assert ev_new is not None
        self.assertEqual(ev_new.action, "NEW")
        self.assertEqual(ev_new.mac, "C0:CE:78:6C:11:6E")
        self.assertEqual(ev_new.name, "Logi K250")

        ev_rssi_hex = parse_scan_line("[CHG] Device CB:0D:23:8C:C0:BC RSSI: 0xffffffc8 (-56)")
        assert ev_rssi_hex is not None
        self.assertEqual(ev_rssi_hex.action, "CHG")
        self.assertEqual(ev_rssi_hex.rssi, -56)

        ev_rssi_dec = parse_scan_line("[CHG] Device 13:08:AC:00:02:3D RSSI: -72")
        assert ev_rssi_dec is not None
        self.assertEqual(ev_rssi_dec.rssi, -72)

        ev_name = parse_scan_line("[CHG] Device 13:08:AC:00:02:3D Name: SC-Mouse1585")
        assert ev_name is not None
        self.assertEqual(ev_name.name, "SC-Mouse1585")

        ev_icon = parse_scan_line("[CHG] Device CB:0D:23:8C:C0:BC Icon: input-keyboard")
        assert ev_icon is not None
        self.assertEqual(ev_icon.icon, "input-keyboard")

        ev_app = parse_scan_line("[CHG] Device CB:0D:23:8C:C0:BC Appearance: 0x03c1 (961)")
        assert ev_app is not None
        self.assertEqual(ev_app.appearance, "0x03c1 (961)")

        ev_conn = parse_scan_line("[CHG] Device CB:0D:23:8C:C0:BC Connected: yes")
        assert ev_conn is not None
        self.assertTrue(ev_conn.connected)

        ev_del = parse_scan_line("\x1b[0;91m[DEL]\x1b[0m Device CB:0D:23:8C:C0:BC Fintie Keyboard")
        assert ev_del is not None
        self.assertEqual(ev_del.action, "DEL")
        self.assertEqual(ev_del.mac, "CB:0D:23:8C:C0:BC")
        self.assertEqual(ev_del.name, "Fintie Keyboard")

        self.assertIsNone(parse_scan_line("[CHG] Controller 2C:CF:67:12:34:56 Discovering: no"))
        self.assertIsNone(parse_scan_line("Agent registered"))
        self.assertIsNone(parse_scan_line(""))


class TestDmesgErrorDetector(unittest.TestCase):
    def test_detect_smp_0x0e(self) -> None:
        log = "[  142.810231] Bluetooth: hci0: unexpected SMP command 0x0e from C0:CE:78:6C:11:6D\n"
        msg = detect_dmesg_bt_error(log)
        self.assertIsNotNone(msg)
        assert msg is not None
        self.assertIn("0x0e", msg)
        self.assertLessEqual(len(msg), 45)
        self.assertTrue(msg.isascii())

    def test_detect_hci_hang_variants(self) -> None:
        samples = [
            "[  512.100001] Bluetooth: hci0: command 0x0408 tx timeout",
            "[  513.200002] Bluetooth: hci0: link tx timeout",
            "[  514.300003] Bluetooth: hci0: killing stalled connection 77:ab:da:fa:90:36",
            "[  520.400004] Bluetooth: hci0: Opcode 0x200c failed: -110",
            "[  525.500005] Bluetooth: hci0: Opcode 0x0401 failed: -110",
        ]
        for s in samples:
            msg = detect_dmesg_bt_error(s)
            self.assertIsNotNone(msg, f"Failed to detect: {s}")
            assert msg is not None
            self.assertIn("Reset BT", msg)
            self.assertLessEqual(len(msg), 45)
            self.assertTrue(msg.isascii())

    def test_detect_other_known_errors_and_newest_wins(self) -> None:
        self.assertIn("0x04", detect_dmesg_bt_error("HCI Status: Page Timeout (0x04)") or "")
        self.assertIn("Auth", detect_dmesg_bt_error("org.bluez.Error.AuthenticationCanceled") or "")
        self.assertIn("0x08", detect_dmesg_bt_error("Reason: Connection Timeout (0x08)") or "")
        self.assertIn("110", detect_dmesg_bt_error("AVDTP Start: Connection timed out (110)") or "")

        combined = "\n".join(
            [
                "[  100.0] Bluetooth: hci0: unexpected SMP command 0x0e from C0:CE:78:6C:11:6D",
                "[  200.0] Bluetooth: hci0: Opcode 0x200c failed: -110",
            ]
        )
        newest = detect_dmesg_bt_error(combined)
        assert newest is not None
        self.assertIn("-110", newest)

    def test_normal_dmesg_returns_none(self) -> None:
        normal = """\
[   12.345678] Bluetooth: Core ver 2.22
[   13.456789] input: Logi K250 Keyboard as /devices/virtual/misc/uhid/0005:046D:B397.0001/input/input6
[   14.567890] hid-generic 0005:0171:0422.0002: input,hidraw1: BLUETOOTH HID v0.04 Keyboard [Fintie Keyboard]
"""
        self.assertIsNone(detect_dmesg_bt_error(normal))

    def test_detect_dmesg_scopes_to_adapter_and_ignores_pre_reset_errors(self) -> None:
        log = "\n".join(
            [
                "[17900.0] Bluetooth: hci0: command 0x0408 tx timeout",
                "[17901.0] Bluetooth: hci0: Opcode 0x200c failed: -110",
                "[18020.3] Bluetooth: hci0: UART 4343A2 wlbga_BU Murata Type-1YN",
                "[18246.5] Bluetooth: hci1: RTL: fw version 0xdfc6d922",
            ]
        )
        # hci0 error occurred BEFORE hci0 reset -> cleared
        self.assertIsNone(detect_dmesg_bt_error(log, adapter_name="hci0"))
        # hci0 error must NOT leak onto healthy hci1
        self.assertIsNone(detect_dmesg_bt_error(log, adapter_name="hci1"))

        log_after = log + "\n[18300.0] Bluetooth: hci0: unexpected SMP command 0x0e from C0:CE:78:6C:11:70\n"
        self.assertIn("0x0e", detect_dmesg_bt_error(log_after, adapter_name="hci0") or "")
        self.assertIsNone(detect_dmesg_bt_error(log_after, adapter_name="hci1"))


if __name__ == "__main__":
    unittest.main()
