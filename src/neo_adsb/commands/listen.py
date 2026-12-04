"""ADS-B listen command implementation.

Monitors aircraft via dump1090/readsb and displays traffic.
"""

from __future__ import annotations

import logging
import os
import time
from argparse import Namespace
import threading
from collections import OrderedDict
from queue import Queue
from datetime import datetime, timezone
from pathlib import Path

from neo_core import config as config_module
from neo_core.rotation import build_log_file_handler
from neo_core.signals import shutdown_signals
from neo_core.term import start_keyboard_listener, process_commands

LOG = logging.getLogger(__name__)

# The per-process set of seen aircraft hex IDs is bounded to this many
# entries (evicting least-recently-seen first) so a months-long run can't
# accumulate unbounded memory (see HARDENING.md item 11). The *count* of
# unique aircraft ever seen is tracked separately as a plain int, so it
# stays accurate even after the membership set has evicted old entries.
UNIQUE_AIRCRAFT_CAP_ENV_VAR = "NEO_RX_ADSB_UNIQUE_AIRCRAFT_CAP"
DEFAULT_UNIQUE_AIRCRAFT_CAP = 10_000


def _resolve_unique_aircraft_cap() -> int:
    raw = os.getenv(UNIQUE_AIRCRAFT_CAP_ENV_VAR)
    if raw:
        try:
            value = int(raw.strip())
        except ValueError:
            value = 0
        if value > 0:
            return value
    return DEFAULT_UNIQUE_AIRCRAFT_CAP


def _find_aircraft_json() -> str:
    """Find aircraft.json from common ADS-B decoders.

    Checks readsb, dump1090-fa, and dump1090 in order.
    Returns the first existing file, or readsb default if none found.
    """
    candidates = [
        "/run/readsb/aircraft.json",
        "/run/dump1090-fa/aircraft.json",
        "/run/dump1090/aircraft.json",
    ]
    for path in candidates:
        if os.path.exists(path):
            LOG.debug("Found aircraft.json at: %s", path)
            return path
    LOG.debug("No aircraft.json found; defaulting to readsb location")
    return "/run/readsb/aircraft.json"


def run_listen(args: Namespace) -> int:
    """Start ADS-B monitoring loop: read dump1090 JSON → display → optional MQTT."""
    cfg = _load_optional_config(args)

    data_dir = config_module.get_mode_data_dir("adsb")
    data_dir.mkdir(parents=True, exist_ok=True)
    _ensure_file_logging()
    json_path = _resolve_json_path(args, cfg)

    LOG.info("Starting ADS-B monitoring")
    LOG.info("JSON source: %s", json_path)
    LOG.info("Note: ADS-B mode uses dump1090/readsb; neo-rx does not control the SDR")
    LOG.info("ADS-B data directory: %s", data_dir)
    LOG.info("Application logs: %s", config_module.get_logs_dir("adsb") / "neo-rx.log")

    if not _check_json_source(json_path):
        return 1

    publisher = _start_publisher(cfg)

    from neo_adsb.adsb.capture import AdsbCapture

    capture = AdsbCapture(
        json_path=json_path,
        poll_interval_s=getattr(args, "poll_interval", 1.0),
        data_dir=data_dir,
        publisher=publisher,
        station_config=cfg,
    )
    monitor = _TrafficMonitor(quiet=getattr(args, "quiet", False))
    capture.add_callback(monitor.on_aircraft)
    _run_until_stopped(capture, monitor)
    return 0


def _load_optional_config(args: Namespace):
    """Return the station configuration, or None if it cannot be loaded."""
    cfg_path = getattr(args, "config", None)
    try:
        if cfg_path:
            return config_module.load_config(cfg_path)
        return config_module.load_config()
    except Exception:
        LOG.warning("Failed to load configuration; using defaults")
        return None


def _ensure_file_logging() -> None:
    """Ensure per-mode file logging is active, in case the CLI did not set it up."""
    try:
        log_dir = config_module.get_logs_dir("adsb")
        log_dir.mkdir(parents=True, exist_ok=True)
        log_file = log_dir / "neo-rx.log"
        handlers = list(logging.getLogger().handlers) + list(LOG.handlers)
        # If any FileHandler already targets our adsb log file, keep it.
        # Handlers record absolute paths, and the data directory may be relative.
        if any(
            isinstance(handler, logging.FileHandler)
            and handler.baseFilename == os.path.abspath(log_file)
            for handler in handlers
        ):
            return
        logging.getLogger().addHandler(build_log_file_handler(log_file))
    except Exception:
        # Continue without file logging if setup fails
        pass


def _resolve_json_path(args: Namespace, cfg) -> str:
    """Pick aircraft.json from the arguments or config, else auto-detect it.

    A path given with ``--json-path`` is always used, so that a mistake is
    reported instead of another file being read.
    """
    requested = getattr(args, "json_path", None)
    if requested:
        return str(requested)

    json_path = getattr(cfg, "adsb_json_path", None) if cfg else None
    # If there is no configured path, or it doesn't exist, auto-detect
    if not json_path or not os.path.exists(json_path):
        if json_path:
            LOG.debug("Configured path %s not found; auto-detecting", json_path)
        json_path = _find_aircraft_json()
        LOG.info("Auto-detected aircraft.json: %s", json_path)
    return json_path


def _check_json_source(json_path: str) -> bool:
    """Log whether the decoder's output exists and is fresh; False if missing."""
    json_file = Path(json_path)
    if not json_file.exists():
        LOG.error("aircraft.json not found at %s", json_path)
        LOG.error(
            "Is readsb/dump1090 running? Check: systemctl status readsb dump1090-fa"
        )
        LOG.error("Detected decoders: systemctl list-units 'dump1090*' 'readsb*'")
        return False

    try:
        stat = json_file.stat()
        age_sec = time.time() - stat.st_mtime
        LOG.info("aircraft.json: size=%d bytes, age=%.1fs", stat.st_size, age_sec)
        if age_sec > 10:
            LOG.warning(
                "aircraft.json hasn't been updated in %.1fs - decoder may not be running",
                age_sec,
            )
            LOG.warning(
                "Check decoder status: journalctl -u readsb -u dump1090-fa --since '5 min ago'"
            )
    except Exception as exc:
        LOG.warning("Could not stat %s: %s", json_path, exc)
    return True


def _start_publisher(cfg):
    """Return a started MQTT publisher if MQTT is enabled, otherwise None."""
    if not (cfg and getattr(cfg, "mqtt_enabled", False)):
        return None
    try:
        from neo_adsb.adsb.capture import DEFAULT_MQTT_TOPIC
        from neo_telemetry.mqtt_publisher import MqttPublisher

        # Unset options are present on the config as None.
        host = getattr(cfg, "mqtt_host", None) or "127.0.0.1"
        port = getattr(cfg, "mqtt_port", None) or 1883
        publisher = MqttPublisher(host=host, port=port)
        publisher.topic = getattr(cfg, "mqtt_topic", None) or DEFAULT_MQTT_TOPIC
        LOG.info("MQTT: connecting to %s:%s, topic=%s", host, port, publisher.topic)
        if publisher.connect():
            LOG.info("MQTT: connected; publishing enabled")
        return publisher
    except Exception:
        LOG.exception("Failed to create/connect publisher; continuing without")
        return None


class _TrafficMonitor:
    """Show live traffic and keep session totals for the keyboard commands."""

    def __init__(self, *, quiet: bool) -> None:
        self._quiet = quiet
        # Set once a keyboard listener is running; a service has none.
        self.keys_available = False
        # Bounded LRU membership set; see UNIQUE_AIRCRAFT_CAP_ENV_VAR above.
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._seen_cap = _resolve_unique_aircraft_cap()
        self._unique_count = 0
        self._current_count = 0
        self._start_time = datetime.now(timezone.utc)
        self._pause_until = 0.0
        self._logging_pause = _LoggingPause()

    def close(self) -> None:
        """Undo anything still pending when monitoring ends."""
        self._logging_pause.end()

    def on_aircraft(self, aircraft_list: list) -> None:
        """Callback for aircraft updates."""
        self._current_count = len(aircraft_list)
        for aircraft in aircraft_list:
            self._remember(aircraft.hex_id)

        # Display aircraft only if not paused
        if aircraft_list and not self._quiet:
            if time.monotonic() > self._pause_until:
                _display_aircraft(aircraft_list, show_keys=self.keys_available)

    def _remember(self, hex_id: str) -> None:
        """Count an aircraft the first time it is seen."""
        if hex_id in self._seen:
            self._seen.move_to_end(hex_id)
            return
        self._seen[hex_id] = None
        self._unique_count += 1
        if len(self._seen) > self._seen_cap:
            self._seen.popitem(last=False)

    def show_version(self) -> None:
        """Display the neo-rx version."""
        # Pause display updates for 3 seconds
        self._pause_until = time.monotonic() + 3.0
        try:
            import neo_core

            version = getattr(neo_core, "__version__", "unknown")
            print(f"\n{'=' * 40}\nneo-rx {version}\n{'=' * 40}\n", flush=True)
        except ImportError:
            print(f"\n{'=' * 40}\nneo-rx\n{'=' * 40}\n", flush=True)

    def show_summary(self) -> None:
        """Display session totals."""
        # Pause display updates for 5 seconds
        self._pause_until = time.monotonic() + 5.0
        self._logging_pause.start(5.0)
        runtime = datetime.now(timezone.utc) - self._start_time
        print(
            f"\n{'=' * 50}\n"
            f"ADS-B activity summary\n"
            f"Runtime: {runtime}\n"
            f"Current aircraft: {self._current_count}\n"
            f"Unique aircraft seen: {self._unique_count}\n"
            f"{'=' * 50}\n",
            flush=True,
        )


class _LoggingPause:
    """Hide routine log messages for a while, so a summary stays readable.

    Starting again during a pause extends it; the level in force before the
    first start is the one restored.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._timer: threading.Timer | None = None
        self._generation = 0
        self._level = logging.NOTSET

    def start(self, seconds: float) -> None:
        """Show only warnings and errors for ``seconds`` from now."""
        root_logger = logging.getLogger()
        with self._lock:
            if self._timer is None:
                self._level = root_logger.level
            else:
                self._timer.cancel()
            # Never make a level that is already stricter more talkative.
            root_logger.setLevel(max(self._level, logging.WARNING))
            self._generation += 1
            self._timer = threading.Timer(
                seconds, self._expire, args=(self._generation,)
            )
            self._timer.daemon = True
            self._timer.start()

    def end(self) -> None:
        """End any pause immediately."""
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._restore()

    def _expire(self, generation: int) -> None:
        with self._lock:
            # A timer superseded just as it fired must not end the new pause.
            if generation == self._generation and self._timer is not None:
                self._restore()

    def _restore(self) -> None:
        logging.getLogger().setLevel(self._level)
        self._timer = None


def _run_until_stopped(capture, monitor: _TrafficMonitor) -> None:
    """Run the capture, handling key presses, until quit or interrupted."""
    stop_event = threading.Event()
    command_queue: "Queue[str]" = Queue()

    def _quit() -> None:
        print("\nExiting ADS-B monitor...\n", flush=True)
        stop_event.set()
        capture.stop()

    commands = {"q": _quit, "v": monitor.show_version, "s": monitor.show_summary}

    with shutdown_signals(stop_event) as begin_cleanup:
        kb_thread = start_keyboard_listener(
            stop_event, command_queue, name="neo-rx-adsb-keyboard"
        )
        monitor.keys_available = kb_thread is not None
        try:
            capture.start()
            keys = " Press 's' for summary, 'q' to quit." if kb_thread else ""
            print(f"\nADS-B monitoring started.{keys}\n")
            print(
                "View live traffic: http://localhost/tar1090/, view your contribution: https://adsbexchange.com/myip/\n",
                flush=True,
            )
            while capture.is_running() and not stop_event.is_set():
                time.sleep(1)
                process_commands(command_queue, commands)
        except KeyboardInterrupt:
            LOG.info("ADS-B monitoring interrupted by user")
        finally:
            begin_cleanup()
            capture.stop()
            stop_event.set()
            if kb_thread and kb_thread.is_alive():
                kb_thread.join(timeout=1)
            monitor.close()


def _display_aircraft(aircraft_list: list, *, show_keys: bool = False) -> None:
    """Display current aircraft in a table format."""
    # Clear and redraw - simple display without curses
    header = f"{'ICAO':<8} {'Flight':<10} {'Alt(ft)':<8} {'Spd(kt)':<8} {'Track':<6} {'Lat':>10} {'Lon':>11} {'RSSI':>6}"
    print("\033[2J\033[H")  # Clear screen and move cursor to top
    print(
        f"ADS-B Monitor - {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%SZ')}"
    )
    print("Map: http://localhost/tar1090/, your data: https://adsbexchange.com/myip/")
    print("-" * 80)
    print(header)
    print("-" * 80)

    # Sort by altitude descending
    sorted_ac = sorted(
        aircraft_list,
        key=lambda x: x.altitude_ft if x.altitude_ft else 0,
        reverse=True,
    )

    for ac in sorted_ac[:20]:  # Show top 20 by altitude
        icao = ac.hex_id or ""
        flight = (ac.flight or "").strip()
        if ac.on_ground:
            alt = "ground"
        else:
            alt = "" if ac.altitude_ft is None else str(ac.altitude_ft)
        spd = f"{ac.ground_speed_kt:.0f}" if ac.ground_speed_kt else ""
        track = f"{ac.track_deg:.0f}" if ac.track_deg else ""
        lat = f"{ac.latitude:.4f}" if ac.latitude else ""
        lon = f"{ac.longitude:.4f}" if ac.longitude else ""
        rssi = f"{ac.rssi_db:.1f}" if ac.rssi_db else ""
        print(
            f"{icao:<8} {flight:<10} {alt:<8} {spd:<8} {track:<6} {lat:>10} {lon:>11} {rssi:>6}"
        )

    print("-" * 80)
    keys = " | Press 's' for summary, 'q' to quit" if show_keys else ""
    print(f"Total aircraft: {len(aircraft_list)}{keys}")
