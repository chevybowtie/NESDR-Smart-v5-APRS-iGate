import argparse
import importlib
import logging
import os
import sys
import time
from pathlib import Path
from typing import Callable

from neo_core.rotation import build_weekly_rotating_handler, resolve_retention_weeks

# `neo-rx.log` rotates weekly; override the retention window (in weeks) via
# this environment variable. See HARDENING.md item 7.
LOG_RETENTION_ENV_VAR = "NEO_RX_LOG_RETENTION_WEEKS"

WSPR_EXPERIMENTAL_WARNING = (
    "WARNING: WSPR mode is experimental and does not currently work end to end. "
    "See the known problems in docs/wspr.md."
)


def _add_common_flags(p: argparse.ArgumentParser) -> None:
    p.add_argument("--device-id", help="Select SDR device by serial or index")
    p.add_argument("--instance-id", help="Instance name for concurrent runs")
    p.add_argument("--config", help="Path to mode config file")
    p.add_argument("--data-dir", help="Override base data directory")
    p.add_argument(
        "--log-level",
        choices=["debug", "info", "warning", "error"],
        help="Logging level",
    )
    p.add_argument("--no-color", action="store_true", help="Disable ANSI colors")
    p.add_argument(
        "--json", action="store_true", help="Enable JSON output for diagnostics"
    )


def _add_aprs_commands(subparsers) -> None:
    """Add ``neo-rx aprs ...``."""
    aprs = subparsers.add_parser("aprs", help="APRS mode commands")
    aprs_sub = aprs.add_subparsers(dest="verb", required=True)

    aprs_setup = aprs_sub.add_parser("setup", help="Run APRS setup wizard")
    _add_common_flags(aprs_setup)
    aprs_setup.add_argument(
        "--reset",
        action="store_true",
        help="Delete existing configuration before starting",
    )
    aprs_setup.add_argument(
        "--non-interactive",
        action="store_true",
        help="Load answers from a config file instead of prompting",
    )
    aprs_setup.add_argument(
        "--dry-run",
        action="store_true",
        help="Run validation without writing any files",
    )

    aprs_listen = aprs_sub.add_parser("listen", help="Run APRS iGate (KISS → APRS-IS)")
    _add_common_flags(aprs_listen)
    aprs_listen.add_argument(
        "--kiss-host", help="Direwolf/KISS host", default="127.0.0.1"
    )
    aprs_listen.add_argument(
        "--kiss-port", type=int, help="Direwolf/KISS TCP port", default=8001
    )
    aprs_listen.add_argument(
        "--once", action="store_true", help="Process a single frame and exit"
    )
    aprs_listen.add_argument(
        "--no-aprsis",
        action="store_true",
        help="Disable APRS-IS uplink (receive-only mode)",
    )
    aprs_listen.add_argument(
        "--frequency-hz",
        type=float,
        help="Override the SDR center frequency for this run, in Hz",
    )
    aprs_listen.add_argument(
        "--verbose",
        action="store_true",
        help="Show Direwolf and audio-level diagnostics",
    )

    aprs_diag = aprs_sub.add_parser("diagnostics", help="Run APRS diagnostics")
    _add_common_flags(aprs_diag)
    aprs_diag.add_argument(
        "--kiss-host", help="Direwolf/KISS host", default="127.0.0.1"
    )
    aprs_diag.add_argument(
        "--kiss-port", type=int, help="Direwolf/KISS TCP port", default=8001
    )
    aprs_diag.add_argument(
        "--verbose", action="store_true", help="Show extended diagnostic information"
    )

    aprs_find = aprs_sub.add_parser(
        "find-devices", help="List connected RTL-SDR devices and serial numbers"
    )
    _add_common_flags(aprs_find)


def _add_wspr_commands(subparsers) -> None:
    """Add ``neo-rx wspr ...``."""
    wspr = subparsers.add_parser(
        "wspr",
        help="WSPR mode commands (experimental)",
        description=WSPR_EXPERIMENTAL_WARNING,
    )
    wspr_sub = wspr.add_subparsers(dest="verb", required=True)

    wspr_setup = wspr_sub.add_parser("setup", help="Run WSPR setup wizard")
    _add_common_flags(wspr_setup)

    wspr_listen = wspr_sub.add_parser(
        "listen", help="Run WSPR capture → decode → upload loop"
    )
    _add_common_flags(wspr_listen)
    wspr_listen.add_argument("--band", help="Override first band (MHz)")
    wspr_listen.add_argument(
        "--duration", type=int, help="Optional run duration (seconds)"
    )

    wspr_scan = wspr_sub.add_parser("scan", help="Run multi-band scan schedule")
    _add_common_flags(wspr_scan)
    wspr_scan.add_argument("--schedule", help="Path to scan schedule file")

    wspr_cal = wspr_sub.add_parser("calibrate", help="Run PPM calibration")
    _add_common_flags(wspr_cal)
    wspr_cal.add_argument("--samples", help="Path to IQ samples for calibration")

    wspr_up = wspr_sub.add_parser(
        "upload", help="Upload decoded spots from a directory"
    )
    _add_common_flags(wspr_up)
    wspr_up.add_argument("--input", help="Directory containing decoded spots")

    wspr_diag = wspr_sub.add_parser("diagnostics", help="Run WSPR diagnostics")
    _add_common_flags(wspr_diag)
    wspr_diag.add_argument("--band", help="Band to validate (MHz)")
    wspr_diag.add_argument(
        "--verbose", action="store_true", help="Show extended diagnostic information"
    )

    wspr_find = wspr_sub.add_parser(
        "find-devices", help="List connected RTL-SDR devices and serial numbers"
    )
    _add_common_flags(wspr_find)


def _add_adsb_commands(subparsers) -> None:
    """Add ``neo-rx adsb ...``."""
    adsb = subparsers.add_parser("adsb", help="ADS-B mode commands")
    adsb_sub = adsb.add_subparsers(dest="verb", required=True)

    adsb_setup = adsb_sub.add_parser("setup", help="Run ADS-B setup wizard")
    _add_common_flags(adsb_setup)
    adsb_setup.add_argument(
        "--reset",
        action="store_true",
        help="Delete existing configuration before starting",
    )
    adsb_setup.add_argument(
        "--non-interactive",
        action="store_true",
        help="Load answers from a config file instead of prompting",
    )

    adsb_listen = adsb_sub.add_parser(
        "listen", help="Monitor ADS-B traffic via dump1090/readsb"
    )
    _add_common_flags(adsb_listen)
    adsb_listen.add_argument(
        "--json-path",
        help="Path to dump1090 aircraft.json",
        default="/run/dump1090-fa/aircraft.json",
    )
    adsb_listen.add_argument(
        "--poll-interval",
        type=float,
        help="Poll interval in seconds",
        default=1.0,
    )
    adsb_listen.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress aircraft display output",
    )

    adsb_diag = adsb_sub.add_parser("diagnostics", help="Run ADS-B diagnostics")
    _add_common_flags(adsb_diag)
    adsb_diag.add_argument(
        "--json-path",
        help="Path to dump1090 aircraft.json",
    )
    adsb_diag.add_argument(
        "--no-adsbexchange",
        action="store_true",
        help="Skip ADS-B Exchange checks",
    )
    adsb_diag.add_argument(
        "--verbose", action="store_true", help="Show extended diagnostic information"
    )

    adsb_find = adsb_sub.add_parser(
        "find-devices", help="List connected RTL-SDR devices and serial numbers"
    )
    _add_common_flags(adsb_find)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="neo-rx", description="Unified CLI for APRS, WSPR, and ADS-B tools"
    )
    try:
        from neo_core import __version__
    except ImportError:
        __version__ = "0.2.3"
    parser.add_argument("--version", action="version", version=f"neo-rx {__version__}")
    subparsers = parser.add_subparsers(dest="mode", required=True)

    _add_aprs_commands(subparsers)
    _add_wspr_commands(subparsers)
    _add_adsb_commands(subparsers)
    return parser


# The function that runs each command, imported only when it is needed.
_FIND_DEVICES = ("neo_adsb.commands.find_devices", "run_find_devices_cmd")
_WSPR_DIAGNOSTICS = ("neo_wspr.commands.diagnostics", "run_diagnostics")
_COMMANDS: dict[tuple[str, str], tuple[str, str]] = {
    ("aprs", "setup"): ("neo_aprs.commands.setup", "run_setup"),
    ("aprs", "listen"): ("neo_aprs.commands.listen", "run_listen"),
    ("aprs", "diagnostics"): ("neo_aprs.commands.diagnostics", "run_diagnostics"),
    ("aprs", "find-devices"): _FIND_DEVICES,
    # There is no dedicated WSPR setup wizard yet; it runs diagnostics.
    ("wspr", "setup"): _WSPR_DIAGNOSTICS,
    ("wspr", "listen"): ("neo_wspr.commands.listen", "run_listen"),
    ("wspr", "scan"): ("neo_wspr.commands.scan", "run_scan"),
    ("wspr", "calibrate"): ("neo_wspr.commands.calibrate", "run_calibrate"),
    ("wspr", "upload"): ("neo_wspr.commands.upload", "run_upload"),
    ("wspr", "diagnostics"): _WSPR_DIAGNOSTICS,
    ("wspr", "find-devices"): _FIND_DEVICES,
    ("adsb", "setup"): ("neo_adsb.commands.setup", "run_setup"),
    ("adsb", "listen"): ("neo_adsb.commands.listen", "run_listen"),
    ("adsb", "diagnostics"): ("neo_adsb.commands.diagnostics", "run_diagnostics_cmd"),
    ("adsb", "find-devices"): _FIND_DEVICES,
}


def main(argv: list[str] | None = None) -> int:
    """Run the ``neo-rx`` command line and return its exit status."""
    parser = build_parser()
    args = parser.parse_args(argv)

    _apply_path_overrides(args)
    # Ensure logging is configured before delegating to subcommands
    _configure_logging(getattr(args, "log_level", None), getattr(args, "mode", None))

    if args.mode == "wspr" and args.verb != "find-devices":
        # On stderr, so that --json output on stdout is unaffected.
        print(WSPR_EXPERIMENTAL_WARNING, file=sys.stderr)

    target = _COMMANDS.get((args.mode, args.verb))
    if target is None:  # pragma: no cover - the parser only accepts known commands
        parser.error(f"Unknown command: {args.mode} {args.verb}")
    module_name, function_name = target
    handler: Callable[[argparse.Namespace], int] = getattr(
        importlib.import_module(module_name), function_name
    )
    return handler(args)


def _apply_path_overrides(args: argparse.Namespace) -> None:
    """Pass instance and data directory options to downstream modules.

    They are set as environment variables, so that namespacing applies without
    signature changes. Variables already set take precedence.
    """
    if getattr(args, "instance_id", None):
        os.environ.setdefault("NEO_RX_INSTANCE_ID", str(args.instance_id))
    if getattr(args, "data_dir", None):
        os.environ.setdefault("NEO_RX_DATA_DIR", str(args.data_dir))


def _resolve_log_level(candidate: str | None) -> int:
    """Return the level named by the option or ``NEO_RX_LOG_LEVEL``, else INFO."""
    aliases = {
        "critical": logging.CRITICAL,
        "error": logging.ERROR,
        "warning": logging.WARNING,
        "info": logging.INFO,
        "debug": logging.DEBUG,
    }
    for value in (candidate, os.getenv("NEO_RX_LOG_LEVEL")):
        if not value:
            continue
        stripped = value.strip()
        if not stripped:
            continue
        lower = stripped.lower()
        if lower in aliases:
            return aliases[lower]
        if stripped.isdigit():
            return int(stripped)
    return logging.INFO


def _build_file_handler(mode: str | None) -> logging.Handler:
    """Create the weekly rotating log file handler for a mode."""
    # Create mode-specific logs directory (aprs/wspr/adsb)
    base = os.getenv("NEO_RX_DATA_DIR")
    if base:
        base_path = Path(base)
    else:
        from neo_core import config as config_module

        base_path = config_module.get_data_dir()
    subdir = (mode or "aprs").strip().lower()
    if subdir not in {"aprs", "wspr", "adsb"}:
        subdir = "aprs"
    log_dir = base_path / "logs" / subdir
    log_dir.mkdir(parents=True, exist_ok=True)
    handler = build_weekly_rotating_handler(
        log_dir / "neo-rx.log",
        retention_weeks=resolve_retention_weeks(LOG_RETENTION_ENV_VAR),
        delay=False,
    )
    formatter = logging.Formatter(
        "%(asctime)sZ %(message)s", datefmt="%Y-%m-%dT%H:%M:%S"
    )
    formatter.converter = time.gmtime
    handler.setFormatter(formatter)
    return handler


def _configure_logging(level_name: str | None, mode: str | None) -> None:
    """Log to stdout and, where possible, to the mode's log file."""
    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(logging.Formatter("%(message)s"))
    handlers: list[logging.Handler] = [stream_handler]
    try:
        handlers.append(_build_file_handler(mode))
    except Exception:
        pass
    logging.basicConfig(
        level=_resolve_log_level(level_name), handlers=handlers, force=True
    )


if __name__ == "__main__":
    sys.exit(main())
