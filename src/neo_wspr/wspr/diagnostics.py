"""Upconverter and SDR diagnostics for WSPR.

Provides heuristics for detecting an upconverter and recommending an LO
offset. Since passive upconverters aren't USB devices, heuristics rely
on spectral analysis, SNR patterns, and frequency shift detection.
"""

from __future__ import annotations

import logging
from typing import Dict, Iterable
from statistics import median

LOG = logging.getLogger(__name__)


# Common nominal WSPR frequencies (Hz) for heuristic matching
_NOMINAL_CENTERS = (
    3_572_000,  # 80m
    5_290_000,  # 60m
    7_040_000,  # 40m
    10_140_000,  # 30m
    14_080_000,  # 20m
    18_110_000,  # 17m
    21_080_000,  # 15m
    28_080_000,  # 10m
)

# If the median frequency is more than 50 kHz from a band centre, this may
# indicate an upconverter.
_FREQ_THRESHOLD_HZ = 50_000


def _read_spots(spots: Iterable[dict]) -> tuple[list[float], list[float]]:
    """Return the frequencies and SNRs found in ``spots``, skipping bad values."""
    freqs: list[float] = []
    snrs: list[float] = []
    for s in spots:
        try:
            freqs.append(float(s["freq_hz"]))
        except Exception:
            continue
        try:
            snrs.append(float(s["snr_db"]))
        except Exception:
            pass
    return freqs, snrs


def _snr_confidence(snrs: list[float]) -> float:
    """Soft indicator (0.2 at most) from the mean SNR, since many factors affect it.

    A typical WSPR SNR is -20 to -5 dB. Consistently lower may mean a converter
    reducing the signal; unusually high may mean an LNA in the converter.
    """
    if not snrs:
        return 0.0
    mean_snr = sum(snrs) / len(snrs)
    if mean_snr < -25:
        return 0.2
    if mean_snr > 0:
        return 0.1
    return 0.0


def detect_upconverter_hint(spots: Iterable[dict] | None = None) -> Dict[str, object]:
    """Return a heuristic result for upconverter detection.

    If `spots` is provided (an iterable of spot dicts with `freq_hz` and optional
    `snr_db` values), the heuristic compares the median observed frequency against
    a set of expected WSPR band center frequencies. If a substantial offset is
    present, returns a recommended LO offset and a confidence score.

    Additional heuristics consider SNR distribution (upconverter may affect noise
    floor or gain characteristics).

    The returned dict includes a `confidence` 0..1 and optional
    `recommended_lo_offset_hz` when a likely offset is detected.
    """
    LOG.debug("Running upconverter detection heuristic")

    freqs, snrs = _read_spots(spots) if spots else ([], [])
    if not freqs:
        return {"confidence": 0.0, "recommended_lo_offset_hz": None}

    med_freq = median(freqs)
    nearest = min(_NOMINAL_CENTERS, key=lambda c: abs(c - med_freq))
    freq_offset = med_freq - nearest
    details = {
        "freq_offset_hz": int(freq_offset),
        "median_freq_hz": int(med_freq),
        "nominal_center_hz": nearest,
        "mean_snr_db": round(sum(snrs) / len(snrs), 2) if snrs else None,
    }

    if abs(freq_offset) >= _FREQ_THRESHOLD_HZ:
        freq_confidence = min(1.0, abs(freq_offset) / 500_000)
        return {
            "confidence": min(1.0, freq_confidence + _snr_confidence(snrs)),
            "recommended_lo_offset_hz": int(-freq_offset),
            **details,
        }
    return {
        "confidence": 0.0,
        "recommended_lo_offset_hz": None,
        **details,
        "freq_offset_hz": int(freq_offset) if freq_offset else None,
    }
