"""Tests for aircraft that the decoder reports as being on the ground."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from neo_adsb.adsb.capture import AdsbCapture, Dump1090Client
from neo_adsb.commands import listen


def _write_aircraft(path: Path, *records: dict) -> Path:
    path.write_text(json.dumps({"aircraft": list(records)}), encoding="utf-8")
    return path


def test_ground_aircraft_does_not_drop_the_update(tmp_path: Path) -> None:
    source = _write_aircraft(
        tmp_path / "aircraft.json",
        {"hex": "aaa111", "alt_baro": 30000},
        {"hex": "bbb222", "alt_baro": "ground"},
        {"hex": "ccc333", "alt_baro": 1200},
    )
    client = Dump1090Client(source)

    aircraft = client.poll()

    assert [(a.hex_id, a.altitude_ft, a.on_ground) for a in aircraft] == [
        ("AAA111", 30000, False),
        ("BBB222", None, True),
        ("CCC333", 1200, False),
    ]
    assert client.get_stats().max_altitude_ft == 30000


@pytest.mark.parametrize(
    ("record", "altitude", "on_ground"),
    [
        ({"alt_geom": 5100, "alt_baro": 5000}, 5100, False),
        ({"alt_baro": 5000}, 5000, False),
        # Sea level is an altitude, not a missing value.
        ({"alt_geom": 0, "alt_baro": 25}, 0, False),
        ({"alt_baro": 0}, 0, False),
        ({"alt_geom": 75, "alt_baro": "ground"}, 75, True),
        ({"alt_baro": "ground"}, None, True),
        ({"alt_baro": "unexpected"}, None, False),
        ({"alt_geom": None}, None, False),
        ({}, None, False),
    ],
)
def test_altitude_parsing(
    tmp_path: Path, record: dict, altitude: int | None, on_ground: bool
) -> None:
    source = _write_aircraft(tmp_path / "a.json", {"hex": "abc", **record})

    (aircraft,) = Dump1090Client(source).poll()

    assert (aircraft.altitude_ft, aircraft.on_ground) == (altitude, on_ground)


def test_aircraft_leaves_the_ground(tmp_path: Path) -> None:
    source = tmp_path / "a.json"
    client = Dump1090Client(source)
    _write_aircraft(source, {"hex": "abc", "alt_baro": "ground"})
    client.poll()
    _write_aircraft(source, {"hex": "abc", "alt_baro": 900})

    (aircraft,) = client.poll()

    assert (aircraft.altitude_ft, aircraft.on_ground) == (900, False)


def test_ground_state_is_logged_and_displayed(tmp_path: Path, capsys) -> None:
    source = _write_aircraft(
        tmp_path / "a.json",
        {"hex": "aaa111", "alt_baro": "ground"},
        {"hex": "bbb222", "alt_baro": 0},
    )
    capture = AdsbCapture(json_path=source, data_dir=tmp_path / "data")
    aircraft = capture.get_client().poll()

    capture._log_aircraft(aircraft)
    listen._display_aircraft(aircraft)

    logged = [
        json.loads(line)
        for line in (tmp_path / "data" / "adsb_aircraft.jsonl").read_text().splitlines()
    ]
    assert [(r["altitude_ft"], r["on_ground"]) for r in logged] == [
        (None, True),
        (0, False),
    ]
    rows = {
        line.split()[0]: line.split()[1:]
        for line in capsys.readouterr().out.splitlines()
        if line.startswith(("AAA111", "BBB222"))
    }
    assert rows == {"AAA111": ["ground"], "BBB222": ["0"]}
