"""Native SSH/serial transport and terminal stream handling."""
from __future__ import annotations

import argparse
import codecs
import getpass
import os
import re
import socket
import sys
import time
from pathlib import Path
from typing import Any


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Command crawler")
    parser.add_argument("--transport", choices=("ssh", "serial"),
                        default=os.getenv("CRAWLER_TRANSPORT", "serial"))
    parser.add_argument("--host", default=os.getenv("CRAWLER_HOST"))
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--username", default=os.getenv("CRAWLER_USERNAME"))
    parser.add_argument("--password", default=os.getenv("CRAWLER_PASSWORD"))
    parser.add_argument("--key", default=os.getenv("CRAWLER_SSH_KEY"))
    parser.add_argument("--trust-new-host-key", action="store_true")
    parser.add_argument("--device", default=os.getenv("CRAWLER_SERIAL_PORT"))
    parser.add_argument("--baud", type=int, default=int(os.getenv("CRAWLER_BAUD", "9600")))
    parser.add_argument("--data-bits", type=int, choices=(5, 6, 7, 8), default=8)
    parser.add_argument("--parity", choices=("N", "E", "O", "M", "S"), default="N")
    parser.add_argument("--stop-bits", type=float, choices=(1, 1.5, 2), default=1)
    parser.add_argument("--output-dir", default=os.getenv("CRAWLER_OUTPUT_DIR", ""))
    parser.add_argument("--yes", action="store_true")
    parser.add_argument("--connect-timeout", type=float, default=15)
    parser.add_argument("--read-timeout", type=float, default=0.15)
    return parser


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI options only when a crawler is invoked."""
    return build_parser().parse_args(argv)


def default_args() -> argparse.Namespace:
    """Create an independent programmatic config from environment defaults."""
    return build_parser().parse_args([])


def notify(message: str, title: str = "Crawler") -> None:
    print(f"\n[{title}]\n{message}")



def render_terminal_text(raw: str) -> str:
    """Render terminal control characters into readable transcript text."""
    raw = re.sub(
        r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))",
        "",
        raw,
    )
    rows: list[list[str]] = [[]]
    column = 0
    for char in raw:
        if char == "\r":
            column = 0
        elif char == "\n":
            rows.append([])
            column = 0
        elif char == "\b":
            column = max(0, column - 1)
        elif char == "\t":
            for _ in range(8 - (column % 8)):
                if column < len(rows[-1]):
                    rows[-1][column] = " "
                else:
                    rows[-1].append(" ")
                column += 1
        elif char >= " " and char != "\x7f":
            if column < len(rows[-1]):
                rows[-1][column] = char
            else:
                rows[-1].extend(" " for _ in range(column - len(rows[-1])))
                rows[-1].append(char)
            column += 1
    return "\n".join("".join(row).rstrip() for row in rows)


def confirm_prompt(
    message: str, title: str = "Crawler", default: str = "", *unused: Any,
    args: Any = None,
) -> str | None:
    notify(message, title)
    if getattr(args, "yes", False):
        match = re.search(r"Type\s+([A-Z0-9_-]+)\s+to continue", str(message), re.I)
        return match.group(1).upper() if match else str(default)
    try:
        return input("Confirmation: ")
    except EOFError:
        return None


class NativeTerminal:
    """A stream-oriented terminal backed directly by Paramiko or pySerial."""

    MAX_BUFFER_CHARS = 2_000_000
    RETAIN_BUFFER_CHARS = 1_000_000

    def __init__(self, args: Any):
        self.args = args
        self.connected = False
        self._channel = None
        self._client = None
        self._serial = None
        self._buffer = ""
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._last_rx = time.monotonic()
        self.log_path = ""
        self.logging = False
        self._log = None
        self._raw_log = None
        self._log_buffer_start = 0
        self.rows = 1000
        self.columns = 240

    def connect(self) -> None:
        try:
            self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
            if self.args.transport == "ssh":
                self._connect_ssh()
            elif self.args.transport == "serial":
                self._connect_serial()
            else:
                raise ValueError(f"Unsupported transport: {self.args.transport}")
            self.connected = True
            self.pause(1200)
        except Exception:
            self.close()
            raise

    def _connect_ssh(self) -> None:
        if not self.args.host:
            raise ValueError("SSH requires --host or CRAWLER_HOST.")
        try:
            import paramiko
        except ImportError as exc:
            raise RuntimeError("Install SSH support with: python -m pip install paramiko") from exc

        username = self.args.username or input("SSH username: ")
        password = self.args.password
        if password is None and not self.args.key:
            password = getpass.getpass("SSH password: ")
        self._client = paramiko.SSHClient()
        self._client.load_system_host_keys()
        policy = paramiko.AutoAddPolicy() if self.args.trust_new_host_key else paramiko.RejectPolicy()
        self._client.set_missing_host_key_policy(policy)
        try:
            self._client.connect(
                self.args.host,
                port=self.args.port or 22,
                username=username,
                password=password,
                key_filename=self.args.key,
                timeout=self.args.connect_timeout,
                banner_timeout=self.args.connect_timeout,
                auth_timeout=self.args.connect_timeout,
                look_for_keys=not bool(self.args.key),
                allow_agent=not bool(self.args.key),
            )
            self._channel = self._client.invoke_shell(width=self.columns, height=self.rows)
            self._channel.settimeout(self.args.read_timeout)
        except paramiko.AuthenticationException as exc:
            raise ConnectionError("SSH authentication failed; check the username and credentials.") from exc
        except paramiko.BadHostKeyException as exc:
            raise ConnectionError("SSH host key did not match the known host key.") from exc
        except paramiko.SSHException as exc:
            raise ConnectionError("SSH connection failed; verify host-key trust and server settings.") from exc
        except socket.timeout as exc:
            raise TimeoutError("SSH connection timed out.") from exc
        except OSError as exc:
            raise ConnectionError("SSH connection could not be established.") from exc

    def _connect_serial(self) -> None:
        if not self.args.device:
            raise ValueError("Serial requires --device or CRAWLER_SERIAL_PORT.")
        try:
            import serial
        except ImportError as exc:
            raise RuntimeError("Install serial support with: python -m pip install pyserial") from exc
        try:
            self._serial = serial.Serial(
                self.args.device,
                self.args.baud,
                bytesize=self.args.data_bits,
                parity=self.args.parity,
                stopbits=self.args.stop_bits,
                timeout=self.args.read_timeout,
                write_timeout=5,
            )
        except serial.SerialException as exc:
            raise ConnectionError(f"Could not open serial port {self.args.device}.") from exc

    def _read_once(self) -> bytes:
        if not self.connected:
            return b""
        try:
            if self._channel is not None:
                if self._channel.recv_ready():
                    data = self._channel.recv(65535)
                    if not data:
                        self.connected = False
                    return data
                if not self._channel.active or self._channel.closed:
                    self.connected = False
                return b""
            if self._serial is not None and self._serial.is_open:
                waiting = self._serial.in_waiting
                return self._serial.read(min(max(waiting, 1), 65535)) if waiting else b""
            self.connected = False
            return b""
        except Exception:
            self.connected = False
            raise

    def _pump(self, seconds: float = 0) -> None:
        deadline = time.monotonic() + max(0, seconds)
        while time.monotonic() < deadline:
            data = self._read_once()
            if data:
                decoded = self._decoder.decode(data, final=False)
                self._append_output(decoded)
                self._last_rx = time.monotonic()
            else:
                time.sleep(min(0.025, max(0, deadline - time.monotonic())))

    def _append_output(self, decoded: str) -> None:
        if not decoded:
            return
        self._buffer += decoded
        if self.logging and self._raw_log:
            self._raw_log.write(decoded)
            self._raw_log.flush()
        sys.stdout.write(decoded)
        sys.stdout.flush()
        if len(self._buffer) > self.MAX_BUFFER_CHARS:
            self._buffer = self._buffer[-self.RETAIN_BUFFER_CHARS:]

    def send(self, data: str | bytes) -> None:
        if not self.connected:
            raise ConnectionError("Device is disconnected.")
        payload = data.encode("utf-8") if isinstance(data, str) else data
        try:
            if self._channel is not None:
                self._channel.sendall(payload)
            elif self._serial is not None:
                written = self._serial.write(payload)
                if written != len(payload):
                    raise ConnectionError("Serial write did not transmit the complete command.")
            else:
                raise ConnectionError("Device transport is unavailable.")
        except Exception:
            self.connected = False
            raise

    def pause(self, milliseconds: int | float) -> None:
        self._pump(max(0, float(milliseconds)) / 1000)

    def wait_for_idle(self, quiet_seconds: float = 1.0) -> bool:
        """Return whether data arrived during one observation interval."""
        if not self.connected:
            raise ConnectionError("Device is disconnected.")
        last = self._last_rx
        self._pump(max(0.1, float(quiet_seconds)))
        if not self.connected:
            raise ConnectionError("Device disconnected while waiting for output.")
        return self._last_rx != last

    @property
    def text(self) -> str:
        return render_terminal_text(self._buffer)

    @property
    def lines(self) -> list[str]:
        return self.text.replace("\r\n", "\n").replace("\r", "\n").splitlines()

    @property
    def current_row(self) -> int:
        return max(1, len(self.lines))

    @property
    def current_column(self) -> int:
        return len(self.lines[-1]) + 1 if self.lines else 1

    def extract_line(self, row: int, start_col: int, end_row: int, end_col: int) -> str:
        del end_row
        lines = self.lines
        if not lines:
            return ""
        line = lines[max(0, min(len(lines) - 1, int(row) - 1))]
        start = max(0, int(start_col) - 1)
        end = max(start, int(end_col))
        return line[start:end]

    def start_log(self) -> None:
        if self.logging:
            return
        if not self.log_path:
            raise RuntimeError("Set log_path before starting output capture.")
        Path(self.log_path).parent.mkdir(parents=True, exist_ok=True)
        self._log_buffer_start = len(self._buffer)
        raw_path = Path(self.log_path)
        raw_path = raw_path.with_name(f"{raw_path.stem}.raw{raw_path.suffix}")
        self._raw_log = open(raw_path, "a", encoding="utf-8", errors="replace")
        self.logging = True

    def stop_log(self) -> None:
        self.logging = False
        raw_file, self._raw_log = self._raw_log, None
        if raw_file:
            try:
                raw_file.flush()
            finally:
                raw_file.close()
        if self.log_path:
            Path(self.log_path).write_text(
                render_terminal_text(self._buffer[self._log_buffer_start:]),
                encoding="utf-8", errors="replace",
            )

    def close(self) -> None:
        failure = None
        try:
            self._append_output(self._decoder.decode(b"", final=True))
        except Exception as exc:
            failure = exc
        try:
            self.stop_log()
        except Exception as exc:
            failure = failure or exc
        resources = (self._channel, self._client, self._serial)
        self._channel = self._client = self._serial = None
        for resource in resources:
            if resource is not None:
                try:
                    resource.close()
                except Exception as exc:
                    failure = failure or exc
        self.connected = False
        if failure is not None:
            raise RuntimeError("Failed to close one or more terminal resources.") from failure

    def __enter__(self) -> NativeTerminal:
        self.connect()
        return self

    def __exit__(self, exc_type: Any, exc_value: Any, traceback: Any) -> None:
        self.close()


def project_output(*parts: str, args: Any = None) -> str:
    """Return an output path rooted at the supplied config or repository."""
    configured_root = getattr(args, "output_dir", None) if args is not None else None
    root = Path(configured_root) if configured_root else Path(__file__).resolve().parents[3] / "outputs"
    return str(root.joinpath(*parts))


def unique_output_path(directory: str | Path, filename: str) -> str:
    """Reserve a new output filename without overwriting an earlier run."""
    output_dir = Path(directory)
    output_dir.mkdir(parents=True, exist_ok=True)
    candidate = output_dir / filename
    stem, suffix = candidate.stem, candidate.suffix
    counter = 1
    while True:
        path = candidate if counter == 1 else output_dir / f"{stem}_{counter}{suffix}"
        try:
            descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o666)
        except FileExistsError:
            counter += 1
            continue
        os.close(descriptor)
        return str(path)
