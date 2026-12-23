"""Calibration helpers for WSPR.

Helpers to estimate frequency offset from observed decoded spots and
convert that offset into parts-per-million (ppm). Includes a small
JSON-lines loader useful for post-processing captured spot files.
"""

from __future__ import annotations

import logging
from typing import Optional, Iterable
from statistics import median
from pathlib import Path
import json

LOG = logging.getLogger(__name__)


def compute_ppm_from_offset(freq_hz: float, offset_hz: float) -> float:
    """Compute parts-per-million correction given an offset in Hz."""
    if freq_hz == 0:
        raise ValueError("freq_hz must be non-zero")
    ppm = (offset_hz / freq_hz) * 1_000_000.0
    LOG.debug("Computed ppm=%s from freq=%s offset=%s", ppm, freq_hz, offset_hz)
    return ppm


def estimate_offset_from_spots(
    spots: Iterable[dict], expected_freq_hz: Optional[float] = None
) -> dict:
    """Estimate frequency offset (Hz) and derived ppm from an iterable of spot dicts.

    Each spot dict is expected to contain a numeric `freq_hz` key and optionally
    an `snr_db` key. If `expected_freq_hz` is omitted the function will compute
    the median observed frequency and return an offset of 0 (caller may prefer
    to provide an expected frequency explicitly).
    """
    freqs: list[float] = []
    snrs: list[float] = []
    for s in spots:
        try:
            freq_val = s.get("freq_hz")
            if freq_val is not None:
                f = float(freq_val)
                freqs.append(f)
        except (TypeError, ValueError):
            continue
        try:
            snr_val = s.get("snr_db")
            if snr_val is not None:
                snrs.append(float(snr_val))
        except (TypeError, ValueError):
            pass

    if not freqs:
        raise ValueError("No frequency observations in spots")

    median_freq = median(freqs)
    count = len(freqs)
    median_snr = median(snrs) if snrs else None

    if expected_freq_hz is None:
        offset_hz = 0.0
        ppm = 0.0
    else:
        offset_hz = median_freq - float(expected_freq_hz)
        ppm = compute_ppm_from_offset(expected_freq_hz, offset_hz)

    return {
        "median_observed_freq_hz": median_freq,
        "offset_hz": offset_hz,
        "ppm": ppm,
        "median_snr_db": median_snr,
        "count": count,
    }


def load_spots_from_jsonl(path: Path) -> list[dict]:
    """Load JSON-lines file containing spot dicts and return as a list."""
    spots: list[dict] = []
    try:
        with Path(path).open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    spots.append(json.loads(line))
                except Exception:
                    LOG.exception("Skipping malformed JSON line in %s", path)
    except FileNotFoundError:
        LOG.debug("Spots file not found: %s", path)
    return spots
