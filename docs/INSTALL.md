# Installation (Debian 13)

This document describes the interactive `install.sh` installer and manual
steps for installing Neo-RX on Debian 13.

Run the installer:

```bash
curl -fsSL https://raw.githubusercontent.com/chevybowtie/NESDR-Smart-v5-APRS-iGate/HEAD/install.sh | bash
```

Or download it first, to read it before running:

```bash
curl -fsSL -o install.sh https://raw.githubusercontent.com/chevybowtie/NESDR-Smart-v5-APRS-iGate/HEAD/install.sh
bash install.sh
```

Options (when piping, put them after `bash -s --`, for example
`... | bash -s -- --dry-run`):

- `--dry-run` — show what would be done without changing anything.
- `--yes` — answer yes to every question, which installs system packages with `sudo`. It does not include ADS-B reception.
- `--adsb` — set up ADS-B reception: the `readsb` decoder and the `tar1090` map.
- `--adsb-device SERIAL` — the RTL-SDR for ADS-B (serial number or index); implies `--adsb`.
- `--target-dir PATH` — where to install (default: `~/.local/share/neo-rx`).

## What the installer does

1. Checks for `python3` (3.11 or newer) with `venv`, `curl`, and `tar`. If any
   are missing, it asks whether to install them with `sudo apt-get`.
2. Asks whether to install the radio tools, `rtl-sdr` and `direwolf`, unless
   they are already present.
3. Downloads the `master` archive: the release asset published by CI, or the
   branch archive if that is unavailable.
4. Replaces `<target>/extracted` with the downloaded source.
5. Creates or reuses `<target>/.venv` and installs the packages into it in
   editable mode.
6. Only if asked (or with `--adsb`), sets up ADS-B reception. This runs
   wiedehopf's `readsb-install.sh` as root, removes the distribution's `readsb`
   package, points `readsb` at your SDR, and restarts it. See
   [ADS-B prerequisites](../README.md#ads-b-prerequisites) for every change it
   makes. If it cannot finish, Neo-RX stays installed and the reason is shown.

Questions default to **no** and are read from the terminal. Without a terminal
(for example in a script) nothing is installed with `sudo` unless you pass
`--yes`. The installer does not change your user's groups. It creates or enables
no services, apart from those of the ADS-B step. Running it again upgrades the
installation in place.

It refuses a target directory that already holds an `extracted` folder or a
`.venv` that it did not create.

## Installing system packages yourself

```bash
sudo apt update
sudo apt install -y python3 python3-venv curl tar
sudo apt install -y rtl-sdr direwolf   # radio tools
```

## Uninstalling

```bash
bash ~/.local/share/neo-rx/extracted/uninstall.sh
```

This removes the program (`.venv` and `extracted`), then asks separately whether
to delete logs and recorded data, and the configuration in `~/.config/neo-rx`.
Both are kept unless you answer yes.

- `--target-dir PATH` — the directory given to the installer, if not the default.
- `--purge` — delete logs, data, and configuration without asking.
- `--dry-run` — show what would be deleted.

The uninstaller leaves the ADS-B decoder and map in place. To remove them:

```bash
sudo systemctl disable --now readsb
sudo /usr/local/share/tar1090/uninstall.sh
```

## After installing

After running the installer, render and review the Direwolf configuration:

```bash
~/.local/share/neo-rx/.venv/bin/neo-rx aprs setup
```

To run Direwolf with the bundled helper script once `~/.config/neo-rx/direwolf.conf`
is created, use:

```bash
./scripts/run_direwolf.sh
```

## Running as a systemd service

The installer does NOT create or enable services automatically. For a
months-scale unattended deployment, create a separate `systemd --user` unit
per listener mode you run, and include the durability controls below —
`Restart=on-failure` alone is not enough for a long-lived deployment:

- `RestartSec` — delay between restart attempts, so a flaky USB/SDR device
  isn't hammered with instant restart loops.
- `StartLimitIntervalSec` + `StartLimitBurst` — bounds how many restarts
  systemd will attempt in a given window. Once the burst limit is hit,
  systemd marks the unit failed instead of restart-looping forever, which
  makes a persistent hardware problem visible in `systemctl --user status`
  and to any external monitoring, rather than silently retrying forever.

APRS:

```ini
[Unit]
Description=Neo-RX APRS listener
StartLimitIntervalSec=600
StartLimitBurst=5

[Service]
ExecStart=%h/.local/share/neo-rx/.venv/bin/neo-rx aprs listen
Restart=on-failure
RestartSec=10

[Install]
WantedBy=default.target
```

WSPR:

```ini
[Unit]
Description=Neo-RX WSPR listener
StartLimitIntervalSec=600
StartLimitBurst=5

[Service]
ExecStart=%h/.local/share/neo-rx/.venv/bin/neo-rx wspr listen
Restart=on-failure
RestartSec=10

[Install]
WantedBy=default.target
```

ADS-B:

```ini
[Unit]
Description=Neo-RX ADS-B listener
StartLimitIntervalSec=600
StartLimitBurst=5

[Service]
ExecStart=%h/.local/share/neo-rx/.venv/bin/neo-rx adsb listen
Restart=on-failure
RestartSec=10

[Install]
WantedBy=default.target
```

Save each as `~/.config/systemd/user/neo-rx-<mode>.service`, then enable with
`systemctl --user enable --now neo-rx-<mode>.service`. If you prefer a system
service instead of `systemd --user`, adapt the same units under
`/etc/systemd/system/` and drop the `%h` prefix from `ExecStart`.

Note: `Restart=on-failure` only helps when the process exits non-zero. The WSPR
listener does not yet do so for every SDR failure; see
[WSPR known problems](wspr.md#known-problems), problem 5.

For a receive-only trial, add `--no-aprsis` to the command. To monitor a
frequency other than the default 144.390 MHz, add
`--frequency-hz FREQUENCY_IN_HZ`; for example:

```bash
neo-rx aprs listen --frequency-hz 146520000 --no-aprsis
```

Use `neo-rx aprs listen --help` to display all listener options.
