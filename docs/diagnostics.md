# Diagnostics Command Outline

Defines the behavior of mode-specific diagnostics commands (`neo-rx aprs diagnostics`, `neo-rx wspr diagnostics`, `neo-rx adsb diagnostics`), providing status snapshots for the SDR, mode-specific services, configuration validation, and network connectivity.

## Command Summary
- Usage: 
  - `neo-rx aprs diagnostics [--json] [--verbose] [--device-id ID] [--kiss-host HOST] [--kiss-port PORT]`
  - `neo-rx wspr diagnostics [--verbose] [--band 20m] [--device-id ID]`
  - `neo-rx adsb diagnostics [--json] [--verbose] [--device-id ID] [--json-path FILE] [--no-adsbexchange]`
- Default output: human-readable status table.
- `--json`: emit structured JSON suitable for scripting (APRS and ADS-B).
- `--verbose`: include extended details.
- `--instance-id NAME`: check instance-specific paths and configuration.
- Run `neo-rx <mode> diagnostics --help` for the complete list.

## Device Discovery

To find RTL-SDR device serial numbers before configuring your mode:
```bash
neo-rx adsb find-devices          # Show user-friendly format
neo-rx adsb find-devices --json   # Show JSON for scripting
```

Available in all modes: `neo-rx {aprs,wspr,adsb} find-devices`

This is critical for robust configuration: use the serial number (e.g., `67411606`) in your device settings rather than USB index (e.g., `0`). Serial number addressing persists across thermal events and USB re-enumeration.

## Checks Performed (Common)

### 1. Environment
- Active virtual environment detected?
- Python version and executable path.
- Package versions (`pyrtlsdr`, `numpy`, etc.).

### 2. Configuration Validation
- **Device Addressing**: Checks if configured to use serial number (robust) vs USB index (fragile).
  - ⚠️ **WARNING**: A USB index (a short number such as `--device 0`) can name a different dongle after a thermal event or USB re-enumeration. A longer number is read as a serial.
  - ✓ **RECOMMENDED**: Use serial number addressing (`--device=67411606`).
  - Use `neo-rx adsb find-devices` to discover your device's serial number.
- **Gain Settings** (ADS-B, from `/etc/default/readsb`): warns when `--gain auto` is used, because a fixed gain is more predictable. The right value depends on your antenna and site; diagnostics does not choose one.

### 3. SDR Hardware
- List RTL-SDR devices (APRS and WSPR use `pyrtlsdr`, ADS-B uses `rtl_test`).
- If configured device is reachable:
  - Tuner info (manufacturer, serial, gain range).
  - Attempt tune to configured frequency and read a short sample buffer.
  - Report signal strength (RSSI estimate) and DC offset metrics (if available).
- The device checked is `--device-id`, otherwise the one saved for the mode in `[devices]`. A missing one is an error.
- A warning is reported if another mode is saved with the same device.
- ADS-B also warns if `/etc/default/readsb` names a different device (or none) and shows what to change. As with its other warnings, this makes `adsb diagnostics` exit with status 1.

## ADS-B-Specific Checks

### 4. Decoder (readsb/dump1090)
- Check if readsb, dump1090-fa, or dump1090 is installed.
- Verify service is running (active and not in failure state).
- Check for decoder output file (aircraft.json). With `--json-path`, only that file is checked.
  - If readsb: `/run/readsb/aircraft.json`
  - If dump1090-fa: `/run/dump1090-fa/aircraft.json`

### 5. RTL-SDR Availability
- Query RTL-SDR device via `rtl_test -t`.
- If device is in use or not accessible, check `/etc/default/readsb` configuration.
- `/etc/default/readsb` is also checked for whether `readsb` can receive at all. It has no default device type, so without `--device-type rtlsdr` it opens no SDR (a warning, unless `--net-only` or another device type shows that this is intended). With that option, a build without RTL-SDR support is an error. Support is read from `readsb --help`.

### 6. ADS-B Exchange Integration
- Check if ADS-B Exchange feedclient is installed.
- Verify `adsbexchange-feed` and `adsbexchange-mlat` services are running.

## APRS-Specific Checks

### 7. Direwolf / KISS
- Check connectivity to KISS host:port.
- Send no-op FEND frame, confirm bytes received.
- If managed Direwolf:
  - Check subprocess status.
  - Tail last N log lines for warnings/errors.
- If external Direwolf:
  - Suggest verifying `direwolf -t 0` output if connection fails.

### 8. APRS-IS Uplink
- Attempt a TCP connection to the configured APRS-IS server.
- It does not log in, so it cannot tell you whether your callsign and passcode are accepted.

## WSPR-Specific Checks

### 9. Decoder Binary
- Verify bundled `wsprd` binary is present and executable.
- Report version information from wsprd.

### 10. Upconverter Detection
- Analyze recent WSPR spots (if available) to detect frequency offsets.
- Report hint: "likely upconverter" or "direct sampling" based on frequency clusters.
- Use `--band BAND` to focus detection on specific band data.

## Configuration & Paths (All Modes)

### 11. Configuration & Paths
- Display config file path(s):
  - `~/.config/neo-rx/config.toml`
- Keyring status for passcode storage (keyring backend name or fallback warning).
- Location of mode-specific logs:
  - APRS: `~/.local/share/neo-rx/logs/aprs/` (or per-instance)
  - WSPR: `~/.local/share/neo-rx/logs/wspr/` (or per-instance)
  - ADS-B: `~/.local/share/neo-rx/logs/adsb/` (or per-instance)
- Data directories:
  - APRS: N/A (minimal state)
  - WSPR: `~/.local/share/neo-rx/wspr/` (spots, queue, runs)
  - ADS-B: `~/.local/share/neo-rx/adsb/`

## Output

Each check has a name, a status (`OK`, `WARNING` or `ERROR`), a message and, with `--verbose` or `--json`, details. With `--json`, ADS-B prints a report with a timestamp, an overall status and the list of checks:

```json
{
  "timestamp": "2026-01-01T12:00:00",
  "status": "WARNING",
  "checks": [
    {"name": "readsb_config", "status": "WARNING", "message": "...", "details": {}}
  ]
}
```

The APRS output is a list of sections in the same spirit (name, status, message, details). The exact check names and details change as checks are added, so treat them as informational.

## Exit Codes
- `0`: every check is OK. For APRS and WSPR, warnings also exit `0`.
- `1`: a check reported an error. ADS-B also exits `1` when there is only a warning.

## Log retention
`neo-rx` rotates its own files weekly (at the end of Monday, 00:00 UTC Tuesday) and keeps 12 weeks of old copies. Each variable below changes the number of weeks:

| File, under the data directory | Variable |
|------|----------|
| `logs/<mode>/neo-rx.log` | `NEO_RX_LOG_RETENTION_WEEKS` |
| `adsb/adsb_aircraft.jsonl` | `NEO_RX_ADSB_LOG_RETENTION_WEEKS` |
| `wspr/runs/<label>/wspr_spots.jsonl` | `NEO_RX_WSPR_LOG_RETENTION_WEEKS` |

A file is rotated when a running process first writes to it after the rollover time. Do not add `logrotate` rules for these files.

### Direwolf log

`scripts/run_direwolf.sh` appends to `logs/direwolf.log`, which nothing rotates. (`neo-rx aprs listen` does not write this file.) If you use the script, a `logrotate` rule keeps it to four weeks. Save this as `~/.config/neo-rx/logrotate.conf`:

```conf
~/.local/share/neo-rx/logs/direwolf.log {
  weekly
  rotate 4
  compress
  missingok
  notifempty
  copytruncate
}
```

Then run it daily as your own user, for example from `crontab -e`:

```
@daily /usr/sbin/logrotate --state $HOME/.local/state/neo-rx-logrotate.state $HOME/.config/neo-rx/logrotate.conf
```

- `copytruncate` lets the script keep writing to the same file. Without it, restart the service that runs the script from a `postrotate` block.
- The state file's directory (`~/.local/state`) must exist.
