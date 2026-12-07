# $language = "python"
# $interface = "1.0"

# APC NMC Command Help Collector
#
# Run from a native Python 3 terminal after connecting to an APC Network Management Card
# over SSH. The script queries the help for each known top-level command:
#
#     command ?
#
# It does not execute the commands themselves, change configuration,
# reboot the NMC, or perform UPS operations.
#
# Output:
#     C:\scripts\command-crawlers\outputs\apc-nmc\
#
# This is a simple, fixed-list collector. It does not recursively follow
# subcommands or dynamically parse the help output.

import codecs
import datetime
import os
import re



from command_crawlers.common.runtime import ARGS, NativeTerminal, confirm_prompt, notify, project_output, set_args

SCRIPT_TITLE = "APC NMC Command Help Collector"

OUTPUT_ROOT = project_output("apc/nmc")

# Wait until the terminal cursor has stopped moving.
IDLE_SECONDS = 1
MAX_IDLE_CHECKS = 120

INITIAL_RENDER_DELAY_MS = 750
AFTER_CANCEL_DELAY_MS = 400
BETWEEN_COMMAND_DELAY_MS = 500

# Commands confirmed by the NMC3 device's top-level '?' output.
# Keep this list aligned with the NMC model/firmware being documented.
SYSTEM_COMMANDS = [
    "about",
    "alarmcount",
    "boot",
    "bye",
    "cd",
    "clrrst",
    "console",
    "date",
    "delete",
    "dir",
    "dns",
    "eapol",
    "email",
    "eventlog",
    "exit",
    "firewall",
    "format",
    "ftp",
    "help",
    "lang",
    "lastrst",
    "ldap",
    "ledblink",
    "logzip",
    "netstat",
    "ntp",
    "ping",
    "portspeed",
    "prompt",
    "pwd",
    "quit",
    "radius",
    "reboot",
    "resetToDef",
    "connection",
    "smtp",
    "snmp",
    "snmptrap",
    "snmpv3",
    "ssh",
    "ssl",
    "system",
    "tacacs+",
    "tcpip",
    "tcpip6",
    "user",
    "userauth",
    "userdflt",
    "web",
    "whoami",
    "xferINI",
    "xferStatus",
]

DEVICE_COMMANDS = [
    "ups",
    "detstatus",
    "cfgshutdn",
    "cfgpower",
    "upsabout",
    "cfgoutlet",
    "upsfwupdate",
    "modbus",
    "bacnet",
    "ethernetip",
]


def Main(args=ARGS):
    global ARGS
    ARGS = args
    set_args(args)
    terminal = NativeTerminal(args)
    terminal.connect()

    if not terminal.connected:
        notify(
            "Not connected. Connect to the APC NMC over SSH first.",
            SCRIPT_TITLE
        )
        return

    
    connection = terminal

    # Use native device connection logging to capture displayed output.
    
    

    # Detect the existing prompt without sending control characters.
    prompt = get_prompt(terminal)

    if prompt == "":
        notify(
            "Could not detect the NMC command prompt.",
            SCRIPT_TITLE
        )
        return

    hostname = hostname_from_prompt(prompt)

    confirmation = confirm_prompt(
        "This will query help for the NMC top-level commands.\n\n"
        "Connection: Standalone SSH or serial connection\n"
        "Commands: " + str(len(SYSTEM_COMMANDS) + len(DEVICE_COMMANDS)) + "\n\n"
        "Only '<command> ?' help requests are sent.\n"
        "No command is executed without the question mark.\n\n"
        "Type COLLECT to continue.",
        SCRIPT_TITLE,
        "",
        False
    )

    if confirmation is None:
        return

    if confirmation.strip().upper() != "COLLECT":
        notify("Canceled.", SCRIPT_TITLE)
        return

    ensure_directory(OUTPUT_ROOT)

    timestamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    log_path = os.path.join(
        OUTPUT_ROOT,
        timestamp + "_" + sanitize_filename(hostname) + "_nmc-help.txt"
    )

    previous_logging = connection.logging
    previous_log_file = connection.log_path

    commands = SYSTEM_COMMANDS + DEVICE_COMMANDS
    completed = 0
    failures = 0

    try:
        # Temporarily use a dedicated log file.
        if connection.logging:
            connection.stop_log()

        connection.log_path = log_path
        write_header(log_path, prompt, commands)

        for command in commands:
            if not connection.connected:
                append_text(
                    log_path,
                    "\nSTOPPED: device connection is no longer connected.\n"
                )
                break

            completed += 1

            section_header = build_section_header(command, 1, completed)
            append_text(log_path, section_header)
            capture_start = get_file_size(log_path)

            try:
                connection.start_log()

                connected = run_help_query(terminal, connection, command)

                if connection.logging:
                    connection.stop_log()

                captured = read_file_from_offset(log_path, capture_start)
                cleaned = normalize_log_text(captured)

                append_text(
                    log_path,
                    "\n--- End of response (" +
                    str(len(cleaned)) + " captured characters) ---\n"
                )

                if not connected:
                    append_text(
                        log_path,
                        "\nSTOPPED: device connection disconnected or send failed.\n"
                    )
                    failures += 1
                    break

            except Exception as exc:
                failures += 1

                try:
                    if connection.logging:
                        connection.stop_log()
                except Exception:
                    pass

                append_text(
                    log_path,
                    "\nCOLLECTION ERROR: " + str(exc) + "\n"
                    "Collection stopped to avoid sending commands to a "
                    "disconnected connection.\n"
                )
                break

        append_text(
            log_path,
            "\n" + ("=" * 80) + "\n"
            "COLLECTION SUMMARY\n"
            + ("=" * 80) + "\n"
            "Commands queried: " + str(completed) + "\n"
            "Failures: " + str(failures) + "\n"
        )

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

        # Restore the user's prior logging connection, if one was active.
        if previous_logging and previous_log_file != "":
            try:
                connection.start_log()
            except Exception:
                pass

    notify(
        "NMC help collection complete.\n\n"
        "Commands queried: " + str(completed) + "\n"
        "Failures: " + str(failures) + "\n\n"
        "Log file:\n" + log_path,
        SCRIPT_TITLE
    )


def run_help_query(terminal, connection, command):
    """
    Query one NMC command's help.

    The previous command is already canceled at the end of its query, so
    do not send an extra Ctrl+C before every command. This avoids needless
    control characters and reduces the chance of a send during disconnect.
    """
    if not connection.connected:
        return False

    try:
        terminal.send(command + " ?")
    except Exception:
        return False

    terminal.pause(INITIAL_RENDER_DELAY_MS)

    try:
        wait_for_screen_idle(terminal)
    except Exception:
        pass

    # Cancel the incomplete command line without executing it.
    if not connection.connected:
        return False

    try:
        terminal.send(chr(3))
    except Exception:
        return False

    terminal.pause(AFTER_CANCEL_DELAY_MS)

    if connection.connected:
        try:
            wait_for_screen_idle(terminal)
        except Exception:
            pass

    terminal.pause(BETWEEN_COMMAND_DELAY_MS)
    return bool(connection.connected)


def wait_for_screen_idle(terminal):
    checks = 0

    while checks < MAX_IDLE_CHECKS:
        moved = terminal.wait_for_idle(IDLE_SECONDS)

        if not moved:
            return

        checks += 1


def get_prompt(terminal):
    """
    Find the NMC prompt in the visible terminal buffer.

    native terminal terminal.Get uses one-based row/column coordinates. Scan the
    current visible terminal from bottom to top because startup banners can
    leave the cursor away from the prompt.
    """
    try:
        rows = terminal.rows
        columns = terminal.columns
    except Exception:
        rows = terminal.current_row
        columns = terminal.current_column

    first_row = max(1, rows - 12)

    for row in range(rows, first_row - 1, -1):
        try:
            line = terminal.extract_line(row, 1, row, columns)
        except Exception:
            continue

        line = normalize_log_text(line).strip()
        if not line:
            continue

        match = re.search(r"([A-Za-z0-9_.:-]+[>#])\s*$", line)
        if match:
            return match.group(1)

    # Fallback: inspect the current row up to the cursor.
    try:
        row = terminal.current_row
        column = max(1, terminal.current_column)
        line = terminal.extract_line(row, 1, row, column)
        match = re.search(
            r"([A-Za-z0-9_.:-]+[>#])\s*$",
            normalize_log_text(line).strip()
        )
        if match:
            return match.group(1)
    except Exception:
        pass

    return ""


def hostname_from_prompt(prompt):
    value = prompt.strip()

    if value.endswith("#") or value.endswith(">"):
        value = value[:-1]

    value = value.strip()

    if value == "":
        return "UNKNOWN"

    # Prompts such as "apc>" become "apc".
    return value.split()[-1]


def write_header(path, prompt, commands):
    lines = [
        "APC NMC Command Help Collection\n",
        "Generated: " + datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S") + "\n",
        "Prompt: " + prompt + "\n",
        "Transport: Standalone SSH or serial connection\n",
        "Method: Send '<command> ?' and capture displayed output\n",
        "Commands queued: " + str(len(commands)) + "\n",
        "Note: This script does not execute the commands themselves.\n",
        "\nSYSTEM COMMANDS\n",
    ]

    for command in SYSTEM_COMMANDS:
        lines.append(command + "\n")

    lines.append("\nDEVICE COMMANDS\n")

    for command in DEVICE_COMMANDS:
        lines.append(command + "\n")

    lines.append("\n")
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



if __name__ == "__main__":
    Main()
