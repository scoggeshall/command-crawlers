# Command Crawlers

Command Crawlers connects to network devices and collects command help and
verification output. Python manages connections and terminal streams directly:
Paramiko provides SSH and pySerial provides serial access. No external terminal
application is required.

## Layout

- `src/command_crawlers/common/runtime.py` — SSH/serial transport, terminal stream buffering, output capture, and CLI arguments.
- `src/command_crawlers/vendors/apc/nmc/` — APC NMC help crawler.
- `src/command_crawlers/vendors/extreme/switch_engine/` — Switch Engine help and configuration-context crawlers.
- `src/command_crawlers/vendors/extreme/fabric_engine/` — Fabric Engine help, configuration-context, and baseline verification crawlers.
- `src/command_crawlers/vendors/cisco/ios_xe/` — IOS XE show-help, configuration-help, and configuration-mode discovery crawlers.
- `src/command_crawlers/vendors/ubiquiti/` — Ubiquiti BusyBox help collector.
- `outputs/` — generated results.

`tests/` contains hardware-free unit tests. Imports do not connect to devices.

## Install

Python 3.10 or later is required. From the repository root in PowerShell:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
$env:PYTHONPATH = "$PWD\src"
```

On Linux/macOS, activate the virtual environment with
`source .venv/bin/activate` and use `export PYTHONPATH="$PWD/src"`.
Install `requirements.txt` in the active environment as above.

## Configuration

The following environment variables provide defaults; command-line options
override them.

| Environment variable | Option | Purpose |
|---|---|---|
| `CRAWLER_TRANSPORT` | `--transport` | `serial` (default) or `ssh` |
| `CRAWLER_HOST` | `--host` | SSH host |
| `CRAWLER_USERNAME` | `--username` | SSH username |
| `CRAWLER_PASSWORD` | `--password` | SSH password |
| `CRAWLER_SSH_KEY` | `--key` | SSH private-key path |
| `CRAWLER_SERIAL_PORT` | `--device` | Serial port |
| `CRAWLER_BAUD` | `--baud` | Baud rate, default 9600 |
| `CRAWLER_OUTPUT_DIR` | `--output-dir` | Output root |

`--port`, `--connect-timeout`, and `--read-timeout` configure connection
behavior. `--data-bits`, `--parity`, and `--stop-bits` configure serial framing.
Use `--help` on any crawler for all options. **`--yes` bypasses the crawler's
interactive confirmation prompt** by supplying its expected confirmation
word; it can authorize operations that change running configuration without
further approval. It does not supply SSH credentials or answer device-side
prompts. Review the crawler and target before using it. Prefer a password
prompt or environment variable over `--password`, which can be visible in
process listings and shell history.

## SSH example

```powershell
python -m command_crawlers.vendors.extreme.switch_engine.show_help_crawler `
  --transport ssh --host 192.0.2.10 --username admin
```

The script prompts for a password unless a key or password environment variable is configured. System known-host keys are checked and unknown host keys are rejected by default. Use `--trust-new-host-key` only when you have independently verified the device; keys accepted this way are not persisted by this application.

```powershell
$env:CRAWLER_PASSWORD = "your-password"
python -m command_crawlers.vendors.extreme.fabric_engine.show_help_crawler `
  --transport ssh --host 192.0.2.20 --username admin
Remove-Item Env:CRAWLER_PASSWORD
```

## Serial example

```powershell
python -m command_crawlers.vendors.extreme.fabric_engine.config_help_crawler `
  --transport serial --device COM3 --baud 9600 --data-bits 8 --parity N --stop-bits 1
```

## Crawler modules

| Device family | Module |
|---|---|
| APC NMC | `command_crawlers.vendors.apc.nmc.help_crawler` |
| Switch Engine configuration help | `command_crawlers.vendors.extreme.switch_engine.config_help_crawler` |
| Switch Engine configuration context | `command_crawlers.vendors.extreme.switch_engine.config_mode_crawler` |
| Switch Engine show help | `command_crawlers.vendors.extreme.switch_engine.show_help_crawler` |
| Fabric Engine baseline verification | `command_crawlers.vendors.extreme.fabric_engine.baseline_verification_crawler` |
| Fabric Engine configuration help | `command_crawlers.vendors.extreme.fabric_engine.config_help_crawler` |
| Fabric Engine configuration context | `command_crawlers.vendors.extreme.fabric_engine.config_mode_crawler` |
| Fabric Engine show help | `command_crawlers.vendors.extreme.fabric_engine.show_help_crawler` |
| Ubiquiti | `command_crawlers.vendors.ubiquiti.help_collector` |
| Cisco IOS XE show help | `command_crawlers.vendors.cisco.ios_xe.show_help_crawler` |
| Cisco IOS XE configuration help | `command_crawlers.vendors.cisco.ios_xe.config_help_crawler` |
| Cisco IOS XE configuration mode | `command_crawlers.vendors.cisco.ios_xe.config_mode_crawler` |

### Cisco IOS XE crawlers

The IOS XE crawlers use the shared Paramiko/pySerial runtime. Serial is the
default transport; specify `--transport ssh` to use SSH. SSH host-key checking
remains enabled by default; add the switch host key to the user's known-hosts
file before connecting. Provide credentials through the normal username/password
prompt or existing runtime environment variables. The crawlers automatically
send `enable` when connected at an unprivileged EXEC prompt (`hostname>`), and
request the enable password if IOS XE requires one. The configuration crawlers
require privileged EXEC (`hostname#`) before proceeding.

PowerShell examples (set `CRAWLER_HOST` and `CRAWLER_USERNAME` to your device
and account first; password is prompted securely):

```powershell
python -m command_crawlers.vendors.cisco.ios_xe.show_help_crawler `
  --transport ssh --host $env:CRAWLER_HOST --username $env:CRAWLER_USERNAME

python -m command_crawlers.vendors.cisco.ios_xe.config_help_crawler `
  --transport ssh --host $env:CRAWLER_HOST --username $env:CRAWLER_USERNAME

python -m command_crawlers.vendors.cisco.ios_xe.config_mode_crawler `
  --transport ssh --host $env:CRAWLER_HOST --username $env:CRAWLER_USERNAME
```

Serial example:

```powershell
python -m command_crawlers.vendors.cisco.ios_xe.show_help_crawler `
  --device COM3 --baud 9600
```

The show crawler records `show version` and `show switch` output, extracts
platform/version/image and available stack-member state, then recursively asks
`show ... ?` within depth and query limits. Unsupported and privilege-denied
responses are recorded and do not by themselves stop traversal. IOS XE pager
prompts are continued with a space. The configuration-help crawler enters
configuration mode only to ask `?`; discovered configuration commands are not
entered. The configuration-mode crawler obtains the physical interface list
from `show ip interface brief`, explores only recognized existing physical
interfaces (up to 32) and uses `exit`/`end` only for mode navigation. Help
traversal is bounded by a depth limit of 5 and a maximum of 500 queries per
crawler run.

These crawlers do not issue configuration statements, save/commit, or alter
terminal paging settings. If a timeout or unexpected prompt prevents confirming
the return to EXEC, inspect the session before reusing it. The crawler cannot
guarantee access to help hidden by privilege, platform/release differences, or
device authorization. Stack information is recorded as reported by IOS XE; a
stack member being `Ready` does not mean every command exists on that member.

For the first physical-device trial, verify the switch host key and configure
the management address and an account that lands at a privileged EXEC prompt:

```powershell
$env:CRAWLER_HOST = "<switch-management-address>"
$env:CRAWLER_USERNAME = "<privileged-username>"
python -m command_crawlers.vendors.cisco.ios_xe.show_help_crawler `
  --transport ssh --host $env:CRAWLER_HOST --username $env:CRAWLER_USERNAME `
  --output-dir .\outputs
```

Confirm the interactive `SHOWCRAWL` prompt, then inspect the output and
platform/stack metadata before trying either configuration discovery crawler.
No crawler has been validated against physical hardware by the unit tests.

### Behavior and confirmation

Without `--yes`, each crawler asks for the indicated confirmation word after
connecting and detecting a prompt. Most send Ctrl+C to clear the command line
before confirmation; the APC collector does not. Canceling the crawler prompt
prevents the subsequent collection, but not those connection and prompt-detection
steps.

| Crawler | Confirmation | Commands and cleanup |
|---|---|---|
| APC NMC help | `COLLECT` | Queries a fixed list with `command ?` and cancels each partial command. |
| Switch Engine show help | `SHOWCRAWL` | Recursively queries `show ?`; executes metadata and paging commands as described below. |
| Switch Engine configuration help | `CONFIGCRAWL` | Queries `configure ?` and literal descendants without executing discovered commands; also executes metadata and paging commands. |
| Switch Engine configuration context | `CONTEXTCRAWL` | Queries multiple roots with example placeholder values; does not execute discovered commands, but does execute metadata and paging commands. |
| Fabric Engine show help | `CRAWL` | Recursively queries `show ?` and sets terminal length to 64. |
| Fabric Engine configuration help | `CRAWL` | Sets terminal length to 64, enters global configuration mode, queries help, and attempts to return to EXEC mode. |
| Fabric Engine configuration mode | `MODECRAWL` | Enters configured profiles; entry commands may change running configuration. Profile cleanup and return to EXEC mode are attempted. |
| Fabric Engine baseline verification | `BUILDVERIFY` | Builds disposable configuration, runs verification show commands, and attempts cleanup. |
| Ubiquiti help | `COLLECT` | Executes shell `help`, `busybox`, `busybox --list`, and applet help commands; selected high-impact applets are skipped. |

Switch Engine crawlers execute `show management` to inspect paging, and, when
needed, `disable cli paging`; they attempt to restore paging with
`enable cli paging`. They also execute `show version` and `show switch` for metadata.
Restoration can fail, so check the output and restore paging manually if needed.
**Known limitation:** if the paging state cannot be determined, the current
code raises an error instead of offering a working follow-up confirmation; the
help crawl does not proceed, even with `--yes`.

Fabric Engine crawlers set terminal length to 64 and do not restore the prior
value. The configuration-mode and baseline crawlers do not save configuration,
but cleanup may fail or be interrupted, and cleanup commands can affect
pre-existing objects matching their test values. Review the configured profiles,
baseline values, and cleanup commands before use; use only an approved offline,
lab, or decommissioned device, and verify its state afterward.

## Output locations

Results are written under the repository's `outputs/` directory, grouped by
vendor, family, and crawler type, for example
`outputs/extreme/fabric_engine/show_help/`, `outputs/apc/nmc/help/`, or
`outputs/cisco/ios_xe/show_help/`.
Files contain a timestamp, hostname, and crawler suffix. Concurrent or repeated
runs with the same filename receive a numbered suffix instead of overwriting
earlier results. Fabric configuration crawlers use per-run temporary capture
directories; interrupted runs may leave those directories behind.

Set `CRAWLER_OUTPUT_DIR` or pass `--output-dir` to override the output root for the current run.

## GUI integration

Each crawler exposes `Main(args=...)` and owns its own connection. A future
PySide6 worker can invoke the same crawler with a separate configuration:

```python
from command_crawlers.common.runtime import default_args
from command_crawlers.vendors.apc.nmc import help_crawler

config = default_args()
config.host = "192.0.2.10"
config.username = "admin"
config.output_dir = "results"
help_crawler.Main(config)
```

Currently the crawlers are synchronous and use console prompts and output;
GUI-safe confirmation, progress callbacks, and cancellation are not yet
implemented. Run them in worker threads only after providing those integrations;
`--yes` is not a substitute for reviewing potentially destructive operations.

## Adding a crawler

Place device-specific code under `src/command_crawlers/vendors/<vendor>/<family>/`
and use the shared runtime for connection, stream capture, configuration and
output paths. Expose an import-safe `Main(args=None)` that parses CLI arguments
only when no configuration is supplied, creates and closes its terminal, and
reserves output using `unique_output_path`. Preserve device-specific safety
confirmations and add mocked tests under `tests/`.

Run tests from the repository root with `python -m unittest discover -s tests -v`
after setting `PYTHONPATH` as above.

## Operational caution

The Fabric Engine baseline verification and configuration mode crawlers may
modify running configuration; cleanup is attempted but not guaranteed.
Captured command output can itself contain sensitive device data: protect output
directories accordingly.
