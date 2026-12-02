"""WSPR calibrate command implementation.

Estimates PPM offset from decoded spots.
"""

from __future__ import annotations

import json
import logging
from argparse import Namespace
from pathlib import Path
from typing import Any

from neo_core import config as config_module
from neo_wspr.wspr.bands import BAND_DIAL_HZ

LOG = logging.getLogger(__name__)


def _expected_frequency(band: str | None, cfg: Any) -> int | None:
    """The frequency the spots should be at: the chosen band, else the first configured."""
    if band:
        return BAND_DIAL_HZ.get(band)
    configured_bands = getattr(cfg, "wspr_bands_hz", None)
    return configured_bands[0] if configured_bands else None


def run_calibrate(args: Namespace) -> int:
    """Run WSPR calibration: estimate PPM offset from known-good spots."""
    cfg_path = getattr(args, "config", None)
    cfg = None
    try:
        if cfg_path:
            cfg = config_module.load_config(cfg_path)
        else:
            cfg = config_module.load_config()
    except Exception:
        LOG.debug("No configuration available")

    LOG.info("Requested WSPR calibration")
    data_dir = config_module.get_mode_data_dir("wspr")

    from neo_wspr.wspr.calibrate import (
        load_spots_from_jsonl,
        estimate_offset_from_spots,
    )

    # Spots file: CLI override -> config data dir
    samples = getattr(args, "samples", None)
    spots_path = Path(samples) if samples else data_dir / "wspr_spots.jsonl"

    spots = load_spots_from_jsonl(spots_path)
    if not spots:
        LOG.warning("No spots found in %s; cannot calibrate", spots_path)
        return 1

    expected_freq = _expected_frequency(getattr(args, "band", None), cfg)

    try:
        result = estimate_offset_from_spots(spots, expected_freq)
    except Exception:
        LOG.exception("Failed to estimate offset from spots")
        return 1

    LOG.info(
        "Calibration result: median_obs=%.0f Hz offset=%.1f Hz ppm=%.3f count=%d",
        result.get("median_observed_freq_hz", 0.0),
        result.get("offset_hz", 0.0),
        result.get("ppm", 0.0),
        result.get("count", 0),
    )

    # Note: --apply flag not currently exposed in unified CLI; reserved for future
    # If needed, can add via: if getattr(args, "apply", False)
    ppm = result.get("ppm", 0.0)
    LOG.info(
        "To apply this correction, add ppm_correction = %.3f to your config.toml", ppm
    )

    if getattr(args, "json", False):
        print(json.dumps(result, indent=2))

    return 0
