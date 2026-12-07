# Native Network Crawlers

Python owns the device connection and terminal byte stream. The crawlers do not depend on an external terminal application.

## Layout

- `src/network_crawlers/common/runtime.py` — SSH/serial transport, terminal stream buffering, output capture, and CLI arguments.
- `src/network_crawlers/vendors/apc/nmc/` — APC NMC help crawler.
- `src/network_crawlers/vendors/extreme/switch_engine/` — Switch Engine help and configuration-context crawlers.
- `src/network_crawlers/vendors/extreme/fabric_engine/` — Fabric Engine help, configuration-context, and baseline verification crawlers.
- `src/network_crawlers/vendors/ubiquiti/` — Ubiquiti BusyBox help collector.
- `outputs/` — generated results.

The crawler entry points accept an argument namespace through `Main(args=...)`, so a future PySide6 worker can supply connection settings and run the same crawler logic. Keep GUI widgets out of the vendor crawler modules.

## Install

From the repository root in PowerShell:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
$env:PYTHONPATH = "$PWD\src"
```

## SSH example

```powershell
python -m network_crawlers.vendors.extreme.switch_engine.show_help_crawler `
  --transport ssh --host 192.0.2.10 --username admin
```

The script prompts for a password unless a key or password environment variable is configured. Unknown host keys are rejected by default. Use `--trust-new-host-key` only when you have independently verified the device.

```powershell
$env:CRAWLER_PASSWORD = "your-password"
python -m network_crawlers.vendors.extreme.fabric_engine.show_help_crawler `
  --transport ssh --host 192.0.2.20 --username admin
Remove-Item Env:CRAWLER_PASSWORD
```

## Serial example

```powershell
python -m network_crawlers.vendors.extreme.fabric_engine.config_help_crawler `
  --transport serial --device COM3 --baud 9600
```

## Crawler modules

| Device family | Module |
|---|---|
| APC NMC | `network_crawlers.vendors.apc.nmc.help_crawler` |
| Switch Engine configuration help | `network_crawlers.vendors.extreme.switch_engine.config_help_crawler` |
| Switch Engine configuration context | `network_crawlers.vendors.extreme.switch_engine.config_mode_crawler` |
| Switch Engine show help | `network_crawlers.vendors.extreme.switch_engine.show_help_crawler` |
| Fabric Engine baseline verification | `network_crawlers.vendors.extreme.fabric_engine.baseline_verification_crawler` |
| Fabric Engine configuration help | `network_crawlers.vendors.extreme.fabric_engine.config_help_crawler` |
| Fabric Engine configuration context | `network_crawlers.vendors.extreme.fabric_engine.config_mode_crawler` |
| Fabric Engine show help | `network_crawlers.vendors.extreme.fabric_engine.show_help_crawler` |
| Ubiquiti | `network_crawlers.vendors.ubiquiti.help_collector` |

## Output locations

Results are written under the repository's `outputs/` directory, grouped by vendor/device family. Switch Engine uses `outputs/extreme/switch_engine`; Fabric Engine uses `outputs/extreme/fabric_engine`; APC and Ubiquiti use their respective subdirectories.

Set `CRAWLER_OUTPUT_DIR` or pass `--output-dir` to override the output root for the current run.

## GUI integration

The GUI should create a connection argument object, run a crawler in a worker thread, and relay progress/output to the UI. The crawler entry point is import-safe and exposes `Main(args=...)`; the connection and terminal classes are in `network_crawlers.common.runtime`.

The current CLI scripts are synchronous. Before a production GUI is introduced, add cancellation and structured progress callbacks to long-running crawl loops rather than running them on the UI thread.

## Operational caution

The Fabric Engine baseline verification crawler is not a read-only discovery task. Review its confirmation and configuration actions carefully and run it only against an approved lab or test device.
