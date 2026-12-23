# Changelog

All notable changes to this project will be documented in this file.

## [Unreleased]

## [0.7.0] - 2026-12-23

### Changed
- On every push to `master`, CI now moves the `master-latest` tag to that commit and recreates the release as a pre-release named after the commit, so its date, notes and "Source code" downloads match `repo-master.tar.gz`. Before, the tag stayed at an old commit. The workflow can also be run by hand with another tag name, and refuses to publish `master-latest` from any other branch.

### Added
- `install.sh --archive FILE|URL` installs the project from a `.tar.gz` file or web address instead of the current release build, so an older version can be installed to go back to it. It is for other versions only; if the archive cannot be read, Neo-RX is not installed or changed. See "Installing an earlier version" in `docs/INSTALL.md`.
- `neo-rx aprs follow` shows the end of the APRS log and then each new line as it is written, like `tail -f`, so a listener running as a service can be watched. It follows the log across weekly rotation; `-n` sets the lines to start with and `--frames` shows only decoded frames.
- `neo-rx aprs setup` now asks for the SDR's gain and ppm correction, which it used to leave unset. For an FC0013 tuner it suggests the highest gain step, and it can measure the frequency error for you (about three minutes; the estimate is approximate).
- `neo-rx aprs setup` now offers to save the attached RTL-SDR's serial number for APRS, or asks which to save if there are several. Before, the choice was saved only with `--device-id`, so the listener chose the device by index and its USB drop-out watch stayed off.

### Fixed
- The setup hardware check no longer reports "rtl_test: timed out (ensure the SDR is connected)" for a working SDR. It ran `rtl_test -p`, which never exits by itself and prints to standard output, so it always timed out and could not read a result. It now identifies the SDR with `rtl_test -t` and reports its name and tuner.
- `find-devices`, `adsb diagnostics`, `adsb setup` and `aprs setup` no longer crash when `rtl_test` or another tool prints text that is not valid UTF-8, as a dongle with a damaged EEPROM does.
- `find-devices` no longer suggests `--device=` with nothing after it for a dongle whose serial number is empty.

## [0.6.0] - 2026-12-22

WSPR mode is experimental in this release: it does not currently work end to end (see `docs/wspr.md`).

### Upgrade notes
- Support for the old `neo-igate` names is removed. `neo-rx` no longer reads `~/.config/neo-igate`, the `NEO_IGATE_CONFIG_PATH` variable, or a passcode kept in the system keyring under the `neo-igate` service. If you still use any of them, move the folder to `~/.config/neo-rx`, set `NEO_RX_CONFIG_PATH`, or run `neo-rx aprs setup` again to store the passcode.
- Options that did nothing are now rejected, so remove them from scripts and service files: `--device-id` on `adsb listen`, `find-devices`, `wspr scan`, `wspr calibrate`, and `wspr upload`; `--config` on `find-devices`; `--json` on `setup` and `listen` commands (`wspr setup`, which runs diagnostics, keeps it); and `wspr scan --schedule`.
- If `latitude` and `longitude` are set under `[station]`, `neo-rx aprs listen` now publishes that position to APRS-IS itself. Remove them to disable the beacon.
- Direwolf's APRS-IS settings (`IG*`, `IBEACON`, `sendto=IG` beacons) in an existing `direwolf.conf` are ignored by `neo-rx`, including any beacon interval or symbol set there. They can be deleted. Running Direwolf separately with them still uploads on its own.
- Check `[upconverter] enabled` in `config.toml`: earlier versions of `aprs setup` could switch it on unintentionally.

### Added
- `neo-rx aprs summary` shows the stations heard in the last 24 hours, for use when the listener runs as a service.
- `install.sh --adsb` (also offered interactively, default no) sets up ADS-B reception: `readsb` with RTL-SDR support and the `tar1090` map, using wiedehopf's install script, then points `readsb` at the chosen SDR. `--adsb-device` names it.
- The installer's closing steps show the ADS-B commands after ADS-B setup, and mark the APRS steps as needed only for APRS.
- An RTL-SDR can be saved for each mode in a `[devices]` table in `config.toml`, using `setup --device-id`. `listen` and `diagnostics` use it unless `--device-id` is given, and warn when two modes name the same device.
- `--device-id` selects the RTL-SDR by serial number or index in `aprs listen` and `wspr listen`, and for the hardware checks in `setup` and `diagnostics`. `wspr diagnostics` now checks the SDR.
- `adsb setup` and `adsb diagnostics` compare the ADS-B device with `/etc/default/readsb` and show what to change. `neo-rx` does not edit that file.
- `adsb diagnostics` reports a `readsb` that cannot receive from an RTL-SDR: no `--device-type rtlsdr`, or a build without RTL-SDR support.
- `wspr listen --duration`, `wspr upload --input`, `wspr diagnostics --band` and `--verbose`, and `wspr calibrate --json` now work. `wspr diagnostics` also reports the configuration, and fails if the `--config` file cannot be loaded.
- APRS-IS position beacon with the registered tocall `APNEO1` (override with `software_tocall`), sent after 30 seconds and then every 30 minutes.
- APRS iGate filtering: packets with `TCPIP`, `TCPXX`, `NOGATE`, or `RFONLY` in the header, and queries, are not forwarded; third-party packets are unwrapped first. Blocked packets are logged and counted as `filtered`.
- Detection of stalled APRS-IS connections: after 90 seconds without server data the connection is aborted, discarding undelivered data, and reopened.

### Changed
- `make coverage` runs the tests and lists the lines no test reaches. CI fails if total test coverage falls below 84% (it is 87% now).
- CI runs `mypy` and also runs for `refactor/**` branches. The code was reformatted with `ruff format`.
- Documentation: `docs/diagnostics.md` describes what the diagnostics do now, including exit codes and the APRS-IS check, which connects but does not log in.
- `scripts/verify_release.sh` always runs `mypy`, which now reports no errors.
- `aprs setup` asks the WSPR questions only when the configuration already has WSPR settings, no longer whenever a system keyring is available.
- With `--json`, log messages go to standard error, so standard output holds only the JSON document.
- With both a custom data directory and an instance ID, log files go to `<data-dir>/instances/<id>/logs/<mode>/` like other instance data.
- The installer asks one question about radio tools (`rtl-sdr`, `direwolf`) instead of asking about extras, and only offers system packages that are missing. All questions default to no.
- `uninstall.sh` accepts `--target-dir`, `--purge`, and `--dry-run`, and asks before deleting logs and recorded data.
- Internal: the largest functions (APRS, ADS-B and WSPR capture loops, ADS-B setup, and the command line) were split into smaller ones, with no intended change in behaviour.
- Internal: more long functions were split into smaller ones (the WSPR listen, scan, calibrate and diagnostics commands and the `wsprd` runner, the WSPR uploader, the APRS SDR check, setup and activity summary, the ADS-B diagnostics, capture and device listing, and the keyboard listener), with no intended change.
- WSPR mode is marked experimental: it does not currently work end to end. The problems are listed in `docs/wspr.md`, and WSPR commands print a warning.
- `neo-rx` is now the only APRS-IS client; Direwolf is used purely as a modem, during listening and during the setup hardware probe.
- Forwarded packets use the `qAO` q construct for receive-only iGates instead of `qAR`.
- `software_tocall` now applies to the beacon only; packets heard on RF are no longer rewritten.
- The Direwolf template no longer contains the APRS-IS passcode, server, or beacon settings.
- The upconverter is disabled by default in new configurations.
- ADS-B MQTT messages and the aircraft log include an `on_ground` field.

### Fixed
- `adsb diagnostics` no longer reports a serial number that begins with `0` or `1` as a device index; only a short number is.
- Running the test suite no longer writes into your own `neo-rx` log files.
- `--kiss-host` and `--kiss-port` override the configured KISS address in `aprs listen` and `aprs diagnostics`.
- `wspr listen --band` with an unknown band is an error instead of silently monitoring 20m.
- `adsb listen --json-path` and `adsb diagnostics --json-path` use only the named file, instead of silently reading another decoder's file when it is missing. Without the option, `adsb listen` auto-detects the file, preferring `readsb`'s.
- `wspr listen` stops with an error, rather than opening the first SDR, if the saved device cannot be read.
- `aprs listen` reports why audio capture stopped, such as `rtl_fm` not finding the SDR.
- `neo-rx aprs listen` now restarts `rtl_fm` and Direwolf when the SDR drops off the USB bus and comes back. Before, `rtl_fm` stayed attached to the old connection and received nothing while the position beacon kept going. This needs the SDR to be chosen by serial number on Linux; otherwise the log says the check is off.
- ADS-B and WSPR listeners shut down cleanly on `kill` or `systemctl stop`, restoring the terminal.
- The APRS and ADS-B listeners mention the `s` and `q` keys only when they can read them, not when running as a service.
- The 24-hour station summary includes frames from a log that has just been rotated.
- Running from a source checkout with `PYTHONPATH=src` no longer loads a test stub in place of `pyrtlsdr`, which made `wspr diagnostics` report "Cannot list RTL-SDR devices".
- A second shutdown signal no longer interrupts a listener's cleanup, which skipped the rest of it and ended in a traceback.
- MQTT messages that the client library reports as unsent are queued, or kept in the queue, instead of being lost.
- KISS frames are read with the port and command in the correct halves of the type byte; unknown commands no longer crash the listener, and repeated frame delimiters no longer drop a frame.
- APRS-IS login no longer fails because a server name or callsign contains a word such as "bad".
- Pressing `s` twice quickly in `adsb listen` no longer leaves logging stuck at warning level.
- The Direwolf template no longer contains the `KISSMASK` line that Direwolf rejects. Existing `direwolf.conf` files keep it; it is harmless and can be deleted.
- `make release` builds all six packages into `dist/`, so it lists and uploads all of them instead of only the metapackage.
- The ADS-B listener no longer creates a log file that is never rotated, or logs each line twice with a relative data directory.
- ADS-B diagnostics honours `--no-color` and `NO_COLOR`, and does not colour output that is not a terminal.
- `scripts/verify_release.sh` no longer fails on `import neo_rx`, a module that no longer exists; it now checks `neo_adsb` and that the `neo-rx` metapackage is installed. `scripts/install_wsprd.sh` installs `wsprd` where `neo-wspr` looks for it.
- `make build` stops when any package fails to build, and no longer reports "Built 0 wheels" on success.
- Documentation: the README no longer says to `apt install readsb`; Debian's package cannot use an RTL-SDR.
- Documentation: local wheel installation commands, and log rotation (`neo-rx` rotates its own logs; only `direwolf.log` needs `logrotate`).
- Installer: prompts work when piped from `curl`; `--yes` no longer tries to add the user to the `sudo` group; target directories containing spaces work; reinstalling no longer leaves deleted files behind; `--dry-run` changes nothing; Python older than 3.11 is rejected; the final instructions show the correct log path.
- `--no-aprsis` no longer lets Direwolf upload or beacon to APRS-IS.
- Rerunning `aprs setup` keeps settings it does not ask about.
- `aprs setup --dry-run` no longer deletes the configuration (with `--reset`) or changes the system keyring.
- A line break inside a packet can no longer inject a second line into the APRS-IS stream.
- ADS-B: an aircraft reported as on the ground no longer causes the whole update to be dropped, and an altitude of zero is no longer treated as missing.
- ADS-B MQTT messages are now JSON objects; they were JSON-encoded twice. Consumers that decoded them twice need updating.
- MQTT publishing works when host, port, or topic are not configured. Previously queued messages with no topic are discarded.
- MQTT connects once instead of reporting a failed first attempt and connecting repeatedly, and an unreachable broker no longer stalls listener startup. Messages are queued until it connects.
- The terminal is restored (echo on) however a listener exits, including Ctrl-C and startup failures.

### Removed
- Unused files: `wsjtx.deb`, `prep.sh`, a placeholder chat mode and `scripts/.gitkeep`.
- The WSPR uploader's heartbeat (`send_heartbeat` and the `heartbeat_sent` output). The command line never accepted `--heartbeat`, and the call behind it could not succeed.
- Unused code: the configuration layering module, the `NESDRBackend` radio abstraction, empty telemetry modules, the WSPR PPM apply/persist helpers and capture-cycle method, the ADS-B Exchange configuration writer, and several unused helpers.
- Documentation of multi-file configuration layering and `NEO_RX_*__*` environment overrides, which were never connected to the application.

## [0.5.1] - 2026-09-11

### Added

- Modernized dependency/tooling versions and added Python 3.13 support.
- Removed the  aprslib  dependency; APRS-IS handling is now internal.
- Added/updated multi-package packaging and  make setup ,  make mypy , build, and release workflows.
- Removed obsolete backup source files.
- Updated README, installation, Direwolf, diagnostics, WSPR, onboarding, and release documentation.
- Added extensive  .github/copilot-instructions.md .
- Minor APRS UX improvement: logs that  q  quits the listener.
- APRS listener frequency temproary override via `--frequency-hz`.
- APRS receive-only mode via `--no-aprsis` (No internet logging).

## [0.5.0] - 2026-04-13

### Added
- Device discovery: `neo-rx {aprs,wspr,adsb} find-devices` lists connected RTL-SDR devices with serial numbers, for robust device addressing across thermal events and USB re-enumeration.
- ADS-B diagnostics: expanded checks for device addressing (serial vs. index) and gain settings (fixed vs. auto) to help prevent thermal shutdown.

## [0.4.0] - 2025-12-22

### Added
- Interactive installer core: moved canonical installer logic to `scripts/install-core.sh` (downloads release archive without requiring git, extracts persistently for editable local installs, and creates a venv).
- Single-file wrapper `install.sh` can fetch and exec the core installer via `curl` for curl|bash workflows.
- APRS summary: 24-hour station activity summary now includes system uptime and program (process) runtime.

### Changed
- Reworked `install.sh` to re-exec under `bash` when needed and to use a robust color-detection/fallback (reliable ANSI escapes via printf when `tput` is unavailable).
- `uninstall.sh` now prompts before removing `~/.config/neo-rx` to avoid accidental data loss.

### Fixed
- Installer: fixed color fallback logic so colorized messages display reliably in common terminals.

### Testing
- Full local test run: 326 tests passed.



## [0.3.0] - 2025-12-03

### Added
- ADS-B monitoring: `neo-rx adsb listen` reads `aircraft.json` from `readsb`/`dump1090` and displays live traffic.
- MQTT publishing for ADS-B: per-aircraft JSON messages to `neo_rx/adsb/aircraft` when `[mqtt].enabled = true`.
- ADS-B diagnostics: checks decoder install/running status, JSON availability, and ADS-B Exchange feeder services.
- Auto-detection of `aircraft.json` path: prefers `/run/readsb/aircraft.json` with fallbacks to dump1090 paths.
- Per-mode logging: logs written to `~/.local/share/neo-rx/logs/<mode>/neo-rx.log` (and per-instance paths).

### Changed
- Prefer `readsb` over `dump1090` in defaults, diagnostics, and docs; README updated with MQTT usage and ADS-B subscription example.
- ADS-B listener UX: persistent header with tar1090 link; `v` (version) and `s` (summary) pause redraw for message visibility.
- Improve `make` release process by switching the verification install step to local-only

### Fixed
- MQTT connection sequencing: start paho network loop before connect to avoid "Connect did not complete yet" retries.
- Logging paths: consistently use `~/.local/share/neo-rx/...` (no legacy `neo-igate` fallback for new runs).
- Decoder JSON freshness checks and path detection reliability.

### Removed
- Legacy data/log path fallback to `~/.local/share/neo-igate` for new runs (now consistently uses `neo-rx`).

## [0.2.12] - 2025-11-29

### Fixed
- Updated github workflow integrations job

## [0.2.11] - 2025-11-29

### Fixed
- Updated github workflow integrations job


## [0.2.10] - 2025-11-29

### Added
- Developer & release documentation: `docs/developer.md` and `docs/release_guide.md` with venv setup, smoke-test steps, and Makefile-driven release examples.

### Changed
- Clarified release workflow and `Makefile` flags (`DRY_RUN`, `SKIP`, `FORCE`, `UPLOAD`) in documentation.
- Packaging guidance added to explain the `neo_wspr.wspr.bin` setuptools warning and how to silence it if desired.

### Fixed
- APRS handling: added typing overloads and fixed `_append_q_construct` to preserve correct `str` vs `bytes` behavior and avoid IDE/type-checker complaints.
- NESDR backend: adjusted `RtlSdr` instantiation to use a positional argument and added a targeted `# type: ignore[call-arg]` to reconcile runtime API with type checking.

### Testing
- Recreated development virtual environment and performed editable installs for subpackages in dependency order.
- Ran full local test suite and built wheels for all packages.
- Performed smoke tests by installing the built wheels into an ephemeral venv (`.venv-smoke`) and verified imports and CLI behavior (`neo-rx --version`).

### Release
- Performed a local release build for `0.2.8` (no upload): built sdists/wheels, created tags `neo-core-v0.2.8`, `neo-telemetry-v0.2.8`, `neo-aprs-v0.2.8`, `neo-wspr-v0.2.8`, `neo-rx-v0.2.8`, and pushed branch + tags to `origin`.
- To publish artifacts to PyPI, run the release target with `UPLOAD=1` (ensure credentials are configured and you understand `SKIP`/`FORCE` semantics).

## [0.2.3] - 2025-11-27

### Changed
- Modularization: Completed split into `neo_core`, `neo_aprs`, `neo_wspr`, and `neo_telemetry` with shims for backward compatibility under `neo_rx`.
- CLI version: `neo-rx --version` now reads from local `pyproject.toml` when running from source, ensuring accurate version reporting during development.

### Fixed
- APRS listen tests aligned with q-construct placement in TNC2 frames.
- Diagnostics logging captured via `neo_aprs.commands.diagnostics` for text mode output checks.
- MQTT testability: telemetry shim exposes `time` and `mqtt`; implementation prefers shim-injected namespaces for deterministic tests.
- WSPR uploader JSON: when `--heartbeat` is requested, JSON includes `"heartbeat_sent": true`.
- RTL-SDR compatibility: added lightweight `rtlsdr` stub and `_compat.prepare_rtlsdr()` to avoid external import failures in tests.

### Testing
- All tests pass (228/228) after updating imports to new package layout and adjusting CLI/APRS expectations.

## [0.2.2] - 2025-11-25

### Fixed
- **APRS packet handling**: Fixed critical issue where APRS packets were being re-encoded with UTF-8, which corrupted binary payloads and created modified duplicates. Packets are now treated as raw byte sequences throughout the iGate, preserving original packet content for correct duplicate suppression and loop prevention.
- **APRS-IS packet truncation**: Implemented proper single-line packet truncation at the first CR or LF character in AX.25 info fields, as required by APRS-IS protocol. Prevents embedded newlines from being misinterpreted as commands or separate packets by APRS-IS servers.


### Changed
- `kiss_payload_to_tnc2()` now returns `bytes` instead of `str` to preserve binary packet content. Accepts binary control codes and non-UTF-8 sequences in packet info fields without modification.
- `APRSISClient.send_packet()` now accepts both `str` and `bytes` packets, sending them as-is without UTF-8 re-encoding.

### Testing & Tooling
- Added comprehensive tests for binary packet preservation (non-UTF-8 data in info fields) and CR/LF truncation behavior.

## [0.2.1] - 2025-11-08

### Changed
- The `listen` command now logs a startup banner that includes the packaged version, callsign, and APRS-IS endpoint, making it easy to confirm the running build from captured logs.
- Text-mode diagnostics runs emit a matching `neo-rx aprs diagnostics v…` banner so operators and support logs clearly identify the tool version without switching to JSON output.

### Testing & Tooling
- Extended CLI and diagnostics tests to assert the new version banners so future regressions are caught automatically.
- Bumped the project version to 0.2.1 in `pyproject.toml` to publish the logging enhancements.

## [0.2.0] - 2025-11-01

### Breaking
- Renamed the project and installable package from `nesdr-igate` to `neo-rx`, including the CLI entry point and Python import paths.

### Added
- Added a persistent listener log at `~/.local/share/neo-rx/logs/neo-rx.log` with UTC timestamps while keeping stdout output unchanged.
- While `neo-rx aprs listen` runs, pressing `s` now prints a 24-hour station activity summary that survives restarts by reading the listener log.
- Introduced optional software TOCALL rewriting for APRS-IS uplink traffic to better identify packets originated by the local station.
- Added opt-in colorized output for CLI commands and diagnostics with explicit `--color`/`--no-color` flags and `NO_COLOR` environment support.

### Changed
- Stats lines now include UTC timestamps and prompt operators about the new summary after establishing the APRS-IS connection.
- Centralized version reporting through `neo_rx.__version__` and ensured the CLI writes both to stdout and the persistent log file.

### Fixed
- Improved diagnostics for Direwolf installation and connectivity checks, providing clearer messaging when dependencies are missing or misconfigured.
- Hardened RTL-SDR detection by instantiating devices during diagnostics to catch partially installed drivers.

### Documentation
- Updated README and supporting docs to reflect the new project name, persistent logging, and required system packages (including `python3-venv`).
- Refreshed Direwolf integration and onboarding specifications to align with the current setup flow.

### Testing & Tooling
- Added unit coverage for the listener summary feature and tightened assertions around timestamped stats output.
- Adjusted release and configuration helpers to match the renamed package structure.

## [0.1.2] - 2025-10-27

- Documentation-only release to align version references with 0.1.2 packaging.

## [0.1.1] - 2025-10-26

- Prep release with packaging metadata fixes, dependency pin updates, and release automation scripts.

## [0.1.0] - 2025-10-26

- Initial public release.
