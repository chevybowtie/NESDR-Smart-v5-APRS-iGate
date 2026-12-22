# Hardening for long-running (months-scale) deployments

This document summarizes a reliability audit of the three listener modes
(APRS, WSPR, ADS-B) plus the shared telemetry/config code, focused on what
breaks — quietly — when neo-rx is left running unattended for weeks or
months under systemd.

The overall pattern is consistent: the code is generally defensive and tries
not to raise, but several failure modes are absorbed into logs and state
changes rather than causing the process to self-heal, exit non-zero, or
surface an obvious operator-visible error. That is exactly the kind of
behavior that defeats `Restart=on-failure` during long-lived deployments.

None of the items below are crash bugs in the usual sense. The main risk is
not a process crash; it is a process that remains "alive" while silently
stopping useful work, or continues appending to disk until storage is
exhausted.

## Critical — silent failures that won't self-heal

1. **RESOLVED — APRS audio capture can die without being restarted.**
   In [`src/neo_aprs/commands/listen.py`](src/neo_aprs/commands/listen.py),
   `_ModemPipeline._pump_audio()` reads from the `RtlFmAudioCapture` stream in a background
   thread. When `capture.read()` hits EOF or an unexpected error, the thread
   used to stop with the error only queued for later reporting, while the
   main loop kept polling KISS frames with no restart of `rtl_fm` and no
   non-zero exit. The main loop now calls `_ModemPipeline.unhealthy()` each
   iteration and, on a dead audio thread or Direwolf process, restarts the
   whole rtl_fm/Direwolf/KISS pipeline via `_ModemPipeline.recover()`, bounded by
   `_MAX_CONSECUTIVE_PIPELINE_FAILURES` before exiting non-zero so systemd
   can remediate.

2. **RESOLVED — Direwolf death is not actively detected or repaired.**
   The APRS listener used to only check `direwolf_proc.stdin is None` before
   writing audio, never actively polling `direwolf_proc.poll()` to detect a
   dead child, so a dead Direwolf was only noticed indirectly via a
   `BrokenPipeError` with no respawn path. `_ModemPipeline.unhealthy()` now polls
   `direwolf_proc.poll()` directly, and `_ModemPipeline._restart()` respawns
   Direwolf (and rtl_fm) and reconnects the KISS client, falling back to a
   non-zero exit once `_ModemPipeline.recover()`'s failure budget is exhausted.

3. **PARTIALLY RESOLVED — WSPR capture could exit cleanly after a hardware/init
   failure, so `Restart=on-failure` never fired.**
   [`src/neo_wspr/wspr/capture.py`](src/neo_wspr/wspr/capture.py) now tracks
   a `WsprCapture.unexpected_stop` flag, set whenever `_capture_loop()`
   gives up due to a missing library, no device found, or an unrecoverable
   SDR failure (as opposed to a caller-initiated `stop()`).
   [`src/neo_wspr/commands/listen.py`](src/neo_wspr/commands/listen.py)'s
   `run_listen()` checks that flag after the capture loop ends and returns 1
   instead of 0, so a device/init failure now looks like a real failure to
   systemd's `Restart=on-failure` instead of a clean shutdown.

4. **PARTIALLY RESOLVED — Mid-run SDR glitches in WSPR can spin forever without
   reinitializing the device.**
   [`src/neo_wspr/wspr/capture.py`](src/neo_wspr/wspr/capture.py) now closes
   and reopens the RTL-SDR handle whenever a per-band capture raises,
   instead of reusing the same (possibly wedged) handle for the rest of the
   run. A consecutive-failure counter resets on each successful band and
   caps out after `WsprCapture._MAX_CONSECUTIVE_SDR_FAILURES` (5) failures
   in a row, at which point the capture loop gives up rather than looping
   forever reopening a permanently dead device (the process then exits per
   item 3's non-zero-exit handling, once that is also addressed).

> **Correction to items 3 and 4:** both fixes only cover errors raised in the
> capture loop itself. With asynchronous capture, the normal path, a read error
> is raised in the reader thread and is lost, so the device is not reopened and
> the process does not exit non-zero. See
> [WSPR known problems](docs/wspr.md#known-problems), problem 5.

## High — unbounded on-disk growth

5. **RESOLVED — `adsb_aircraft.jsonl` grows forever.**
   [`src/neo_adsb/adsb/capture.py`](src/neo_adsb/adsb/capture.py) now writes
   through a `RotatingJsonlWriter`
   ([`src/neo_core/rotation.py`](src/neo_core/rotation.py)) that rotates the
   file weekly and retains 12 weeks of backups by default. Override via the
   `NEO_RX_ADSB_LOG_RETENTION_WEEKS` environment variable.

6. **RESOLVED — `wspr_spots.jsonl` had the same unbounded-append pattern.**
   [`src/neo_wspr/wspr/capture.py`](src/neo_wspr/wspr/capture.py) now writes
   through the same `RotatingJsonlWriter` helper, rotating weekly with a
   12-week default retention. Override via the
   `NEO_RX_WSPR_LOG_RETENTION_WEEKS` environment variable.

7. **RESOLVED — Log files used plain, non-rotating `FileHandler`s.**
   [`src/neo_core/cli.py`](src/neo_core/cli.py) now configures file logging
   with a `TimedRotatingFileHandler` (via
   [`src/neo_core/rotation.py`](src/neo_core/rotation.py)) that rotates
   `neo-rx.log` weekly and retains 12 weeks of backups by default. Override
   via the `NEO_RX_LOG_RETENTION_WEEKS` environment variable.

## Medium

8. **RESOLVED — Systemd guidance was incomplete for a long-lived deployment.**
   [`docs/INSTALL.md`](docs/INSTALL.md) now documents a
   "Running as a systemd service" section with a separate sample unit per
   listener mode (APRS, WSPR, ADS-B), each including `RestartSec`,
   `StartLimitBurst`, and `StartLimitIntervalSec`, plus a note that
   `Restart=on-failure` now correctly catches the failure modes described in
   items 1-4, all of which are fixed.

9. **RESOLVED — Legacy duplicate package (`src/neo_rx/`) was a
   compatibility-risk drift point.**
   `src/neo_rx/` has been removed entirely. The handful of real
   implementations that hadn't yet been migrated (SDR backend abstractions,
   the `pkg_resources`-patching rtlsdr shim, the Direwolf template, and six
   WSPR modules that had already silently diverged from their
   `src/neo_wspr/wspr/` counterparts) were consolidated into
   [`neo_core`](src/neo_core/), [`neo_aprs`](src/neo_aprs/), and
   [`neo_wspr`](src/neo_wspr/). [`src/neo_core/cli.py`](src/neo_core/cli.py) no
   longer imports `neo_rx` for version reporting, config fallback, or CLI
   delegation, and the `neo-rx` distribution is now a pure meta-package
   (console scripts + pinned deps on the five sub-packages, no code of its
   own).

10. **RESOLVED — No disk-space or queue-depth health check was surfaced in
    diagnostics.**
    All three diagnostics commands (APRS, WSPR, ADS-B) now report free disk
    space on the relevant data directory via a shared
    `check_disk_space()` helper in
    [`src/neo_core/diagnostics_helpers.py`](src/neo_core/diagnostics_helpers.py).
    Warning/error thresholds default to 10%/3% free and are overridable via
    `NEO_RX_DISK_WARN_PERCENT_FREE` / `NEO_RX_DISK_ERROR_PERCENT_FREE`. The
    queue-depth half of this item is now also covered: WSPR diagnostics
    (`run_diagnostics()` in
    [`src/neo_wspr/commands/diagnostics.py`](src/neo_wspr/commands/diagnostics.py))
    counts backed-up entries in `wspr_upload_queue.jsonl` via the sibling
    `check_queue_depth()` helper, so an unreachable wsprnet.org during an
    outage is surfaced (and fails diagnostics past the error threshold)
    instead of only showing up as unbounded queue-file growth. Thresholds
    default to 100/500 queued items and are overridable via
    `NEO_RX_WSPR_QUEUE_WARN_COUNT` / `NEO_RX_WSPR_QUEUE_ERROR_COUNT`.

## Minor

11. **RESOLVED — `stats["unique_aircraft"]` grew without bound.**
    In [`src/neo_adsb/commands/listen.py`](src/neo_adsb/commands/listen.py),
    the per-process set of seen aircraft hex IDs is now a bounded LRU
    (default 10,000 entries, overridable via
    `NEO_RX_ADSB_UNIQUE_AIRCRAFT_CAP`) used only for membership checks; the
    displayed "unique aircraft seen" total is tracked separately as a plain
    counter, so it stays accurate even after old entries are evicted.

## Found while running as a service

12. **RESOLVED — A dongle that re-enumerated left the iGate deaf.**
    When an SDR drops off the USB bus and comes back (a knocked cable or a
    power glitch), it gets a new USB device number. The running `rtl_fm` kept
    its handle to the old one: it neither exited nor received anything, so
    items 1-2 never fired, while the position beacon made the iGate look
    healthy. It went unnoticed for about 77 hours.
    [`src/neo_core/radio/usb_watch.py`](src/neo_core/radio/usb_watch.py) now
    finds the SDR by serial number in sysfs and compares its port and device
    number every few seconds. `_ModemPipeline.restart_after_usb_change()`
    restarts `rtl_fm` and Direwolf when the device returns under a different
    number, without using up the failure budget unless the restart fails. The
    check is skipped, with a log line, when the device is chosen by index,
    when several devices share a serial number, or off Linux. It does not
    catch an `rtl_fm` that hangs for another reason.

## Recommended priority order

Items 3 and 4 below were marked done before the correction above and are only
partly done.

1. ~~Make the APRS capture loop detect dead subprocesses (`rtl_fm`, Direwolf)
   and either restart the subsystem or exit non-zero so systemd can
   remediate the service (#1-2).~~ Done — see #1-2. ~~Make WSPR capture exit
   non-zero after an unrecoverable device/library failure instead of
   returning 0 (#3).~~ Done — see #3. ~~Reinitialize the RTL-SDR handle
   after a mid-run glitch instead of reusing a wedged one (#4).~~ Done — see
   #4.
2. ~~Add rotation or size limits to `adsb_aircraft.jsonl` and
   `wspr_spots.jsonl` (#5-6).~~ Done — see #5-7.
3. ~~Publish complete systemd units for all three modes, including backoff and
   restart timing guidance (#8).~~ Done — see #8.
4. ~~Fold or remove the legacy `neo_rx` package once compatibility imports are
   no longer needed (#9).~~ Done — see #9.

## Bottom line

Findings 3 and 4 remain open for WSPR's asynchronous capture path (see the
correction above). The other 10 findings are resolved: silent degradation in
APRS is detected and either self-heals or exits non-zero for `Restart=on-failure`,
JSONL/log artifacts rotate instead of growing without bound, and free disk
space plus WSPR upload-queue depth are surfaced as diagnostics health
signals. This document is kept as a record of the audit and the fixes
applied, not as an open punch list.
