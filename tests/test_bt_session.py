"""Unit tests for babyblue.bt_system and babyblue.bt_session."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from babyblue import bt_system
from babyblue.bt_session import BluetoothSession, pair_and_connect_with_fallback
from babyblue.bt_system import CommandResult
from babyblue.models import AdapterState


class FakePtyTransport:
    """In-memory mock PTY transport simulating `bluetoothctl --agent NoInputNoOutput`."""

    def __init__(
        self,
        initial_output: list[str],
        responder: Callable[[str], list[str]],
    ) -> None:
        self._queue: list[str] = list(initial_output)
        self._responder = responder
        self.sent_commands: list[str] = []
        self.started = False
        self.closed = False

    def start(self) -> None:
        self.started = True

    def write_line(self, command: str) -> None:
        self.sent_commands.append(command)
        responses = self._responder(command)
        self._queue.extend(responses)

    def read_available(self, timeout: float) -> str:
        if not self._queue:
            return ""
        return self._queue.pop(0)

    def is_alive(self) -> bool:
        return self.started and not self.closed

    def close(self) -> None:
        self.closed = True


class FakeClock:
    def __init__(self, step: float = 0.05) -> None:
        self.now = 0.0
        self.step = step

    def __call__(self) -> float:
        val = self.now
        self.now += self.step
        return val


class TestBtSystem(unittest.TestCase):
    def test_list_adapters_combines_bus_hang_and_dmesg(self) -> None:
        def runner(args: list[str], timeout: float) -> CommandResult:
            cmd = " ".join(args)
            if cmd == "sudo -n btmgmt info":
                return CommandResult(
                    0,
                    """\
Index list with 2 items
hci0:\tPrimary controller
\taddr 02:00:00:AA:BB:01 version 13 manufacturer 15 class 0x6c0000
\tcurrent settings: powered bondable ssp br/edr le secure-conn
hci1:\tPrimary controller
\taddr 02:00:00:00:00:02 version 10 manufacturer 10 class 0x000000
\tcurrent settings: powered bondable ssp br/edr le
""",
                    "",
                )
            if cmd == "hciconfig -a":
                return CommandResult(
                    0,
                    "hci0:\tType: Primary  Bus: UART\nhci1:\tType: Primary  Bus: USB\n",
                    "",
                )
            if cmd == "hciconfig hci0 pageto":
                return CommandResult(1, "", "Can't read page timeout on hci0: Connection timed out (110)\n")
            if cmd == "hciconfig hci1 pageto":
                return CommandResult(0, "hci1:\tPage timeout: 8192 slots (5120.00 ms)\n", "")
            if cmd == "dmesg":
                return CommandResult(
                    0,
                    "[ 10.0] Bluetooth: hci0: command 0x0408 tx timeout\n"
                    "[ 11.0] Bluetooth: hci1: unexpected SMP command 0x0e from 02:22:33:44:BB:01\n",
                    "",
                )
            return CommandResult(1, "", "unexpected")

        adapters = bt_system.list_adapters(runner=runner)
        self.assertEqual(len(adapters), 2)
        self.assertEqual(adapters[0].bus, "UART")
        self.assertTrue(adapters[0].hung)
        self.assertIn("Reset BT", adapters[0].error_hint)
        self.assertEqual(adapters[1].bus, "USB")
        self.assertFalse(adapters[1].hung)
        self.assertFalse(adapters[1].secure_conn)
        self.assertIn("0x0e", adapters[1].error_hint)

    def test_set_secure_connections_sequence_and_sudo_guard(self) -> None:
        calls: list[list[str]] = []

        def ok_runner(args: list[str], timeout: float) -> CommandResult:
            calls.append(args)
            return CommandResult(0, "ok\n", "")

        ok, msg = bt_system.set_secure_connections(False, index=1, runner=ok_runner, sleep_fn=lambda _: None)
        self.assertTrue(ok)
        self.assertEqual(msg, "SC:OFF")
        self.assertEqual(
            calls,
            [
                ["sudo", "-n", "true"],
                ["sudo", "-n", "btmgmt", "--index", "1", "power", "off"],
                ["sudo", "-n", "btmgmt", "--index", "1", "sc", "off"],
                ["sudo", "-n", "btmgmt", "--index", "1", "power", "on"],
            ],
        )

        # Without NOPASSWD sudo, must abort before calling btmgmt
        denied_calls: list[list[str]] = []

        def denied_runner(args: list[str], timeout: float) -> CommandResult:
            denied_calls.append(args)
            return CommandResult(1, "", "sudo: a password is required")

        ok2, msg2 = bt_system.set_secure_connections(False, index=0, runner=denied_runner, sleep_fn=lambda _: None)
        self.assertFalse(ok2)
        self.assertIn("NOPASSWD", msg2)
        self.assertEqual(denied_calls, [["sudo", "-n", "true"]])

    def test_ensure_sc_on_guard_restores_only_non_hung_sc_off_controllers(self) -> None:
        calls: list[list[str]] = []

        def runner(args: list[str], timeout: float) -> CommandResult:
            calls.append(args)
            cmd = " ".join(args)
            if cmd == "sudo -n btmgmt info":
                return CommandResult(
                    0,
                    """\
Index list with 2 items
hci0:\tPrimary controller
\taddr 02:00:00:AA:BB:01 version 13 manufacturer 15 class 0x6c0000
\tcurrent settings: powered bondable ssp br/edr le
hci1:\tPrimary controller
\taddr 02:00:00:00:00:02 version 10 manufacturer 10 class 0x000000
\tcurrent settings: powered bondable ssp br/edr le secure-conn
""",
                    "",
                )
            if cmd == "hciconfig -a":
                return CommandResult(0, "hci0:\tType: Primary  Bus: UART\nhci1:\tType: Primary  Bus: USB\n", "")
            if cmd.startswith("hciconfig hci"):
                return CommandResult(0, "Page timeout: 8192 slots\n", "")
            return CommandResult(0, "", "")

        msg = bt_system.ensure_sc_on_guard(runner=runner)
        self.assertEqual(msg, "Restored SC:ON (hci0)")
        self.assertIn(["sudo", "-n", "btmgmt", "--index", "0", "sc", "on"], calls)
        self.assertNotIn(["sudo", "-n", "btmgmt", "--index", "1", "sc", "on"], calls)

    def test_reset_controller_selects_driver_by_bus(self) -> None:
        for bus, expected_mod in [("UART", "hci_uart"), ("USB", "btusb")]:
            calls: list[list[str]] = []
            progress: list[str] = []
            sleeps: list[float] = []

            def runner(args: list[str], timeout: float) -> CommandResult:
                calls.append(args)
                cmd = " ".join(args)
                if cmd == "sudo -n btmgmt info":
                    return CommandResult(
                        0,
                        "hci0:\tPrimary controller\n\taddr 02:00:00:AA:BB:01\n\tcurrent settings: powered secure-conn\n",
                        "",
                    )
                if cmd == "hciconfig -a":
                    return CommandResult(0, f"hci0:\tType: Primary  Bus: {bus}\n", "")
                if cmd == "hciconfig hci0 pageto":
                    return CommandResult(0, "Page timeout: 8192 slots\n", "")
                return CommandResult(0, "", "")

            res = bt_system.reset_controller(
                bus,
                progress_cb=progress.append,
                runner=runner,
                sleep_fn=sleeps.append,
            )
            self.assertTrue(res.ok)
            self.assertIn(expected_mod, res.message)
            self.assertIn(["sudo", "-n", "modprobe", "-r", expected_mod], calls)
            self.assertIn(["sudo", "-n", "modprobe", expected_mod], calls)
            self.assertIn(["sudo", "-n", "systemctl", "restart", "bluetooth.service"], calls)
            self.assertEqual(sleeps, [2.0, 3.0, 2.0])
            self.assertGreaterEqual(len(progress), 4)


class TestBluetoothSessionAndFallback(unittest.TestCase):
    def test_open_waits_for_agent_registered_and_never_sends_agent_off(self) -> None:
        def responder(cmd: str) -> list[str]:
            if cmd == "default-agent":
                return ["Default agent request successful\n[bluetooth]# "]
            if cmd.startswith("select "):
                mac = cmd.split()[1]
                return [f"Controller {mac} cardputerzero [default]\n[bluetooth]# "]
            return ["[bluetooth]# "]

        transport = FakePtyTransport(["Agent registered\n[bluetooth]# "], responder)
        session = BluetoothSession(
            adapter_mac="02:00:00:AA:BB:01",
            transport_factory=lambda: transport,
            sleep_fn=lambda _: None,
            clock_fn=FakeClock(),
        )
        self.assertTrue(session.open())
        self.assertNotIn("agent off", transport.sent_commands)
        self.assertEqual(transport.sent_commands[0], "default-agent")
        self.assertEqual(transport.sent_commands[1], "select 02:00:00:AA:BB:01")
        session.close()

    def test_select_controller_returns_promptly_on_bluez582_gt_prompt(self) -> None:
        # BlueZ 5.82 uses `[bluetoothctl]> ` and emits no Controller line when already selected.
        clock = FakeClock(step=0.05)

        def responder(cmd: str) -> list[str]:
            if cmd == "default-agent":
                return ["Default agent request successful\n[bluetoothctl]> "]
            if cmd.startswith("select "):
                return ["select 02:00:00:00:00:10\r\n\x1b[0;94m[bluetoothctl]> \x1b[0m"]
            return ["[bluetoothctl]> "]

        transport = FakePtyTransport(["Agent registered\r\n\x1b[0;94m[bluetoothctl]> \x1b[0m"], responder)
        session = BluetoothSession(
            adapter_mac="02:00:00:00:00:10",
            transport_factory=lambda: transport,
            sleep_fn=lambda _: None,
            clock_fn=clock,
        )
        self.assertTrue(session.open())
        t_before = clock.now
        self.assertTrue(session.select_controller("02:00:00:00:00:10"))
        # Must complete on prompt match rather than stalling until the 2.5s timeout
        self.assertLess(clock.now - t_before, 0.5)
        session.close()

    def test_standard_pair_trust_connect_order_and_select_controller(self) -> None:
        def responder(cmd: str) -> list[str]:
            if cmd == "default-agent":
                return ["Default agent request successful\n[bluetooth]# "]
            if cmd.startswith("select "):
                return [f"Controller {cmd.split()[1]} [default]\n[bluetooth]# "]
            if cmd == "pair 02:11:22:33:AA:01":
                return ["Attempting to pair with 02:11:22:33:AA:01\n", "Pairing successful\n[bluetooth]# "]
            if cmd == "trust 02:11:22:33:AA:01":
                return ["Changing 02:11:22:33:AA:01 trust succeeded\n[bluetooth]# "]
            if cmd == "connect 02:11:22:33:AA:01":
                return ["Attempting to connect to 02:11:22:33:AA:01\n", "Connection successful\n[bluetooth]# "]
            return ["[bluetooth]# "]

        transport = FakePtyTransport(["Agent registered\n[bluetooth]# "], responder)
        adapter = AdapterState(
            index=0,
            name="hci0",
            bus="UART",
            powered=True,
            secure_conn=True,
            address="02:00:00:AA:BB:01",
        )
        btmgmt_calls: list[list[str]] = []

        def runner(args: list[str], timeout: float) -> CommandResult:
            btmgmt_calls.append(args)
            return CommandResult(0, "", "")

        session = BluetoothSession(
            adapter_mac=adapter.address,
            transport_factory=lambda: transport,
            sleep_fn=lambda _: None,
            clock_fn=FakeClock(),
        )
        res = pair_and_connect_with_fallback(
            adapter,
            "02:11:22:33:AA:01",
            device_name="Sample BLE Keyboard",
            session=session,
            runner=runner,
            sleep_fn=lambda _: None,
            settle_seconds=0.0,
        )
        session.close()

        self.assertTrue(res.ok)
        self.assertFalse(res.used_sc_fallback)
        self.assertEqual(btmgmt_calls, [])

        cmds = transport.sent_commands
        pair_idx = cmds.index("pair 02:11:22:33:AA:01")
        trust_idx = cmds.index("trust 02:11:22:33:AA:01")
        conn_idx = cmds.index("connect 02:11:22:33:AA:01")
        # Guarantee pair precedes trust, and trust precedes connect
        self.assertLess(pair_idx, trust_idx)
        self.assertLess(trust_idx, conn_idx)
        # Guarantee select <adapter_mac> precedes each operation
        self.assertEqual(cmds[pair_idx - 1], "select 02:00:00:AA:BB:01")
        self.assertEqual(cmds[trust_idx - 1], "select 02:00:00:AA:BB:01")
        self.assertEqual(cmds[conn_idx - 1], "select 02:00:00:AA:BB:01")

    def test_cache_expired_triggers_rescan_discovering_no_and_retry(self) -> None:
        sleeps: list[float] = []
        pair_attempts = {"count": 0}

        def responder(cmd: str) -> list[str]:
            if cmd == "default-agent":
                return ["Default agent request successful\n[bluetooth]# "]
            if cmd.startswith("select "):
                return [f"Controller {cmd.split()[1]} [default]\n[bluetooth]# "]
            if cmd == "pair 02:11:22:33:AA:01":
                pair_attempts["count"] += 1
                if pair_attempts["count"] == 1:
                    return ["Device 02:11:22:33:AA:01 not available\n[bluetooth]# "]
                return ["Pairing successful\n[bluetooth]# "]
            if cmd == "scan le":
                return [
                    "Discovery started\n",
                    "[NEW] Device 02:11:22:33:AA:01 Sample BLE Keyboard\n",
                ]
            if cmd == "scan off":
                return ["[CHG] Controller 02:00:00:AA:BB:01 Discovering: no\nDiscovery stopped\n[bluetooth]# "]
            return ["[bluetooth]# "]

        transport = FakePtyTransport(["Agent registered\n[bluetooth]# "], responder)
        session = BluetoothSession(
            adapter_mac="02:00:00:AA:BB:01",
            transport_factory=lambda: transport,
            sleep_fn=sleeps.append,
            clock_fn=FakeClock(),
        )
        session.open()
        res, final_mac = session.pair_single(
            "02:11:22:33:AA:01",
            device_name="Sample BLE Keyboard",
            scan_mode="le",
            settle_seconds=0.8,
        )
        session.close()

        self.assertTrue(res.ok)
        self.assertEqual(final_mac, "02:11:22:33:AA:01")
        self.assertEqual(pair_attempts["count"], 2)
        self.assertIn("scan le", transport.sent_commands)
        self.assertIn("scan off", transport.sent_commands)
        self.assertEqual(sleeps, [0.8])
        # Ensure second pair happens strictly after scan off
        scan_off_idx = transport.sent_commands.index("scan off")
        second_pair_idx = len(transport.sent_commands) - 1 - transport.sent_commands[::-1].index("pair 02:11:22:33:AA:01")
        self.assertGreater(second_pair_idx, scan_off_idx)

    def test_auto_sc_off_fallback_variable_mac_and_sc_on_restore(self) -> None:
        # Simulate Fallback KB: fails on SC:ON with AuthenticationCanceled, then advertises with changed MAC (BB:02)
        phase_a_transport = FakePtyTransport(
            ["Agent registered\n[bluetooth]# "],
            lambda cmd: (
                ["Default agent request successful\n[bluetooth]# "]
                if cmd == "default-agent"
                else [f"Controller {cmd.split()[1]} [default]\n[bluetooth]# "]
                if cmd.startswith("select ")
                else ["Failed to pair: org.bluez.Error.AuthenticationCanceled\n[bluetooth]# "]
                if cmd.startswith("pair ")
                else ["[bluetooth]# "]
            ),
        )

        phase_b_transport = FakePtyTransport(
            ["Agent registered\n[bluetooth]# "],
            lambda cmd: (
                ["Default agent request successful\n[bluetooth]# "]
                if cmd == "default-agent"
                else [f"Controller {cmd.split()[1]} [default]\n[bluetooth]# "]
                if cmd.startswith("select ")
                else ["Discovery started\n", "[NEW] Device 02:22:33:44:BB:02 Fallback KB\n"]
                if cmd == "scan le"
                else ["[CHG] Controller 02:00:00:AA:BB:01 Discovering: no\n[bluetooth]# "]
                if cmd == "scan off"
                else ["Pairing successful\n[bluetooth]# "]
                if cmd == "pair 02:22:33:44:BB:02"
                else ["Changing 02:22:33:44:BB:02 trust succeeded\n[bluetooth]# "]
                if cmd == "trust 02:22:33:44:BB:02"
                else ["Connection successful\n[bluetooth]# "]
                if cmd == "connect 02:22:33:44:BB:02"
                else ["[bluetooth]# "]
            ),
        )

        post_sync_transport = FakePtyTransport(
            ["Agent registered\n[bluetooth]# "],
            lambda cmd: (
                ["Default agent request successful\n[bluetooth]# "]
                if cmd == "default-agent"
                else [f"Controller {cmd.split()[1]} [default]\n[bluetooth]# "]
                if cmd.startswith("select ")
                else ["Connection successful\n[bluetooth]# "]
                if cmd == "connect 02:22:33:44:BB:02"
                else ["[bluetooth]# "]
            ),
        )

        transports = [phase_a_transport, phase_b_transport, post_sync_transport]
        created_idx = {"i": 0}

        def session_factory(addr: str) -> BluetoothSession:
            tr = transports[created_idx["i"]]
            created_idx["i"] += 1
            return BluetoothSession(
                adapter_mac=addr,
                transport_factory=lambda t=tr: t,
                sleep_fn=lambda _: None,
                clock_fn=FakeClock(),
            )

        sys_calls: list[list[str]] = []

        def runner(args: list[str], timeout: float) -> CommandResult:
            sys_calls.append(args)
            if args == ["dmesg"]:
                return CommandResult(
                    0,
                    "[ 142.8] Bluetooth: hci0: unexpected SMP command 0x0e from 02:22:33:44:BB:01\n",
                    "",
                )
            return CommandResult(0, "", "")

        adapter = AdapterState(
            index=0,
            name="hci0",
            bus="UART",
            powered=True,
            secure_conn=True,
            address="02:00:00:AA:BB:01",
        )
        progress: list[str] = []

        res = pair_and_connect_with_fallback(
            adapter,
            "02:22:33:44:BB:01",
            device_name="Fallback KB",
            session_factory=session_factory,
            progress_cb=progress.append,
            runner=runner,
            sleep_fn=lambda _: None,
            settle_seconds=0.0,
        )

        self.assertTrue(res.ok)
        self.assertTrue(res.used_sc_fallback)
        self.assertIn("Paired & Connected (SC:ON)", res.message)
        # Verify SC:OFF -> SC:ON restore -> bluetooth.service restart order
        sc_off_idx = sys_calls.index(["sudo", "-n", "btmgmt", "--index", "0", "sc", "off"])
        sc_on_idx = sys_calls.index(["sudo", "-n", "btmgmt", "--index", "0", "sc", "on"])
        restart_idx = sys_calls.index(["sudo", "-n", "systemctl", "restart", "bluetooth.service"])
        self.assertLess(sc_off_idx, sc_on_idx)
        self.assertLess(sc_on_idx, restart_idx)
        # Verify Phase B tracked changed MAC BB:02, ran pair -> trust, and deferred connect until after sync
        b_cmds = phase_b_transport.sent_commands
        self.assertLess(b_cmds.index("pair 02:22:33:44:BB:02"), b_cmds.index("trust 02:22:33:44:BB:02"))
        self.assertNotIn("connect 02:22:33:44:BB:02", b_cmds)
        self.assertIn("connect 02:22:33:44:BB:02", post_sync_transport.sent_commands)

    def test_sc_on_always_restored_even_when_fallback_raises_exception(self) -> None:
        phase_a_transport = FakePtyTransport(
            ["Agent registered\n[bluetooth]# "],
            lambda cmd: (
                ["Default agent request successful\n[bluetooth]# "]
                if cmd == "default-agent"
                else [f"Controller {cmd.split()[1]} [default]\n[bluetooth]# "]
                if cmd.startswith("select ")
                else ["Failed to pair: org.bluez.Error.AuthenticationFailed\n[bluetooth]# "]
                if cmd.startswith("pair ")
                else ["[bluetooth]# "]
            ),
        )

        class ExplodingTransport(FakePtyTransport):
            def start(self) -> None:
                raise RuntimeError("Simulated PTY crash")

        call_count = {"n": 0}

        def session_factory(addr: str) -> BluetoothSession:
            call_count["n"] += 1
            if call_count["n"] == 1:
                return BluetoothSession(
                    adapter_mac=addr,
                    transport_factory=lambda: phase_a_transport,
                    sleep_fn=lambda _: None,
                    clock_fn=FakeClock(),
                )
            return BluetoothSession(
                adapter_mac=addr,
                transport_factory=lambda: ExplodingTransport([], lambda _: []),
                sleep_fn=lambda _: None,
                clock_fn=FakeClock(),
            )

        sys_calls: list[list[str]] = []

        def runner(args: list[str], timeout: float) -> CommandResult:
            sys_calls.append(args)
            return CommandResult(0, "", "")

        adapter = AdapterState(
            index=0,
            name="hci0",
            bus="UART",
            powered=True,
            secure_conn=True,
            address="02:00:00:AA:BB:01",
        )

        with self.assertRaises(RuntimeError):
            pair_and_connect_with_fallback(
                adapter,
                "02:22:33:44:BB:01",
                device_name="Fallback KB",
                session_factory=session_factory,
                runner=runner,
                sleep_fn=lambda _: None,
                settle_seconds=0.0,
            )

        # Even on unhandled exception in Phase B, finally MUST have restored SC:ON
        self.assertIn(["sudo", "-n", "btmgmt", "--index", "0", "sc", "off"], sys_calls)
        self.assertIn(["sudo", "-n", "btmgmt", "--index", "0", "sc", "on"], sys_calls)

    def test_list_paired_devices_and_device_actions(self) -> None:
        def responder(cmd: str) -> list[str]:
            if cmd == "default-agent":
                return ["Default agent request successful\n[bluetooth]# "]
            if cmd.startswith("select "):
                return [f"Controller {cmd.split()[1]} [default]\n[bluetooth]# "]
            if cmd == "devices":
                return [
                    "Device 02:22:33:44:BB:02 Fallback KB\n"
                    "Device 02:11:22:33:AA:01 Sample BLE Keyboard\n"
                    "Device 99:88:77:66:55:44 Unpaired Beacon\n"
                    "[bluetooth]# "
                ]
            if cmd == "info 02:22:33:44:BB:02":
                return [
                    "Device 02:22:33:44:BB:02 (random)\n"
                    "\tName: Fallback KB\n"
                    "\tIcon: input-keyboard\n"
                    "\tPaired: yes\n"
                    "\tBonded: yes\n"
                    "\tTrusted: yes\n"
                    "\tConnected: no\n"
                    "[bluetooth]# "
                ]
            if cmd == "info 02:11:22:33:AA:01":
                return [
                    "Device 02:11:22:33:AA:01 (random)\n"
                    "\tName: Sample BLE Keyboard\n"
                    "\tIcon: input-keyboard\n"
                    "\tPaired: yes\n"
                    "\tBonded: yes\n"
                    "\tTrusted: yes\n"
                    "\tConnected: yes\n"
                    "[bluetooth]# "
                ]
            if cmd == "info 99:88:77:66:55:44":
                return [
                    "Device 99:88:77:66:55:44 (random)\n"
                    "\tName: Unpaired Beacon\n"
                    "\tPaired: no\n"
                    "\tConnected: no\n"
                    "[bluetooth]# "
                ]
            if cmd == "disconnect 02:11:22:33:AA:01":
                return ["Successful disconnected\n[bluetooth]# "]
            if cmd == "remove 02:22:33:44:BB:02":
                return ["Device has been removed\n[bluetooth]# "]
            return ["[bluetooth]# "]

        transport = FakePtyTransport(["Agent registered\n[bluetooth]# "], responder)
        session = BluetoothSession(
            adapter_mac="02:00:00:AA:BB:01",
            transport_factory=lambda: transport,
            sleep_fn=lambda _: None,
            clock_fn=FakeClock(),
        )
        paired = session.list_paired_devices()
        self.assertEqual([d.mac for d in paired], ["02:11:22:33:AA:01", "02:22:33:44:BB:02"])
        self.assertTrue(paired[0].connected)
        self.assertEqual(paired[0].kind, "KB")

        disc = session.disconnect("02:11:22:33:AA:01")
        self.assertTrue(disc.ok)
        rem = session.remove("02:22:33:44:BB:02")
        self.assertTrue(rem.ok)
        session.close()

    def test_stop_scan_waits_for_discovering_no_after_discovery_stopped(self) -> None:
        reads = {"after_stop": 0}

        def responder(cmd: str) -> list[str]:
            if cmd == "default-agent":
                return [
                    "default-agent\r\n\x1b[0;94m[bluetoothctl]> \x1b[0m",
                    "\r   \rDefault agent request successful\r\n\x1b[0;94m[bluetoothctl]> \x1b[0m",
                ]
            if cmd.startswith("select "):
                return ["select 02:00:00:00:00:10\r\n[bluetoothctl]> "]
            if cmd == "scan off":
                return [
                    "scan off\r\nDiscovery stopped\r\n[bluetoothctl]> ",
                    "[CHG] Controller 02:00:00:00:00:10 Discovering: no\r\n[bluetoothctl]> ",
                ]
            return ["[bluetoothctl]> "]

        transport = FakePtyTransport(["Agent registered\r\n[bluetoothctl]> "], responder)
        sleeps: list[float] = []
        session = BluetoothSession(
            adapter_mac="02:00:00:00:00:10",
            transport_factory=lambda: transport,
            sleep_fn=sleeps.append,
            clock_fn=FakeClock(),
        )
        self.assertTrue(session.open())
        # Both chunks of default-agent response must have been consumed before select
        self.assertEqual(transport.sent_commands[:2], ["default-agent", "select 02:00:00:00:00:10"])
        self.assertTrue(session.stop_scan(settle_seconds=0.8))
        # Both Discovery stopped AND Discovering: no chunks must have been consumed
        self.assertEqual(transport._queue, [])
        self.assertEqual(sleeps, [0.8])
        session.close()

    def test_pair_auto_responds_to_authorize_service_and_keeps_start_scan_events(self) -> None:
        def responder(cmd: str) -> list[str]:
            if cmd == "default-agent":
                return ["Default agent request successful\n[bluetoothctl]> "]
            if cmd.startswith("select "):
                return ["[bluetoothctl]> "]
            if cmd == "scan le":
                return [
                    "Discovery started\n[NEW] Device 02:11:22:33:AA:01 Sample BLE Keyboard\n[bluetoothctl]> "
                ]
            if cmd == "scan off":
                return ["Discovery stopped\n[CHG] Controller 02:00:00:00:00:10 Discovering: no\n[bluetoothctl]> "]
            if cmd == "pair 02:11:22:33:AA:01":
                return [
                    "Attempting to pair with 02:11:22:33:AA:01\n",
                    "[agent] Authorize service 00001812-0000-1000-8000-00805f9b34fb (yes/no): ",
                ]
            if cmd == "yes":
                return ["Pairing successful\n[bluetoothctl]> "]
            return ["[bluetoothctl]> "]

        transport = FakePtyTransport(["Agent registered\n[bluetoothctl]> "], responder)
        session = BluetoothSession(
            adapter_mac="02:00:00:00:00:10",
            transport_factory=lambda: transport,
            sleep_fn=lambda _: None,
            clock_fn=FakeClock(),
        )
        session.open()
        # Event arriving in the same chunk as Discovery started must NOT be dropped
        found = session.rescan_for_target(
            "02:11:22:33:AA:01",
            device_name="Sample BLE Keyboard",
            mode="le",
            settle_seconds=0.0,
        )
        self.assertEqual(found, "02:11:22:33:AA:01")

        res, mac = session.pair_single("02:11:22:33:AA:01", allow_rescan=False, settle_seconds=0.0)
        self.assertTrue(res.ok)
        self.assertEqual(mac, "02:11:22:33:AA:01")
        self.assertIn("yes", transport.sent_commands)
        session.close()

    def test_phase_a_external_session_is_closed_before_phase_b_fallback(self) -> None:
        events: list[str] = []

        class TrackingTransport(FakePtyTransport):
            def __init__(self, label: str, initial: list[str], responder: Callable[[str], list[str]]) -> None:
                super().__init__(initial, responder)
                self._label = label

            def start(self) -> None:
                events.append(f"start:{self._label}")
                super().start()

            def close(self) -> None:
                if not self.closed:
                    events.append(f"close:{self._label}")
                super().close()

        tr_a = TrackingTransport(
            "A",
            ["Agent registered\n[bluetoothctl]> "],
            lambda cmd: (
                ["Default agent request successful\n[bluetoothctl]> "]
                if cmd == "default-agent"
                else ["Failed to pair: org.bluez.Error.AuthenticationCanceled\n[bluetoothctl]> "]
                if cmd.startswith("pair ")
                else ["[bluetoothctl]> "]
            ),
        )
        tr_b = TrackingTransport(
            "B",
            ["Agent registered\n[bluetoothctl]> "],
            lambda cmd: (
                ["Default agent request successful\n[bluetoothctl]> "]
                if cmd == "default-agent"
                else ["Discovery started\n[NEW] Device 02:22:33:44:BB:03 Fallback KB\n"]
                if cmd == "scan le"
                else ["[CHG] Controller 02:00:00:00:00:10 Discovering: no\n[bluetoothctl]> "]
                if cmd == "scan off"
                else ["Pairing successful\n[bluetoothctl]> "]
                if cmd == "pair 02:22:33:44:BB:03"
                else ["trust succeeded\n[bluetoothctl]> "]
                if cmd == "trust 02:22:33:44:BB:03"
                else ["Connection successful\n[bluetoothctl]> "]
                if cmd == "connect 02:22:33:44:BB:03"
                else ["[bluetoothctl]> "]
            ),
        )

        ext_session = BluetoothSession(
            adapter_mac="02:00:00:00:00:10",
            transport_factory=lambda: tr_a,
            sleep_fn=lambda _: None,
            clock_fn=FakeClock(),
        )
        ext_session.open()

        def runner(args: list[str], timeout: float) -> CommandResult:
            if "btmgmt" in args:
                events.append("btmgmt:" + " ".join(args[-2:]))
            return CommandResult(0, "", "")

        adapter = AdapterState(
            index=0,
            name="hci0",
            bus="UART",
            powered=True,
            secure_conn=True,
            address="02:00:00:00:00:10",
        )
        tr_c = TrackingTransport(
            "C",
            ["Agent registered\n[bluetoothctl]> "],
            lambda cmd: (
                ["Default agent request successful\n[bluetoothctl]> "]
                if cmd == "default-agent"
                else ["Connection successful\n[bluetoothctl]> "]
                if cmd == "connect 02:22:33:44:BB:03"
                else ["[bluetoothctl]> "]
            ),
        )
        post_transports = [tr_b, tr_c]
        idx = {"n": 0}

        def make_fb_session(addr: str) -> BluetoothSession:
            tr = post_transports[idx["n"]]
            idx["n"] += 1
            return BluetoothSession(
                adapter_mac=addr,
                transport_factory=lambda t=tr: t,
                sleep_fn=lambda _: None,
                clock_fn=FakeClock(),
            )

        res = pair_and_connect_with_fallback(
            adapter,
            "02:22:33:44:BB:03",
            device_name="Fallback KB",
            session=ext_session,
            session_factory=make_fb_session,
            runner=runner,
            sleep_fn=lambda _: None,
            settle_seconds=0.0,
        )
        self.assertTrue(res.ok)
        self.assertTrue(res.used_sc_fallback)
        # Session A MUST close strictly before btmgmt power off and Session B start
        self.assertLess(events.index("close:A"), events.index("btmgmt:power off"))
        self.assertLess(events.index("close:A"), events.index("start:B"))
        self.assertLess(events.index("close:B"), events.index("start:C"))

    def test_disconnect_succeeds_on_connected_no_event(self) -> None:
        def responder(cmd: str) -> list[str]:
            if cmd == "default-agent":
                return ["Default agent request successful\n[bluetoothctl]> "]
            if cmd.startswith("select "):
                return ["[bluetoothctl]> "]
            if cmd == "disconnect 02:22:33:44:BB:04":
                return ["[CHG] Device 02:22:33:44:BB:04 Connected: no\n[bluetoothctl]> "]
            return ["[bluetoothctl]> "]

        transport = FakePtyTransport(["Agent registered\n[bluetoothctl]> "], responder)
        session = BluetoothSession(
            adapter_mac="02:00:00:00:00:10",
            transport_factory=lambda: transport,
            sleep_fn=lambda _: None,
            clock_fn=FakeClock(),
        )
        res = session.disconnect("02:22:33:44:BB:04")
        session.close()
        self.assertTrue(res.ok)
        self.assertEqual(res.message, "Disconnected")

    def test_phase_a_retries_connection_attempt_failed_without_sc_off(self) -> None:
        attempts = {"n": 0}

        def responder(cmd: str) -> list[str]:
            if cmd == "default-agent":
                return ["Default agent request successful\n[bluetoothctl]> "]
            if cmd.startswith("select "):
                return ["[bluetoothctl]> "]
            if cmd == "pair 02:33:44:55:CC:02":
                attempts["n"] += 1
                if attempts["n"] <= 2:
                    return ["Failed to pair: org.bluez.Error.ConnectionAttemptFailed\n[bluetoothctl]> "]
                return ["Pairing successful\n[bluetoothctl]> "]
            if cmd == "trust 02:33:44:55:CC:02":
                return ["Changing 02:33:44:55:CC:02 trust succeeded\n[bluetoothctl]> "]
            if cmd == "connect 02:33:44:55:CC:02":
                return ["Connection successful\n[bluetoothctl]> "]
            return ["[bluetoothctl]> "]

        transport = FakePtyTransport(["Agent registered\n[bluetoothctl]> "], responder)
        sleeps: list[float] = []
        sys_calls: list[list[str]] = []

        adapter = AdapterState(
            index=0,
            name="hci0",
            bus="UART",
            powered=True,
            secure_conn=True,
            address="02:00:00:00:00:10",
        )
        session = BluetoothSession(
            adapter_mac=adapter.address,
            transport_factory=lambda: transport,
            sleep_fn=sleeps.append,
            clock_fn=FakeClock(),
        )
        res = pair_and_connect_with_fallback(
            adapter,
            "02:33:44:55:CC:02",
            device_name="Sample BLE Mouse",
            session=session,
            runner=lambda args, timeout: (sys_calls.append(args), CommandResult(0, "", ""))[1],
            sleep_fn=sleeps.append,
            settle_seconds=0.8,
        )
        session.close()

        self.assertTrue(res.ok)
        self.assertFalse(res.used_sc_fallback)
        self.assertEqual(attempts["n"], 3)
        self.assertEqual(sleeps, [0.8, 0.8])
        self.assertEqual(sys_calls, [])


if __name__ == "__main__":
    unittest.main()
