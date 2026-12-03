"""WSPR listen command implementation.

Runs the WSPR capture/decode/upload pipeline continuously.
"""

from __future__ import annotations

import logging
import time
from argparse import Namespace
from collections.abc import Callable, Mapping
from pathlib import Path
import threading
from queue import Queue
from typing import Any

import neo_core
from neo_core import config as config_module
from neo_core.radio.device import choose_device
from neo_core.signals import shutdown_signals
from neo_core.term import start_keyboard_listener, process_commands
from neo_wspr.wspr.bands import BAND_DIAL_HZ, unknown_band_message
from datetime import datetime, timezone

LOG = logging.getLogger(__name__)


def _load_config(cfg_path: str | None) -> Any:
    """Load the configuration, or return None (and warn) if it cannot be read."""
    try:
        if cfg_path:
            return config_module.load_config(cfg_path)
        return config_module.load_config()
    except Exception:
        LOG.warning("Failed to load configuration; using defaults")
        return None


def _make_publisher(cfg: Any) -> Any:
    """Return a connected MQTT publisher if MQTT is enabled, else None."""
    if not (cfg and getattr(cfg, "mqtt_enabled", False)):
        return None
    try:
        from neo_wspr.wspr.capture import DEFAULT_MQTT_TOPIC
        from neo_wspr.wspr.publisher import make_publisher_from_config

        publisher = make_publisher_from_config(cfg)
        if publisher:
            publisher.topic = getattr(cfg, "mqtt_topic", None) or DEFAULT_MQTT_TOPIC
            publisher.connect()
        return publisher
    except Exception:
        LOG.exception("Failed to create/connect publisher; continuing without")
        return None


def _make_uploader(cfg: Any, run_dir: Path) -> Any:
    """Return an uploader queue if the uploader is enabled, else None."""
    if not (cfg and getattr(cfg, "wspr_uploader_enabled", False)):
        return None
    from neo_wspr.wspr.uploader import WsprUploader

    queue_path = run_dir / "wspr_upload_queue.jsonl"
    LOG.info("WSPR uploader queue enabled: %s", queue_path)
    return WsprUploader(queue_path=queue_path)


def _select_bands(cfg: Any, selected_band: str | None) -> list[int] | None:
    """Return the band to monitor: the chosen one, else the configured bands."""
    if selected_band:
        bands = [BAND_DIAL_HZ[selected_band]]
        LOG.info("Monitoring only %s band (%s Hz)", selected_band, bands[0])
        return bands
    return getattr(cfg, "wspr_bands_hz", None) if cfg else None


def _print_spot_summary(run_dir: Path) -> None:
    """Print how many spots the run has saved and when the file last changed."""
    spots_path = run_dir / "wspr_spots.jsonl"
    if not spots_path.exists():
        print(
            "\nNo WSPR spots file available yet; try again after captures.\n",
            flush=True,
        )
        return
    try:
        with spots_path.open("r", encoding="utf-8") as fh:
            total = sum(1 for line in fh if line.strip())
        updated = datetime.fromtimestamp(spots_path.stat().st_mtime, tz=timezone.utc)
        print(
            f"\nWSPR activity summary\nSpots file: {spots_path}\n"
            f"Total spots: {total}\n"
            f"Last update: {updated.strftime('%Y-%m-%d %H:%MZ')}\n",
            flush=True,
        )
    except Exception:
        pass


def _print_version() -> None:
    """Print the neo-rx version for the ``v`` key."""
    version = getattr(neo_core, "__version__", None)
    print(f"\nneo-rx {version}\n" if version else "\nneo-rx\n", flush=True)


def _monitor(
    capture: Any,
    stop_event: threading.Event,
    commands: Mapping[str, Callable[[], object]],
    command_queue: "Queue[str]",
    run_seconds: float | None,
) -> None:
    """Run until the capture stops, the user quits or the duration passes."""
    deadline = None if run_seconds is None else time.monotonic() + run_seconds
    while capture.is_running() and not stop_event.is_set():
        if deadline is not None and time.monotonic() >= deadline:
            LOG.info("Run duration of %d s reached; stopping", run_seconds)
            break
        time.sleep(1)
        process_commands(command_queue, commands)


def _build_capture(cfg: Any, args: Namespace, device: Any) -> tuple[Any, Path]:
    """Create the run directory and the capture object; return both."""
    config_module.get_mode_data_dir("wspr").mkdir(parents=True, exist_ok=True)

    # Use per-run directories for artifacts (spots, queue, temp files)
    run_dir = config_module.get_wspr_runs_dir(getattr(args, "run_label", None))
    run_dir.mkdir(parents=True, exist_ok=True)

    LOG.info("Starting WSPR monitoring")
    LOG.info("WSPR run directory: %s", run_dir)
    LOG.info("WSPR spots will be saved to: %s", run_dir / "wspr_spots.jsonl")
    LOG.info("Application logs: %s", config_module.get_logs_dir("wspr"))

    from neo_wspr.wspr.capture import WsprCapture

    capture = WsprCapture(
        bands_hz=_select_bands(cfg, getattr(args, "band", None)),
        capture_duration_s=getattr(cfg, "wspr_capture_duration_s", 119) if cfg else 119,
        data_dir=run_dir,
        publisher=_make_publisher(cfg),
        upconverter_enabled=(
            getattr(cfg, "upconverter_enabled", False) if cfg else False
        ),
        upconverter_offset_hz=(
            getattr(cfg, "upconverter_lo_offset_hz", None) if cfg else None
        ),
        station_config=cfg,
        uploader=_make_uploader(cfg, run_dir),
        device=device,
    )
    return capture, run_dir


def run_listen(args: Namespace) -> int:
    """Start WSPR monitoring loop: capture → decode → upload."""
    selected_band = getattr(args, "band", None)
    if selected_band and selected_band not in BAND_DIAL_HZ:
        LOG.error(unknown_band_message(selected_band))
        return 1

    cfg_path = getattr(args, "config", None)
    cfg = _load_config(cfg_path)

    try:
        choice = choose_device("wspr", getattr(args, "device_id", None), cfg_path)
    except ValueError as exc:
        # Falling back to the first SDR could take one another mode is using.
        LOG.error("Cannot read the saved RTL-SDR: %s", exc)
        return 1
    if choice.saved:
        LOG.info("Using RTL-SDR %s saved in the configuration", choice.device)
    if choice.sharing_warning:
        LOG.warning("%s", choice.sharing_warning)

    capture, run_dir = _build_capture(cfg, args, choice.device)

    # Minimal keyboard listener for interactive commands
    stop_event = threading.Event()
    command_queue: "Queue[str]" = Queue()
    kb_thread = start_keyboard_listener(
        stop_event, command_queue, name="neo-rx-wspr-keyboard"
    )

    with shutdown_signals(stop_event) as begin_cleanup:

        def _quit() -> None:
            begin_cleanup()
            print("\nExiting WSPR monitor...\n", flush=True)
            stop_event.set()
            capture.stop()

        commands = {
            "q": _quit,
            "v": _print_version,
            "s": lambda: _print_spot_summary(run_dir),
        }

        try:
            capture.start()
            _monitor(
                capture,
                stop_event,
                commands,
                command_queue,
                getattr(args, "duration", None),
            )
        except KeyboardInterrupt:
            LOG.info("WSPR monitoring interrupted by user")
        finally:
            begin_cleanup()
            capture.stop()
            stop_event.set()
            if kb_thread and kb_thread.is_alive():
                kb_thread.join(timeout=1)

    if capture.unexpected_stop:
        LOG.error(
            "WSPR capture stopped unexpectedly (device/library failure); "
            "exiting non-zero so a process supervisor can restart the service"
        )
        return 1

    return 0
