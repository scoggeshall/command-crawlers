"""Discover IOS XE global configuration syntax using help only."""
from __future__ import annotations

from collections import deque

from command_crawlers.common.runtime import notify, parse_args
from command_crawlers.vendors.cisco.ios_xe.common import (
    IOSCommandTimeout,
    MAX_HELP_COMMANDS,
    MAX_HELP_DEPTH,
    append_text,
    classify_response,
    collect_platform,
    confirm_and_connect,
    current_prompt,
    parse_help_options,
    reserve_output_and_header,
    return_to_exec,
    run_help_query,
    run_mode_command,
)

TITLE = "Cisco IOS XE Configuration Help Crawler"
CONFIG_CONTEXT = "(config)"


def _run(args, terminal, original_prompt):
    if original_prompt.context is not None or not original_prompt.is_privileged:
        notify("Configuration help requires a privileged IOS XE EXEC prompt (hostname#).", TITLE)
        return

    output_path = reserve_output_and_header(args, "config_help", original_prompt)
    append_text(
        output_path,
        "Scope: global configuration syntax. Help is requested with `?`; discovered commands are never entered.\n"
        "Only `configure terminal` is used to enter configuration mode. No configuration or save commands are issued.\n",
    )
    metadata, _, _ = collect_platform(terminal, output_path)
    if not terminal.connected:
        notify(f"IOS XE disconnected during platform detection.\nOutput: {output_path}", TITLE)
        return

    try:
        _, prompt = run_mode_command(terminal, output_path, "configure terminal")
        if prompt.host != original_prompt.host or prompt.context != CONFIG_CONTEXT or not prompt.is_privileged:
            append_text(output_path, f"\nCONFIGURATION ENTRY FAILED: unexpected prompt {prompt.text}\n")
            return

        queue = deque([("", 0)])
        visited = set()
        queried = 0
        unsupported = 0
        privilege_denied = 0
        failures = 0
        while queue and queried < MAX_HELP_COMMANDS:
            command, depth = queue.popleft()
            key = command.casefold()
            if key in visited:
                continue
            visited.add(key)
            queried += 1
            try:
                response, prompt = run_help_query(terminal, output_path, command)
                status = classify_response(response)
                if status == "unsupported":
                    unsupported += 1
                elif status == "privilege-denied":
                    privilege_denied += 1
                if prompt.host != original_prompt.host:
                    failures += 1
                    append_text(
                        output_path,
                        f"\nSTOPPED: unexpected device prompt transition to {prompt.text}\n",
                    )
                    break
                if prompt.context is None and prompt.is_privileged:
                    append_text(
                        output_path,
                        "\nRECOVERY: help query returned to privileged EXEC; "
                        "re-entering global configuration mode.\n",
                    )
                    _, prompt = run_mode_command(terminal, output_path, "configure terminal")
                if (
                    prompt.host != original_prompt.host
                    or prompt.context != CONFIG_CONTEXT
                    or not prompt.is_privileged
                ):
                    failures += 1
                    append_text(
                        output_path,
                        f"\nSTOPPED: unexpected configuration prompt transition to {prompt.text}\n",
                    )
                    break
                options = parse_help_options(response)
                append_text(output_path, f"\nHELP OPTIONS for `{command or '?'} ?`:\n")
                for token, description, literal in options:
                    append_text(
                        output_path,
                        f"  {token}: {description}" + (" [followed]" if literal else " [recorded only]") + "\n",
                    )
                    child = f"{command} {token}".strip()
                    if literal and depth < MAX_HELP_DEPTH and child.casefold() not in visited:
                        queue.append((child, depth + 1))
            except IOSCommandTimeout as exc:
                failures += 1
                append_text(output_path, f"\nQUERY TIMEOUT for `{command or '?'} ?`: {exc}\n")
                prompt = current_prompt(terminal)
                if not terminal.connected or prompt is None or prompt.context != CONFIG_CONTEXT:
                    append_text(output_path, "STOPPED: configuration prompt was not recovered.\n")
                    break
            except (ConnectionError, OSError) as exc:
                failures += 1
                append_text(output_path, f"\nQUERY FAILED for `{command or '?'} ?`: {exc}\n")
                if not terminal.connected:
                    break

        if queue and queried >= MAX_HELP_COMMANDS:
            append_text(output_path, f"\nSTOPPED: query limit {MAX_HELP_COMMANDS} reached.\n")
        append_text(
            output_path,
            "\nCRAWL SUMMARY\n"
            f"Platform: {metadata['platform']}\nIOS XE version: {metadata['version']}\n"
            f"Help queries: {queried}\nUnsupported/invalid responses: {unsupported}\n"
            f"Privilege-denied responses: {privilege_denied}\nOther failures: {failures}\n",
        )
    except (IOSCommandTimeout, ConnectionError, OSError) as exc:
        append_text(output_path, f"\nCRAWL FAILED: {exc}\n")
    finally:
        restored = return_to_exec(terminal, output_path, original_prompt.host)
        if not restored:
            append_text(
                output_path,
                "\nSESSION RESTORE FAILED: unable to confirm return to the original privileged EXEC prompt.\n",
            )
            notify(
                "Could not confirm return to privileged EXEC. Check the console session before reuse.",
                TITLE,
            )
    status = "finished" if restored else "finished, but CLI restoration was not confirmed"
    notify(f"Configuration help discovery {status}.\nOutput: {output_path}", TITLE)


def Main(args=None):
    args = parse_args() if args is None else args
    terminal, prompt = confirm_and_connect(
        args,
        TITLE,
        "This discovers global configuration syntax. It enters configuration mode only to request `?` help; "
        "no discovered command, configuration change, save, or commit command is executed.",
        "CONFIGCRAWL",
    )
    if terminal is None:
        return
    try:
        _run(args, terminal, prompt)
    finally:
        terminal.close()


if __name__ == "__main__":
    Main()
