import tempfile
import unittest
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, redirect_stdout
from io import StringIO
from datetime import datetime
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from command_crawlers.common.runtime import NativeTerminal, parse_args, project_output, unique_output_path


def terminal_args(**overrides):
    values = {
        "transport": "ssh",
        "host": None,
        "port": None,
        "username": None,
        "password": None,
        "key": None,
        "trust_new_host_key": False,
        "device": None,
        "baud": 9600,
        "data_bits": 8,
        "parity": "N",
        "stop_bits": 1,
        "output_dir": "",
        "connect_timeout": 15,
        "read_timeout": 0.1,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


class TerminalStreamTests(unittest.TestCase):
    def setUp(self):
        self.terminal = NativeTerminal(terminal_args())
        self.terminal.connected = True

    def test_pump_appends_multiple_chunks_and_decodes_utf8(self):
        chunks = deque([b"caf\xc3", b"\xa9"])
        self.terminal._read_once = Mock(side_effect=lambda: chunks.popleft() if chunks else b"")
        self.terminal.pause(60)
        self.assertIn("café", self.terminal.text)

    def test_lines_and_ansi_sequences(self):
        self.terminal._buffer = "\x1b[32mSwitch#\x1b[0m\r\nshow version\r\n"
        self.assertEqual(self.terminal.lines, ["Switch#", "show version"])
        self.assertEqual(self.terminal.extract_line(1, 1, 1, 8), "Switch#")

    def test_ssh_sendall_transmits_payload(self):
        channel = Mock()
        self.terminal._channel = channel
        self.terminal.send("show version\r")
        channel.sendall.assert_called_once_with(b"show version\r")
        channel.send.assert_not_called()

    def test_serial_send_uses_write_and_checks_complete_write(self):
        serial_port = Mock()
        serial_port.write.return_value = 4
        self.terminal._serial = serial_port
        self.terminal.send(b"help")
        serial_port.write.assert_called_once_with(b"help")

        serial_port.write.return_value = 1
        with self.assertRaisesRegex(ConnectionError, "complete command"):
            self.terminal.send(b"help")

    def test_disconnected_channel_is_reported(self):
        self.terminal.connected = False
        with self.assertRaisesRegex(ConnectionError, "disconnected"):
            self.terminal.send("help")

    def test_channel_eof_marks_terminal_disconnected(self):
        self.terminal._channel = Mock()
        self.terminal._channel.recv_ready.return_value = True
        self.terminal._channel.recv.return_value = b""
        self.assertEqual(self.terminal._read_once(), b"")
        self.assertFalse(self.terminal.connected)

    def test_received_output_is_displayed_live(self):
        output = StringIO()
        with redirect_stdout(output):
            self.terminal._append_output("Switch#\\r\\n")
        self.assertEqual(output.getvalue(), "Switch#\\r\\n")

    def test_received_output_is_written_to_log(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "nested" / "output.txt"
            self.terminal.log_path = str(path)
            chunks = deque([b"prompt"])
            self.terminal._read_once = Mock(side_effect=lambda: chunks.popleft() if chunks else b"")
            self.terminal.start_log()
            self.terminal.pause(40)
            self.terminal.stop_log()
            self.assertEqual(path.read_text(encoding="utf-8"), "prompt")
            raw_path = path.with_name(f"{path.stem}.raw{path.suffix}")
            self.assertEqual(raw_path.read_text(encoding="utf-8"), "prompt")

    def test_close_releases_channel_client_and_serial_port(self):
        resources = [Mock(), Mock(), Mock()]
        self.terminal._channel, self.terminal._client, self.terminal._serial = resources
        self.terminal.connected = True
        self.terminal.close()
        for resource in resources:
            resource.close.assert_called_once_with()
        self.assertFalse(self.terminal.connected)
        self.terminal.close()
        for resource in resources:
            resource.close.assert_called_once_with()

    def test_close_attempts_all_resources_when_one_fails(self):
        resources = [Mock(), Mock(), Mock()]
        resources[0].close.side_effect = OSError("closed")
        self.terminal._channel, self.terminal._client, self.terminal._serial = resources
        with self.assertRaisesRegex(RuntimeError, "Failed to close"):
            self.terminal.close()
        for resource in resources:
            resource.close.assert_called_once_with()
        self.assertFalse(self.terminal.connected)

    def test_each_config_controls_its_output_root(self):
        first = project_output("vendor", args=terminal_args(output_dir="first"))
        second = project_output("vendor", args=terminal_args(output_dir="second"))
        self.assertNotEqual(first, second)

    def test_serial_is_default_transport_and_ssh_can_be_selected(self):
        with patch.dict("os.environ", {}, clear=True):
            self.assertEqual(parse_args([]).transport, "serial")
            self.assertEqual(parse_args(["--transport", "ssh"]).transport, "ssh")

    def test_transport_environment_variable_overrides_default(self):
        with patch.dict("os.environ", {"CRAWLER_TRANSPORT": "ssh"}, clear=True):
            self.assertEqual(parse_args([]).transport, "ssh")

    def test_parser_supports_serial_settings(self):
        args = parse_args([
            "--transport", "serial", "--device", "COM4", "--baud", "19200",
            "--data-bits", "7", "--parity", "E", "--stop-bits", "2",
        ])
        self.assertEqual(
            (args.transport, args.device, args.baud, args.data_bits, args.parity, args.stop_bits),
            ("serial", "COM4", 19200, 7, "E", 2),
        )

    def test_idle_reports_activity_in_one_interval(self):
        self.terminal._pump = Mock()
        self.assertFalse(self.terminal.wait_for_idle(0.1))
        def receive(_seconds):
            self.terminal._last_rx += 1
        self.terminal._pump.side_effect = receive
        self.assertTrue(self.terminal.wait_for_idle(0.1))

    def test_idle_raises_on_disconnect(self):
        self.terminal._pump = Mock(side_effect=lambda _: setattr(self.terminal, "connected", False))
        with self.assertRaisesRegex(ConnectionError, "disconnected"):
            self.terminal.wait_for_idle(0.1)

    def test_concurrent_output_reservations_preserve_existing_files(self):
        with tempfile.TemporaryDirectory() as directory:
            existing = Path(directory) / "report.txt"
            existing.write_text("original", encoding="utf-8")
            with ThreadPoolExecutor(max_workers=8) as pool:
                paths = list(pool.map(lambda _: unique_output_path(directory, "report.txt"), range(20)))
            self.assertEqual(len(set(paths)), 20)
            self.assertTrue(all(Path(path).is_file() for path in paths))
            self.assertEqual(existing.read_text(encoding="utf-8"), "original")

    def test_ssh_uses_reject_policy_and_closes_after_auth_failure(self):
        class SSHError(Exception):
            pass
        class AuthenticationError(SSHError):
            pass
        class HostKeyError(SSHError):
            pass
        client = Mock()
        client.connect.side_effect = AuthenticationError("bad credentials")
        paramiko = SimpleNamespace(
            SSHClient=Mock(return_value=client),
            RejectPolicy=Mock(return_value="reject"),
            AutoAddPolicy=Mock(return_value="accept"),
            AuthenticationException=AuthenticationError,
            BadHostKeyException=HostKeyError,
            SSHException=SSHError,
        )
        terminal = NativeTerminal(terminal_args(host="host", username="admin", password="secret"))
        with patch.dict("sys.modules", {"paramiko": paramiko}):
            with self.assertRaisesRegex(ConnectionError, "authentication failed"):
                terminal.connect()
        client.set_missing_host_key_policy.assert_called_once_with("reject")
        client.close.assert_called_once_with()
        self.assertFalse(terminal.connected)

    def test_serial_connection_passes_framing_and_timeout_settings(self):
        serial_port = Mock(is_open=True, in_waiting=0)
        serial = SimpleNamespace(Serial=Mock(return_value=serial_port), SerialException=OSError)
        args = terminal_args(transport="serial", device="COM3", baud=19200,
                             data_bits=7, parity="E", stop_bits=2)
        terminal = NativeTerminal(args)
        with patch.dict("sys.modules", {"serial": serial}), patch.object(terminal, "pause"):
            terminal.connect()
        serial.Serial.assert_called_once_with(
            "COM3", 19200, bytesize=7, parity="E", stopbits=2,
            timeout=0.1, write_timeout=5,
        )
        terminal.close()
        serial_port.close.assert_called_once_with()


CRAWLERS = [
    "apc.nmc.help_crawler",
    "extreme.switch_engine.config_help_crawler",
    "extreme.switch_engine.config_mode_crawler",
    "extreme.switch_engine.show_help_crawler",
    "extreme.fabric_engine.baseline_verification_crawler",
    "extreme.fabric_engine.config_help_crawler",
    "extreme.fabric_engine.config_mode_crawler",
    "extreme.fabric_engine.show_help_crawler",
    "ubiquiti.help_collector",
]


class CrawlerIntegrationTests(unittest.TestCase):
    def test_apc_prompt_scan_checks_recent_lines(self):
        module = import_module("command_crawlers.vendors.apc.nmc.help_crawler")
        terminal = NativeTerminal(terminal_args())
        terminal._buffer = "apc>\r\nStartup message"
        self.assertEqual(module.get_prompt(terminal), "apc>")

    def test_all_crawlers_use_per_run_confirmation_and_reserve_output(self):
        class OutputReserved(Exception):
            pass

        with tempfile.TemporaryDirectory() as directory:
            for name in CRAWLERS:
                with self.subTest(crawler=name):
                    module = import_module("command_crawlers.vendors." + name)
                    args = terminal_args(output_dir=directory, yes=True)
                    terminal = Mock(connected=True, logging=False, log_path="")
                    paths = []

                    def reserve(root, filename):
                        paths.append(unique_output_path(root, filename))
                        raise OutputReserved

                    with ExitStack() as stack:
                        stack.enter_context(patch.object(module, "NativeTerminal", return_value=terminal))
                        stack.enter_context(patch.object(module, "get_prompt", return_value="switch#"))
                        if hasattr(module, "clear_command_line"):
                            stack.enter_context(patch.object(module, "clear_command_line"))
                        stack.enter_context(patch.object(module, "unique_output_path", side_effect=reserve))
                        stack.enter_context(patch.object(module, "datetime", SimpleNamespace(
                            datetime=SimpleNamespace(now=lambda: datetime(2026, 1, 1))
                        )))
                        stack.enter_context(patch("builtins.input", side_effect=AssertionError("unexpected prompt")))
                        stack.enter_context(patch("builtins.print"))
                        for _ in range(2):
                            with self.assertRaises(OutputReserved):
                                module.Main(args)
                    self.assertEqual(len(paths), 2)
                    self.assertNotEqual(*paths)
                    self.assertTrue(all(Path(path).is_file() for path in paths))
                    self.assertEqual(terminal.close.call_count, 2)


if __name__ == "__main__":
    unittest.main()
