import pytest
from pathlib import Path
import json
import tempfile

from neo_wspr.wspr.calibrate import (
    compute_ppm_from_offset,
    estimate_offset_from_spots,
    load_spots_from_jsonl,
)


class TestComputePpmFromOffset:
    def test_positive_offset(self):
        ppm = compute_ppm_from_offset(100_000_000, 1000)
        assert ppm == 10.0

    def test_negative_offset(self):
        ppm = compute_ppm_from_offset(100_000_000, -500)
        assert ppm == -5.0

    def test_zero_freq_raises(self):
        with pytest.raises(ValueError, match="freq_hz must be non-zero"):
            compute_ppm_from_offset(0, 100)


class TestEstimateOffsetFromSpots:
    def test_with_expected_freq(self):
        spots = [
            {"freq_hz": 14_097_000, "snr_db": 10},
            {"freq_hz": 14_097_100, "snr_db": 12},
        ]
        result = estimate_offset_from_spots(spots, expected_freq_hz=14_097_050)
        assert result["median_observed_freq_hz"] == 14_097_050
        assert result["offset_hz"] == 0
        assert result["ppm"] == 0
        assert result["median_snr_db"] == 11
        assert result["count"] == 2

    def test_without_expected_freq(self):
        spots = [{"freq_hz": 14_097_000}]
        result = estimate_offset_from_spots(spots)
        assert result["offset_hz"] == 0
        assert result["ppm"] == 0

    def test_no_freqs_raises(self):
        with pytest.raises(ValueError, match="No frequency observations"):
            estimate_offset_from_spots([])

    def test_skips_invalid_freq(self):
        spots = [{"freq_hz": None}, {"freq_hz": 14_097_000}]
        result = estimate_offset_from_spots(spots)
        assert result["count"] == 1


class TestLoadSpotsFromJsonl:
    def test_load_valid_file(self):
        data = [
            {"freq_hz": 14097000, "snr_db": 10},
            {"freq_hz": 14097100, "snr_db": 12},
        ]
        with tempfile.NamedTemporaryFile(mode="w", suffix=".jsonl", delete=False) as f:
            for spot in data:
                json.dump(spot, f)
                f.write("\n")
            path = Path(f.name)

        try:
            spots = load_spots_from_jsonl(path)
            assert len(spots) == 2
            assert spots[0]["freq_hz"] == 14097000
        finally:
            path.unlink()

    def test_file_not_found(self):
        spots = load_spots_from_jsonl(Path("/nonexistent.jsonl"))
        assert spots == []


def test_compute_ppm_from_offset_basic():
    # 1 kHz offset at 14.08 MHz -> ~0.0710 ppm
    freq = 14_080_000.0
    offset = 1000.0
    ppm = compute_ppm_from_offset(freq, offset)
    assert abs(ppm - (1000.0 / 14_080_000.0 * 1_000_000.0)) < 1e-6


def test_estimate_offset_from_spots_with_expected():
    spots = [
        {"freq_hz": 14_080_020.0, "snr_db": 10},
        {"freq_hz": 14_080_010.0, "snr_db": 12},
        {"freq_hz": 14_080_050.0, "snr_db": 8},
    ]
    expected = 14_080_000.0
    res = estimate_offset_from_spots(spots, expected)
    # median of freqs is 14080020.0
    assert res["count"] == 3
    assert res["median_observed_freq_hz"] == 14_080_020.0
    assert res["offset_hz"] == 20.0
    assert abs(res["ppm"] - compute_ppm_from_offset(expected, 20.0)) < 1e-9
