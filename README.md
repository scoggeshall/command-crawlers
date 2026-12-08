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
| `CRAWLER_TRANSPORT` | `--transport` | `ssh` (default) or `serial` |
| `CRAWLER_HOST` | `--host` | SSH host |
| `CRAWLER_USERNAME` | `--username` | SSH username |
| `CRAWLER_PASSWORD` | `--password` | SSH password |
| `CRAWLER_SSH_KEY` | `--key` | SSH private-key path |
| `CRAWLER_SERIAL_PORT` | `--device` | Serial port |
| `CRAWLER_BAUD` | `--baud` | Baud rate, default 9600 |
| `CRAWLER_OUTPUT_DIR` | `--output-dir` | Output root |

`--port`, `--connect-timeout`, and `--read-timeout` configure connection
behavior. `--data-bits`, `--parity`, and `--stop-bits` configure serial framing.
Use `--help` on any crawler for all options. `--yes` automatically answers
the crawler's confirmation prompt, including prompts for operations that can
change configuration. Prefer a password prompt or environment variable over
`--password`, which can be visible in process listings and shell history.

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

## Output locations

Results are written under the repository's `outputs/` directory, grouped by
vendor, family, and crawler type, for example
`outputs/extreme/fabric_engine/show_help/` or `outputs/apc/nmc/help/`.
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
modify running configuration; cleanup is attempted but not guaranteed. Review
their confirmation and commands and run them only on an approved offline lab or
test device. Captured command output can itself contain sensitive device data:
protect output directories accordingly.
