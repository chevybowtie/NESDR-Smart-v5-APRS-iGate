# Neo-RX

Multi-mode command-line utility for turning an SDR (for example a NESDR Smart v5 RTL-SDR) into a turn-key APRS iGate or ADS-B aircraft tracker, with experimental WSPR support.

[![Setup manual](https://gitmanual.com/chevybowtie/NESDR-Smart-v5-APRS-iGate/badge.svg)](https://gitmanual.com/chevybowtie/NESDR-Smart-v5-APRS-iGate)

Features:

- **APRS iGate**: Receive-only APRS with APRS-IS uplink, using Direwolf as the modem
- **WSPR monitoring (experimental, not yet working)**: Multi-band propagation tracking with WSPRnet integration; see [known problems](docs/wspr.md#known-problems)
- **ADS-B monitoring**: Aircraft tracking from `readsb`/`dump1090`, with status checks for the ADS-B Exchange feeder
- **Concurrent operation**: Run ADS-B alongside another mode on separate SDRs (see [limitations](#concurrent-operation))
- **Per-instance separation**: Separate data and log directories via `--instance-id`
- **Multi-package architecture**: Modular design with separate packages for core, telemetry, APRS, WSPR, and ADS-B functionality

## Prerequisites

- Linux host with Python 3.11 or newer
- NESDR Smart v5 (or compatible RTL-SDR); see [docs/hardware.md](docs/hardware.md) for the radios known to work
- Direwolf packet modem installed and on `PATH`
  - `rtl_fm`, `rtl_test`, and `direwolf` binaries must be callable

On Debian- or Ubuntu-based systems you can install the radio tools and Direwolf with:

```bash
sudo apt install rtl-sdr direwolf python3-venv
```

### WSPR Support (experimental)

> **WSPR mode does not currently work end to end.** See
> [known problems](docs/wspr.md#known-problems) before using it.

WSPR support is installed with `neo-rx`. It includes a `wsprd` binary (from WSJT-X) built for x86-64.

## Quick install (recommended)

Neo-RX is not published on PyPI — install it with the installer, which downloads
the latest `master` archive, creates a virtualenv, and installs the packages into
it:

```bash
curl -fsSL https://raw.githubusercontent.com/chevybowtie/NESDR-Smart-v5-APRS-iGate/HEAD/install.sh | bash
```

It asks before installing any system packages with `sudo`, and offers to set up
[ADS-B reception](#ads-b-prerequisites) (`--adsb`). To pass options, use
`| bash -s -- --dry-run` (preview the steps) or `| bash -s -- --target-dir PATH`
(install somewhere other than `~/.local/share/neo-rx`). To uninstall, run
`bash ~/.local/share/neo-rx/extracted/uninstall.sh`; your data and configuration
are kept unless you agree to delete them. To upgrade, stop any service, run the installer again, then start the service (see [Upgrading](docs/INSTALL.md#upgrading)). See [docs/INSTALL.md](docs/INSTALL.md)
for the full walkthrough, including the systemd unit templates and manual apt
packages.

The rest of this section covers installing from a local clone instead, which is
useful for development or if you want to build your own wheels.

## 1. Clone the repo and create a virtual environment

```bash
git clone https://github.com/chevybowtie/NESDR-Smart-v5-APRS-iGate.git
cd NESDR-Smart-v5-APRS-iGate

python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
```

## 2. Install project dependencies

### Build and install local wheels

There is no PyPI package, so `pip install neo-rx` will fail. Build wheels for all
packages, then install the metapackage, telling `pip` where the other wheels are:

```bash
make build
pip install dist/neo_rx-*.whl \
  --find-links src/neo_core/dist \
  --find-links src/neo_telemetry/dist \
  --find-links src/neo_aprs/dist \
  --find-links src/neo_wspr/dist \
  --find-links src/neo_adsb/dist
```

`make build` uses the `.venv` created in step 1. It writes the `neo_rx` wheel to
`dist/` and each of the `neo_core`, `neo_telemetry`, `neo_aprs`, `neo_wspr`, and
`neo_adsb` wheels to its own `src/<package>/dist/`.

### For developers (editable install from source)

Install in dependency order for development:

```bash
# Install core package first
pip install -e ./src/neo_core[dev]

# Install feature packages
pip install -e ./src/neo_telemetry[dev]
pip install -e ./src/neo_aprs[dev,direwolf]
pip install -e ./src/neo_wspr[dev]
pip install -e ./src/neo_adsb[dev]

# Install metapackage CLI
pip install -e .[dev,all]
```

Or use the automated setup:

```bash
make setup
```

### Optional extras

All five sub-packages are required dependencies of `neo-rx`, so no extra is
needed to get APRS, WSPR, or ADS-B support.

- `dev`: Formatting, linting, and test tooling
- `direwolf`: Adds the Python `sox` package, which `neo-rx` does not currently use. It does not install Direwolf or the SoX program.
- `adsb`: Adds nothing beyond the required dependencies
- `all`: The same as `direwolf`

## 3. Run the interactive setup

Run the APRS wizard to capture station details and create the configuration:

```bash
neo-rx aprs setup
```

It asks for:

- Callsign-SSID and APRS-IS passcode (optionally stored in the system keyring)
- APRS-IS server and port
- Station latitude/longitude and beacon comment (optional)
- Direwolf KISS host/port
- WSPR reporter grid, power, and uploader switch, but only if the configuration already has WSPR settings; add them [by hand](#wspr-uploader-configuration) the first time

The wizard writes `config.toml` to `~/.config/neo-rx/` (override via `NEO_RX_CONFIG_PATH`) and can render `direwolf.conf` plus run a quick hardware validation. Running it again keeps the settings it does not ask about. `--reset` deletes the existing configuration, including every mode's saved SDR, and starts over.

ADS-B has a separate command that checks for the ADS-B Exchange feeder and prints guidance. The only setting it saves is the [SDR chosen with `--device-id`](#4-choose-an-sdr-for-each-mode):

```bash
neo-rx adsb setup
```

There is no WSPR setup wizard; `neo-rx wspr setup` saves the SDR chosen with `--device-id`, if any, and runs the WSPR diagnostics.

### Which configuration is used

All modes read a single TOML file, `~/.config/neo-rx/config.toml` by default. Choose another with `--config PATH` or the `NEO_RX_CONFIG_PATH` environment variable. Files such as `defaults.toml` or `aprs.toml` are not read, and individual settings cannot be overridden with environment variables.

To validate an existing configuration without prompts, use the non-interactive mode:

```bash
neo-rx aprs setup --non-interactive --config path/to/config.toml
```

## 4. Choose an SDR for each mode

With one RTL-SDR you can skip this section. With several, first find their serial numbers:

```bash
# Discover connected RTL-SDR devices
neo-rx adsb find-devices
# or: neo-rx aprs find-devices, neo-rx wspr find-devices
```

The output shows each device's serial number (e.g., `67411606`). The command needs `rtl_test`. Then save one for each mode you use:

```bash
neo-rx aprs setup --device-id <serial>   # runs the APRS wizard, then saves
neo-rx wspr setup --device-id <serial>
neo-rx adsb setup --device-id <serial>
```

To save the APRS choice without answering the wizard's questions again, add `--non-interactive`. The choices are stored in `config.toml`, and you can edit them there:

```toml
[devices]
aprs = "11111111"
wspr = "22222222"
adsb = "33333333"
```

Each command uses `--device-id` if given, otherwise the saved device, otherwise the first one. `--device-id` on `listen` and `diagnostics` applies to that run only.

- **ADS-B:** `neo-rx` does not open the SDR; `readsb` or `dump1090` does. Set the same serial in the decoder's configuration (for `readsb`, `--device-type rtlsdr --device <serial>` in `RECEIVER_OPTIONS`). The [ADS-B setup](#ads-b-prerequisites) installs a suitable decoder and does this. `adsb setup` and `adsb diagnostics` compare the saved value with `/etc/default/readsb` and show what to change. They do not check `dump1090` settings.
- **Shared devices:** `neo-rx` warns when two modes name the same device. It compares the values as written, so it does not notice an index and a serial number that mean the same dongle.
- **Saving** rewrites `config.toml`, as the APRS wizard does, so comments added by hand are lost.

## 5. Verify the environment (optional)

Use diagnostics to confirm software, SDR, and network reachability:

```bash
# APRS diagnostics
neo-rx aprs diagnostics --verbose

# WSPR diagnostics (experimental)
neo-rx wspr diagnostics

# ADS-B diagnostics
neo-rx adsb diagnostics --verbose
```

Add `--json` for machine-readable output. Standard output then carries only the
JSON document; log messages go to standard error:

```bash
neo-rx adsb diagnostics --json
```

ADS-B diagnostics also checks `/etc/default/readsb`. It reports a `readsb` that cannot receive from an RTL-SDR (no `--device-type rtlsdr`, or a build without RTL-SDR support) and warns about index-based device addressing and automatic gain.

### Colorized output

APRS and ADS-B diagnostics color their status labels when writing to a terminal.
Turn color off with `--no-color` or the `NO_COLOR` environment variable:

```bash
neo-rx aprs diagnostics --verbose --no-color
NO_COLOR=1 neo-rx aprs diagnostics --verbose
```

JSON output never contains color codes.

## 6. Start listening

You can run a listener two ways:

- **In a terminal**, as shown below. Use this for setup, testing, and watching what is received. Press `s` for a summary and `q` to quit. It stops when you close the terminal.
- **As a service**, for unattended running. It restarts after failures and can start at boot, but it reads no keys. Use `neo-rx aprs summary` for the APRS station summary and `neo-rx aprs follow` to watch frames as they are decoded. See [Running as a systemd service](docs/INSTALL.md#running-as-a-systemd-service).

Only one of them can use an SDR at a time, so stop the service before running the same mode in a terminal.

`neo-rx aprs summary` lists the stations heard in the last 24 hours. It reads the log, so it works while a listener is running. Add `--instance-id NAME` for a named instance.

`neo-rx aprs follow` shows the end of the log and then each new line as it is written, like `tail -f`, so you can watch a service decode. It keeps going when the log rotates, and stops with Ctrl-C. `-n N` sets how many earlier lines to start with (default 20, `0` for none), and `--frames` hides the status messages and shows only decoded frames.

```bash
neo-rx aprs listen --no-aprsis
```

The listener will:

1. Launch `rtl_fm` and pipe audio into Direwolf
2. Read KISS frames from Direwolf
3. Decode AX.25 payloads for console display
4. Unless `--no-aprsis` is given, forward packets to APRS-IS using the configured credentials

`neo-rx` is the only APRS-IS client. Direwolf is started with its own APRS-IS
settings (`IG*`, `IBEACON`, and `sendto=IG` beacons) removed, whatever
`direwolf.conf` says; the file itself is not changed. While listening:

- Packets with `TCPIP`, `TCPXX`, `NOGATE`, or `RFONLY` in the header, and
  queries, are not forwarded. Third-party packets are unwrapped first.
- Forwarded packets are tagged `qAO`, marking a receive-only iGate.
- If `latitude` and `longitude` are set under `[station]`, a position beacon is
  sent after 30 seconds and then every 30 minutes, using `beacon_comment` and
  the tocall `APNEO1` (override with `software_tocall`). Remove the coordinates
  to disable it.
- A server connection that is silent for 90 seconds is dropped and reopened.
  Packets heard while disconnected are not sent later.

For a receive-only trial on a non-standard APRS frequency, specify the
frequency in Hz:

```bash
neo-rx aprs listen --frequency-hz 146520000 --no-aprsis
```

`--frequency-hz` overrides the saved `[radio].center_frequency_hz` value for
that run. The saved value defaults to 144.390 MHz and can be changed in
`~/.config/neo-rx/config.toml`.

Useful flags:

- `--no-aprsis` to operate receive-only without APRS-IS uplink
- `--once` to exit after processing one frame (helpful for smoke tests)
- `--frequency-hz HZ` to override the SDR center frequency for one run
- `--device-id ID` to use a different RTL-SDR (serial number or device index) from the saved one for this run
- `--kiss-host HOST` and `--kiss-port PORT` to override the configured KISS address; the Direwolf that `neo-rx` starts listens on the given port
- `--config PATH` to point at an alternate configuration file
- `--verbose` to show Direwolf output and audio levels
- `--instance-id NAME` to keep this run's data and logs separate
- `--log-level {debug,info,warning,error}` to control how much is logged
- `--help` to display the complete command help

Inspect the available options with:

```bash
neo-rx aprs listen --help
```

### Console output and logging

By default, the listener runs at `INFO` log level, which displays:

- Startup messages (version, callsign, server connection)
- Each received frame with port and TNC2 packet preview
- APRS-IS connection status and errors
- Running totals, logged with the first frame received after each 60-second interval
- When run in a terminal, a prompt to press `s` for a 24-hour summary or `q` to quit

All console output is simultaneously written to `~/.local/share/neo-rx/logs/aprs/neo-rx.log` (or `~/.local/share/neo-rx/instances/<id>/logs/aprs/neo-rx.log` when using `--instance-id`) with ISO 8601 timestamps.

The log level applies to the console and the file alike: `--log-level warning`
or `--log-level error` removes informational messages from both. Use
`--log-level debug` for troubleshooting. Log files rotate weekly and are kept for
12 weeks (set `NEO_RX_LOG_RETENTION_WEEKS` to change this).

You can also set the log level via the `NEO_RX_LOG_LEVEL` environment variable:

```bash
NEO_RX_LOG_LEVEL=debug neo-rx aprs listen
```

## 7. WSPR Monitoring (experimental)

> **WSPR mode does not currently work end to end:** decoded signals are not
> turned into spots, and `scan` and `upload` do not work. The description below
> is the intended behaviour. See [known problems](docs/wspr.md#known-problems).

The monitor is started with:

```bash
neo-rx wspr listen
```

The WSPR monitor is intended to:

1. Cycle through WSPR bands (80m, 40m, 20m, 30m, 10m, 6m, 2m, 70cm) with 2-minute intervals
2. Capture IQ samples from the RTL-SDR
3. Decode signals using `wsprd`
4. Log spots to JSON-lines and publish to MQTT (if configured)
5. Enrich spots with reporter metadata and enqueue them for upload when `[wspr].uploader_enabled = true`

### WSPR commands

```bash
# Start WSPR monitoring listener
neo-rx wspr listen [--band 20m] [--instance-id wspr-1]

# Multi-band scan
neo-rx wspr scan

# Calibrate frequency correction
neo-rx wspr calibrate [--samples path/to/wspr_spots.jsonl]

# Upload queued spots to WSPRnet
neo-rx wspr upload [--json] [--input path/to/run-directory]

# WSPR diagnostics (configuration, SDR, upconverter detection)
neo-rx wspr diagnostics
```

Useful flags:

- `--band {80m,40m,30m,20m,10m,6m,2m,70cm}` to monitor a single band (`listen`) or analyze one band's spots (`diagnostics`)
- `--duration SECONDS` to stop `listen` after a set time
- `--device-id ID` to choose the RTL-SDR: for one run of `listen` or `diagnostics`, or to save it with `setup`
- `--input DIR` to upload the queue in a particular directory
- `--json` for machine-readable output from `scan`, `calibrate`, `upload`, and `diagnostics`
- `--instance-id NAME` to isolate data/logs for concurrent runs
- `--config PATH` to point at an alternate configuration file

WSPR data is stored beneath `~/.local/share/neo-rx/wspr/` by default (or `~/.local/share/neo-rx/instances/<id>/wspr/` when using `--instance-id`). Each listen run creates a timestamped or instance-labeled directory under `wspr/runs/` for spots and upload queue.

### WSPR uploader configuration

The uploader reuses the main `config.toml`. Add the following keys under the `[wspr]` table to describe your reporter:

```toml
[wspr]
grid = "EM12ab"          # Maidenhead grid (6 characters recommended)
power_dbm = 37            # Reported transmit power in dBm (37 ≈ 5 W)
uploader_enabled = false  # Flip to true to allow `neo-rx wspr upload`
```

- `grid` is required by WSPRnet. You can enter it manually or derive it from your lat/long via any Maidenhead converter.
- `power_dbm` defaults to 37 if omitted. Set it to the nearest whole-dBm value for your transmit chain.
- `uploader_enabled` is a safety gate: it must be `true` before the CLI queues spots or contacts WSPRnet.

The `[wspr]` table also accepts `bands_hz` and `capture_duration_s`. The `enabled` and `auto_upload` keys do not start or upload anything.

When `uploader_enabled = true`, `neo-rx wspr listen` also writes an upload queue to `wspr/runs/<label>/wspr_upload_queue.jsonl` under the data directory. Each record holds the tuned band (`dial_freq_hz`), the 2-minute slot start, and your reporter callsign, grid, and power. `neo-rx wspr upload` reads `wspr/wspr_upload_queue.jsonl` by default, so name the run directory with `--input` to find these records ([known problem 4](docs/wspr.md#known-problems)).

`neo-rx wspr upload --json` drains the queue and reports `attempted`, `succeeded`,
`failed`, and a `last_error` string so automation can react to stalled queues.
Each upload uses the rtlsdr-wsprd HTTPS GET contract (same params as `function=wspr`).

Uploader logs live under `~/.local/share/neo-rx/logs/wspr/` (or per-instance when using `--instance-id`); set
`NEO_RX_LOG_LEVEL=DEBUG` to watch each attempt in real time, and see
`docs/wspr.md` for rate-limit and troubleshooting guidance.

> **Safety gate:** `neo-rx wspr upload` refuses to contact WSPRnet unless `[wspr].uploader_enabled = true`, preventing accidental network submissions.

## 8. ADS-B Monitoring (optional)

Monitor aircraft traffic using dump1090/readsb. Reporting to ADS-B Exchange is done by its own feeder; `neo-rx` only checks the feeder's status.

```bash
neo-rx adsb listen
```

### ADS-B prerequisites

ADS-B monitoring requires a decoder daemon that owns the SDR and writes `aircraft.json`; neo-rx reads that file and does not tune the SDR in ADS-B mode. Use `readsb` (recommended, with the `tar1090` map) or `dump1090-fa`.

> **Do not use `apt install readsb` on Debian 13.** That package is built without RTL-SDR support, so it cannot receive from your dongle.

#### Set up the decoder and map with the installer

```bash
curl -fsSL https://raw.githubusercontent.com/chevybowtie/NESDR-Smart-v5-APRS-iGate/HEAD/install.sh | bash -s -- --adsb
```

From a clone of this repository, run `bash install.sh --adsb`. Add `--adsb-device <serial>` to name the SDR; otherwise the installer uses the only one connected, or asks. Without `--adsb`, an interactive run asks whether to set up ADS-B, and the answer defaults to no. `--yes` alone never includes it.

This runs [wiedehopf's install script](https://github.com/wiedehopf/adsb-scripts/wiki/Automatic-installation-for-readsb), third-party code, as root. Read it first if that matters to you. The step:

- stops if a web server other than `lighttpd`, such as Apache, is using port 80 (if you do not need Apache: `sudo systemctl disable --now apache2`)
- removes the distribution's `readsb` package, keeping its settings file
- builds `readsb` with RTL-SDR support, and installs the `tar1090` map and, unless `nginx` is present, the `lighttpd` web server
- removes any `dump1090` packages, and points `fr24feed` and `rbfeeder`, if installed, at `readsb`
- sets `--device-type rtlsdr` and your SDR in `/etc/default/readsb`, saving the earlier file as `/etc/default/readsb.neo-rx.bak`
- saves the SDR as the ADS-B device in your neo-rx configuration, and restarts `readsb`

Afterwards, open <http://localhost/tar1090/> and run `neo-rx adsb diagnostics`. To show distances and centre the map, set your location with `sudo readsb-set-location <latitude> <longitude>`, and tune reception with `sudo readsb-gain <dB>`. A new `readsb` settings file uses automatic gain, which diagnostics reports as a warning.

Optionally, install the ADS-B Exchange feeder (handles network reporting):

```bash
curl -L -o /tmp/axfeed.sh https://adsbexchange.com/feed.sh
sudo bash /tmp/axfeed.sh
```

Typical services involved:

```bash
systemctl list-units 'dump1090*' 'readsb*' 'adsbexchange*'
# expect: readsb.service (running), adsbexchange-feed.service (running),
#         adsbexchange-mlat.service (auto-restart if not configured)
```

### ADS-B commands

```bash
# Start ADS-B monitoring
neo-rx adsb listen [--json-path /run/readsb/aircraft.json]

# Run diagnostics
neo-rx adsb diagnostics [--verbose] [--json]

# Check the environment, and optionally save the ADS-B SDR
neo-rx adsb setup [--device-id <serial>]
```

Useful flags:

- `--json-path PATH` to specify decoder JSON location; without it, common paths such as `/run/readsb/aircraft.json` and `/run/dump1090-fa/aircraft.json` are tried. A named file that does not exist is an error.
- `--poll-interval SECONDS` to set update frequency (default: 1.0)
- `--quiet` to suppress aircraft display output
- `--instance-id NAME` to isolate data/logs for concurrent runs
- `--config PATH` to point at your `config.toml` (ensures MQTT settings load)
- `--device-id ID` on `setup` and `diagnostics` to save or check the decoder's SDR

### Live map

If you installed `tar1090` ([the setup above](#ads-b-prerequisites) does), you can view a
live map of local traffic at:

- <http://localhost/tar1090/>

neo-rx reads from the same decoder backend; the map is independent and provides
a rich browser-based view alongside the terminal table.

### ADS-B Exchange Integration

For feeding data to ADS-B Exchange, install the official feedclient:

```bash
curl -L -o /tmp/axfeed.sh https://adsbexchange.com/feed.sh
sudo bash /tmp/axfeed.sh
```

**Python 3.13/3.12 Users:** The MLAT client requires the `asyncore` module, which was removed in Python 3.12+. After installing the feeder, if the `adsbexchange-mlat` service fails to start, fix the venv:

```bash
# Option 1: Install asyncore backport
sudo /usr/local/share/adsbexchange/venv/bin/pip install pyasyncore
sudo systemctl restart adsbexchange-mlat

# Option 2: Recreate venv with Python 3.11 (if available)
sudo apt install python3.11 python3.11-venv
sudo rm -rf /usr/local/share/adsbexchange/venv
sudo python3.11 -m venv /usr/local/share/adsbexchange/venv
sudo /usr/local/share/adsbexchange/venv/bin/pip install --upgrade pip setuptools wheel
cd /usr/local/share/adsbexchange/mlat-client-git
sudo /usr/local/share/adsbexchange/venv/bin/pip install .
sudo systemctl restart adsbexchange-mlat
```

Verify MLAT is running:

```bash
sudo systemctl status adsbexchange-mlat
neo-rx adsb diagnostics --verbose
```

neo-rx provides status monitoring for ADS-B Exchange services:

```bash
neo-rx adsb diagnostics --verbose
```

This will show:

- dump1090/readsb installation, service status, and configuration
- Whether `aircraft.json` is readable, the SDR, and free disk space
- ADS-B Exchange feedclient installation
- Feed and MLAT service status

Check your feed status:

- <https://www.adsbexchange.com/myip>
- <https://map.adsbexchange.com/mlat-map>

ADS-B data is stored beneath `~/.local/share/neo-rx/adsb/` by default.

When MQTT is enabled, ADS-B publishes per-aircraft JSON to `neo_rx/adsb/aircraft`. Verify with:

```bash
mosquitto_sub -h <broker-host> -p 1883 -t 'neo_rx/adsb/aircraft' -v
```

## MQTT Publishing

The ADS-B and WSPR modes can publish to an MQTT broker for dashboards or downstream processing. APRS mode does not publish to MQTT.

### Configure MQTT

Add the following to `config.toml`:

```toml
[mqtt]
enabled = true           # set true to publish
host = "localhost"       # broker host (default 127.0.0.1)
port = 1883              # broker port
# topic = "my/topic"     # optional: replaces the default topic for BOTH modes
```

Leave `topic` unset to keep each mode on its own default topic. The value is used exactly as written; there are no placeholders.

While the broker is unreachable, messages are queued on disk (up to 10,000, in `~/.local/state/neo_rx/mqtt/`, or under `XDG_STATE_HOME`) and sent once it connects. All modes and instances share this queue.

### ADS-B

- Default topic: `neo_rx/adsb/aircraft`
- Payload: one JSON object per aircraft with `hex`, `flight`, `altitude_ft`, `on_ground`, `latitude`, `longitude`.
- neo-rx reads `aircraft.json` from `readsb`/`dump1090`; publishing does not control the SDR.

```bash
neo-rx adsb listen
mosquitto_sub -h localhost -p 1883 -t 'neo_rx/adsb/aircraft' -v
```

### WSPR (experimental)

- Default topic: `neo_rx/wspr/spots`
- Intended payload: spot JSON including reporter callsign, grid, frequency, SNR, drift, and timestamp.
- Nothing is published at present, because decoded signals are not turned into spots ([known problems](docs/wspr.md#known-problems)).

### Notes

- Broker auth/TLS is not supported. If your broker requires it, run a local bridge.
- ADS-B publishes at the poll interval (1 second by default).
- `--instance-id` does not change topics.

## Concurrent operation

`--instance-id` gives each run its own data and log directories. Give each mode its own SDR: [save one per mode](#4-choose-an-sdr-for-each-mode), and set the ADS-B one in the decoder's configuration too. Use serial numbers, as indexes can change when USB devices are re-detected. As with `rtl_fm`, a number smaller than the count of connected devices is read as an index, so avoid serials such as `00000001`.

- **ADS-B with APRS** needs two dongles, one for the decoder and one for APRS.
- **APRS with WSPR** needs two dongles, one saved for each mode.
- **Two APRS listeners** share the configuration file, so give the second its own `--device-id` and `--kiss-port`.

```bash
# Terminal 1: APRS iGate on the SDR saved for APRS
neo-rx aprs listen --instance-id aprs-east

# Terminal 2: ADS-B monitor (second SDR, owned by the decoder)
neo-rx adsb listen --instance-id adsb-local
```

Each instance has its own directories:

- APRS: `~/.local/share/neo-rx/instances/aprs-east/logs/aprs/` (logs)
- ADS-B: `~/.local/share/neo-rx/instances/adsb-local/adsb/` (data), `~/.local/share/neo-rx/instances/adsb-local/logs/adsb/` (logs)

With `--data-dir` or `NEO_RX_DATA_DIR`, the same `instances/<id>/` layout is used beneath that directory. An existing `NEO_RX_INSTANCE_ID` or `NEO_RX_DATA_DIR` environment variable takes precedence over the matching option.

## Troubleshooting

- `neo-rx aprs diagnostics` checks the Python environment, configuration, SDR, Direwolf, APRS-IS reachability, and disk space. `neo-rx adsb diagnostics` checks the decoder, SDR, disk space, and feeder. `neo-rx wspr diagnostics` checks the configuration, SDR, disk space, and upload queue depth, and reports an upconverter hint.
- For APRS, ensure `rtl_fm`, `rtl_test`, and `direwolf` are installed and executable.
- Review the logs under `~/.local/share/neo-rx/logs/{aprs,wspr,adsb}/` (or per-instance paths). `neo-rx.log` rotates weekly on its own; see `docs/diagnostics.md` for systemd notes and for rotating other logs.
- To start the configuration over, run `neo-rx aprs setup --reset`.

## Onboarding and setup details

The onboarding specification describes the intended setup flow (preconditions, prompts, validation rules, and implementation notes). Not all of it is implemented:

- [docs/onboarding-spec.md](docs/onboarding-spec.md)

## More documentation

- [docs/INSTALL.md](docs/INSTALL.md) — full installer walkthrough and manual setup
- [docs/diagnostics.md](docs/diagnostics.md) — diagnostics internals and log rotation
- [docs/wspr.md](docs/wspr.md) — WSPR known problems, design, and uploader notes
- [docs/direwolf-setup-debian.md](docs/direwolf-setup-debian.md) / [docs/direwolf-integration.md](docs/direwolf-integration.md) — Direwolf configuration
- [docs/troubleshooting.md](docs/troubleshooting.md) — common problems and fixes
- [docs/ROADMAP.md](docs/ROADMAP.md) — planned features and open follow-ups
- [CHANGELOG.md](CHANGELOG.md) — release history
- [CONTRIBUTING.md](CONTRIBUTING.md) / [DEVELOPER_NOTES.md](DEVELOPER_NOTES.md) — contribution workflow and coding conventions

## License

Neo-RX is proprietary software (`LicenseRef-Proprietary`); it is not published to PyPI and is not open source. Contact the author for licensing terms.
