"""Tests for the station position beacon."""

from __future__ import annotations

import pytest

from neo_aprs.aprs.beacon import (
    BeaconSchedule,
    build_position_beacon,
    resolve_tocall,
)
from neo_core.config import StationConfig


def _station(**overrides: object) -> StationConfig:
    values: dict[str, object] = dict(
        callsign="N0CALL-10",
        passcode="12345",
        latitude=30.5,
        longitude=-97.75,
        beacon_comment="Neo iGate",
    )
    values.update(overrides)
    return StationConfig(**values)  # type: ignore[arg-type]


def test_beacon_uses_the_software_tocall() -> None:
    assert build_position_beacon(_station()) == (
        b"N0CALL-10>APNEO1,TCPIP*:!3030.00NI09745.00W#Neo iGate"
    )


@pytest.mark.parametrize(
    ("latitude", "longitude", "position"),
    [
        (-33.8688, 151.2093, b"3352.13SI15112.56E#"),
        (0.0, 0.0, b"0000.00NI00000.00E#"),
        (-0.001, -0.001, b"0000.06SI00000.06W#"),
        # Minutes that round up to 60 carry into the degrees.
        (29.9999999, -179.9999999, b"3000.00NI18000.00W#"),
        (90.0, 180.0, b"9000.00NI18000.00E#"),
    ],
)
def test_beacon_position_format(
    latitude: float, longitude: float, position: bytes
) -> None:
    beacon = build_position_beacon(_station(latitude=latitude, longitude=longitude))

    assert beacon is not None
    assert position in beacon


@pytest.mark.parametrize(
    ("latitude", "longitude"),
    [
        (None, -97.75),
        (30.5, None),
        (90.1, 0.0),
        (0.0, -180.1),
        (float("nan"), 0.0),
    ],
)
def test_no_beacon_without_a_valid_position(
    latitude: float | None, longitude: float | None
) -> None:
    station = _station(latitude=latitude, longitude=longitude)

    assert build_position_beacon(station) is None


def test_beacon_comment_defaults_to_callsign() -> None:
    beacon = build_position_beacon(_station(beacon_comment=None))

    assert beacon is not None
    assert beacon.endswith(b"#N0CALL-10 Neo iGate")


def test_beacon_comment_cannot_start_a_second_line() -> None:
    beacon = build_position_beacon(_station(beacon_comment="one\r\ntwo\nthree"))

    assert beacon is not None
    assert beacon.endswith(b"#one two three")
    assert b"\r" not in beacon and b"\n" not in beacon


@pytest.mark.parametrize(
    ("configured", "expected"),
    [(None, "APNEO1"), ("", "APNEO1"), ("APNEO3", "APNEO3"), (" apneo2 ", "APNEO2")],
)
def test_resolve_tocall(configured: str | None, expected: str) -> None:
    assert resolve_tocall(configured) == expected


@pytest.mark.parametrize("configured", ["TOOLONG1", "AP-1", "AP,qAR", "AP:X"])
def test_invalid_tocall_falls_back_with_warning(configured: str, caplog) -> None:
    assert resolve_tocall(configured) == "APNEO1"
    assert "Ignoring invalid software_tocall" in caplog.text


def test_schedule_follows_initial_delay_and_interval() -> None:
    now = [100.0]
    schedule = BeaconSchedule(initial_delay=30, interval=1800, clock=lambda: now[0])

    assert not schedule.due()
    now[0] = 130.0
    assert schedule.due()
    # Still due until it has actually been sent.
    now[0] = 5000.0
    assert schedule.due()
    schedule.mark_sent()
    now[0] = 6799.0
    assert not schedule.due()
    now[0] = 6800.0
    assert schedule.due()


def test_default_schedule_is_every_thirty_minutes() -> None:
    now = [0.0]
    schedule = BeaconSchedule(clock=lambda: now[0])

    now[0] = 29.9
    assert not schedule.due()
    now[0] = 30.0
    assert schedule.due()
    schedule.mark_sent()
    now[0] = 30.0 + 1799.0
    assert not schedule.due()
    now[0] = 30.0 + 1800.0
    assert schedule.due()
