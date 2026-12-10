import unittest
from types import SimpleNamespace
from command_crawlers.common.runtime import NativeTerminal

class TerminalBufferTests(unittest.TestCase):
    def setUp(self):
        self.terminal = NativeTerminal(SimpleNamespace(transport="ssh"))
        self.terminal._buffer = "Switch#\r\nshow version\r\n"

    def test_line_extraction(self):
        self.assertEqual(self.terminal.extract_line(1, 0, 1, 80), "Switch#")
        self.assertEqual(self.terminal.extract_line(2, 1, 2, 5), "show ")

    def test_terminal_rows(self):
        self.assertEqual(self.terminal.current_row, 2)

    def test_ansi_sequences_are_removed(self):
        self.terminal._buffer = "\x1b[32mSwitch#\x1b[0m"
        self.assertEqual(self.terminal.text, "Switch#")

    def test_backspaces_and_carriage_returns_render_as_terminal_output(self):
        self.terminal._buffer = "Switch#\r\n--More--\b\b\b\b\b\b\b\b        \b\b\b\b\b\b\b\bUptime"
        self.assertEqual(self.terminal.text, "Switch#\nUptime")

if __name__ == "__main__":
    unittest.main()
