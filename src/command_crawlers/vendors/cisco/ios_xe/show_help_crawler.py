"""Discover IOS XE operational show-command help without executing commands."""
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
    run_help_query,
)

TITLE = "Cisco IOS XE Show Help Crawler"


def _run(args, terminal, original_prompt):
    if original_prompt.context is not None:
        notify("Start this crawler from the IOS XE EXEC prompt, not configuration mode.", TITLE)
        return

    output_path = reserve_output_and_header(args, "show_help", original_prompt)
    append_text(
        output_path,
        "Scope: read-only `show` command help. Every discovered command is queried with `?` only.\n"
        "No discovered command is submitted with Enter.\n",
    )
    metadata, _, _ = collect_platform(terminal, output_path)
    if not terminal.connected:
        notify(f"IOS XE disconnected during platform detection.\nOutput: {output_path}", TITLE)
        return

    queue = deque([("show", 0)])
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
            append_text(output_path, f"\nHELP OPTIONS for `{command} ?`:\n")
            options = parse_help_options(response)
            for token, description, literal in options:
                append_text(
                    output_path,
                    f"  {token}: {description}" + (" [followed]" if literal else " [recorded only]") + "\n",
                )
                child = f"{command} {token}"
                if literal and depth < MAX_HELP_DEPTH and child.casefold() not in visited:
                    queue.append((child, depth + 1))
            if prompt.host != original_prompt.host or prompt.context is not None:
                append_text(output_path, f"\nSTOPPED: unexpected prompt transition to {prompt.text}\n")
                failures += 1
                break
        except IOSCommandTimeout as exc:
            failures += 1
            append_text(output_path, f"\nQUERY TIMEOUT for `{command} ?`: {exc}\n")
            prompt = current_prompt(terminal)
            if not terminal.connected or prompt is None or prompt.host != original_prompt.host:
                append_text(output_path, "STOPPED: the IOS XE prompt was not recovered.\n")
                break
        except (ConnectionError, OSError) as exc:
            failures += 1
            append_text(output_path, f"\nQUERY FAILED for `{command} ?`: {exc}\n")
            if not terminal.connected:
                break

    if queue and queried >= MAX_HELP_COMMANDS:
        append_text(output_path, f"\nSTOPPED: query limit {MAX_HELP_COMMANDS} reached.\n")
    if not terminal.connected:
        append_text(output_path, "\nCRAWL STOPPED: IOS XE session disconnected.\n")
    append_text(
        output_path,
        "\nCRAWL SUMMARY\n"
        f"Platform: {metadata['platform']}\n"
        f"IOS XE version: {metadata['version']}\n"
        f"Help queries: {queried}\nUnsupported/invalid responses: {unsupported}\n"
        f"Privilege-denied responses: {privilege_denied}\nOther failures: {failures}\n",
    )
    status = "finished" if terminal.connected else "stopped after session disconnect"
    notify(f"Show help discovery {status}.\nQueries: {queried}\nOutput: {output_path}", TITLE)


def Main(args=None):
    args = parse_args() if args is None else args
    terminal, prompt = confirm_and_connect(
        args,
        TITLE,
        "This discovers operational show-command help. It runs read-only platform/stack metadata commands, "
        "then queries `show` help using `?`; discovered commands are never executed.",
        "SHOWCRAWL",
    )
    if terminal is None:
        return
    try:
        _run(args, terminal, prompt)
    finally:
        terminal.close()


if __name__ == "__main__":
    Main()
