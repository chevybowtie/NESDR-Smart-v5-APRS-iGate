"""WSPR diagnostics command implementation.

Checks the configuration and RTL-SDR and runs upconverter detection heuristics.
"""

from __future__ import annotations

import json
import logging
from argparse import Namespace
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from neo_core import config as config_module
from neo_core._compat.rtlsdr import prepare_rtlsdr
from neo_core.diagnostics_helpers import check_disk_space, check_queue_depth
from neo_core.radio.device import choose_device, find_device_index, list_serials
from neo_wspr.wspr.bands import BAND_DIAL_HZ, unknown_band_message

LOG = logging.getLogger(__name__)


def _log_check(title: str, status: str, message: str) -> None:
    """Log a check's message, as a warning unless the check is ok."""
    (LOG.info if status == "ok" else LOG.warning)("%s: %s", title, message)


def _load_spots(spots_file: Path, band: str | None) -> list[dict[str, Any]]:
    """Load recent spots (best-effort), limited to ``band`` if given."""
    from neo_wspr.wspr.calibrate import load_spots_from_jsonl

    spots: list[dict[str, Any]] = []
    try:
        spots = load_spots_from_jsonl(spots_file)
    except Exception:
        LOG.debug("Failed to load spots for diagnostics; proceeding without spot data")
    if band:
        spots = [s for s in spots if s.get("dial_freq_hz") == BAND_DIAL_HZ[band]]
        LOG.info("Analyzing %d spot(s) on %s", len(spots), band)
    return spots


def _print_json(result: dict[str, Any]) -> None:
    print(json.dumps(result, indent=2))


def _print_table(
    rows: Sequence[tuple[str, str, dict[str, Any]]],
    verbose: bool,
    spots_file: Path,
    spots_analyzed: int,
) -> None:
    """Print one line per check, with the details of each if ``verbose``."""
    for title, message, details in rows:
        print(f"{title}: {message}")
        if verbose:
            for key, value in details.items():
                print(f"    {key}: {value}")
    if verbose:
        print(f"Spots file: {spots_file} ({spots_analyzed} spot(s) analyzed)")


def _section(status: str, message: str, details: dict[str, Any]) -> dict[str, Any]:
    """One check's entry in the JSON output."""
    return {"status": status, "message": message, "details": details}


def run_diagnostics(args: Namespace) -> int:
    """Run WSPR diagnostics: configuration, SDR, upconverter, disk, and queue."""
    band = getattr(args, "band", None)
    if band and band not in BAND_DIAL_HZ:
        LOG.error(unknown_band_message(band))
        return 1

    config_status, config_message, config_details = _check_config(
        getattr(args, "config", None)
    )

    LOG.info("Requested WSPR diagnostics")
    _log_check("Configuration", config_status, config_message)
    sdr_status, sdr_message, sdr_details = _check_sdr(
        getattr(args, "device_id", None), getattr(args, "config", None)
    )
    _log_check("SDR", sdr_status, sdr_message)
    data_dir = config_module.get_mode_data_dir("wspr")

    from neo_wspr.wspr import diagnostics as wspr_diag

    spots_file = data_dir / "wspr_spots.jsonl"
    spots = _load_spots(spots_file, band)

    hint = wspr_diag.detect_upconverter_hint(spots)
    LOG.info("Upconverter diagnostic: %s", hint)

    # HARDENING.md #10: surface low free-space as a health signal, since it
    # matters more than raw connectivity for a months-long unattended run.
    disk = check_disk_space(data_dir)
    _log_check("Disk space", disk.status, disk.message)

    # HARDENING.md #10: also surface a backed-up upload queue, since an
    # unreachable wsprnet.org during an outage otherwise only shows up as
    # unbounded growth of wspr_upload_queue.jsonl.
    queue = check_queue_depth(
        data_dir / "wspr_upload_queue.jsonl", label="WSPR upload queue"
    )
    _log_check("Upload queue", queue.status, queue.message)

    if getattr(args, "json", False):
        _print_json(
            {
                "config": _section(config_status, config_message, config_details),
                "sdr": _section(sdr_status, sdr_message, sdr_details),
                "band": band,
                "upconverter_hint": hint,
                "spots_analyzed": len(spots),
                "disk_space": _section(disk.status, disk.message, disk.details),
                "upload_queue": _section(queue.status, queue.message, queue.details),
            }
        )
    else:
        _print_table(
            (
                ("Configuration", config_message, config_details),
                ("SDR", sdr_message, sdr_details),
                ("Disk space", disk.message, disk.details),
                ("Upload queue", queue.message, queue.details),
            ),
            getattr(args, "verbose", False),
            spots_file,
            len(spots),
        )

    statuses = (config_status, sdr_status, disk.status, queue.status)
    return 1 if "error" in statuses else 0


def _check_config(cfg_path: str | None) -> tuple[str, str, dict[str, Any]]:
    """Return the status, message, and details of the configuration.

    A file named with ``--config`` that cannot be used is an error; having no
    usable default configuration, or only saved devices, is a warning.
    """
    path = config_module.resolve_config_path(cfg_path)
    details: dict[str, Any] = {"path": str(path)}
    if config_module.holds_only_devices(path):
        return "warning", f"No station settings found at {path}", details
    try:
        config = config_module.load_config(path)
    except Exception as exc:
        status = "error" if cfg_path else "warning"
        return status, f"Cannot load {path}: {exc}", details
    details["grid"] = config.wspr_grid
    details["uploader_enabled"] = config.wspr_uploader_enabled
    return "ok", f"Loaded {path}", details


def _check_sdr(
    requested: str | None, cfg_path: str | None
) -> tuple[str, str, dict[str, Any]]:
    """Return the status, message, and details of the RTL-SDR for WSPR.

    Devices are only listed, never opened. A chosen device that is missing is
    an error; other problems are warnings.
    """
    try:
        choice = choose_device("wspr", requested, cfg_path)
    except ValueError as exc:
        return "error", f"Cannot read the saved RTL-SDR: {exc}", {}

    status, message, details = _find_sdr(choice.device)
    if choice.saved:
        details["saved_device"] = choice.device
    if choice.sharing_warning:
        details["shared_with"] = list(choice.shared_with)
        message += f"; {choice.sharing_warning}"
        if status == "ok":
            status = "warning"
    return status, message, details


def _find_sdr(device: str | None) -> tuple[str, str, dict[str, Any]]:
    """Look for ``device``, or for any RTL-SDR if none was chosen."""
    try:
        serials = list_serials(_rtlsdr_class())
    except Exception as exc:  # missing library, or a hardware failure
        return "warning", f"Cannot list RTL-SDR devices: {exc}", {}

    details: dict[str, Any] = {"device_count": len(serials), "serials": serials}
    if device is None:
        if not serials:
            return "warning", "No RTL-SDR devices detected", details
        message = f"{len(serials)} RTL-SDR device(s) present; using the first"
        return "ok", message, details

    details["requested_device"] = device
    index = find_device_index(device, len(serials), lambda: serials)
    if index is None:
        message = f"RTL-SDR {device!r} not found ({len(serials)} device(s) present)"
        return "error", message, details
    details["device_index"] = index
    return "ok", f"RTL-SDR {device!r} found at index {index}", details


def _rtlsdr_class() -> Any:
    """Return the ``pyrtlsdr`` device class; raises if it cannot be imported."""
    prepare_rtlsdr()
    from rtlsdr import RtlSdr  # type: ignore[import]

    return RtlSdr
