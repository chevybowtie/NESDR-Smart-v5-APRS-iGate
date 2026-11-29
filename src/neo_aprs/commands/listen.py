"""Runtime command implementation for the APRS iGate listener."""

from __future__ import annotations

import logging
import math
import os
import signal
import struct
import subprocess
import tempfile
import threading
import time
import wave
from dataclasses import dataclass
import sys  # noqa: F401 - accessed by tests via neo_aprs.commands.listen.sys
from datetime import datetime, timedelta, timezone
from argparse import Namespace
from pathlib import Path
from queue import Empty, Queue
from typing import Optional, overload

from neo_core import config as config_module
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
    config_path = config_module.resolve_config_path(getattr(args, "config", None))
    try:
        station_config = config_module.load_config(config_path)
    except FileNotFoundError:
        logger.error(
            "Config not found at %s; run `neo-rx aprs setup` first.", config_path
        )
        return 1
    except ValueError as exc:
        logger.error("Config invalid: %s", exc)
        return 1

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
        return 1

    aprs_enabled = not getattr(args, "no_aprsis", False)

    frequency_hz = getattr(args, "frequency_hz", None)
    if frequency_hz is None:
        frequency_hz = station_config.center_frequency_hz
    if frequency_hz <= 0:
        logger.error("Frequency must be greater than zero Hz.")
        return 1

    logger.info("Listening center frequency: %.6f MHz", frequency_hz / 1_000_000)

    rtl_config = RtlFmConfig(
        frequency_hz=frequency_hz,
        sample_rate=AUDIO_SAMPLE_RATE,
        gain=station_config.gain,
        ppm=station_config.ppm_correction or 0,
        device_index=0,
    )
    verbose = getattr(args, "verbose", False)

    def _spawn_direwolf() -> subprocess.Popen[bytes]:
        # Direwolf is only the modem here; neo-rx alone talks to APRS-IS. The
        # copy is rewritten on each launch in case temporary files were purged.
        modem_conf = write_modem_only_config(direwolf_conf, runtime_dir)
        return subprocess.Popen(
            [
                "direwolf",
                "-c",
                str(modem_conf),
                "-r",
                str(rtl_config.sample_rate),
                "-t",
                "0",
                "-",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE if verbose else subprocess.DEVNULL,
            stderr=subprocess.STDOUT if verbose else subprocess.DEVNULL,
        )

    capture = RtlFmAudioCapture(rtl_config)
    audio_recording: wave.Wave_write | None = None
    direwolf_proc: subprocess.Popen[bytes] | None = None
    direwolf_output_thread: threading.Thread | None = None
    audio_thread: threading.Thread | None = None
    audio_errors: "Queue[Exception]" = Queue()
    pipeline_failures = 0

    aprs_client: Optional[APRSISClient] = None
    aprs_config: Optional[APRSISConfig] = None
    aprs_backoff = RetryBackoff(base_delay=2.0, max_delay=120.0, multiplier=2.0)
    aprs_forwarded = 0
    aprs_failed = 0
    aprs_filtered = 0

    stats_interval = 60.0
    next_stats_report = time.monotonic() + stats_interval

    stop_event = threading.Event()
    command_queue: "Queue[str]" = Queue()
    keyboard_thread = start_keyboard_listener(
        stop_event, command_queue, name="neo-rx-aprs-keyboard"
    )
    summary_log_path = config_module.get_logs_dir("aprs") / "neo-rx.log"

    def _pump_audio() -> None:
        interval_started = time.monotonic()
        interval_bytes = 0
        interval_square_sum = 0
        interval_samples = 0
        try:
            while not stop_event.is_set():
                chunk = capture.read(_AUDIO_CHUNK_BYTES)
                if not chunk:
                    continue
                if direwolf_proc is None or direwolf_proc.stdin is None:
                    continue
                try:
                    direwolf_proc.stdin.write(chunk)
                    direwolf_proc.stdin.flush()
                except BrokenPipeError as exc:  # pragma: no cover
                    audio_errors.put(exc)
                    break

                if verbose:
                    square_sum, sample_count = _pcm_square_sum(chunk)
                    interval_bytes += len(chunk)
                    interval_square_sum += square_sum
                    interval_samples += sample_count
                    now = time.monotonic()
                    if now - interval_started >= 5.0:
                        rms = (
                            math.sqrt(interval_square_sum / interval_samples) / 32768
                            if interval_samples
                            else 0.0
                        )
                        logger.info(
                            "rtl_fm audio to Direwolf: %d bytes/%.1fs, RMS %.4f",
                            interval_bytes,
                            now - interval_started,
                            rms,
                        )
                        interval_started = now
                        interval_bytes = 0
                        interval_square_sum = 0
                        interval_samples = 0

                if audio_recording is not None:
                    audio_recording.writeframesraw(chunk)
        except Exception as exc:  # pragma: no cover - defensive
            audio_errors.put(exc)

    def _cleanup() -> None:
        nonlocal aprs_client
        stop_event.set()
        capture.stop()
        if audio_thread and audio_thread.is_alive():
            audio_thread.join(timeout=1)
            if audio_thread.is_alive():
                logger.debug("Audio pump thread still running after timeout")
        if aprs_client is not None:
            aprs_client.close()
            aprs_client = None
        if direwolf_proc is not None:
            if direwolf_proc.stdin:
                try:
                    direwolf_proc.stdin.close()
                except OSError as exc:
                    logger.debug("Unable to close Direwolf stdin: %s", exc)
            direwolf_proc.terminate()
            try:
                direwolf_proc.wait(timeout=2)
            except subprocess.TimeoutExpired:  # pragma: no cover - defensive
                direwolf_proc.kill()
            if direwolf_output_thread is not None:
                direwolf_output_thread.join(timeout=1)
        if audio_recording is not None:
            audio_recording.close()
        if keyboard_thread and keyboard_thread.is_alive():
            keyboard_thread.join(timeout=1)

    def _pipeline_unhealthy() -> bool:
        """True if the rtl_fm audio pump or Direwolf has died unnoticed."""
        if audio_thread is None or not audio_thread.is_alive():
            return True
        if direwolf_proc is None or direwolf_proc.poll() is not None:
            return True
        return False

    def _restart_audio_pipeline() -> bool:
        """Tear down and relaunch rtl_fm, Direwolf, and the KISS connection.

        Returns True if the pipeline came back up and KISS reconnected,
        False if any step failed (caller decides whether to retry or give
        up). See HARDENING.md items 1-2: previously a dead rtl_fm or
        Direwolf process was only logged, never recovered.
        """
        nonlocal capture, direwolf_proc, direwolf_output_thread, audio_thread

        if audio_thread is not None and audio_thread.is_alive():
            audio_thread.join(timeout=1)

        try:
            capture.stop()
        except Exception as exc:
            logger.debug("Error stopping rtl_fm capture during restart: %s", exc)

        if direwolf_proc is not None:
            if direwolf_proc.stdin:
                try:
                    direwolf_proc.stdin.close()
                except OSError:
                    pass
            if direwolf_proc.poll() is None:
                direwolf_proc.terminate()
                try:
                    direwolf_proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    direwolf_proc.kill()
            if direwolf_output_thread is not None:
                direwolf_output_thread.join(timeout=1)
        direwolf_proc = None
        direwolf_output_thread = None
        audio_thread = None

        new_capture = RtlFmAudioCapture(rtl_config)
        try:
            new_capture.start()
        except AudioCaptureError as exc:
            logger.error("Failed to restart rtl_fm capture: %s", exc)
            return False
        capture = new_capture

        try:
            direwolf_proc = _spawn_direwolf()
        except OSError as exc:
            logger.error("Failed to restart Direwolf: %s", exc)
            capture.stop()
            return False
        if verbose:
            direwolf_output_thread = _start_direwolf_output_reader(direwolf_proc)
        logger.info("Direwolf restarted (PID %s)", direwolf_proc.pid)

        audio_thread = threading.Thread(
            target=_pump_audio, name="rtl_fm_audio", daemon=True
        )
        audio_thread.start()

        if not _wait_for_kiss(client, attempts=10, delay=0.5):
            logger.error("Unable to reconnect to Direwolf KISS after restart")
            return False

        logger.info("APRS audio pipeline restarted successfully")
        return True

    def _recover_pipeline(reason: str) -> bool:
        """Attempt bounded recovery of the audio pipeline.

        Returns True if the caller should keep looping (recovery succeeded
        or is still worth retrying), False if the failure budget is
        exhausted and run_listen() should exit non-zero.
        """
        nonlocal pipeline_failures
        pipeline_failures += 1
        if pipeline_failures > _MAX_CONSECUTIVE_PIPELINE_FAILURES:
            logger.error(
                "APRS audio pipeline failed %d times in a row (%s); giving up",
                pipeline_failures,
                reason,
            )
            return False

        logger.warning(
            "APRS audio pipeline unhealthy (%s); restarting rtl_fm/Direwolf "
            "(attempt %d/%d)",
            reason,
            pipeline_failures,
            _MAX_CONSECUTIVE_PIPELINE_FAILURES,
        )
        client.close()
        if not _restart_audio_pipeline():
            logger.error("Pipeline restart attempt failed; will retry")
            time.sleep(_PIPELINE_RESTART_BACKOFF_S)
        return True

    previous_signals = {
        signal.SIGINT: signal.getsignal(signal.SIGINT),
        signal.SIGTERM: signal.getsignal(signal.SIGTERM),
    }

    def _restore_signals() -> None:
        for sig, previous in previous_signals.items():
            signal.signal(sig, previous)

    def _handle_shutdown(signum, frame):  # type: ignore[override]
        stop_event.set()
        raise KeyboardInterrupt

    for sig in previous_signals:
        signal.signal(sig, _handle_shutdown)

    try:
        logger.info("Starting rtl_fm capture...")
        capture.start()
        audio_recording = _open_audio_recording()
    except AudioCaptureError as exc:
        _restore_signals()
        logger.error("Audio capture failed: %s", exc)
        return 1
    except OSError as exc:
        capture.stop()
        _restore_signals()
        logger.error("Unable to create APRS audio recording: %s", exc)
        return 1

    if audio_recording is not None:
        logger.info(
            "Recording rtl_fm audio to %s",
            os.environ["NEO_RX_APRS_AUDIO_RECORD"],
        )

    try:
        direwolf_proc = _spawn_direwolf()
        if verbose:
            direwolf_output_thread = _start_direwolf_output_reader(direwolf_proc)
        logger.info("Direwolf launched (PID %s)", direwolf_proc.pid)
    except OSError as exc:
        capture.stop()
        if audio_recording is not None:
            audio_recording.close()
        _restore_signals()
        logger.error("Failed to start Direwolf: %s", exc)
        return 1

    audio_thread = threading.Thread(
        target=_pump_audio, name="rtl_fm_audio", daemon=True
    )
    audio_thread.start()

    client = KISSClient(
        KISSClientConfig(
            host=station_config.kiss_host,
            port=station_config.kiss_port,
            timeout=2.0,
        )
    )

    if not _wait_for_kiss(client, attempts=10, delay=0.5):
        logger.error(
            "Unable to connect to Direwolf KISS at %s:%s.",
            station_config.kiss_host,
            station_config.kiss_port,
        )
        _cleanup()
        _restore_signals()
        return 1

    if aprs_enabled:
        aprs_config = APRSISConfig(
            host=station_config.aprs_server,
            port=station_config.aprs_port,
            callsign=station_config.callsign,
            passcode=station_config.passcode,
            software_name=_SOFTWARE_NAME,
            software_version=_SOFTWARE_VERSION,
        )
    else:
        logger.info("APRS-IS uplink disabled (receive-only mode)")

    logger.info("Connected to Direwolf KISS port; awaiting frames...")
    frame_count = 0

    beacon = build_position_beacon(station_config) if aprs_enabled else None
    if aprs_enabled and beacon is None:
        logger.warning(
            "No valid station latitude/longitude configured; position beacon disabled"
        )
    beacon_schedule = BeaconSchedule()

    def _drop_aprs_connection() -> None:
        nonlocal aprs_client
        if aprs_client is not None:
            aprs_client.close()
            aprs_client = None
        aprs_backoff.reset()

    def _maintain_aprs_link() -> None:
        """Connect if needed, check the link is alive, and beacon when due."""
        _attempt_aprs_connect()
        if aprs_client is None:
            return
        try:
            aprs_client.check_connection()
            if beacon is not None and beacon_schedule.due():
                aprs_client.send_packet(beacon)
                beacon_schedule.mark_sent()
                logger.info("Position beacon sent to APRS-IS")
        except APRSISClientError as exc:
            logger.warning("APRS-IS link lost: %s; scheduling reconnect", exc)
            _drop_aprs_connection()

    def _attempt_aprs_connect() -> None:
        nonlocal aprs_client
        if not aprs_enabled or aprs_config is None:
            return
        if aprs_client is not None:
            return
        if not aprs_backoff.ready():
            return
        try:
            candidate = APRSISClient(aprs_config)
            candidate.connect()
            aprs_client = candidate
            aprs_backoff.record_success()
            logger.info(
                "Connected to APRS-IS %s:%s",
                aprs_config.host,
                aprs_config.port,
            )
            logger.info(
                "Press `s` at any time for a 24h station summary, or `q` to quit."
            )
        except APRSISClientError as exc:
            delay = aprs_backoff.record_failure()
            logger.warning(
                "APRS-IS connection failed: %s; retrying in %ss", exc, int(delay)
            )

    _attempt_aprs_connect()

    try:
        while True:
            if stop_event.is_set():
                break
            _maintain_aprs_link()

            if _pipeline_unhealthy():
                if not _recover_pipeline("rtl_fm/Direwolf process died"):
                    return 1
                continue

            try:
                frame = client.read_frame(timeout=1.0)
            except TimeoutError:
                _report_audio_error(audio_errors)
                _handle_keyboard_commands(command_queue, summary_log_path, stop_event)
                continue
            except KISSClientError as exc:
                if not _recover_pipeline(f"KISS connection error: {exc}"):
                    return 1
                continue

            pipeline_failures = 0

            try:
                tnc2_packet = kiss_payload_to_tnc2(frame.payload)
            except AX25DecodeError as exc:
                logger.warning("Skipping undecodable frame: %s", exc)
                continue

            frame_count += 1
            _display_frame(frame_count, frame.port, tnc2_packet)

            if aprs_client is not None:
                decision = evaluate_for_gating(tnc2_packet)
                gated_packet = decision.packet
                if gated_packet is None:
                    aprs_filtered += 1
                    logger.info(
                        "Frame %06d not forwarded to APRS-IS: %s",
                        frame_count,
                        decision.reason,
                    )
                else:
                    try:
                        aprs_client.send_packet(
                            _append_q_construct(gated_packet, station_config.callsign)
                        )
                        aprs_forwarded += 1
                    except APRSISClientError as exc:
                        aprs_failed += 1
                        logger.warning(
                            "APRS-IS transmission error: %s; scheduling reconnect",
                            exc,
                        )
                        _drop_aprs_connection()

            if getattr(args, "once", False):
                stop_event.set()
                break

            _report_audio_error(audio_errors)
            _handle_keyboard_commands(command_queue, summary_log_path, stop_event)

            if (
                not getattr(args, "once", False)
                and time.monotonic() >= next_stats_report
            ):
                timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                logger.info(
                    "[stats %s] frames=%s aprs_ok=%s aprs_fail=%s aprs_filtered=%s",
                    timestamp,
                    frame_count,
                    aprs_forwarded,
                    aprs_failed,
                    aprs_filtered,
                )
                next_stats_report = time.monotonic() + stats_interval
    except KeyboardInterrupt:
        logger.info("Stopping listener...")
    finally:
        client.close()
        _cleanup()
        _restore_signals()

    if aprs_enabled:
        logger.info(
            "Frames processed: %s (APRS-IS ok=%s, failed=%s, filtered=%s)",
            frame_count,
            aprs_forwarded,
            aprs_failed,
            aprs_filtered,
        )
    else:
        logger.info("Frames processed: %s", frame_count)
    return 0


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
        line = bytes(tnc2_line)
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

    line = tnc2_line
    if not igate_callsign or ":" not in line or ">" not in line:
        return tnc2_line
    header, info = line.split(":", 1)
    try:
        src, rest = header.split(">", 1)
    except ValueError:
        return tnc2_line

    parts = rest.split(",") if rest else []
    if not parts:
        return tnc2_line

    dest = parts[0]
    path_parts = parts[1:]
    has_q = any(
        component.lower().startswith("q") and len(component) >= 3
        for component in path_parts
    )
    if has_q:
        return tnc2_line

    new_path = path_parts + [q_type, igate_callsign.upper()]
    combined = ",".join([dest] + new_path)
    return f"{src}>{combined}:{info}"


# Backward compatibility: tests rely on _start_keyboard_listener existing.
# Delegate to shared implementation in neo_core.term.
def _start_keyboard_listener(
    stop_event: threading.Event, command_queue: "Queue[str]"
) -> threading.Thread | None:  # pragma: no cover - thin wrapper
    from neo_core.term import start_keyboard_listener as _delegate

    return _delegate(stop_event, command_queue, name="neo-rx-aprs-keyboard")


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
    process_commands(
        command_queue,
        {
            "s": lambda: print(
                "\n" + _summarize_recent_activity(log_path) + "\n", flush=True
            ),
            "q": (lambda: (print("\nExiting iGate...\n", flush=True), stop_event.set()))
            if stop_event is not None
            else (lambda: print("\nExiting iGate...\n", flush=True)),
            "v": lambda: print(f"\n{_SOFTWARE_NAME} {_SOFTWARE_VERSION}\n", flush=True),
        },
    )


@dataclass
class _StationActivity:
    count: int = 0
    last: datetime = datetime.min.replace(tzinfo=timezone.utc)


def _summarize_recent_activity(
    log_path: Path,
    *,
    window: timedelta = timedelta(hours=24),
    now: datetime | None = None,
) -> str:
    reference_time = now or datetime.now(timezone.utc)
    cutoff = reference_time - window

    if not log_path.exists():
        return "No listener log file available yet; try again after packets arrive."

    stations: dict[str, _StationActivity] = {}
    total_frames = 0

    try:
        with log_path.open("r", encoding="utf-8") as handle:
            for raw_line in handle:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    timestamp_text, message = line.split(" ", 1)
                except ValueError:
                    continue
                try:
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
    except OSError as exc:
        return f"Unable to read listener log: {exc}"

    if not stations:
        return "No stations heard in the last 24 hours."
    lines = [
        f"Station activity summary for {reference_time.strftime('%Y-%m-%dT%H:%M:%SZ')}",
        f"Window: last {window}",
        f"Log file: {log_path}",
    ]

    # Include system uptime and program uptime near the top of the summary
    try:
        sys_uptime_seconds = _read_system_uptime_seconds()
        sys_uptime = _format_duration(timedelta(seconds=int(sys_uptime_seconds)))
    except Exception:
        sys_uptime = "unknown"

    prog_uptime_seconds = max(0, time.monotonic() - _PROCESS_START_MONO)
    prog_uptime = _format_duration(timedelta(seconds=int(prog_uptime_seconds)))

    lines.extend(
        [
            "",
            f"System uptime: {sys_uptime} | Program uptime: {prog_uptime}",
            "",
            "── Station activity (last 24h) ──",
            f"Unique stations: {len(stations)} | Frames: {total_frames}",
            "",
        ]
    )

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


def _extract_station_from_message(message: str) -> str | None:
    tokens = message.split()
    for token in tokens:
        if ">" in token:
            return token.split(">", 1)[0]
    return None
