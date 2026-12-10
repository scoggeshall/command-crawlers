"""Explore IOS XE configuration contexts using help and existing interfaces only."""
from __future__ import annotations

from collections import deque

from command_crawlers.common.runtime import notify, parse_args
from command_crawlers.vendors.cisco.ios_xe.common import (
    IOSCommandTimeout,
    MAX_HELP_COMMANDS,
    MAX_HELP_DEPTH,
    MAX_MODE_INTERFACES,
    append_text,
    classify_response,
    collect_platform,
    confirm_and_connect,
    interface_context_prompt,
    parse_existing_physical_interfaces,
    parse_help_options,
    reserve_output_and_header,
    return_to_exec,
    run_help_query,
    run_mode_command,
    run_readonly_command,
)

TITLE = "Cisco IOS XE Configuration Mode Crawler"
CONFIG_CONTEXT = "(config)"
CONTEXT_HELP_LIMIT = 40


def _record_context(
    terminal,
    path: str,
    *,
    host: str,
    interface: str | None,
    total_queries: int,
) -> tuple[int, int, int]:
    queue = deque([("", 0)])
    visited = set()
    queried = unsupported = privilege_denied = 0
    expected_context = CONFIG_CONTEXT if interface is None else None
    while queue and queried < CONTEXT_HELP_LIMIT and total_queries + queried < MAX_HELP_COMMANDS:
        command, depth = queue.popleft()
        key = command.casefold()
        if key in visited:
            continue
        visited.add(key)
        queried += 1
        try:
            response, prompt = run_help_query(terminal, path, command)
            status = classify_response(response)
            if status == "unsupported":
                unsupported += 1
            elif status == "privilege-denied":
                privilege_denied += 1
            if prompt.host != host or not prompt.is_config:
                append_text(path, f"STOPPED CONTEXT: unexpected prompt {prompt.text}\n")
                break
            if interface is not None and not interface_context_prompt(prompt, host):
                append_text(path, f"STOPPED CONTEXT: expected interface mode, got {prompt.text}\n")
                break
            if expected_context and prompt.context != expected_context:
                append_text(path, f"STOPPED CONTEXT: expected global configuration, got {prompt.text}\n")
                break
            options = parse_help_options(response)
            append_text(path, f"\nHELP OPTIONS for `{command or '?'} ?`:\n")
            for token, description, literal in options:
                append_text(
                    path,
                    f"  {token}: {description}" + (" [followed]" if literal else " [recorded only]") + "\n",
                )
                child = f"{command} {token}".strip()
                if literal and depth < MAX_HELP_DEPTH and child.casefold() not in visited:
                    queue.append((child, depth + 1))
        except IOSCommandTimeout as exc:
            append_text(path, f"HELP TIMEOUT for `{command or '?'} ?`: {exc}\n")
            prompt = current_prompt(terminal)
            if not terminal.connected or prompt is None or not prompt.is_config:
                break
        except (ConnectionError, OSError) as exc:
            append_text(path, f"HELP FAILED for `{command or '?'} ?`: {exc}\n")
            if not terminal.connected:
                break
    return queried, unsupported, privilege_denied


def _run(args, terminal, original_prompt):
    if original_prompt.context is not None or not original_prompt.is_privileged:
        notify("Configuration mode discovery requires a privileged IOS XE EXEC prompt (hostname#).", TITLE)
        return

    output_path = reserve_output_and_header(args, "config_mode", original_prompt)
    append_text(
        output_path,
        "Safety: help requests use `?` only. Configuration mode is entered only to inspect existing physical interfaces.\n"
        "No discovered command is submitted with Enter. No configuration, save, or commit command is issued.\n",
    )
    metadata, _, _ = collect_platform(terminal, output_path)
    if not terminal.connected:
        notify(f"IOS XE disconnected during platform detection.\nOutput: {output_path}", TITLE)
        return

    try:
        interface_output, _ = run_readonly_command(
            terminal, output_path, "show ip interface brief"
        )
    except (IOSCommandTimeout, ConnectionError, OSError) as exc:
        append_text(output_path, f"\nINTERFACE INVENTORY FAILED: {exc}\n")
        interface_output = ""
    discovered = parse_existing_physical_interfaces(interface_output)
    interfaces = discovered[:MAX_MODE_INTERFACES]
    append_text(
        output_path,
        f"\nExisting physical interfaces detected: {len(discovered)}\n"
        f"Interfaces scheduled for context inspection (limit {MAX_MODE_INTERFACES}): {interfaces}\n"
        f"Additional interfaces skipped: {max(0, len(discovered) - len(interfaces))}\n"
        "VLAN, loopback, port-channel, and unrecognized interface identifiers are not entered.\n",
    )

    global_queries = unsupported = privilege_denied = 0
    entered = 0
    failures = 0
    try:
        _, prompt = run_mode_command(terminal, output_path, "configure terminal")
        if prompt.host != original_prompt.host or prompt.context != CONFIG_CONTEXT:
            append_text(output_path, f"\nCONFIGURATION ENTRY FAILED: unexpected prompt {prompt.text}\n")
            return
        append_text(output_path, f"\nACCESSIBLE CONTEXT: global configuration ({prompt.text})\n")
        counts = _record_context(
            terminal,
            output_path,
            host=original_prompt.host,
            interface=None,
            total_queries=0,
        )
        global_queries, unsupported, privilege_denied = counts

        for interface in interfaces:
            if not terminal.connected or global_queries + entered >= MAX_HELP_COMMANDS:
                break
            append_text(output_path, f"\n\n{'#' * 78}\nINTERFACE CONTEXT CANDIDATE: {interface}\n")
            try:
                _, prompt = run_mode_command(terminal, output_path, f"interface {interface}")
            except (IOSCommandTimeout, ConnectionError, OSError) as exc:
                failures += 1
                append_text(output_path, f"INACCESSIBLE CONTEXT: {interface}: {exc}\n")
                continue
            if not interface_context_prompt(prompt, original_prompt.host):
                failures += 1
                append_text(
                    output_path,
                    f"INACCESSIBLE CONTEXT: {interface}; prompt transition was {prompt.text}\n",
                )
                if prompt.context == CONFIG_CONTEXT:
                    continue
                break

            entered += 1
            append_text(output_path, f"ACCESSIBLE CONTEXT: interface {interface} ({prompt.text})\n")
            counts = _record_context(
                terminal,
                output_path,
                host=original_prompt.host,
                interface=interface,
                total_queries=global_queries + entered,
            )
            global_queries += counts[0]
            unsupported += counts[1]
            privilege_denied += counts[2]
            if not terminal.connected:
                break
            try:
                _, prompt = run_mode_command(terminal, output_path, "exit")
            except (IOSCommandTimeout, ConnectionError, OSError) as exc:
                failures += 1
                append_text(output_path, f"CONTEXT EXIT FAILED for {interface}: {exc}\n")
                break
            if prompt.host != original_prompt.host or prompt.context != CONFIG_CONTEXT:
                failures += 1
                append_text(output_path, f"CONTEXT EXIT FAILED for {interface}: reached {prompt.text}\n")
                break
            append_text(output_path, f"CONTEXT EXITED: {interface}; returned to {prompt.text}\n")

    except (IOSCommandTimeout, ConnectionError, OSError) as exc:
        failures += 1
        append_text(output_path, f"\nCRAWL FAILED: {exc}\n")
    finally:
        if not return_to_exec(terminal, output_path, original_prompt.host):
            failures += 1
            append_text(
                output_path,
                "\nSESSION RESTORE FAILED: unable to confirm return to the original privileged EXEC prompt.\n",
            )
            notify(
                "Could not confirm return to privileged EXEC. Check the console session before reuse.",
                TITLE,
            )

    append_text(
        output_path,
        "\nCRAWL SUMMARY\n"
        f"Platform: {metadata['platform']}\nIOS XE version: {metadata['version']}\n"
        f"Configuration help queries: {global_queries}\n"
        f"Accessible interface contexts: {entered}\n"
        f"Privilege-denied responses: {privilege_denied}\nUnsupported/invalid responses: {unsupported}\n"
        f"Other failures: {failures}\n",
    )
    notify(
        f"Configuration mode discovery finished.\nContexts entered: {entered}\nOutput: {output_path}",
        TITLE,
    )


def Main(args=None):
    args = parse_args() if args is None else args
    terminal, prompt = confirm_and_connect(
        args,
        TITLE,
        "This discovers global and existing physical-interface configuration contexts. Only `?` help and "
        "safe mode navigation are used; no configuration statements are applied or saved.",
        "MODECRAWL",
    )
    if terminal is None:
        return
    try:
        _run(args, terminal, prompt)
    finally:
        terminal.close()


if __name__ == "__main__":
    Main()
