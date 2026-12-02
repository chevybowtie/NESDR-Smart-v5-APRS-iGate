"""ADS-B diagnostics command implementation.

Run diagnostic checks for ADS-B functionality.
"""

from __future__ import annotations

import json
import logging
from argparse import Namespace

from neo_adsb.adsb.diagnostics import (
    DiagnosticResult,
    DiagnosticsReport,
    run_diagnostics,
)
from neo_core.radio.device import DeviceChoice, choose_device
from neo_core.term import supports_color

LOG = logging.getLogger(__name__)


def _print_check(check: DiagnosticResult, *, color: bool, verbose: bool) -> None:
    """Print one check: its status and message, hint and, if verbose, details."""
    print(f"\n{check.name}: {_colorize_status(check.status, enabled=color)}")
    print(f"  {check.message}")

    # Always show installation hints for errors/warnings
    if check.details:
        hint = check.details.get("install_hint") or check.details.get("hint")
        if hint and check.status != "OK":
            print(f"  → {hint}")

    # Show all details in verbose mode
    if verbose and check.details:
        for key, value in check.details.items():
            # Skip hints in verbose since we already showed them
            if key in ("install_hint", "hint"):
                continue
            if isinstance(value, dict):
                print(f"    {key}:")
                for k, v in value.items():
                    print(f"      {k}: {v}")
            else:
                print(f"    {key}: {value}")


def _print_report(report: DiagnosticsReport, *, color: bool, verbose: bool) -> None:
    """Print the report as text."""
    print("\nADS-B Diagnostics Report")
    print("=" * 60)
    print(f"Timestamp: {report.timestamp.strftime('%Y-%m-%d %H:%M:%S UTC')}")
    status = report.to_dict()["status"]
    print(f"Status: {_colorize_status(status, enabled=color)}")
    print("-" * 60)

    for check in report.checks:
        _print_check(check, color=color, verbose=verbose)

    print("\n" + "=" * 60)
    if report.ok:
        print("All checks passed!")
    elif report.has_errors:
        print("Some checks failed. See details above.")
    else:
        print("Some warnings detected. See details above.")


def run_diagnostics_cmd(args: Namespace) -> int:
    """Run ADS-B diagnostics and display results."""
    json_path = getattr(args, "json_path", None)
    check_adsbexchange = not getattr(args, "no_adsbexchange", False)
    output_json = getattr(args, "json", False)
    verbose = getattr(args, "verbose", False)
    # Off for --no-color, NO_COLOR, and output that is not a terminal.
    color = not getattr(args, "no_color", False) and supports_color()

    LOG.info("Running ADS-B diagnostics...")

    device_error = None
    try:
        choice = choose_device(
            "adsb", getattr(args, "device_id", None), getattr(args, "config", None)
        )
    except ValueError as exc:
        choice = DeviceChoice(None)
        device_error = f"Cannot read the saved RTL-SDR: {exc}"

    report = run_diagnostics(
        check_adsbexchange=check_adsbexchange,
        json_path=json_path,
        device=choice.device,
    )
    if device_error:
        report.checks.append(
            DiagnosticResult(name="adsb_device", status="ERROR", message=device_error)
        )
    if choice.sharing_warning:
        report.checks.append(
            DiagnosticResult(
                name="device_sharing",
                status="WARNING",
                message=choice.sharing_warning,
                details={"shared_with": list(choice.shared_with)},
            )
        )

    if output_json:
        print(json.dumps(report.to_dict(), indent=2))
        return 0 if report.ok else 1

    _print_report(report, color=color, verbose=verbose)
    return 0 if report.ok else 1


def _colorize_status(status: str, *, enabled: bool) -> str:
    """Return the status, wrapped in ANSI color codes if ``enabled``."""
    if not enabled:
        return status
    colors = {
        "OK": "\033[32m",  # Green
        "WARNING": "\033[33m",  # Yellow
        "ERROR": "\033[31m",  # Red
    }
    reset = "\033[0m"
    color = colors.get(status, "")
    return f"{color}{status}{reset}"
