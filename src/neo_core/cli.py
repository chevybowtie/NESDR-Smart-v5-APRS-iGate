"""The ``neo-rx`` command line: parser and dispatch to each mode's commands."""

import argparse
import importlib
import logging
import os
import sys
from typing import Callable, TextIO

from neo_core.rotation import LOG_RETENTION_ENV_VAR, build_log_file_handler

__all__ = ["LOG_RETENTION_ENV_VAR", "build_parser", "main"]

WSPR_EXPERIMENTAL_WARNING = (
    "WARNING: WSPR mode is experimental and does not currently work end to end. "
    "See the known problems in docs/wspr.md."
)


def _non_empty(value: str) -> str:
    if not value.strip():
        raise argparse.ArgumentTypeError("must not be empty")
    return value.strip()


def _positive_int(value: str) -> int:
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return number


def _non_negative_int(value: str) -> int:
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("must not be negative")
    return number


def _port(value: str) -> int:
    number = int(value)
    if not 1 <= number <= 65535:
        raise argparse.ArgumentTypeError("must be between 1 and 65535")
    return number


def _add_common_flags(
    p: argparse.ArgumentParser,
    *,
    device: str | None = None,
    config: bool = True,
    json_output: bool = False,
) -> None:
    """Add the options shared between commands.

    A command is given only the options it acts on: ``device`` is the help text
    for ``--device-id`` if the command uses an SDR, and ``config`` and
    ``json_output`` add ``--config`` and ``--json``.
    """
    if device:
        p.add_argument("--device-id", metavar="ID", type=_non_empty, help=device)
    p.add_argument("--instance-id", help="Instance name for concurrent runs")
    if config:
        p.add_argument("--config", help="Path to the configuration file")
    p.add_argument("--data-dir", help="Override base data directory")
    p.add_argument(
        "--log-level",
        choices=["debug", "info", "warning", "error"],
        help="Logging level",
    )
    p.add_argument("--no-color", action="store_true", help="Disable ANSI colors")
    if json_output:
        p.add_argument("--json", action="store_true", help="Print the results as JSON")


def _add_kiss_flags(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--kiss-host", type=_non_empty, help="Override the configured KISS host"
    )
    p.add_argument(
        "--kiss-port", type=_port, help="Override the configured KISS TCP port"
    )


_DEVICE_HELP = (
    "RTL-SDR to use: serial number or device index "
    "(default: the saved device, else the first)"
)
_SETUP_DEVICE_HELP = "Save this RTL-SDR (serial number or index) for this mode"
_CHECK_DEVICE_HELP = (
    "Check this RTL-SDR (serial number or index) instead of the saved one"
)


def _add_aprs_commands(subparsers) -> None:
    """Add ``neo-rx aprs ...``."""
    aprs = subparsers.add_parser("aprs", help="APRS mode commands")
    aprs_sub = aprs.add_subparsers(dest="verb", required=True)

    aprs_setup = aprs_sub.add_parser("setup", help="Run APRS setup wizard")
    _add_common_flags(
        aprs_setup,
        device=_SETUP_DEVICE_HELP,
    )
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
    _add_common_flags(aprs_listen, device=_DEVICE_HELP)
    _add_kiss_flags(aprs_listen)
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

    aprs_summary = aprs_sub.add_parser(
        "summary", help="Show the stations heard in the last 24 hours"
    )
    _add_common_flags(aprs_summary, config=False)

    aprs_follow = aprs_sub.add_parser(
        "follow", help="Show the APRS log as it is written (like tail -f)"
    )
    _add_common_flags(aprs_follow, config=False)
    aprs_follow.add_argument(
        "-n",
        "--lines",
        type=_non_negative_int,
        default=20,
        metavar="N",
        help="Start with the last N lines (default: 20)",
    )
    aprs_follow.add_argument(
        "--frames",
        action="store_true",
        help="Show only the decoded frames, not status messages",
    )

    aprs_diag = aprs_sub.add_parser("diagnostics", help="Run APRS diagnostics")
    _add_common_flags(
        aprs_diag,
        device=_CHECK_DEVICE_HELP,
        json_output=True,
    )
    _add_kiss_flags(aprs_diag)
    aprs_diag.add_argument(
        "--verbose", action="store_true", help="Show extended diagnostic information"
    )

    aprs_find = aprs_sub.add_parser(
        "find-devices", help="List connected RTL-SDR devices and serial numbers"
    )
    _add_common_flags(aprs_find, config=False, json_output=True)


def _add_wspr_commands(subparsers) -> None:
    """Add ``neo-rx wspr ...``."""
    wspr = subparsers.add_parser(
        "wspr",
        help="WSPR mode commands (experimental)",
        description=WSPR_EXPERIMENTAL_WARNING,
    )
    wspr_sub = wspr.add_subparsers(dest="verb", required=True)

    wspr_setup = wspr_sub.add_parser("setup", help="Run WSPR setup wizard")
    _add_common_flags(wspr_setup, device=_SETUP_DEVICE_HELP, json_output=True)

    wspr_listen = wspr_sub.add_parser(
        "listen", help="Run WSPR capture → decode → upload loop"
    )
    _add_common_flags(wspr_listen, device=_DEVICE_HELP)
    wspr_listen.add_argument(
        "--band", help="Monitor one band only, e.g. 20m (80m to 70cm)"
    )
    wspr_listen.add_argument(
        "--duration",
        type=_positive_int,
        metavar="SECONDS",
        help="Stop after this many seconds",
    )

    wspr_scan = wspr_sub.add_parser("scan", help="Run multi-band scan schedule")
    _add_common_flags(wspr_scan, json_output=True)

    wspr_cal = wspr_sub.add_parser("calibrate", help="Run PPM calibration")
    _add_common_flags(wspr_cal, json_output=True)
    wspr_cal.add_argument("--samples", help="Spots file (JSON lines) to calibrate from")

    wspr_up = wspr_sub.add_parser("upload", help="Upload queued spots to WSPRnet")
    _add_common_flags(wspr_up, json_output=True)
    wspr_up.add_argument(
        "--input",
        metavar="DIR",
        help="Directory holding wspr_upload_queue.jsonl, such as a run directory",
    )

    wspr_diag = wspr_sub.add_parser("diagnostics", help="Run WSPR diagnostics")
    _add_common_flags(wspr_diag, device=_CHECK_DEVICE_HELP, json_output=True)
    wspr_diag.add_argument("--band", help="Analyze one band's spots only, e.g. 20m")
    wspr_diag.add_argument(
        "--verbose", action="store_true", help="Show the details of each check"
    )

    wspr_find = wspr_sub.add_parser(
        "find-devices", help="List connected RTL-SDR devices and serial numbers"
    )
    _add_common_flags(wspr_find, config=False, json_output=True)


def _add_adsb_commands(subparsers) -> None:
    """Add ``neo-rx adsb ...``."""
    adsb = subparsers.add_parser("adsb", help="ADS-B mode commands")
    adsb_sub = adsb.add_subparsers(dest="verb", required=True)

    adsb_setup = adsb_sub.add_parser("setup", help="Run ADS-B setup wizard")
    _add_common_flags(adsb_setup, device=_SETUP_DEVICE_HELP)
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
        help="Path to the decoder's aircraft.json (default: auto-detect)",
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
    _add_common_flags(adsb_diag, device=_CHECK_DEVICE_HELP, json_output=True)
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
    _add_common_flags(adsb_find, config=False, json_output=True)


def build_parser() -> argparse.ArgumentParser:
    """Build the ``neo-rx`` command line: one command group for each mode."""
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
    ("aprs", "summary"): ("neo_aprs.commands.listen", "run_summary"),
    ("aprs", "follow"): ("neo_aprs.commands.follow", "run_follow"),
    ("aprs", "diagnostics"): ("neo_aprs.commands.diagnostics", "run_diagnostics"),
    ("aprs", "find-devices"): _FIND_DEVICES,
    ("wspr", "setup"): ("neo_wspr.commands.setup", "run_setup"),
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
    json_output = getattr(args, "json", False)
    _configure_logging(
        args.log_level,
        args.mode,
        # Keep stdout for the JSON document alone.
        console=sys.stderr if json_output else None,
    )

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
    from neo_core import config as config_module

    subdir = (mode or "aprs").strip().lower()
    if subdir not in {"aprs", "wspr", "adsb"}:
        subdir = "aprs"
    # The same resolution as everywhere else, including instance namespacing.
    log_dir = config_module.get_logs_dir(subdir)
    log_dir.mkdir(parents=True, exist_ok=True)
    return build_log_file_handler(log_dir / "neo-rx.log")


def _configure_logging(
    level_name: str | None, mode: str | None, *, console: TextIO | None = None
) -> None:
    """Log to the console (stdout by default) and to the mode's log file."""
    stream_handler = logging.StreamHandler(console or sys.stdout)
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
