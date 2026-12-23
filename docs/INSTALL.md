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
- `--archive FILE|URL` — install this `.tar.gz` of the project instead of the current release. For installing another version only; see [Installing an earlier version](#installing-an-earlier-version).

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

## Upgrading

Run the installer again. It replaces the program and keeps your configuration,
logs, recorded data and service files, so you do not need to uninstall first.

1. **Read the upgrade notes.** If you are skipping versions, read the
   "Upgrade notes" under each version in [CHANGELOG.md](../CHANGELOG.md) between
   yours (`neo-rx --version`) and the new one. Some releases remove options or
   settings that an older script or service file may still use.
2. **Stop the service**, if you run one. The installer replaces the source
   folder that a running program was started from, and it does not stop or
   restart services:

   ```bash
   systemctl --user stop neo-rx-aprs
   ```

   If you run `neo-rx` in a terminal instead, quit it with `q`.
3. **Run the installer** as when installing:

   ```bash
   curl -fsSL https://raw.githubusercontent.com/chevybowtie/NESDR-Smart-v5-APRS-iGate/HEAD/install.sh | bash
   ```

   Add `-s -- --yes` after `bash` when there is no terminal to answer its
   questions. Packages that are already installed are left alone. In testing, an
   upgrade of an existing installation took about a minute.
4. **Start the service and check it:**

   ```bash
   systemctl --user start neo-rx-aprs
   ~/.local/share/neo-rx/.venv/bin/neo-rx --version
   tail -f ~/.local/share/neo-rx/logs/aprs/neo-rx.log
   ```

   Within a minute or two the log should show the new version, `Connected to
   APRS-IS`, a position beacon and decoded frames, with no warnings. From 0.7.0,
   `neo-rx aprs follow` shows the same.

What is kept: `~/.config/neo-rx` (including `config.toml`, the passcode and the
saved SDR), the logs and data under `~/.local/share/neo-rx`, and your
`systemd` unit. What is replaced: `extracted` (the source) and the packages in
`.venv`.

New settings are not added to an existing `config.toml`; the program uses its
defaults for any that are missing. To be asked about new questions, run
`neo-rx aprs setup` again. Press Enter at each prompt to keep your answers.

The ADS-B decoder and map are not touched unless you run the installer with
`--adsb`.

### Installing an earlier version

The installer installs the current release build. To install another version,
such as an earlier one to go back to, give it that version's source with
`--archive`. It takes a `.tar.gz` file or an `http`/`https` address. GitHub
serves one for any commit or tag:
`https://github.com/chevybowtie/NESDR-Smart-v5-APRS-iGate/archive/<commit-or-tag>.tar.gz`.
You can also make a file from a clone with `git archive -o old.tar.gz <commit>`.

```bash
systemctl --user stop neo-rx-aprs
curl -fsSL https://raw.githubusercontent.com/chevybowtie/NESDR-Smart-v5-APRS-iGate/HEAD/install.sh \
  | bash -s -- --archive https://github.com/chevybowtie/NESDR-Smart-v5-APRS-iGate/archive/<commit-or-tag>.tar.gz
systemctl --user start neo-rx-aprs
```

Use `--archive` only for a version other than the current release; for the
current one, run the installer without it. Only use an archive you trust. If the
archive cannot be read, the installer stops without installing or changing
Neo-RX (radio tools that it offered to install first may already be in place);
it does not fall back to the current release. Everything else is as for an upgrade, and your
configuration is kept.

A configuration written by a much newer version may hold settings that an older
version does not know. The next run of the installer without `--archive` brings
you back to the current release.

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

A listener can run in a terminal or as a service. A terminal suits setup and
testing; a service suits unattended running. Set up and test in a terminal
first (`neo-rx aprs setup`, then `neo-rx aprs listen --no-aprsis`), and quit
with `q` before starting the service, as only one of them can use the SDR.

A service has no keyboard input, so the `q` and `s` keys do nothing. Use the
commands under [Managing the service](#managing-the-service).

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

The paths assume the installer's default directory. If you installed somewhere
else, or from a clone, change `ExecStart` to the `neo-rx` in that virtual
environment.

Save each as `~/.config/systemd/user/neo-rx-<mode>.service`, then load and
start it:

```bash
systemctl --user daemon-reload
systemctl --user enable --now neo-rx-<mode>.service
```

If you prefer a system service, put the unit under `/etc/systemd/system/`, add
`User=` with your user name, write the full path in `ExecStart` in place of
`%h`, use `WantedBy=multi-user.target`, and use `sudo systemctl` without
`--user`.

### Managing the service

For APRS; replace `aprs` with `wspr` or `adsb` for the other modes, which have
no `summary` command.

```bash
systemctl --user status neo-rx-aprs     # is it running?
~/.local/share/neo-rx/.venv/bin/neo-rx aprs summary  # stations heard (APRS only)
~/.local/share/neo-rx/.venv/bin/neo-rx aprs follow  # watch the log (APRS only); add --frames for packets only
tail -f ~/.local/share/neo-rx/logs/aprs/neo-rx.log  # the same for any mode
journalctl --user -u neo-rx-aprs        # service messages, including startup errors
systemctl --user restart neo-rx-aprs    # apply configuration changes or updates
systemctl --user stop neo-rx-aprs       # stop until the next start
systemctl --user disable --now neo-rx-aprs  # stop, and do not start again
```

If `journalctl --user` shows nothing, your system may not keep a per-user
journal; try `sudo journalctl _SYSTEMD_USER_UNIT=neo-rx-aprs.service`.

### Running while logged out

By default, user services start when you log in and stop when you log out. To
start them at boot and keep them running, enable lingering:

```bash
sudo loginctl enable-linger "$USER"
```

With nobody logged in:

- The service may be refused access to the SDR. If so, add your user to the
  group named in the RTL-SDR udev rules (usually `plugdev`) and reboot.
- A passcode kept in the system keyring may not be readable, because the
  keyring stays locked until you log in.

### Preventing sleep

A service does not stop the computer from suspending, and nothing is received
while it is suspended. Turn off automatic suspend in your desktop's power
settings.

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
