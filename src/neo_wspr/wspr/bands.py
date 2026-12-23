"""The bands that can be named on the command line."""

from __future__ import annotations

# Dial frequencies in Hz.
BAND_DIAL_HZ = {
    "80m": 3_594_000,
    "40m": 7_038_600,
    "30m": 10_140_200,
    "20m": 14_095_600,
    "10m": 28_124_600,
    "6m": 50_294_800,
    "2m": 144_489_000,
    "70cm": 432_500_000,
}


def unknown_band_message(name: str) -> str:
    """The error text for a band name that is not in ``BAND_DIAL_HZ``."""
    return f"Unknown band {name!r}; choose from {', '.join(BAND_DIAL_HZ)}"
