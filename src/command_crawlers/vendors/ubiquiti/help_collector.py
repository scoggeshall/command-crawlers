# Ubiquiti airMAX BusyBox Help Collector
#
# The crawler connects to the device over SSH or serial.
#
# The device uses an ash shell and BusyBox, not a network-device CLI
# with context-sensitive "command ?" help. This collector therefore:
#
#   1. Captures the ash built-in command list with "help".
#   2. Captures the BusyBox overview and applet list with "busybox" and
#      "busybox --list".
#   3. Requests applet usage with "busybox APPLET --help".
#
# Commands are submitted with Enter because this is a Unix shell.
# Only help/list requests are sent. High-impact applets are skipped.
#
# Connection is created directly by this crawler.

import codecs
import datetime
import os
import re


SCRIPT_TITLE = "Ubiquiti BusyBox Help Collector"

from command_crawlers.common.runtime import NativeTerminal, confirm_prompt, notify, parse_args, project_output, unique_output_path

IDLE_SECONDS = 1
MAX_IDLE_CHECKS = 120

INITIAL_RENDER_DELAY_MS = 500
BETWEEN_COMMAND_DELAY_MS = 350

# Applets shown by the device's "busybox" output.
# The collector uses the BusyBox dispatcher for consistent help requests.
BUSYBOX_APPLETS = [
    "[", "[[", "adjtimex", "arping", "ash", "awk", "basename", "brctl",
    "bunzip2", "bzcat", "cat", "chgrp", "chmod", "chown", "chroot",
    "clear", "cp", "crond", "crontab", "cut", "date", "dd", "depmod",
    "df", "diff", "dirname", "dmesg", "du", "echo", "egrep", "env",
    "expr", "false", "fgrep", "find", "free", "garp", "getty", "grep",
    "gunzip", "gzip", "halt", "head", "hexdump", "hostid", "hwclock",
    "id", "ifconfig", "init", "insmod", "kill", "killall", "killall5",
    "klogd", "less", "ln", "lock", "logger", "login", "logread", "ls",
    "lsmod", "md5sum", "mesg", "mkdir", "mkfifo", "mknod", "mktemp",
    "modprobe", "mount", "mv", "netmsg", "netstat", "nice", "nslookup",
    "passwd", "patch", "pgrep", "pidof", "ping", "ping6", "pivot_root",
    "pkill", "poweroff", "printf", "ps", "pwd", "pwdog", "rdate",
    "realpath", "reboot", "reset", "rm", "rmdir", "rmmod", "route",
    "sed", "seq", "sh", "sleep", "sort", "start-stop-daemon", "switch_root",
    "sync", "sysctl", "syslogd", "tail", "tar", "tee", "telnet", "telnetd",
    "test", "tftp", "time", "top", "touch", "tr", "traceroute",
    "traceroute6", "true", "udhcpc", "umount", "uname", "uniq", "uptime",
    "uudecode", "uuencode", "vconfig", "vi", "watchdog", "wc", "wget",
    "which", "xargs", "yes", "zcat", "zcip"
]

# These applets can affect system state or interrupt access if invoked
# without reliable help handling. They are listed in the report as skipped.
SKIP_APPLETS = [
    "halt", "poweroff", "reboot", "init", "switch_root",
    "kill", "killall", "killall5", "pkill", "passwd", "login",
    "mount", "umount", "insmod", "rmmod", "modprobe",
    "start-stop-daemon", "watchdog", "crond", "crontab"
]


def _run(args, terminal):

    if not terminal.connected:
        notify(
            "Not connected. Connect to the Ubiquiti device over SSH first.",
            SCRIPT_TITLE
        )
        return

    
    connection = terminal

    
    

    clear_command_line(terminal)
    prompt = get_prompt(terminal)

    if prompt == "":
        notify(
            "Could not detect the shell prompt.",
            SCRIPT_TITLE
        )
        return

    hostname = hostname_from_prompt(prompt)

    safe_applets = []
    for applet in BUSYBOX_APPLETS:
        if applet not in SKIP_APPLETS:
            safe_applets.append(applet)

    confirmation = confirm_prompt(
        "This will collect Ubiquiti ash/BusyBox help information.\n\n"
        "Connection: Standalone SSH or serial connection\n"
        "Shell built-in query: help\n"
        "BusyBox applet-list query: busybox --list\n"
        "Applet help requests: " + str(len(safe_applets)) + "\n"
        "High-impact applets skipped: " + str(len(SKIP_APPLETS)) + "\n\n"
        "Each applet help request is submitted as:\n"
        "busybox APPLET --help\n\n"
        "No configuration commands will be run.\n\n"
        "Type COLLECT to continue.",
        SCRIPT_TITLE,
        "",
        False,
        args=args,
    )

    if confirmation is None:
        return

    if confirmation.strip().upper() != "COLLECT":
        notify("Canceled.", SCRIPT_TITLE)
        return

    output_root = project_output("ubiquiti", "help", args=args)

    timestamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    log_path = unique_output_path(
        output_root,
        timestamp + "_" + sanitize_filename(hostname) +
        "_ubiquiti-help.txt"
    )

    previous_logging = connection.logging
    previous_log_file = connection.log_path

    completed = 0
    failures = 0

    try:
        if connection.logging:
            connection.stop_log()

        connection.log_path = log_path
        write_header(log_path, prompt, safe_applets)

        # Ash built-ins: ash's "help" lists built-ins; it does not provide
        # a uniform per-built-in usage interface.
        completed += run_logged_command(
            connection, terminal, log_path, "Shell built-ins", "help"
        )

        # Capture the BusyBox version, usage, and complete applet inventory.
        completed += run_logged_command(
            connection, terminal, log_path, "BusyBox version and overview", "busybox"
        )
        completed += run_logged_command(
            connection, terminal, log_path, "BusyBox applet inventory", "busybox --list"
        )

        for applet in safe_applets:
            try:
                run_logged_command(
                    connection,
                    terminal,
                    log_path,
                    "BusyBox applet help: " + applet,
                    "busybox " + applet + " --help"
                )
                completed += 1
            except Exception as exc:
                failures += 1
                try:
                    if connection.logging:
                        connection.stop_log()
                except Exception:
                    pass

                append_text(
                    log_path,
                    "\nCOLLECTION ERROR for " + applet + ": " +
                    str(exc) + "\n"
                )
                clear_command_line(terminal)

        append_text(
            log_path,
            "\n" + ("=" * 80) + "\n"
            "COLLECTION SUMMARY\n"
            + ("=" * 80) + "\n"
            "Successful command requests: " + str(completed) + "\n"
            "Collection failures: " + str(failures) + "\n"
            "Skipped high-impact applets:\n"
        )

        for applet in SKIP_APPLETS:
            append_text(log_path, "  " + applet + "\n")

    finally:
        try:
            if connection.logging:
                connection.stop_log()
        except Exception:
            pass

        try:
            connection.log_path = previous_log_file
        except Exception:
            pass

        if previous_logging and previous_log_file != "":
            try:
                connection.start_log()
            except Exception:
                pass

    notify(
        "Ubiquiti help collection complete.\n\n"
        "Successful command requests: " + str(completed) + "\n"
        "Failures: " + str(failures) + "\n\n"
        "Log file:\n" + log_path,
        SCRIPT_TITLE
    )


def run_logged_command(connection, terminal, path, section, command):
    append_text(
        path,
        "\n" + ("=" * 80) + "\n" +
        section + "\n" +
        "Command: " + command + "\n" +
        ("=" * 80) + "\n"
    )

    capture_start = get_file_size(path)

    # Enable native terminal's native connection logging for this command.
    connection.start_log()

    try:
        clear_command_line(terminal)
        terminal.send(command + "\r")
        terminal.pause(INITIAL_RENDER_DELAY_MS)
        wait_for_screen_idle(terminal)
        terminal.pause(BETWEEN_COMMAND_DELAY_MS)
    finally:
        # Stop logging to flush the response before reading the file.
        if connection.logging:
            connection.stop_log()

    captured = read_file_from_offset(path, capture_start)
    cleaned = normalize_log_text(captured)

    append_text(
        path,
        "\n--- End of response (" +
        str(len(cleaned)) + " captured characters) ---\n"
    )

    return 1


def clear_command_line(terminal):
    # Ctrl+C clears a partially typed shell command.
    terminal.send(chr(3))
    terminal.pause(200)


def wait_for_screen_idle(terminal):
    checks = 0

    while checks < MAX_IDLE_CHECKS:
        moved = terminal.wait_for_idle(IDLE_SECONDS)

        if not moved:
            return

        checks += 1


def get_prompt(terminal):
    row = terminal.current_row
    column = terminal.current_column - 1

    if column < 1:
        column = 1

    value = terminal.extract_line(row, 0, row, column)
    return value.strip()


def hostname_from_prompt(prompt):
    value = prompt.strip()

    # Example: XW.v6.2.0#
    value = re.sub(r"[#>$]\s*$", "", value).strip()

    if value == "":
        return "UNKNOWN"

    return value.split()[-1]


def write_header(path, prompt, safe_applets):
    lines = [
        "Ubiquiti airMAX BusyBox Help Collection\n",
        "Generated: " + datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S") + "\n",
        "Prompt: " + prompt + "\n",
        "Transport: Standalone SSH or serial connection\n",
        "Shell: ash / BusyBox\n",
        "Help method: help; busybox --list; busybox APPLET --help\n",
        "Safe applets queued: " + str(len(safe_applets)) + "\n",
        "\n"
    ]

    write_text(path, "".join(lines))


def normalize_log_text(value):
    if value is None:
        return ""

    value = str(value)
    value = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", value)
    value = value.replace("\x1b", "")
    value = value.replace("\n\r", "\n")
    value = value.replace("\r\n", "\n")
    value = value.replace("\r", "\n")
    return value


def get_file_size(path):
    if not os.path.exists(path):
        return 0

    return os.path.getsize(path)


def read_file_from_offset(path, offset):
    handle = open(path, "rb")

    try:
        handle.seek(offset)
        data = handle.read()
    finally:
        handle.close()

    try:
        return data.decode("utf-8")
    except Exception:
        pass

    try:
        return data.decode("cp1252")
    except Exception:
        pass

    return data.decode("latin-1", "replace")


def sanitize_filename(value):
    value = str(value).strip()
    value = re.sub(r"[^A-Za-z0-9_.-]+", "-", value)
    value = value.strip("-._")

    if value == "":
        return "UNKNOWN"

    return value


def ensure_directory(path):
    if not os.path.exists(path):
        os.makedirs(path)


def write_text(path, data):
    handle = codecs.open(path, "w", "utf-8")

    try:
        handle.write(data)
    finally:
        handle.close()


def append_text(path, data):
    handle = codecs.open(path, "a", "utf-8")

    try:
        handle.write(data)
        handle.flush()
    finally:
        handle.close()



def Main(args=None):
    args = parse_args() if args is None else args
    terminal = NativeTerminal(args)
    try:
        terminal.connect()
        return _run(args, terminal)
    finally:
        terminal.close()


if __name__ == "__main__":
    Main()
