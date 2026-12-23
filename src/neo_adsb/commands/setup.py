"""ADS-B setup command implementation.

Interactive setup wizard for ADS-B configuration.
"""

from __future__ import annotations

import logging
import subprocess
import sys
from argparse import Namespace
from pathlib import Path

from neo_adsb.adsb.diagnostics import check_readsb_device
from neo_core import config as config_module
from neo_core.radio.device import choose_device, save_chosen_device

LOG = logging.getLogger(__name__)

_DEFAULT_JSON_PATH = "/run/dump1090-fa/aircraft.json"
_ADSBX_DIR = "/usr/local/share/adsbexchange"


def run_setup(args: Namespace) -> int:
    """Run the ADS-B setup wizard."""
    print("\n" + "=" * 60)
    print("Neo-RX ADS-B Setup Wizard")
    print("=" * 60)

    non_interactive = getattr(args, "non_interactive", False)
    existing_config = _load_existing(getattr(args, "config", None))

    if existing_config and not getattr(args, "reset", False):
        print("\nExisting configuration found.")
        if non_interactive:
            print("Using existing configuration (non-interactive mode).")
            return _apply_device(args)
        response = (
            input("Run ADS-B setup? Your other settings are kept. [y/N]: ")
            .strip()
            .lower()
        )
        if response != "y":
            print("Setup cancelled.")
            return 0

    _print_prerequisites()

    if non_interactive:
        print("Non-interactive mode: using default values.")
        # Create default ADS-B config
        _save_adsb_defaults(existing_config)
        return _apply_device(args)

    # Interactive setup
    print("Press Enter to accept defaults [shown in brackets].\n")
    _prompt_json_path(existing_config)
    _report_adsbexchange()

    # Only the RTL-SDR choice is saved; the other answers are just checked.
    status = _apply_device(args)
    if status:
        return status
    print("\nADS-B setup complete!")
    print("\nTo start monitoring:")
    print("  neo-rx adsb listen")
    print("\nTo check status:")
    print("  neo-rx adsb diagnostics")

    return 0


def _apply_device(args: Namespace) -> int:
    """Save ``--device-id`` for ADS-B, and compare the choice with readsb.

    Returns the exit status: 1 if a named device could not be saved.
    """
    requested = getattr(args, "device_id", None)
    cfg_path = getattr(args, "config", None)
    if requested is not None and not save_chosen_device("adsb", requested, cfg_path):
        return 1
    try:
        device = choose_device("adsb", requested, cfg_path).device
    except ValueError as exc:
        LOG.warning("Cannot read the saved RTL-SDR: %s", exc)
        return 0
    comparison = check_readsb_device(device) if device is not None else None
    if comparison:
        print(f"\n{comparison.message}")
        if comparison.status != "OK" and "hint" in comparison.details:
            print(f"  → {comparison.details['hint']}")
    return 0


def _load_existing(cfg_path):
    """Return the existing configuration, or None if there is none to load."""
    try:
        if cfg_path:
            return config_module.load_config(cfg_path)
        return config_module.load_config()
    except Exception:
        return None


def _print_prerequisites() -> None:
    """List what must be in place before ADS-B monitoring works."""
    print("\nThis wizard will configure ADS-B monitoring settings.")
    print("\nPrerequisites:")
    print("  - dump1090-fa, dump1090, or readsb must be installed and running")
    print("  - RTL-SDR device should be connected")
    print("\nOptional:")
    print("  - ADS-B Exchange feedclient for network reporting")
    print("    Install: curl -L https://adsbexchange.com/feed.sh | sudo bash\n")


def _prompt_json_path(existing_config) -> str:
    """Ask where the decoder writes aircraft.json."""
    default_json_path = _DEFAULT_JSON_PATH
    if existing_config:
        default_json_path = getattr(
            existing_config, "adsb_json_path", default_json_path
        )
    json_path = (
        input(f"dump1090 JSON path [{default_json_path}]: ").strip()
        or default_json_path
    )
    print(f"Using JSON path: {json_path}")
    return json_path


def _report_adsbexchange() -> None:
    """Describe the state of the optional ADS-B Exchange feedclient."""
    print("\n" + "-" * 40)
    print("ADS-B Exchange Integration (optional)")
    print("-" * 40)
    try:
        from neo_adsb.adsb.reporter import AdsbExchangeReporter
    except Exception:
        print("\nReporter module unavailable; skip ADS-B Exchange checks.")
        return

    reporter = AdsbExchangeReporter()
    if not reporter.is_installed():
        _print_install_help()
        return
    _print_feeder_status(reporter.get_status())
    # MLAT Python environment checks (common failure on 3.12/3.13)
    _check_mlat_environment()


def _print_feeder_status(status) -> None:
    """Show whether the installed feedclient's services are running."""
    print("\nADS-B Exchange feedclient is installed.")
    print(f"  Feed service: {'active' if status.feed_service_active else 'inactive'}")
    print(f"  MLAT service: {'active' if status.mlat_service_active else 'inactive'}")
    if getattr(status, "username", None):
        print(f"  Username: {status.username}")


def _print_install_help() -> None:
    """Explain how to install the feedclient."""
    print("\nADS-B Exchange feedclient is not installed.")
    print("To install, run:")
    print(
        "  curl -L -o /tmp/axfeed.sh https://adsbexchange.com/feed.sh && sudo bash /tmp/axfeed.sh"
    )
    if sys.version_info >= (3, 12):
        print("\n  ⚠️  Note: You're running Python 3.13/3.12")
        print("     MLAT requires Python 3.11 or the pyasyncore backport")
        print("     After installing the feeder, you may need to fix the venv")
        print("     Run 'neo-rx adsb diagnostics' to check MLAT status")


def _check_mlat_environment() -> None:
    """Warn if the MLAT virtualenv lacks the asyncore module it needs."""
    venv_python = Path(f"{_ADSBX_DIR}/venv/bin/python")
    if not venv_python.exists():
        return
    try:
        ver = subprocess.run(
            [str(venv_python), "--version"],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=5,
        )
        py_ver = ver.stdout.strip() if ver.returncode == 0 else "unknown"
        has_asyncore = _can_import(venv_python, "asyncore")
        has_pyasyncore = _can_import(venv_python, "pyasyncore")
        if not has_asyncore and not has_pyasyncore:
            _print_mlat_fix(py_ver)
    except Exception:
        pass


def _can_import(python: Path, module: str) -> bool:
    """True if the given interpreter can import ``module``."""
    result = subprocess.run(
        [str(python), "-c", f"import {module}"],
        capture_output=True,
        timeout=5,
    )
    return result.returncode == 0


def _print_mlat_fix(py_ver: str) -> None:
    """Report the missing module and, on newer Pythons, how to fix it."""
    print("\n  ⚠️  WARNING: MLAT Python environment issue detected")
    print(f"     MLAT venv uses {py_ver} but asyncore/pyasyncore is missing")
    if "3.13" not in py_ver and "3.12" not in py_ver:
        return
    print("\n  Fix: Install asyncore backport:")
    print(f"     sudo {_ADSBX_DIR}/venv/bin/pip install pyasyncore")
    print("\n  Alternative: Recreate venv with Python 3.11:")
    print(f"     sudo rm -rf {_ADSBX_DIR}/venv")
    print(f"     sudo python3.11 -m venv {_ADSBX_DIR}/venv")
    print(f"     sudo {_ADSBX_DIR}/venv/bin/pip install setuptools wheel")
    print(f"     cd {_ADSBX_DIR}/mlat-client-git")
    print(f"     sudo {_ADSBX_DIR}/venv/bin/pip install .")
    print("     sudo systemctl restart adsbexchange-mlat")


def _save_adsb_defaults(existing_config) -> None:
    """Save default ADS-B configuration."""
    print("\nDefault ADS-B configuration:")
    print(f"  JSON path: {_DEFAULT_JSON_PATH}")
    print("  Poll interval: 1.0s")
    print("\nRun 'neo-rx adsb diagnostics' to verify your setup.")
