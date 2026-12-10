import re
import tempfile
import time
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

from command_crawlers.vendors.cisco.ios_xe import (
    config_help_crawler,
    config_mode_crawler,
    show_help_crawler,
)
from command_crawlers.vendors.cisco.ios_xe.common import (
    IOSCommandTimeout,
    classify_response,
    configure_terminal_display,
    enter_privileged_exec,
    detect_platform,
    interface_context_prompt,
    parse_existing_physical_interfaces,
    parse_help_options,
    parse_prompt,
    return_to_exec,
    run_help_query,
    run_mode_command,
    run_readonly_command,
    wait_for_prompt,
)


VERSION_FIXTURE = """
Cisco IOS XE Software, Version 17.15.6
cisco C9300X-48HX (X86) processor with 8388608K/6147K bytes of memory.
System image file is \"flash:packages.conf\"
"""
SWITCH_FIXTURE = """
Switch/Stack Mac Address : 0011.2233.4455
Switch#  Role    Mac Address     Priority Version  State
--------------------------------------------------------
*1       Active  0011.2233.4455  15       V03      Ready
 2       Standby 0011.2233.4466  14       V03      Ready
"""
HELP_FIXTURE = """
  access-lists     Access lists
  archive          Archive functions
  boot             Boot commands
  <cr>
  WORD             A device-specific value
"""
INTERFACES_FIXTURE = """
Interface              IP-Address      OK? Method Status                Protocol
GigabitEthernet1/0/1    unassigned      YES unset  down                  down
GigabitEthernet2/0/1    192.0.2.2       YES manual up                    up
Vlan1                   192.0.2.1       YES manual up                    up
Loopback0               192.0.2.3       YES manual up                    up
"""


class ScriptedTerminal:
    """Small in-memory IOS CLI fixture; it never opens a transport."""

    def __init__(self):
        self._buffer = "Switch#"
        self._last_rx = time.monotonic() - 1
        self.connected = True
        self.logging = False
        self.log_path = ""
        self._log = None
        self.commands = []
        self.sent_values = []
        self.current = "exec"
        self.pager_pending = False
        self.pager_count = 0
        self.exec_after_help_cancel = False
        self.disconnect_on_next = False
        self.never_prompt = False
        self._pending_output = ""

    @property
    def text(self):
        return re.sub(r"\x1b(?:\[[0-?]*[ -/]*[@-~])", "", self._buffer)

    def _emit(self, data):
        self._buffer += data
        self._last_rx = time.monotonic()
        if self.logging and self._log:
            self._log.write(data)
            self._log.flush()

    def send(self, value):
        self.sent_values.append(value)
        self.commands.append(value)
        if self.disconnect_on_next:
            self.connected = False
            return
        if value == " " and self.pager_pending:
            self.pager_count += 1
            self.pager_pending = False
            self._emit("\r\n  clock            Time and date information\r\n")
            return
        if value == "\x03":
            if self.exec_after_help_cancel and self.current == "config":
                self.exec_after_help_cancel = False
                self.current = "exec"
            if not self.never_prompt:
                self._emit("\r\nSwitch" + ("(config-if)#" if self.current == "interface" else
                                           "(config)#" if self.current == "config" else "#"))
            return
        if value.endswith(" ?") or value == "?":
            if self.pager_count == -1:
                self._emit("\r\n% Invalid input detected at '^' marker.\r\n")
            elif self.pager_count == -2:
                self._emit("\r\n% Authorization failed.\r\n")
            else:
                self.pager_pending = True
                self._emit("\r\n" + HELP_FIXTURE + "\r\n--More--")
            return
        command = value.rstrip("\r")
        self.commands.append(command)
        if command in {"terminal length 0", "terminal width 0"}:
            self._emit("\r\nSwitch#")
        elif command == "enable":
            self._emit("\r\nSwitch#")
        elif command == "show version":
            self._emit("\r\n" + VERSION_FIXTURE + "\r\nSwitch#")
        elif command == "show switch":
            self._emit("\r\n" + SWITCH_FIXTURE + "\r\nSwitch#")
        elif command == "show ip interface brief":
            self._emit("\r\n" + INTERFACES_FIXTURE + "\r\nSwitch#")
        elif command == "configure terminal":
            self.current = "config"
            self._emit("\r\nSwitch(config)#")
        elif command.startswith("interface "):
            self.current = "interface"
            self._emit("\r\nSwitch(config-if)#")
        elif command == "exit":
            self.current = "config"
            self._emit("\r\nSwitch(config)#")
        elif command == "end":
            self.current = "exec"
            self._emit("\r\nSwitch#")
        else:
            self._emit("\r\n% Invalid input detected at '^' marker.\r\nSwitch#")

    def pause(self, milliseconds):
        if not self.connected:
            raise ConnectionError("IOS XE session disconnected.")
        if self._pending_output:
            self._emit(self._pending_output)
            self._pending_output = ""

    def start_log(self):
        Path(self.log_path).parent.mkdir(parents=True, exist_ok=True)
        self._log = open(self.log_path, "a", encoding="utf-8")
        self.logging = True

    def stop_log(self):
        self.logging = False
        if self._log:
            self._log.close()
            self._log = None


class IOSXEParsingTests(unittest.TestCase):
    def test_detect_platform_version_image_and_stack_members(self):
        result = detect_platform(VERSION_FIXTURE, SWITCH_FIXTURE)
        self.assertEqual(result["platform"], "C9300X-48HX")
        self.assertEqual(result["version"], "17.15.6")
        self.assertEqual(result["image"], "flash:packages.conf")
        self.assertEqual(
            result["stack_members"],
            [
                {"number": 1, "role": "Active", "state": "Ready"},
                {"number": 2, "role": "Standby", "state": "Ready"},
            ],
        )

    def test_detect_platform_reports_unknown_data_without_assumptions(self):
        result = detect_platform("old IOS output", "not a stack")
        self.assertEqual(result["platform"], "unknown")
        self.assertEqual(result["version"], "unknown")
        self.assertEqual(result["stack_members"], [])

    def test_help_parser_separates_keywords_and_dynamic_values(self):
        options = parse_help_options(HELP_FIXTURE)
        self.assertEqual([item[0] for item in options], [
            "access-lists", "archive", "boot", "<cr>", "WORD",
        ])
        self.assertTrue(all(item[2] for item in options[:3]))
        self.assertFalse(any(item[2] for item in options[3:]))

    def test_help_parser_handles_iosxe_rows_and_filesystem_tokens(self):
        response = (
            "  aaa                         Show AAA values\n"
            "  bootflash:                  display information about bootflash: file system\n"
            "  <cr>                        <cr>\n"
        )
        options = parse_help_options(response)
        self.assertEqual([item[0] for item in options], ["aaa", "bootflash:", "<cr>"])
        self.assertTrue(options[0][2])
        self.assertFalse(options[1][2])

    def test_response_classifier_handles_privilege_and_invalid_commands(self):
        self.assertEqual(classify_response("% Authorization failed."), "privilege-denied")
        self.assertEqual(classify_response("Authorization failed"), "privilege-denied")
        self.assertEqual(classify_response("% Invalid input detected at '^' marker."), "unsupported")
        self.assertEqual(classify_response("  clock  Time and date"), "ok")

    def test_prompt_recognizes_privilege_and_nested_context(self):
        exec_prompt = parse_prompt("banner\nSwitch-2#")
        config_prompt = parse_prompt("Switch-2(config-if-range)#")
        self.assertTrue(exec_prompt.is_privileged)
        self.assertFalse(exec_prompt.is_config)
        self.assertEqual(config_prompt.context, "(config-if-range)")
        self.assertTrue(config_prompt.is_config)
        self.assertTrue(interface_context_prompt(config_prompt, "Switch-2"))
        self.assertIsNone(parse_prompt("Unknown output"))

    def test_stack_aware_interface_inventory_filters_non_physical_contexts(self):
        self.assertEqual(
            parse_existing_physical_interfaces(INTERFACES_FIXTURE),
            ["GigabitEthernet1/0/1", "GigabitEthernet2/0/1"],
        )


class IOSXETransportBehaviorTests(unittest.TestCase):
    def test_terminal_display_is_configured_immediately_in_privileged_exec(self):
        terminal = ScriptedTerminal()
        prompt = configure_terminal_display(terminal, parse_prompt(terminal.text))
        self.assertTrue(prompt.is_privileged)
        self.assertEqual(terminal.sent_values[:2], [
            "terminal length 0\r", "terminal width 0\r",
        ])
    def test_user_exec_prompt_sends_enable_and_enters_privileged_exec(self):
        terminal = ScriptedTerminal()
        terminal._buffer = "Switch>"
        prompt = parse_prompt(terminal.text)
        privileged = enter_privileged_exec(terminal, prompt)
        self.assertEqual(privileged.text, "Switch#")
        self.assertIn("enable\r", terminal.commands)

    def test_help_query_handles_more_and_cancels_the_partial_line(self):
        terminal = ScriptedTerminal()
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "show.txt")
            response, prompt = run_help_query(terminal, path, "show")
            self.assertEqual(prompt.text, "Switch#")
            self.assertEqual(terminal.pager_count, 1)
            self.assertIn("clock", response)
            self.assertIn("\x03", terminal.commands)

    def test_help_query_records_invalid_command_instead_of_failing(self):
        terminal = ScriptedTerminal()
        terminal.pager_count = -1
        with tempfile.TemporaryDirectory() as directory:
            response, _ = run_help_query(terminal, str(Path(directory) / "invalid.txt"), "show bogus")
        self.assertEqual(classify_response(response), "unsupported")

    def test_privilege_denied_command_response_is_recorded(self):
        terminal = ScriptedTerminal()
        terminal.pager_count = -2
        with tempfile.TemporaryDirectory() as directory:
            response, _ = run_help_query(terminal, str(Path(directory) / "denied.txt"), "show secret")
        self.assertEqual(classify_response(response), "privilege-denied")

    def test_readonly_command_captures_stack_aware_responses(self):
        terminal = ScriptedTerminal()
        with tempfile.TemporaryDirectory() as directory:
            response, prompt = run_readonly_command(
                terminal, str(Path(directory) / "version.txt"), "show version"
            )
        self.assertEqual(prompt.text, "Switch#")
        self.assertIn("C9300X-48HX", response)

    def test_mode_transition_and_restore_use_only_safe_navigation(self):
        terminal = ScriptedTerminal()
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "mode.txt")
            _, config = run_mode_command(terminal, path, "configure terminal")
            self.assertEqual(config.context, "(config)")
            _, interface = run_mode_command(terminal, path, "interface GigabitEthernet2/0/1")
            self.assertTrue(interface_context_prompt(interface, "Switch"))
            _, global_config = run_mode_command(terminal, path, "exit")
            self.assertEqual(global_config.context, "(config)")
            self.assertTrue(return_to_exec(terminal, path, "Switch"))
        self.assertFalse(any(
            re.search(r"\b(?:write|copy|commit|reload|erase|delete|no)\b", command, re.I)
            for command in terminal.commands
        ))

    def test_unapproved_or_unverified_configuration_command_is_rejected(self):
        terminal = ScriptedTerminal()
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, "Refusing"):
                run_mode_command(terminal, str(Path(directory) / "mode.txt"), "write memory")
            with self.assertRaisesRegex(ValueError, "Refusing"):
                run_mode_command(terminal, str(Path(directory) / "mode.txt"), "interface Vlan1")
            with self.assertRaisesRegex(ValueError, "Refusing"):
                run_readonly_command(
                    terminal, str(Path(directory) / "mode.txt"), "show running-config"
                )
        self.assertEqual(terminal.commands, [])

    def test_disconnect_and_prompt_timeout_are_reported(self):
        terminal = ScriptedTerminal()
        terminal.connected = False
        with self.assertRaisesRegex(ConnectionError, "disconnected"):
            wait_for_prompt(terminal, after_length=0, after_rx=0, timeout=0.01)

        terminal = ScriptedTerminal()
        terminal.never_prompt = True
        with patch("command_crawlers.vendors.cisco.ios_xe.common.time.monotonic",
                   side_effect=[0, 0, 1]):
            with self.assertRaises(IOSCommandTimeout):
                wait_for_prompt(
                    terminal,
                    after_length=len(terminal.text),
                    after_rx=terminal._last_rx,
                    timeout=0.1,
                )


class IOSXECrawlerIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.terminal = ScriptedTerminal()
        self.prompt = parse_prompt("Switch#")
        self.args = Namespace(transport="ssh", output_dir="")
        self.tempdir = tempfile.TemporaryDirectory()
        self.args.output_dir = self.tempdir.name

    def tearDown(self):
        self.tempdir.cleanup()

    def test_show_crawler_uses_help_only_for_discovered_commands(self):
        with (
            patch.object(show_help_crawler, "MAX_HELP_COMMANDS", 1),
            patch.object(show_help_crawler, "MAX_HELP_DEPTH", 0),
            patch.object(
                show_help_crawler,
                "run_help_query",
                return_value=(HELP_FIXTURE, self.prompt),
            ),
            patch.object(show_help_crawler, "notify"),
        ):
            show_help_crawler._run(self.args, self.terminal, self.prompt)

        self.assertIn("show version", self.terminal.commands)
        self.assertIn("show switch", self.terminal.commands)
        self.assertLessEqual(
            {command.rstrip("\r") for command in self.terminal.commands},
            {"show version", "show switch"},
        )

    def test_configuration_help_restores_exec_without_entering_discovered_commands(self):
        config_prompt = parse_prompt("Switch(config)#")
        with (
            patch.object(config_help_crawler, "MAX_HELP_COMMANDS", 1),
            patch.object(config_help_crawler, "MAX_HELP_DEPTH", 0),
            patch.object(
                config_help_crawler,
                "run_help_query",
                return_value=(HELP_FIXTURE, config_prompt),
            ),
            patch.object(config_help_crawler, "notify"),
        ):
            config_help_crawler._run(self.args, self.terminal, self.prompt)

        self.assertEqual(self.terminal.current, "exec")
        self.assertIn("configure terminal", self.terminal.commands)
        self.assertIn("end", self.terminal.commands)
        self.assertLessEqual(
            {command.rstrip("\r") for command in self.terminal.commands},
            {"show version", "show switch", "configure terminal", "end"},
        )

    def test_configuration_help_reenters_global_config_after_help_returns_to_exec(self):
        self.terminal.exec_after_help_cancel = True
        with (
            patch.object(config_help_crawler, "MAX_HELP_COMMANDS", 2),
            patch.object(config_help_crawler, "MAX_HELP_DEPTH", 1),
            patch.object(config_help_crawler, "notify"),
        ):
            config_help_crawler._run(self.args, self.terminal, self.prompt)

        self.assertEqual(self.terminal.current, "exec")
        self.assertEqual(
            self.terminal.commands.count("configure terminal\r"),
            2,
        )
        output_files = list(Path(self.tempdir.name).rglob("*_config_help.txt"))
        self.assertEqual(len(output_files), 1)
        output = output_files[0].read_text(encoding="utf-8")
        self.assertIn("RECOVERY: help query returned to privileged EXEC", output)
        self.assertIn("Help queries: 2", output)
        self.assertNotIn("STOPPED: unexpected configuration prompt transition", output)

    def test_configuration_mode_explores_existing_physical_interfaces_only(self):
        with (
            patch.object(config_mode_crawler, "_record_context", return_value=(1, 0, 0)) as record,
            patch.object(config_mode_crawler, "notify"),
        ):
            config_mode_crawler._run(self.args, self.terminal, self.prompt)

        self.assertEqual(self.terminal.current, "exec")
        self.assertEqual(record.call_count, 3)
        self.assertIn("interface GigabitEthernet1/0/1", self.terminal.commands)
        self.assertIn("interface GigabitEthernet2/0/1", self.terminal.commands)
        self.assertNotIn("interface Vlan1", self.terminal.commands)
        self.assertLessEqual(
            {command.rstrip("\r") for command in self.terminal.commands},
            {
                "show version",
                "show switch",
                "show ip interface brief",
                "configure terminal",
                "interface GigabitEthernet1/0/1",
                "interface GigabitEthernet2/0/1",
                "exit",
                "end",
            },
        )
        self.assertFalse(any(
            re.search(r"\b(?:write|copy|commit|reload|erase|delete|no)\b", command, re.I)
            for command in self.terminal.commands
        ))


if __name__ == "__main__":
    unittest.main()
