"""Capture orchestration for WSPR.

This module coordinates SDR captures, scheduling, and hand-off to the
decoder. It provides real-time multi-band WSPR capture using RTL-SDR.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional, TYPE_CHECKING

from neo_core.config import StationConfig
from neo_core.publisher import Publisher
from neo_core.radio.device import find_device_index, list_serials
from neo_core.rotation import RotatingJsonlWriter

if TYPE_CHECKING:  # pragma: no cover - type-checking only
    from neo_wspr.wspr.uploader import WsprUploader

LOG = logging.getLogger(__name__)


# `wspr_spots.jsonl` rotates weekly; override the retention window (in
# weeks) via this environment variable. See HARDENING.md item 6.
SPOTS_LOG_RETENTION_ENV_VAR = "NEO_RX_WSPR_LOG_RETENTION_WEEKS"

DEFAULT_MQTT_TOPIC = "neo_rx/wspr/spots"

_SAMPLE_RATE_HZ = 1_200_000  # Standard for WSPR
# Large reads improve throughput with some rtlsdr bindings.
_CHUNK_SAMPLES = 16384


def _encode_iq_samples(samples: Iterable[complex]) -> bytes:
    """Encode complex SDR samples as interleaved signed 16-bit IQ bytes."""
    return b"".join(
        int(sample.real * 32767).to_bytes(2, "little", signed=True)
        + int(sample.imag * 32767).to_bytes(2, "little", signed=True)
        for sample in samples
    )


def _load_sdr_driver():
    """Return the RTL-SDR driver class, or None if the library is unavailable."""
    try:
        from rtlsdr import RtlSdrAio as RtlSdr
    except ImportError:
        try:
            from rtlsdr import RtlSdr
        except ImportError as exc:
            LOG.error("RTL-SDR library not available: %s", exc)
            return None
    return RtlSdr


def _has_device(driver) -> bool:
    """True if at least one SDR is present, or the driver cannot say."""
    try:
        device_count = driver.get_device_count()
    except AttributeError:
        # Some versions don't have get_device_count, assume available
        return True
    return bool(device_count != 0)


def _open_device(driver, device: str | None):
    """Open the named RTL-SDR, or the first one if none is named."""
    if device is None:
        return driver()

    # pyrtlsdr lists serial numbers but has no public device count.
    serials = list_serials(driver)
    index = find_device_index(device, len(serials), lambda: serials)
    if index is None:
        raise RuntimeError(f"RTL-SDR {device!r} not found")
    LOG.info("Using RTL-SDR %r at index %d", device, index)
    return driver(device_index=index)


def _log_clock_status() -> None:
    """Warn if the system clock is obviously wrong; WSPR needs accurate time."""
    now = datetime.now()
    if now.year < 2024:
        LOG.warning(
            "System time appears to be incorrect (year %d). WSPR synchronization requires accurate system time within seconds. Please configure NTP (e.g., 'sudo apt install ntp' and 'sudo systemctl enable ntp').",
            now.year,
        )
    else:
        LOG.info(
            "System time appears reasonable. For optimal WSPR reception, ensure NTP synchronization: 'timedatectl status' should show 'NTP synchronized: yes'"
        )


def _seconds_until_slot(now: float) -> int:
    """Seconds from ``now`` to the start of the next even minute (1 to 120)."""
    seconds_since_epoch = int(now)
    current_minute = (seconds_since_epoch // 60) % 60
    seconds_into_minute = seconds_since_epoch % 60
    if current_minute % 2 == 0:
        # Already at even minute, wait until next even minute
        return 120 - seconds_into_minute
    # At odd minute, wait until next even minute
    return (120 - seconds_into_minute) % 120


def _stop_async_read(sdr, reader_thread: threading.Thread) -> None:
    """Cancel an asynchronous read and wait for its thread to finish.

    Cancelling from this thread, not from the callback, avoids races that can
    cause segmentation faults in librtlsdr.
    """
    try:
        sdr.cancel_read_async()
    except Exception:
        LOG.debug("sdr.cancel_read_async() raised an exception during shutdown")

    # Wait for the reader thread to exit (give it up to 5s).
    timeout = 5.0
    waited = 0.0
    interval = 0.05
    while reader_thread.is_alive() and waited < timeout:
        time.sleep(interval)
        waited += interval

    if reader_thread.is_alive():
        LOG.warning(
            "Async reader thread did not exit within %.1fs",
            timeout,
        )


def _log_capture_progress(num_bytes: int, elapsed: float) -> None:
    """Log how many samples have been captured so far."""
    total_samples = num_bytes // 4
    LOG.info(
        "WSPR capture progress: %d complex samples in %.1fs (%.1f sps)",
        total_samples,
        elapsed,
        total_samples / max(1.0, elapsed),
    )


def _log_capture_diagnostics(sdr, iq_data: bytes) -> None:
    """Log the driver's sample rate and how much data one slot produced."""
    try:
        actual_sr = getattr(sdr, "get_sample_rate", None)
        if callable(actual_sr):
            reported_sr = actual_sr()
        else:
            # Some bindings expose property instead
            reported_sr = getattr(sdr, "sample_rate", None)
        if reported_sr:
            LOG.info("RTL-SDR reported sample rate: %s", reported_sr)
    except Exception:
        LOG.debug("Could not read sample rate from SDR object")
    total_samples = len(iq_data) // 4
    LOG.info(
        "Captured %d complex samples (%.2f seconds at 1.2e6 sps assumed)",
        total_samples,
        total_samples / float(_SAMPLE_RATE_HZ),
    )


class WsprCapture:
    """Orchestrate WSPR captures across bands using RTL-SDR.

    This class manages a background thread that cycles through configured
    WSPR bands, captures IQ samples from the RTL-SDR, decodes them using
    `wsprd`, and publishes spots.

    When a `publisher` is provided, parsed spots will be published via
    `publisher.publish(topic, payload)`. Spots are also appended to a
    JSON-lines file under the provided `data_dir`.
    """

    # After this many consecutive per-band capture failures, the RTL-SDR
    # handle is assumed to be wedged beyond repair via reinit; give up
    # instead of reopening it forever. See HARDENING.md item 4.
    _MAX_CONSECUTIVE_SDR_FAILURES = 5

    def __init__(
        self,
        bands_hz: list[int] | None = None,
        capture_duration_s: int = 119,  # 119 seconds to allow processing time before next 2-min window
        data_dir: Path | None = None,
        publisher: Optional[Publisher] = None,
        upconverter_enabled: bool = False,
        upconverter_offset_hz: int | None = None,
        keep_temp: bool = False,
        station_config: StationConfig | None = None,
        uploader: "WsprUploader | None" = None,
        device: str | None = None,
    ) -> None:
        # Default to primary WSPR bands (Hz)
        self.bands_hz = bands_hz or [
            3_594_000,  # 80m
            7_038_600,  # 40m
            14_095_600,  # 20m
            10_140_200,  # 30m
            28_124_600,  # 10m
            50_294_800,  # 6m
            144_489_000,  # 2m
            432_500_000,  # 70cm
        ]
        self.capture_duration_s = capture_duration_s
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        # The open RTL-SDR handle while the capture loop is running.
        self._sdr: Any = None
        # True when _capture_loop() exited on its own due to an
        # unrecoverable error (missing library/device, wedged SDR) rather
        # than a caller-initiated stop(). Callers use this to decide whether
        # to exit non-zero so systemd can restart the service. See
        # HARDENING.md item 3.
        self._unexpected_stop = False
        self._data_dir = Path(data_dir) if data_dir is not None else Path("./data")
        self._data_dir.mkdir(parents=True, exist_ok=True)
        self._spots_file = self._data_dir / "wspr_spots.jsonl"
        self._spots_writer = RotatingJsonlWriter(
            self._spots_file, retention_env_var=SPOTS_LOG_RETENTION_ENV_VAR
        )
        self._publisher = publisher
        self._upconverter_enabled = upconverter_enabled
        self._upconverter_offset_hz = (
            upconverter_offset_hz or 125_000_000
        )  # Default 125MHz
        # When True, preserve wsprd temp files for debugging
        self._keep_temp = bool(keep_temp)
        self._station_config = station_config
        self._uploader = uploader
        # Serial number or index of the RTL-SDR to use; None for the first.
        self._device = device

    def start(self) -> None:
        """Start capturing in a background thread; do nothing if already started."""
        if self._running:
            LOG.warning("WSPR capture already started")
            return
        LOG.info("Starting WSPR capture with bands: %s", self.bands_hz)
        self._running = True
        self._unexpected_stop = False
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._capture_loop, name="wspr_capture", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        """Stop the capture thread and close the spots file; do nothing if not running."""
        if not self._running:
            LOG.warning("WSPR capture not running")
            return
        LOG.info("Stopping WSPR capture")
        self._running = False
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=5)
            if self._thread.is_alive():
                LOG.warning("WSPR capture thread did not stop cleanly")
        self._spots_writer.close()

    def is_running(self) -> bool:
        """True while the capture is running; False after ``stop()`` or a failure."""
        return self._running

    @property
    def unexpected_stop(self) -> bool:
        """Whether the capture loop exited on its own due to an error.

        False after a caller-initiated stop() (or before the loop has run
        at all); True if _capture_loop() gave up because of a missing
        library/device or an unrecoverable SDR failure.
        """
        return self._unexpected_stop

    def _capture_loop(self) -> None:
        """Background capture loop: cycle through bands, capture, decode, publish."""
        from .decoder import WsprDecoder
        from neo_core._compat.rtlsdr import prepare_rtlsdr

        # Prepare RTL-SDR with compatibility patches
        prepare_rtlsdr()

        driver = _load_sdr_driver()
        if driver is None:
            self._give_up()
            return

        self._sdr = None
        try:
            if not _has_device(driver):
                LOG.error("No RTL-SDR devices found")
                self._give_up()
                return

            self._sdr = _open_device(driver, self._device)
            LOG.info("RTL-SDR initialized for WSPR capture")
            LOG.info(
                "Note: '[R82XX] PLL not locked!' messages during tuning are normal and don't indicate errors"
            )
            _log_clock_status()
            decoder = WsprDecoder()
            if self._wait_for_slot():
                self._cycle_bands(driver, decoder)
        except Exception as exc:
            LOG.error("WSPR capture loop failed: %s", exc)
            self._unexpected_stop = True
        finally:
            if self._sdr:
                try:
                    self._sdr.close()
                except Exception:
                    pass
            self._running = False

    def _give_up(self) -> None:
        """Stop because capture cannot work, so the process should fail."""
        self._running = False
        self._unexpected_stop = True

    def _wait_for_slot(self) -> bool:
        """Wait for the next even minute, when WSPR transmissions start.

        Returns False if a stop was requested while waiting.
        """
        wait_seconds = _seconds_until_slot(time.time())
        if wait_seconds <= 0:
            return True
        LOG.info(
            "Waiting %d seconds to synchronize with WSPR schedule (next even minute)",
            wait_seconds,
        )
        # Countdown with updates every second
        for remaining in range(wait_seconds, 0, -1):
            if self._stop_event.wait(1.0):  # Wait 1 second, check for stop
                return False
            # Log every 10 seconds, or last 10
            if remaining <= 10 or remaining % 10 == 0:
                LOG.info("WSPR sync: %d seconds remaining", remaining)
        LOG.info("WSPR synchronization complete - starting capture")
        return True

    def _cycle_bands(self, driver, decoder) -> None:
        """Capture each band in turn until stopped.

        Re-raises the error once the SDR has failed too many times in a row.
        """
        consecutive_sdr_failures = 0
        while not self._stop_event.is_set():
            for band_hz in self.bands_hz:
                if self._stop_event.is_set():
                    break

                LOG.info(
                    "Tuning to band %s Hz for %s s",
                    band_hz,
                    self.capture_duration_s,
                )
                try:
                    self._capture_band(band_hz, decoder)
                    consecutive_sdr_failures = 0
                except Exception as exc:
                    LOG.error("Error capturing band %s: %s", band_hz, exc)
                    consecutive_sdr_failures += 1
                    if consecutive_sdr_failures > self._MAX_CONSECUTIVE_SDR_FAILURES:
                        LOG.error(
                            "RTL-SDR failed %d times in a row; giving up "
                            "instead of reinitializing again",
                            consecutive_sdr_failures,
                        )
                        raise
                    self._reinitialize_sdr(driver, band_hz)

    def _reinitialize_sdr(self, driver, band_hz: int) -> None:
        """Replace the SDR handle after an error; raise if it cannot be opened."""
        try:
            try:
                self._sdr.close()
            except Exception:
                LOG.debug(
                    "Error closing RTL-SDR device before reinit",
                    exc_info=True,
                )
            # Looked up again, as indexes can change when USB re-enumerates.
            self._sdr = _open_device(driver, self._device)
            LOG.info(
                "Reinitialized RTL-SDR device after error on band %s",
                band_hz,
            )
        except Exception as reopen_exc:
            LOG.error(
                "Failed to reinitialize RTL-SDR device: %s",
                reopen_exc,
            )
            raise

    def _capture_band(self, band_hz: int, decoder) -> None:
        """Tune to one band, capture a slot, decode it, and handle the spots."""
        self._tune(band_hz)
        # Prefer async/callback-based capture if supported by the binding.
        if hasattr(self._sdr, "read_samples_async"):
            iq_data = self._read_slot_async()
        else:
            iq_data = self._read_slot_sync()
        if not iq_data:
            return
        _log_capture_diagnostics(self._sdr, iq_data)
        for spot in decoder.run_wsprd_subprocess(
            iq_data, band_hz, keep_temp=self._keep_temp
        ):
            self._handle_spot(spot, band_hz)

    def _tune(self, band_hz: int) -> None:
        """Set frequency, sample rate, and gain for a band."""
        # Apply upconverter offset if enabled
        if self._upconverter_enabled and self._upconverter_offset_hz:
            actual_freq = band_hz + self._upconverter_offset_hz
            LOG.info(
                "RTL-SDR tuning to %.3f MHz (HF: %.3f MHz + %d MHz upconverter offset)",
                actual_freq / 1e6,
                band_hz / 1e6,
                self._upconverter_offset_hz // 1_000_000,
            )
        else:
            actual_freq = band_hz
            LOG.info(
                "RTL-SDR tuning to %.3f MHz (no upconverter)",
                actual_freq / 1e6,
            )
        self._sdr.set_center_freq(actual_freq)
        # Allow PLL to settle after frequency change
        time.sleep(0.1)  # 100ms delay for tuner stabilization
        self._sdr.set_sample_rate(_SAMPLE_RATE_HZ)
        # Matches SDR++ settings of 20-35dB range
        self._sdr.set_gain(35)
        LOG.info("RTL-SDR configured: sample rate 1.2 MHz, gain 35dB")

    def _slot_in_progress(self, start_time: float) -> bool:
        """True while the slot has time left and no stop has been requested."""
        return (
            time.time() - start_time < self.capture_duration_s
            and not self._stop_event.is_set()
        )

    def _read_slot_async(self) -> bytes:
        """Capture one slot using the driver's callback-based reader.

        Known problem: an error raised inside the reader thread is not seen
        here. See "Known problems" in docs/wspr.md.
        """
        LOG.info("Using async capture via read_samples_async")
        sdr = self._sdr
        buf = bytearray()

        def _async_cb(samples, rtlsdr_obj=None):
            # samples is typically a numpy array of complex64
            try:
                buf.extend(_encode_iq_samples(samples))
                # Do not call cancel_read_async() from the callback; the
                # main thread will stop the async read when the duration
                # has elapsed. Calling cancel from the callback can race
                # with librtlsdr internals and cause crashes.
            except Exception:
                LOG.exception("Error in async capture callback")

        start_time = time.time()
        reader_thread = threading.Thread(
            target=lambda: sdr.read_samples_async(_async_cb, _CHUNK_SAMPLES),
            daemon=True,
        )
        reader_thread.start()

        # Wait until duration elapsed or stop requested
        while self._slot_in_progress(start_time):
            time.sleep(0.1)

        _stop_async_read(sdr, reader_thread)
        return bytes(buf)

    def _read_slot_sync(self) -> bytes:
        """Capture one slot by reading blocks of samples in this thread."""
        iq_data = b""
        start_time = time.time()
        last_progress = start_time
        while self._slot_in_progress(start_time):
            samples = self._sdr.read_samples(_CHUNK_SAMPLES)
            # Convert complex samples to bytes (IQ as int16)
            iq_data += _encode_iq_samples(samples)

            # Periodically log progress (every ~5 seconds)
            now = time.time()
            if now - last_progress >= 5.0:
                _log_capture_progress(len(iq_data), now - start_time)
                last_progress = now
        return iq_data

    def _handle_spot(self, spot: dict, band_hz: int) -> dict:
        """Handle a decoded spot: enrich, persist, publish, and enqueue if enabled."""
        enriched, missing_for_queue = self._enrich_spot(spot, band_hz)
        self._persist_spot(enriched)
        self._publish_spot(enriched)
        self._maybe_enqueue_spot(enriched, missing_for_queue)
        return enriched

    def _persist_spot(self, spot: dict) -> None:
        try:
            self._spots_writer.write_line(json.dumps(spot, default=str))
        except Exception:
            LOG.exception("Failed to write spot to file: %s", self._spots_file)

    def _publish_spot(self, spot: dict) -> None:
        if self._publisher is None:
            return
        try:
            topic = getattr(self._publisher, "topic", None) or DEFAULT_MQTT_TOPIC
            self._publisher.publish(topic, spot)
        except Exception:
            LOG.exception("Publisher failed to publish spot; continuing")

    def _maybe_enqueue_spot(self, spot: dict, missing_fields: list[str]) -> None:
        if self._uploader is None:
            return
        lacking = sorted({field for field in missing_fields})
        if lacking:
            LOG.warning(
                "Skipping WSPR uploader enqueue due to missing metadata: %s",
                ", ".join(lacking),
            )
            return
        try:
            self._uploader.enqueue_spot(spot)
        except Exception:
            LOG.exception("Failed to enqueue spot for WSPR uploader; queue unchanged")

    def _enrich_spot(self, spot: dict, band_hz: int) -> tuple[dict, list[str]]:
        enriched = dict(spot)
        missing: list[str] = []

        enriched["dial_freq_hz"] = band_hz

        slot_start = _compute_slot_start(enriched.get("timestamp"))
        if slot_start is None:
            missing.append("slot_start_utc")
        else:
            enriched["slot_start_utc"] = slot_start

        if self._station_config is not None:
            reporter_callsign = self._station_config.callsign
            if reporter_callsign:
                enriched["reporter_callsign"] = reporter_callsign
            else:
                missing.append("reporter_callsign")

            reporter_grid = self._station_config.wspr_grid
            if reporter_grid:
                enriched["reporter_grid"] = reporter_grid
            else:
                missing.append("reporter_grid")

            reporter_power = self._station_config.wspr_power_dbm
            if reporter_power is not None:
                enriched["reporter_power_dbm"] = reporter_power
            else:
                missing.append("reporter_power_dbm")
        else:
            missing.extend(["reporter_callsign", "reporter_grid", "reporter_power_dbm"])

        return enriched, missing


def _compute_slot_start(timestamp: str | None) -> str | None:
    if not timestamp:
        return None
    try:
        normalized = timestamp.replace("Z", "+00:00")
        dt = datetime.fromisoformat(normalized)
    except ValueError:
        return None

    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)

    slot_minute = (dt.minute // 2) * 2
    dt = dt.replace(minute=slot_minute, second=0, microsecond=0)
    return dt.isoformat().replace("+00:00", "Z")
