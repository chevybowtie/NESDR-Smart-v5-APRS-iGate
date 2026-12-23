"""Runtime command implementation for the APRS iGate listener."""

from __future__ import annotations

import logging
import math
import os
import struct
import subprocess
import tempfile
import threading
import time
import wave
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from argparse import Namespace
from pathlib import Path
from queue import Empty, Queue
from typing import Any, Optional, overload

from neo_core import config as config_module
from neo_core.signals import shutdown_signals
from neo_core.term import start_keyboard_listener, process_commands
from neo_aprs.aprs.ax25 import AX25DecodeError, kiss_payload_to_tnc2  # type: ignore[import]
from neo_aprs.aprs.aprsis_client import (  # type: ignore[import]
    APRSISClient,
    APRSISClientError,
    APRSISConfig,
    RetryBackoff,
)
from neo_aprs.aprs.kiss_client import KISSClient, KISSClientConfig, KISSClientError  # type: ignore[import]
from neo_aprs.aprs.beacon import BeaconSchedule, build_position_beacon
from neo_aprs.aprs.direwolf_config import write_modem_only_config
from neo_aprs.aprs.igate import evaluate_for_gating
from neo_core.radio.capture import AudioCaptureError, RtlFmAudioCapture, RtlFmConfig  # type: ignore[import]
from neo_core.radio.device import DeviceChoice, choose_device
from neo_core.radio.usb_watch import UsbDeviceWatch, UsbEvent

try:
    from neo_core import __version__ as _SOFTWARE_VERSION
except ImportError:
    _SOFTWARE_VERSION = "0.2.2"


AUDIO_SAMPLE_RATE = 22_050
_AUDIO_CHUNK_BYTES = 4096
_SOFTWARE_NAME = "neo-rx"
# q construct for packets gated by an iGate that cannot transmit.
_RECEIVE_ONLY_Q_CONSTRUCT = "qAO"

# After this many consecutive rtl_fm/Direwolf pipeline failures, give up and
# exit non-zero instead of restarting forever, so systemd can remediate
# (e.g. a reboot or udev re-enumeration). See HARDENING.md items 1-2.
_MAX_CONSECUTIVE_PIPELINE_FAILURES = 5
_PIPELINE_RESTART_BACKOFF_S = 2.0

# Record process start time for program uptime reporting
_PROCESS_START_MONO = time.monotonic()


def _read_system_uptime_seconds() -> float:
    """Return system uptime in seconds.

    On Linux read /proc/uptime; otherwise raise OSError.
    """
    try:
        with open("/proc/uptime", "r", encoding="utf-8") as fh:
            first = fh.read().split()[0]
            return float(first)
    except Exception as exc:
        raise OSError("Unable to read /proc/uptime") from exc


def _format_duration(delta: timedelta) -> str:
    """Format a timedelta as a compact human-readable string.

    Examples: "1d 02:03:04", "02:03:04", "5m 03s"
    """
    total_seconds = int(delta.total_seconds())
    days, rem = divmod(total_seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, seconds = divmod(rem, 60)
    if days:
        return f"{days}d {hours:02d}:{minutes:02d}:{seconds:02d}"
    if hours:
        return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
    if minutes:
        return f"{minutes}m {seconds:02d}s"
    return f"{seconds}s"


def _pcm_square_sum(chunk: bytes) -> tuple[int, int]:
    usable_bytes = len(chunk) - len(chunk) % 2
    square_sum = 0
    sample_count = 0
    for (sample,) in struct.iter_unpack("<h", chunk[:usable_bytes]):
        square_sum += sample * sample
        sample_count += 1
    return square_sum, sample_count


def _open_audio_recording() -> wave.Wave_write | None:
    path = os.environ.get("NEO_RX_APRS_AUDIO_RECORD")
    if not path:
        return None
    recording = wave.open(path, "wb")
    recording.setnchannels(1)
    recording.setsampwidth(2)
    recording.setframerate(AUDIO_SAMPLE_RATE)
    return recording


def _start_direwolf_output_reader(
    process: subprocess.Popen[bytes],
) -> threading.Thread | None:
    """Forward Direwolf diagnostics to the APRS listener log."""
    output = getattr(process, "stdout", None)
    if output is None:
        return None

    def _read_output() -> None:
        for line in output:
            message = line.decode("utf-8", errors="replace").rstrip()
            if message:
                logger.info("Direwolf: %s", message)

    thread = _REAL_THREAD(
        target=_read_output,
        name="neo-rx-direwolf-output",
        daemon=True,
    )
    thread.start()
    return thread


# _SOFTWARE_VERSION is provided by the package-level __version__ value.


logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())

# Capture the real Thread class to avoid tests monkeypatching threading.Thread
# from inadvertently running the keyboard listener synchronously.
_REAL_THREAD = threading.Thread


def run_listen(args: Namespace) -> int:
    """Run the igate listening loop."""
    # Holds files generated for this run only; removed however the run ends.
    with tempfile.TemporaryDirectory(prefix="neo-rx-aprs-") as runtime_dir:
        return _listen(args, Path(runtime_dir))


def _listen(args: Namespace, runtime_dir: Path) -> int:
    """Run the listener, writing any generated files into ``runtime_dir``."""
    settings = _load_listen_settings(args)
    if settings is None:
        return 1

    stop_event = threading.Event()
    pipeline = _ModemPipeline(
        settings,
        runtime_dir,
        verbose=getattr(args, "verbose", False),
        stop_event=stop_event,
    )
    stats = _ListenStats()
    command_queue: "Queue[str]" = Queue()
    keyboard_thread = start_keyboard_listener(
        stop_event, command_queue, name="neo-rx-aprs-keyboard"
    )
    operator = _Operator(
        command_queue, config_module.get_logs_dir("aprs") / "neo-rx.log", stop_event
    )

    with shutdown_signals(stop_event) as begin_cleanup:
        if not pipeline.start_audio():
            return 1
        if not pipeline.connect_kiss():
            begin_cleanup()
            pipeline.stop_audio()
            pipeline.stop_modem()
            _join_if_alive(keyboard_thread)
            return 1

        uplink = _AprsUplink(
            settings.station, enabled=not getattr(args, "no_aprsis", False)
        )
        logger.info("Connected to Direwolf KISS port; awaiting frames...")
        uplink.start()
        if keyboard_thread is not None:
            logger.info(
                "Press `s` at any time for a 24h station summary, or `q` to quit."
            )

        pipeline_ok = True
        try:
            pipeline_ok = _receive_frames(args, pipeline, uplink, stats, operator)
        except KeyboardInterrupt:
            logger.info("Stopping listener...")
        finally:
            begin_cleanup()
            pipeline.close_kiss()
            pipeline.stop_audio()
            uplink.close()
            pipeline.stop_modem()
            _join_if_alive(keyboard_thread)

    if not pipeline_ok:
        return 1
    _log_totals(stats, uplink)
    return 0


@dataclass(slots=True)
class _ListenSettings:
    """Validated inputs for one listener run."""

    station: config_module.StationConfig
    direwolf_conf: Path
    frequency_hz: float
    device: str | None = None
    kiss_port_override: int | None = None


def _choose_sdr(device_id: str | None, config_path: Path) -> DeviceChoice | None:
    """Pick the RTL-SDR to use, logging it; None if the saved one is unreadable."""
    try:
        choice = choose_device("aprs", device_id, config_path)
    except ValueError as exc:
        logger.error("Cannot read the saved RTL-SDR: %s", exc)
        return None
    if choice.device is not None:
        source = " (saved in the configuration)" if choice.saved else ""
        logger.info("Using RTL-SDR %s%s", choice.device, source)
    if choice.sharing_warning:
        logger.warning("%s", choice.sharing_warning)
    return choice


def _load_listen_settings(args: Namespace) -> _ListenSettings | None:
    """Load and validate the settings, logging why if they cannot be used."""
    config_path = config_module.resolve_config_path(getattr(args, "config", None))
    try:
        station_config = config_module.load_config(config_path)
    except FileNotFoundError:
        logger.error(
            "Config not found at %s; run `neo-rx aprs setup` first.", config_path
        )
        return None
    except ValueError as exc:
        logger.error("Config invalid: %s", exc)
        return None

    logger.info(
        "neo-rx v%s — starting listener (callsign=%s, aprs_server=%s:%s)",
        _SOFTWARE_VERSION,
        station_config.callsign,
        station_config.aprs_server,
        station_config.aprs_port,
    )

    direwolf_conf = _resolve_direwolf_config(config_path.parent)
    if direwolf_conf is None:
        logger.error(
            "Direwolf configuration missing; rerun setup to render direwolf.conf"
        )
        return None

    frequency_hz = getattr(args, "frequency_hz", None)
    if frequency_hz is None:
        frequency_hz = station_config.center_frequency_hz
    if frequency_hz <= 0:
        logger.error("Frequency must be greater than zero Hz.")
        return None

    logger.info("Listening center frequency: %.6f MHz", frequency_hz / 1_000_000)

    kiss_host = getattr(args, "kiss_host", None)
    kiss_port = getattr(args, "kiss_port", None)
    kiss_overrides: dict[str, Any] = {
        name: value
        for name, value in (("kiss_host", kiss_host), ("kiss_port", kiss_port))
        if value is not None
    }
    if kiss_overrides:
        station_config = replace(station_config, **kiss_overrides)

    choice = _choose_sdr(getattr(args, "device_id", None), config_path)
    if choice is None:
        return None

    return _ListenSettings(
        station_config,
        direwolf_conf,
        frequency_hz,
        device=choice.device,
        kiss_port_override=kiss_port,
    )


class _AudioLevelMeter:
    """Log the volume and loudness of the audio passed to Direwolf."""

    _INTERVAL_S = 5.0

    def __init__(self) -> None:
        self._reset(time.monotonic())

    def _reset(self, started: float) -> None:
        """Start a new measuring interval."""
        self._started = started
        self._bytes = 0
        self._square_sum = 0
        self._samples = 0

    def add(self, chunk: bytes) -> None:
        """Include a chunk, logging a summary once per interval."""
        square_sum, sample_count = _pcm_square_sum(chunk)
        self._bytes += len(chunk)
        self._square_sum += square_sum
        self._samples += sample_count
        now = time.monotonic()
        if now - self._started < self._INTERVAL_S:
            return
        rms = (
            math.sqrt(self._square_sum / self._samples) / 32768
            if self._samples
            else 0.0
        )
        logger.info(
            "rtl_fm audio to Direwolf: %d bytes/%.1fs, RMS %.4f",
            self._bytes,
            now - self._started,
            rms,
        )
        self._reset(now)


class _ModemPipeline:
    """rtl_fm audio feeding Direwolf, and the KISS connection back from it."""

    def __init__(
        self,
        settings: _ListenSettings,
        runtime_dir: Path,
        *,
        verbose: bool,
        stop_event: threading.Event,
    ) -> None:
        self._station = settings.station
        self._direwolf_conf = settings.direwolf_conf
        self._kiss_port_override = settings.kiss_port_override
        self._runtime_dir = runtime_dir
        self._verbose = verbose
        self._stop_event = stop_event
        self._rtl_config = RtlFmConfig(
            frequency_hz=settings.frequency_hz,
            sample_rate=AUDIO_SAMPLE_RATE,
            gain=settings.station.gain,
            ppm=settings.station.ppm_correction or 0,
            device=0 if settings.device is None else settings.device,
        )
        self._capture = RtlFmAudioCapture(self._rtl_config)
        self._usb_watch = UsbDeviceWatch(settings.device)
        self._recording: wave.Wave_write | None = None
        self._direwolf: subprocess.Popen[bytes] | None = None
        self._direwolf_output: threading.Thread | None = None
        self._audio_thread: threading.Thread | None = None
        self._client: Optional[KISSClient] = None
        self._failures = 0
        self.audio_errors: "Queue[Exception]" = Queue()

    # -- Start up ---------------------------------------------------------

    def start_audio(self) -> bool:
        """Start rtl_fm, Direwolf, and the audio pump.

        On failure the cause is logged, whatever had started is stopped, and
        ``False`` is returned.
        """
        try:
            logger.info("Starting rtl_fm capture...")
            self._capture.start()
            self._recording = _open_audio_recording()
        except AudioCaptureError as exc:
            logger.error("Audio capture failed: %s", exc)
            return False
        except OSError as exc:
            self._capture.stop()
            logger.error("Unable to create APRS audio recording: %s", exc)
            return False

        if self._recording is not None:
            logger.info(
                "Recording rtl_fm audio to %s",
                os.environ["NEO_RX_APRS_AUDIO_RECORD"],
            )

        try:
            self._direwolf = self._spawn_direwolf()
            self._follow_direwolf("launched")
        except OSError as exc:
            self._capture.stop()
            self._close_recording()
            logger.error("Failed to start Direwolf: %s", exc)
            return False

        self._start_audio_pump()
        if self._usb_watch.arm():
            logger.info("Watching the SDR's USB connection for drop-outs")
        else:
            logger.info(
                "Not watching the SDR's USB connection: %s",
                self._usb_watch.disabled_reason,
            )
        return True

    def connect_kiss(self) -> bool:
        """Connect to Direwolf's KISS port, logging if that is not possible."""
        self._client = KISSClient(
            KISSClientConfig(
                host=self._station.kiss_host,
                port=self._station.kiss_port,
                timeout=2.0,
            )
        )
        if _wait_for_kiss(self._client, attempts=10, delay=0.5):
            return True
        logger.error(
            "Unable to connect to Direwolf KISS at %s:%s.",
            self._station.kiss_host,
            self._station.kiss_port,
        )
        return False

    def _spawn_direwolf(self) -> subprocess.Popen[bytes]:
        # Direwolf is only the modem here; neo-rx alone talks to APRS-IS. The
        # copy is rewritten on each launch in case temporary files were purged.
        """Launch Direwolf on a modem-only copy of the user's configuration."""
        modem_conf = write_modem_only_config(
            self._direwolf_conf,
            self._runtime_dir,
            kiss_port=self._kiss_port_override,
        )
        return subprocess.Popen(
            [
                "direwolf",
                "-c",
                str(modem_conf),
                "-r",
                str(self._rtl_config.sample_rate),
                "-t",
                "0",
                "-",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE if self._verbose else subprocess.DEVNULL,
            stderr=subprocess.STDOUT if self._verbose else subprocess.DEVNULL,
        )

    def _follow_direwolf(self, event: str) -> None:
        """Forward Direwolf's output when verbose, and log that it started."""
        assert self._direwolf is not None
        if self._verbose:
            self._direwolf_output = _start_direwolf_output_reader(self._direwolf)
        logger.info("Direwolf %s (PID %s)", event, self._direwolf.pid)

    def _start_audio_pump(self) -> None:
        """Start the thread that feeds rtl_fm audio to Direwolf."""
        self._audio_thread = threading.Thread(
            target=self._pump_audio, name="rtl_fm_audio", daemon=True
        )
        self._audio_thread.start()

    def _pump_audio(self) -> None:
        """Copy audio from rtl_fm to Direwolf until stopped or it fails."""
        meter = _AudioLevelMeter()
        try:
            while not self._stop_event.is_set():
                chunk = self._capture.read(_AUDIO_CHUNK_BYTES)
                if not chunk:
                    continue
                direwolf = self._direwolf
                if direwolf is None or direwolf.stdin is None:
                    continue
                try:
                    direwolf.stdin.write(chunk)
                    direwolf.stdin.flush()
                except BrokenPipeError as exc:  # pragma: no cover
                    self.audio_errors.put(exc)
                    break

                if self._verbose:
                    meter.add(chunk)
                if self._recording is not None:
                    self._recording.writeframesraw(chunk)
        except Exception as exc:  # pragma: no cover - defensive
            self.audio_errors.put(exc)

    # -- While running ----------------------------------------------------

    def read_frame(self, timeout: float):
        """Return the next KISS frame from Direwolf."""
        assert self._client is not None
        return self._client.read_frame(timeout=timeout)

    def unhealthy(self) -> bool:
        """True if the rtl_fm audio pump or Direwolf has died unnoticed."""
        if self._audio_thread is None or not self._audio_thread.is_alive():
            return True
        if self._direwolf is None or self._direwolf.poll() is not None:
            return True
        return False

    def usb_reenumerated(self) -> bool:
        """True if the SDR dropped off the USB bus and came back.

        rtl_fm keeps its handle to the old device and receives nothing, yet
        does not exit, so only a restart helps.
        """
        event = self._usb_watch.poll()
        if event is UsbEvent.GONE:
            logger.warning("The SDR has dropped off the USB bus; waiting for it")
        return event is UsbEvent.REAPPEARED

    def restart_after_usb_change(self) -> bool:
        """Restart the pipeline because the SDR re-enumerated.

        This is not a failure, so it does not use up the failure budget unless
        the restart itself fails. Returns False if the budget runs out.
        """
        logger.warning("The SDR came back on the USB bus; restarting rtl_fm/Direwolf")
        self.close_kiss()
        if self._restart():
            return True
        return self.recover("restart after the SDR re-enumerated failed")

    def mark_healthy(self) -> None:
        """Reset the failure budget once frames are arriving again."""
        self._failures = 0

    def recover(self, reason: str) -> bool:
        """Attempt bounded recovery of the audio pipeline.

        Returns True if the caller should keep looping (recovery succeeded
        or is still worth retrying), False if the failure budget is
        exhausted and run_listen() should exit non-zero.
        """
        # Say why, such as rtl_fm not finding the SDR, before restarting.
        _report_audio_error(self.audio_errors)
        self._failures += 1
        if self._failures > _MAX_CONSECUTIVE_PIPELINE_FAILURES:
            logger.error(
                "APRS audio pipeline failed %d times in a row (%s); giving up",
                self._failures,
                reason,
            )
            return False

        logger.warning(
            "APRS audio pipeline unhealthy (%s); restarting rtl_fm/Direwolf "
            "(attempt %d/%d)",
            reason,
            self._failures,
            _MAX_CONSECUTIVE_PIPELINE_FAILURES,
        )
        self.close_kiss()
        if not self._restart():
            logger.error("Pipeline restart attempt failed; will retry")
            time.sleep(_PIPELINE_RESTART_BACKOFF_S)
        return True

    def _restart(self) -> bool:
        """Tear down and relaunch rtl_fm, Direwolf, and the KISS connection.

        Returns True if the pipeline came back up and KISS reconnected,
        False if any step failed (caller decides whether to retry or give
        up). See HARDENING.md items 1-2: previously a dead rtl_fm or
        Direwolf process was only logged, never recovered.
        """
        self._tear_down_for_restart()
        self._usb_watch.resync()

        new_capture = RtlFmAudioCapture(self._rtl_config)
        try:
            new_capture.start()
        except AudioCaptureError as exc:
            logger.error("Failed to restart rtl_fm capture: %s", exc)
            return False
        self._capture = new_capture

        try:
            self._direwolf = self._spawn_direwolf()
        except OSError as exc:
            logger.error("Failed to restart Direwolf: %s", exc)
            self._capture.stop()
            return False
        self._follow_direwolf("restarted")
        self._start_audio_pump()

        assert self._client is not None
        if not _wait_for_kiss(self._client, attempts=10, delay=0.5):
            logger.error("Unable to reconnect to Direwolf KISS after restart")
            return False

        logger.info("APRS audio pipeline restarted successfully")
        return True

    def _tear_down_for_restart(self) -> None:
        """Stop the pump, rtl_fm, and Direwolf ahead of relaunching them."""
        _join_if_alive(self._audio_thread)
        try:
            self._capture.stop()
        except Exception as exc:
            logger.debug("Error stopping rtl_fm capture during restart: %s", exc)

        direwolf = self._direwolf
        if direwolf is not None:
            if direwolf.stdin:
                try:
                    direwolf.stdin.close()
                except OSError:
                    pass
            if direwolf.poll() is None:
                _terminate(direwolf)
            if self._direwolf_output is not None:
                self._direwolf_output.join(timeout=1)
        self._direwolf = None
        self._direwolf_output = None
        self._audio_thread = None

    # -- Shut down ----------------------------------------------------------

    def close_kiss(self) -> None:
        """Close the KISS connection, if one was made."""
        if self._client is not None:
            self._client.close()

    def stop_audio(self) -> None:
        """Signal the pump to stop and end the rtl_fm capture."""
        self._stop_event.set()
        self._capture.stop()
        if _join_if_alive(self._audio_thread):
            logger.debug("Audio pump thread still running after timeout")

    def stop_modem(self) -> None:
        """Stop Direwolf and finish any audio recording."""
        direwolf = self._direwolf
        if direwolf is not None:
            if direwolf.stdin:
                try:
                    direwolf.stdin.close()
                except OSError as exc:
                    logger.debug("Unable to close Direwolf stdin: %s", exc)
            _terminate(direwolf)
            if self._direwolf_output is not None:
                self._direwolf_output.join(timeout=1)
        self._close_recording()

    def _close_recording(self) -> None:
        """Finish the audio recording, if one is being made."""
        if self._recording is not None:
            self._recording.close()


def _terminate(process: subprocess.Popen[bytes]) -> None:
    """Terminate a child process, killing it if it does not exit promptly."""
    process.terminate()
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:  # pragma: no cover - defensive
        process.kill()


def _join_if_alive(thread: threading.Thread | None) -> bool:
    """Wait briefly for a thread; return True if it is still running after."""
    if thread is None or not thread.is_alive():
        return False
    thread.join(timeout=1)
    return thread.is_alive()


class _AprsUplink:
    """The APRS-IS side: the connection, the position beacon, and gating."""

    def __init__(
        self, station_config: config_module.StationConfig, *, enabled: bool
    ) -> None:
        self.enabled = enabled
        self.forwarded = 0
        self.failed = 0
        self.filtered = 0
        self._station = station_config
        self._client: Optional[APRSISClient] = None
        self._config: Optional[APRSISConfig] = None
        self._beacon: bytes | None = None
        self._beacon_schedule: BeaconSchedule | None = None
        self._backoff = RetryBackoff(base_delay=2.0, max_delay=120.0, multiplier=2.0)
        if enabled:
            self._config = APRSISConfig(
                host=station_config.aprs_server,
                port=station_config.aprs_port,
                callsign=station_config.callsign,
                passcode=station_config.passcode,
                software_name=_SOFTWARE_NAME,
                software_version=_SOFTWARE_VERSION,
            )
        else:
            logger.info("APRS-IS uplink disabled (receive-only mode)")

    def start(self) -> None:
        """Prepare the beacon and make the first connection attempt."""
        if self.enabled:
            self._beacon = build_position_beacon(self._station)
            if self._beacon is None:
                logger.warning(
                    "No valid station latitude/longitude configured; "
                    "position beacon disabled"
                )
        self._beacon_schedule = BeaconSchedule()
        self._connect_if_due()

    def maintain(self) -> None:
        """Connect if needed, check the link is alive, and beacon when due."""
        self._connect_if_due()
        if self._client is None:
            return
        try:
            self._client.check_connection()
            assert self._beacon_schedule is not None
            if self._beacon is not None and self._beacon_schedule.due():
                self._client.send_packet(self._beacon)
                self._beacon_schedule.mark_sent()
                logger.info("Position beacon sent to APRS-IS")
        except APRSISClientError as exc:
            logger.warning("APRS-IS link lost: %s; scheduling reconnect", exc)
            self._drop_connection()

    def forward(self, frame_number: int, tnc2_packet: str | bytes) -> None:
        """Gate a packet heard on RF to APRS-IS, if connected and allowed."""
        if self._client is None:
            return
        decision = evaluate_for_gating(tnc2_packet)
        gated_packet = decision.packet
        if gated_packet is None:
            self.filtered += 1
            logger.info(
                "Frame %06d not forwarded to APRS-IS: %s",
                frame_number,
                decision.reason,
            )
            return
        try:
            self._client.send_packet(
                _append_q_construct(gated_packet, self._station.callsign)
            )
            self.forwarded += 1
        except APRSISClientError as exc:
            self.failed += 1
            logger.warning(
                "APRS-IS transmission error: %s; scheduling reconnect",
                exc,
            )
            self._drop_connection()

    def close(self) -> None:
        """Close the connection, if there is one."""
        if self._client is not None:
            self._client.close()
            self._client = None

    def _drop_connection(self) -> None:
        """Discard a failed connection so it can be reopened immediately."""
        self.close()
        self._backoff.reset()

    def _connect_if_due(self) -> None:
        """Open a connection if needed and the retry delay has passed."""
        if self._config is None or self._client is not None:
            return
        if not self._backoff.ready():
            return
        try:
            candidate = APRSISClient(self._config)
            candidate.connect()
            self._client = candidate
            self._backoff.record_success()
            logger.info(
                "Connected to APRS-IS %s:%s",
                self._config.host,
                self._config.port,
            )
        except APRSISClientError as exc:
            delay = self._backoff.record_failure()
            logger.warning(
                "APRS-IS connection failed: %s; retrying in %ss", exc, int(delay)
            )


class _ListenStats:
    """Count received frames and report totals periodically."""

    _INTERVAL_S = 60.0

    def __init__(self) -> None:
        self.frames = 0
        self._next_report = time.monotonic() + self._INTERVAL_S

    def report_if_due(self, uplink: _AprsUplink) -> None:
        """Log the running totals once per interval."""
        if time.monotonic() < self._next_report:
            return
        timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        logger.info(
            "[stats %s] frames=%s aprs_ok=%s aprs_fail=%s aprs_filtered=%s",
            timestamp,
            self.frames,
            uplink.forwarded,
            uplink.failed,
            uplink.filtered,
        )
        self._next_report = time.monotonic() + self._INTERVAL_S


@dataclass(slots=True)
class _Operator:
    """The person at the keyboard: their commands and the means to stop."""

    commands: "Queue[str]"
    summary_log_path: Path
    stop_event: threading.Event

    def service(self, audio_errors: "Queue[Exception]") -> None:
        """Report any audio error and act on pending key presses."""
        _report_audio_error(audio_errors)
        _handle_keyboard_commands(self.commands, self.summary_log_path, self.stop_event)


def _receive_frames(
    args: Namespace,
    pipeline: _ModemPipeline,
    uplink: _AprsUplink,
    stats: _ListenStats,
    operator: _Operator,
) -> bool:
    """Process frames until asked to stop.

    Returns False if the audio pipeline failed too often to continue.
    """
    while not operator.stop_event.is_set():
        uplink.maintain()

        if pipeline.unhealthy():
            if not pipeline.recover("rtl_fm/Direwolf process died"):
                return False
            continue

        if pipeline.usb_reenumerated():
            if not pipeline.restart_after_usb_change():
                return False
            continue

        try:
            frame = pipeline.read_frame(timeout=1.0)
        except TimeoutError:
            operator.service(pipeline.audio_errors)
            continue
        except KISSClientError as exc:
            if not pipeline.recover(f"KISS connection error: {exc}"):
                return False
            continue

        pipeline.mark_healthy()

        try:
            tnc2_packet = kiss_payload_to_tnc2(frame.payload)
        except AX25DecodeError as exc:
            logger.warning("Skipping undecodable frame: %s", exc)
            continue

        stats.frames += 1
        _display_frame(stats.frames, frame.port, tnc2_packet)
        uplink.forward(stats.frames, tnc2_packet)

        if getattr(args, "once", False):
            operator.stop_event.set()
            break

        operator.service(pipeline.audio_errors)
        stats.report_if_due(uplink)
    return True


def _log_totals(stats: _ListenStats, uplink: _AprsUplink) -> None:
    """Log what the run processed."""
    if uplink.enabled:
        logger.info(
            "Frames processed: %s (APRS-IS ok=%s, failed=%s, filtered=%s)",
            stats.frames,
            uplink.forwarded,
            uplink.failed,
            uplink.filtered,
        )
    else:
        logger.info("Frames processed: %s", stats.frames)


@overload
def _append_q_construct(
    tnc2_line: str, igate_callsign: str, q_type: str = _RECEIVE_ONLY_Q_CONSTRUCT
) -> str: ...


@overload
def _append_q_construct(
    tnc2_line: bytes | bytearray,
    igate_callsign: str,
    q_type: str = _RECEIVE_ONLY_Q_CONSTRUCT,
) -> bytes: ...


def _append_q_construct(
    tnc2_line: str | bytes | bytearray,
    igate_callsign: str,
    q_type: str = _RECEIVE_ONLY_Q_CONSTRUCT,
) -> str | bytes:
    """Append a q construct hop identifying this iGate.

    Frames forwarded to APRS-IS must include a `q` hop describing how they
    reached the Internet (`qAO,<igate>` for traffic heard via RF by a
    receive-only iGate, which this one is). This helper injects the hop unless the frame already carries any q construct.
    """

    if isinstance(tnc2_line, (bytes, bytearray)):
        return _append_q_to_bytes(bytes(tnc2_line), igate_callsign, q_type)
    return _append_q_to_text(tnc2_line, igate_callsign, q_type)


def _append_q_to_bytes(line: bytes, igate_callsign: str, q_type: str) -> bytes:
    if not igate_callsign or b":" not in line or b">" not in line:
        return line
    header, info = line.split(b":", 1)
    try:
        src, rest = header.split(b">", 1)
    except ValueError:
        return line

    parts = rest.split(b",") if rest else []
    if not parts:
        return line

    dest = parts[0]
    path_parts = parts[1:]
    has_q = any(
        component.lower().startswith(b"q") and len(component) >= 3
        for component in path_parts
    )
    if has_q:
        return line

    new_path = path_parts + [
        q_type.encode("ascii"),
        igate_callsign.upper().encode("ascii"),
    ]
    combined = b",".join([dest] + new_path)
    return src + b">" + combined + b":" + info


def _append_q_to_text(line: str, igate_callsign: str, q_type: str) -> str:
    if not igate_callsign or ":" not in line or ">" not in line:
        return line
    header, info = line.split(":", 1)
    try:
        src, rest = header.split(">", 1)
    except ValueError:
        return line

    parts = rest.split(",") if rest else []
    if not parts:
        return line

    dest = parts[0]
    path_parts = parts[1:]
    has_q = any(
        component.lower().startswith("q") and len(component) >= 3
        for component in path_parts
    )
    if has_q:
        return line

    new_path = path_parts + [q_type, igate_callsign.upper()]
    combined = ",".join([dest] + new_path)
    return f"{src}>{combined}:{info}"


def _resolve_direwolf_config(config_dir: Path) -> Optional[Path]:
    candidate = config_dir / "direwolf.conf"
    if candidate.exists():
        return candidate
    default_path = config_module.get_config_dir() / "direwolf.conf"
    return default_path if default_path.exists() else None


def _wait_for_kiss(client: KISSClient, *, attempts: int, delay: float) -> bool:
    for attempt in range(attempts):
        try:
            client.connect()
            return True
        except KISSClientError:
            time.sleep(delay)
    return False


def _display_frame(count: int, port: int, tnc2_line: str | bytes) -> None:
    # Convert bytes to str for display with error handling
    if isinstance(tnc2_line, bytes):
        snippet = tnc2_line.decode("ascii", errors="replace")
    else:
        snippet = tnc2_line

    if len(snippet) > 120:
        snippet = snippet[:117] + "…"
    logger.info("[%06d] port=%s %s", count, port, snippet)


def _report_audio_error(queue: "Queue[Exception]") -> None:
    try:
        exc = queue.get_nowait()
    except Empty:
        return
    logger.error("Audio pipeline error: %s", exc)


def _handle_keyboard_commands(
    command_queue: "Queue[str]",
    log_path: Path,
    stop_event: threading.Event | None = None,
) -> None:
    def quit_listener() -> None:
        print("\nExiting iGate...\n", flush=True)
        if stop_event is not None:
            stop_event.set()

    process_commands(
        command_queue,
        {
            "s": lambda: print(
                "\n" + _summarize_recent_activity(log_path) + "\n", flush=True
            ),
            "q": quit_listener,
            "v": lambda: print(f"\n{_SOFTWARE_NAME} {_SOFTWARE_VERSION}\n", flush=True),
        },
    )


@dataclass
class _StationActivity:
    count: int = 0
    last: datetime = datetime.min.replace(tzinfo=timezone.utc)


def _read_activity(
    log_path: Path, cutoff: datetime
) -> tuple[dict[str, _StationActivity], int]:
    """Count the frames heard from each station since ``cutoff``.

    Returns the activity by station and the total number of frames.
    """
    stations: dict[str, _StationActivity] = {}
    total_frames = 0
    with log_path.open("r", encoding="utf-8", errors="replace") as handle:
        for raw_line in handle:
            line = raw_line.strip()
            if not line:
                continue
            try:
                timestamp_text, message = line.split(" ", 1)
                observed = datetime.strptime(
                    timestamp_text, "%Y-%m-%dT%H:%M:%SZ"
                ).replace(tzinfo=timezone.utc)
            except ValueError:
                continue
            if observed < cutoff:
                continue
            if not message.startswith("[") or " port=" not in message:
                continue
            station = _extract_station_from_message(message)
            if station is None:
                continue
            total_frames += 1
            entry = stations.get(station)
            if entry is None:
                stations[station] = _StationActivity(count=1, last=observed)
            else:
                entry.count += 1
                if observed > entry.last:
                    entry.last = observed
    return stations, total_frames


def _recent_log_files(log_path: Path, cutoff: datetime) -> list[Path]:
    """Return the log and its rotated copies that were written since ``cutoff``."""
    # Rotation renames the log to "<name>.YYYY-MM-DD".
    rotated = sorted(log_path.parent.glob(f"{log_path.name}.????-??-??"))
    recent = [path for path in rotated if path.stat().st_mtime >= cutoff.timestamp()]
    if log_path.exists():
        recent.append(log_path)
    return recent


def _merge_activity(
    log_paths: list[Path], cutoff: datetime
) -> tuple[dict[str, _StationActivity], int]:
    """Combine the activity recorded in several log files."""
    stations: dict[str, _StationActivity] = {}
    total_frames = 0
    for path in log_paths:
        found, frames = _read_activity(path, cutoff)
        total_frames += frames
        for station, activity in found.items():
            entry = stations.setdefault(station, _StationActivity())
            entry.count += activity.count
            entry.last = max(entry.last, activity.last)
    return stations, total_frames


def _uptime_line() -> str:
    """Describe how long the system and this program have been running."""
    try:
        sys_uptime_seconds = _read_system_uptime_seconds()
        sys_uptime = _format_duration(timedelta(seconds=int(sys_uptime_seconds)))
    except Exception:
        sys_uptime = "unknown"
    prog_uptime_seconds = max(0, time.monotonic() - _PROCESS_START_MONO)
    prog_uptime = _format_duration(timedelta(seconds=int(prog_uptime_seconds)))
    return f"System uptime: {sys_uptime} | Program uptime: {prog_uptime}"


def _summarize_recent_activity(
    log_path: Path,
    *,
    window: timedelta = timedelta(hours=24),
    now: datetime | None = None,
    include_uptime: bool = True,
) -> str:
    reference_time = now or datetime.now(timezone.utc)
    cutoff = reference_time - window

    try:
        log_paths = _recent_log_files(log_path, cutoff)
        if not log_paths:
            return "No listener log file available yet; try again after packets arrive."
        stations, total_frames = _merge_activity(log_paths, cutoff)
    except OSError as exc:
        return f"Unable to read listener log: {exc}"

    if not stations:
        return "No stations heard in the last 24 hours."
    lines = [
        f"Station activity summary for {reference_time.strftime('%Y-%m-%dT%H:%M:%SZ')}",
        f"Window: last {window}",
        f"Log file: {log_path}",
        "",
    ]
    if include_uptime:
        lines += [_uptime_line(), ""]
    lines += [
        "── Station activity (last 24h) ──",
        f"Unique stations: {len(stations)} | Frames: {total_frames}",
        "",
    ]

    sorted_items = sorted(
        stations.items(),
        key=lambda item: (-item[1].count, item[0]),
    )

    max_rows = 15
    for station, data in sorted_items[:max_rows]:
        last_text = data.last.strftime("%Y-%m-%d %H:%MZ")
        lines.append(f"{station:<12} {data.count:>5} frames  last {last_text}")

    remaining = len(sorted_items) - max_rows
    if remaining > 0:
        lines.append(f"… plus {remaining} more station(s)")

    return "\n".join(lines)


def run_summary(args: Namespace) -> int:
    """Print the stations heard in the last 24 hours, from the listener's log."""
    log_path = config_module.get_logs_dir("aprs") / "neo-rx.log"
    # This process's uptime would say nothing about the listener's.
    print(_summarize_recent_activity(log_path, include_uptime=False))
    return 0


def _extract_station_from_message(message: str) -> str | None:
    tokens = message.split()
    for token in tokens:
        if ">" in token:
            return token.split(">", 1)[0]
    return None
