"""Commands that read tool output must survive text that is not UTF-8.

A dongle with a damaged EEPROM makes ``rtl_test`` print garbage for its
manufacturer and product names. Decoding that strictly crashed the command.
"""

from __future__ import annotations

import argparse
import re
import stat
from pathlib import Path

import pytest

from neo_adsb.commands import find_devices

# "Found 1 device(s):" then a device line whose strings are not valid UTF-8,
# the way a damaged EEPROM shows up.
_FAKE_RTL_TEST = """#!/usr/bin/env python3
import sys
sys.stderr.buffer.write(b"Found 1 device(s):\\n  0:  \\x84\\xff9\\x80, <uT, SN: 00000001\\n")
sys.exit(0)
"""


@pytest.fixture
def fake_rtl_test(tmp_path: Path, monkeypatch) -> Path:
    script = tmp_path / "rtl_test"
    script.write_text(_FAKE_RTL_TEST)
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    return script


def test_find_devices_survives_garbled_device_strings(
    fake_rtl_test: Path, capsys
) -> None:
    result = find_devices.run_find_devices_cmd(argparse.Namespace(json=False))

    out = capsys.readouterr().out
    assert result == 0
    assert "Found 1 RTL-SDR device(s)" in out
    assert "--device=00000001" in out


def test_find_devices_json_survives_garbled_device_strings(
    fake_rtl_test: Path, capsys
) -> None:
    result = find_devices.run_find_devices_cmd(argparse.Namespace(json=True))

    assert result == 0
    assert '"serial": "00000001"' in capsys.readouterr().out


def test_every_text_mode_subprocess_call_tolerates_bad_bytes() -> None:
    """A call that decodes output as text must say how to treat bad bytes."""
    src = Path(__file__).resolve().parent.parent / "src"
    missing = []
    for path in src.rglob("*.py"):
        text = path.read_text()
        for match in re.finditer(r"subprocess\.(?:run|Popen)\(", text):
            depth, i = 0, match.end() - 1
            while True:
                depth += text[i] == "("
                depth -= text[i] == ")"
                if depth == 0:
                    break
                i += 1
            call = text[match.start() : i + 1]
            if "text=True" in call and "errors=" not in call:
                missing.append(f"{path.relative_to(src)}: {call[:60]!r}")
    assert missing == []
