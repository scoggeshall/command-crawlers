"""Shared, conservative IOS XE terminal and discovery helpers."""
from __future__ import annotations

import getpass
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path

from command_crawlers.common.runtime import (
    NativeTerminal,
    project_output,
    unique_output_path,
)

MAX_RESPONSE_SECONDS = 30.0
QUIET_SECONDS = 0.5
MAX_HELP_DEPTH = 5
MAX_HELP_COMMANDS = 500
MAX_MODE_INTERFACES = 32

PROMPT_RE = re.compile(
    r"^(?P<host>[A-Za-z0-9_.-]+)(?P<context>\([^()\r\n]*\))?(?P<mode>[>#])\s*$"
)
PAGER_RE = re.compile(r"--\s*More\s*--", re.IGNORECASE)
LITERAL_OPTION_RE = re.compile(r"^[a-z][a-z0-9-]*$")
PHYSICAL_INTERFACE_RE = re.compile(
    r"^(?:GigabitEthernet|TwoGigabitEthernet|FiveGigabitEthernet|TenGigabitEthernet|"
    r"TwentyFiveGigE|FortyGigabitEthernet|HundredGigE|FastEthernet|Ethernet)"
    r"\d+(?:/\d+){1,2}$",
    re.IGNORECASE,
)
OPTION_LINE_RE = re.compile(r"^\s{1,}(\S+)\s{2,}(.+?)\s*$")
IOS_FAILURES = (
    (
        re.compile(
            r"%\s*(?:authorization failed|not authorized|access denied|"
            r"insufficient privileges|privilege level too low)",
            re.I,
        ),
        "privilege-denied",
    ),
    (
        re.compile(
            r"(?:not authorized|authorization failed|permission denied|"
            r"insufficient privileges|access to this command is denied|"
            r"privilege level too low)",
            re.I,
        ),
        "privilege-denied",
    ),
    (
        re.compile(
            r"(?:invalid input|incomplete command|ambiguous command|"
            r"unrecognized command|unknown command|not a valid command)",
            re.I,
        ),
        "unsupported",
    ),
)
READONLY_COMMANDS = frozenset({"show version", "show switch", "show ip interface brief"})


@dataclass(frozen=True)
class IOSPrompt:
    host: str
    context: str | None
    mode: str
    text: str

    @property
    def is_privileged(self) -> bool:
        return self.mode == "#"

    @property
    def is_config(self) -> bool:
        return self.context is not None and self.context.lower().startswith("(config")


class IOSCommandTimeout(TimeoutError):
    """The CLI did not return a prompt or become idle before the deadline."""


class IOSUnexpectedPrompt(ConnectionError):
    """The session returned an unrecognized or unexpected prompt."""


def parse_prompt(text: str) -> IOSPrompt | None:
    for line in reversed(text.replace("\r", "\n").split("\n")):
        candidate = line.replace("\x08", "").strip()
        match = PROMPT_RE.fullmatch(candidate)
        if match:
            return IOSPrompt(
                host=match.group("host"),
                context=match.group("context"),
                mode=match.group("mode"),
                text=candidate,
            )
    return None


def current_prompt(terminal: NativeTerminal) -> IOSPrompt | None:
    return parse_prompt(terminal.text)


def wait_for_prompt(
    terminal: NativeTerminal,
    *,
    after_length: int,
    after_rx: float,
    timeout: float = MAX_RESPONSE_SECONDS,
) -> IOSPrompt:
    deadline = time.monotonic() + timeout
    pager_end = 0
    while time.monotonic() < deadline:
        if not terminal.connected:
            raise ConnectionError("IOS XE session disconnected.")
        terminal.pause(100)
        text = terminal.text
        delta = text[after_length:] if len(text) >= after_length else text
        for marker in PAGER_RE.finditer(delta):
            if marker.end() > pager_end:
                pager_end = marker.end()
                terminal.send(" ")
        prompt = parse_prompt(delta)
        if prompt is not None and terminal._last_rx > after_rx:
            return prompt
    raise IOSCommandTimeout("IOS XE prompt was not received before the timeout.")


def wait_for_quiet(
    terminal: NativeTerminal,
    *,
    after_length: int,
    timeout: float = MAX_RESPONSE_SECONDS,
    quiet_seconds: float = QUIET_SECONDS,
) -> str:
    deadline = time.monotonic() + timeout
    marker_end = 0
    quiet_since = time.monotonic()
    while time.monotonic() < deadline:
        if not terminal.connected:
            raise ConnectionError("IOS XE session disconnected.")
        terminal.pause(100)
        text = terminal.text
        delta = text[after_length:] if len(text) >= after_length else text
        for marker in PAGER_RE.finditer(delta):
            if marker.end() > marker_end:
                marker_end = marker.end()
                terminal.send(" ")
                quiet_since = time.monotonic()
        if terminal._last_rx > quiet_since:
            quiet_since = terminal._last_rx
        if time.monotonic() - quiet_since >= quiet_seconds:
            return delta
    raise IOSCommandTimeout("IOS XE output did not become idle before the timeout.")


def classify_response(text: str) -> str:
    for pattern, status in IOS_FAILURES:
        if pattern.search(text):
            return status
    return "ok"


def parse_help_options(text: str) -> list[tuple[str, str, bool]]:
    """Parse IOS XE help rows into (token, description, safe_literal)."""
    options: list[tuple[str, str, bool]] = []
    seen: set[str] = set()
    for line in text.replace("\r", "\n").split("\n"):
        if re.match(r"^\s+<cr>\s*$", line):
            token = "<cr>"
            description = "Press Enter to execute the completed command"
            if token not in seen:
                options.append((token, description, False))
                seen.add(token)
            continue
        match = OPTION_LINE_RE.match(line)
        if not match:
            continue
        token, description = match.groups()
        if token in seen:
            continue
        seen.add(token)
        options.append((token, description, bool(LITERAL_OPTION_RE.fullmatch(token))))
    return options


def detect_platform(show_version: str, show_switch: str) -> dict[str, object]:
    combined = show_version + "\n" + show_switch
    version_match = re.search(
        r"Cisco IOS XE Software,\s*Version\s+([^\s,]+)", combined, re.IGNORECASE
    )
    platform_match = re.search(
        r"\bcisco\s+(C\d{4}[A-Z0-9-]*)\b", combined, re.IGNORECASE
    )
    image_match = re.search(
        r"System image file is\s+[\"']?([^\"'\r\n]+)", show_version, re.IGNORECASE
    )
    members = []
    for line in show_switch.replace("\r", "\n").split("\n"):
        match = re.match(
            r"^\s*\*?\s*(\d+)\s+(Active|Standby|Member)\s+\S+\s+\d+\s+\S+\s+(\S+)",
            line,
            re.IGNORECASE,
        )
        if match:
            members.append(
                {"number": int(match.group(1)), "role": match.group(2), "state": match.group(3)}
            )
    return {
        "platform": platform_match.group(1) if platform_match else "unknown",
        "version": version_match.group(1) if version_match else "unknown",
        "image": image_match.group(1).strip() if image_match else "unknown",
        "stack_members": members,
    }


def parse_existing_physical_interfaces(text: str) -> list[str]:
    """Extract only physical interface identifiers from the IP brief table."""
    names: list[str] = []
    for line in text.replace("\r", "\n").split("\n"):
        fields = line.strip().split()
        if not fields:
            continue
        name = fields[0]
        if PHYSICAL_INTERFACE_RE.fullmatch(name) and name not in names:
            names.append(name)
    return names


def begin_output(crawler: str, args: object, host: str) -> str:
    directory = project_output("cisco", "ios_xe", crawler, args=args)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    safe_host = re.sub(r"[^A-Za-z0-9_.-]+", "-", host).strip("-._") or "unknown"
    path = unique_output_path(directory, f"{stamp}_{safe_host}_{crawler}.txt")
    return path


def append_text(path: str, text: str) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8", errors="replace") as output:
        output.write(text)


def output_header(path: str, crawler: str, prompt: IOSPrompt, args: object) -> None:
    append_text(
        path,
        "Cisco IOS XE " + crawler.replace("_", " ").title() + "\n"
        + "Generated: " + time.strftime("%Y-%m-%d %H:%M:%S") + "\n"
        + "Initial prompt: " + prompt.text + "\n"
        + "Transport: " + str(getattr(args, "transport", "unknown")) + "\n"
        + "Safety: read-only show queries and context-sensitive help; configuration mode is used only for "
        "approved mode navigation, with no configuration statements issued.\n\n",
    )


def _read_capture(path: str, offset: int) -> str:
    try:
        with open(path, "rb") as capture:
            capture.seek(offset)
            return capture.read().decode("utf-8", errors="replace")
    except OSError:
        return ""


def _capture_start(terminal: NativeTerminal, path: str) -> int:
    terminal.log_path = path
    offset = os.path.getsize(path)
    terminal.start_log()
    return offset


def run_readonly_command(
    terminal: NativeTerminal,
    path: str,
    command: str,
    *,
    timeout: float = MAX_RESPONSE_SECONDS,
) -> tuple[str, IOSPrompt]:
    """Execute only a caller-supplied fixed read-only command and capture it."""
    if command not in READONLY_COMMANDS:
        raise ValueError("Refusing an unapproved IOS XE read-only command.")
    before = current_prompt(terminal)
    if before is None:
        raise IOSUnexpectedPrompt("No IOS XE prompt before read-only command.")
    append_text(path, f"\n{'=' * 78}\nREAD-ONLY COMMAND: {command}\n{'=' * 78}\n")
    offset = _capture_start(terminal, path)
    text_length = len(terminal.text)
    last_rx = terminal._last_rx
    try:
        terminal.send(command + "\r")
        wait_for_prompt(terminal, after_length=text_length, after_rx=last_rx, timeout=timeout)
    except Exception:
        if terminal.connected:
            try:
                cancel_length = len(terminal.text)
                cancel_rx = terminal._last_rx
                terminal.send("\x03")
                wait_for_prompt(
                    terminal,
                    after_length=cancel_length,
                    after_rx=cancel_rx,
                    timeout=min(timeout, 5.0),
                )
            except Exception:
                pass
        raise
    finally:
        terminal.stop_log()
    captured = _read_capture(path, offset)
    prompt = current_prompt(terminal)
    if prompt is None:
        raise IOSUnexpectedPrompt("IOS XE command ended without a recognized prompt.")
    append_text(path, f"\nCOMMAND STATUS: {classify_response(captured)}\n")
    return captured, prompt


def run_help_query(
    terminal: NativeTerminal,
    path: str,
    command: str,
    *,
    timeout: float = MAX_RESPONSE_SECONDS,
) -> tuple[str, IOSPrompt]:
    """Request `command ?`, handle pagers, then cancel the partial input line."""
    before = current_prompt(terminal)
    if before is None:
        raise IOSUnexpectedPrompt("No IOS XE prompt before help query.")
    if command and not all(LITERAL_OPTION_RE.fullmatch(token) for token in command.split()):
        raise ValueError("Help query contains a token outside the safe IOS XE keyword grammar.")
    append_text(path, f"\n{'=' * 78}\nHELP QUERY: {command} ?\n{'=' * 78}\n")
    offset = _capture_start(terminal, path)
    text_length = len(terminal.text)
    try:
        terminal.send((command + " " if command else "") + "?")
        wait_for_quiet(terminal, after_length=text_length, timeout=timeout)
    finally:
        try:
            if terminal.connected:
                cancel_length = len(terminal.text)
                cancel_rx = terminal._last_rx
                terminal.send("\x03")
                wait_for_prompt(
                    terminal,
                    after_length=cancel_length,
                    after_rx=cancel_rx,
                    timeout=min(timeout, 5.0),
                )
        finally:
            terminal.stop_log()
    captured = _read_capture(path, offset)
    prompt = current_prompt(terminal)
    if prompt is None:
        raise IOSUnexpectedPrompt("IOS XE prompt was not recovered after help query.")
    append_text(path, f"\nHELP STATUS: {classify_response(captured)}\n")
    return captured, prompt


def collect_platform(terminal: NativeTerminal, path: str) -> tuple[dict[str, object], str, str]:
    """Record version and stack information without assuming stack capability."""
    responses: list[str] = []
    for command in ("show version", "show switch"):
        try:
            response, _ = run_readonly_command(terminal, path, command)
        except (IOSCommandTimeout, IOSUnexpectedPrompt, ConnectionError) as exc:
            append_text(path, f"\nMETADATA COMMAND FAILED: {command}: {exc}\n")
            response = ""
        responses.append(response)
        if not terminal.connected:
            break
    while len(responses) < 2:
        responses.append("")
    metadata = detect_platform(responses[0], responses[1])
    append_text(
        path,
        "\nPLATFORM METADATA\n"
        f"Platform: {metadata['platform']}\n"
        f"IOS XE version: {metadata['version']}\n"
        f"System image: {metadata['image']}\n"
        f"Detected stack members: {metadata['stack_members']}\n",
    )
    return metadata, responses[0], responses[1]


def _wait_for_enable_result(terminal: NativeTerminal, *, after_length: int, timeout: float = 10.0):
    """Wait for either an IOS XE prompt or the enable password challenge."""
    deadline = time.monotonic() + timeout
    password_re = re.compile(r"(?im)^\s*password\s*:\s*$")
    while time.monotonic() < deadline:
        if not terminal.connected:
            raise ConnectionError("IOS XE session disconnected while entering privileged EXEC.")
        terminal.pause(100)
        delta = terminal.text[after_length:] if len(terminal.text) >= after_length else terminal.text
        if password_re.search(delta.replace("\r", "\n")):
            return "password", None
        prompt = parse_prompt(delta)
        if prompt is not None:
            if prompt.is_privileged:
                return "prompt", prompt
            if re.search(r"(?i)(?:%\s*(?:access denied|authorization failed)|\bauthorization failed\b)", delta):
                raise PermissionError("IOS XE rejected enable; check the enable password and account privilege.")
            raise PermissionError(
                f"IOS XE did not enter privileged EXEC after enable; current prompt is {prompt.text}."
            )
    raise IOSCommandTimeout("IOS XE did not respond to the enable command.")


def enter_privileged_exec(terminal: NativeTerminal, prompt: IOSPrompt) -> IOSPrompt:
    """Send enable when connected at user EXEC and handle an optional password prompt."""
    if prompt.is_privileged:
        return prompt
    if prompt.context is not None:
        raise PermissionError(f"Cannot enter privileged EXEC from configuration context {prompt.text}.")
    command_start = len(terminal.text)
    terminal.send("enable\r")
    result, privileged_prompt = _wait_for_enable_result(
        terminal, after_length=command_start
    )
    if result == "password":
        password = getpass.getpass("IOS XE enable password: ")
        if not password:
            raise PermissionError("No enable password was supplied.")
        password_start = len(terminal.text)
        terminal.send(password + "\r")
        result, privileged_prompt = _wait_for_enable_result(
            terminal, after_length=password_start
        )
    if privileged_prompt is None or not privileged_prompt.is_privileged:
        raise PermissionError("IOS XE did not reach privileged EXEC.")
    return privileged_prompt


def configure_terminal_display(terminal: NativeTerminal, prompt: IOSPrompt) -> IOSPrompt:
    """Disable IOS XE paging and widen the terminal for this session."""
    if prompt.context is not None or not prompt.is_privileged:
        raise PermissionError("Terminal display setup requires privileged EXEC mode.")
    for command in ("terminal length 0", "terminal width 0"):
        start_length = len(terminal.text)
        start_rx = terminal._last_rx
        terminal.send(command + "\\r")
        prompt = wait_for_prompt(
            terminal,
            after_length=start_length,
            after_rx=start_rx,
            timeout=10.0,
        )
        if prompt.context is not None or not prompt.is_privileged:
            raise IOSUnexpectedPrompt(f"Unexpected prompt after {command!r}: {prompt.text}")
    return prompt

def confirm_and_connect(args: object, title: str, message: str, word: str):
    """Connect, establish an empty prompt, and require the crawler confirmation."""
    from command_crawlers.common.runtime import NativeTerminal, confirm_prompt, notify

    terminal = NativeTerminal(args)
    try:
        terminal.connect()
        prompt = current_prompt(terminal)
        if prompt is None:
            start_length = len(terminal.text)
            start_rx = terminal._last_rx
            terminal.send("\x03")
            try:
                prompt = wait_for_prompt(
                    terminal,
                    after_length=start_length,
                    after_rx=start_rx,
                    timeout=4,
                )
            except IOSCommandTimeout:
                start_length = len(terminal.text)
                start_rx = terminal._last_rx
                terminal.send("\r")
                prompt = wait_for_prompt(
                    terminal,
                    after_length=start_length,
                    after_rx=start_rx,
                    timeout=4,
                )
        response = confirm_prompt(
            message + f"\n\nType {word} to continue.",
            title,
            "",
            args=args,
        )
        if response is None or response.strip().upper() != word:
            terminal.close()
            return None, None
        prompt = enter_privileged_exec(terminal, prompt)
        prompt = configure_terminal_display(terminal, prompt)
        return terminal, prompt
    except Exception as exc:
        terminal.close()
        notify(f"Could not start IOS XE crawler: {exc}", title)
        raise


def interface_context_prompt(prompt: IOSPrompt, host: str) -> bool:
    return (
        prompt.host == host
        and prompt.is_config
        and prompt.context is not None
        and prompt.context.lower().startswith("(config-if")
    )


def return_to_exec(terminal: NativeTerminal, path: str, original_host: str) -> bool:
    prompt = current_prompt(terminal)
    if prompt is None or not terminal.connected or prompt.host != original_host:
        return False
    if prompt.context is None:
        return prompt.is_privileged
    if not prompt.is_config:
        return False
    append_text(path, "\nSESSION RESTORE: sending end to return to privileged EXEC.\n")
    length = len(terminal.text)
    last_rx = terminal._last_rx
    terminal.send("end\r")
    try:
        restored = wait_for_prompt(
            terminal,
            after_length=length,
            after_rx=last_rx,
            timeout=8,
        )
    except (IOSCommandTimeout, IOSUnexpectedPrompt, ConnectionError) as exc:
        append_text(path, f"SESSION RESTORE FAILED: {exc}\n")
        return False
    ok = restored.host == original_host and restored.context is None and restored.is_privileged
    append_text(path, f"SESSION RESTORE: {restored.text}; expected EXEC: {ok}\n")
    return ok


def reserve_output_and_header(args: object, crawler: str, prompt: IOSPrompt) -> str:
    path = begin_output(crawler, args, prompt.host)
    output_header(path, crawler, prompt, args)
    return path


def run_mode_command(
    terminal: NativeTerminal,
    path: str,
    command: str,
    *,
    timeout: float = MAX_RESPONSE_SECONDS,
) -> tuple[str, IOSPrompt]:
    """Run only non-mutating IOS mode transitions used by the crawlers."""
    allowed = command in {"configure terminal", "end", "exit"}
    interface_match = re.fullmatch(r"interface\s+(\S+)", command, re.IGNORECASE)
    if interface_match and PHYSICAL_INTERFACE_RE.fullmatch(interface_match.group(1)):
        allowed = True
    if not allowed:
        raise ValueError("Refusing an unapproved IOS XE mode-transition command.")
    before = current_prompt(terminal)
    if before is None:
        raise IOSUnexpectedPrompt("No IOS XE prompt before mode transition.")
    append_text(path, f"\n{'=' * 78}\nSAFE MODE TRANSITION: {command}\n{'=' * 78}\n")
    offset = _capture_start(terminal, path)
    text_length = len(terminal.text)
    last_rx = terminal._last_rx
    try:
        terminal.send(command + "\r")
        wait_for_prompt(terminal, after_length=text_length, after_rx=last_rx, timeout=timeout)
    except Exception:
        if terminal.connected:
            try:
                cancel_length = len(terminal.text)
                cancel_rx = terminal._last_rx
                terminal.send("\x03")
                wait_for_prompt(
                    terminal,
                    after_length=cancel_length,
                    after_rx=cancel_rx,
                    timeout=min(timeout, 5.0),
                )
            except Exception:
                pass
        raise
    finally:
        terminal.stop_log()
    captured = _read_capture(path, offset)
    prompt = current_prompt(terminal)
    if prompt is None:
        raise IOSUnexpectedPrompt("IOS XE prompt was not recovered after mode transition.")
    append_text(path, f"\nTRANSITION STATUS: {classify_response(captured)}\n")
    return captured, prompt
