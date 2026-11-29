"""What commands write to standard output: clean JSON, and colour only if wanted."""

from __future__ import annotations

import json
import logging
import sys
from argparse import Namespace
from pathlib import Path
from typing import Iterator

import pytest

from neo_adsb.adsb import diagnostics as adsb_checks
from neo_adsb.commands import diagnostics as adsb_diagnostics
from neo_core import cli

_HANDLERS = {
    ("aprs", "diagnostics"): "neo_aprs.commands.diagnostics.run_diagnostics",
    ("wspr", "setup"): "neo_wspr.commands.diagnostics.run_diagnostics",
    ("wspr", "scan"): "neo_wspr.commands.scan.run_scan",
    ("wspr", "upload"): "neo_wspr.commands.upload.run_upload",
    ("wspr", "calibrate"): "neo_wspr.commands.calibrate.run_calibrate",
    ("wspr", "diagnostics"): "neo_wspr.commands.diagnostics.run_diagnostics",
    ("adsb", "diagnostics"): "neo_adsb.commands.diagnostics.run_diagnostics_cmd",
    ("aprs", "find-devices"): "neo_adsb.commands.find_devices.run_find_devices_cmd",
    ("wspr", "find-devices"): "neo_adsb.commands.find_devices.run_find_devices_cmd",
    ("adsb", "find-devices"): "neo_adsb.commands.find_devices.run_find_devices_cmd",
}


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch) -> Iterator[None]:
    for name in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME"):
        monkeypatch.setenv(name, str(tmp_path / name))
    for name in ("NEO_RX_DATA_DIR", "NEO_RX_INSTANCE_ID", "NEO_RX_LOG_LEVEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("NO_COLOR", raising=False)
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    yield
    for handler in root.handlers:
        if handler not in handlers:
            handler.close()
    root.handlers, root.level = handlers, level


def _logging_command(args) -> int:
    logging.getLogger("test").info("PROGRESS-MESSAGE")
    logging.getLogger("test").warning("WARNING-MESSAGE")
    print(json.dumps({"ok": True}))
    return 0


def _commands_accepting_json() -> set[tuple[str, str]]:
    found = set()
    for command in cli._COMMANDS:
        try:
            cli.build_parser().parse_args([*command, "--json"])
        except SystemExit:
            continue
        found.add(command)
    return found


def test_every_json_command_is_covered() -> None:
    assert set(_HANDLERS) == _commands_accepting_json()


@pytest.mark.parametrize("command", sorted(_HANDLERS), ids=" ".join)
def test_json_goes_to_stdout_and_logs_to_stderr(
    command: tuple[str, str], monkeypatch, capsys
) -> None:
    monkeypatch.setattr(_HANDLERS[command], _logging_command)

    assert cli.main([*command, "--json"]) == 0

    captured = capsys.readouterr()
    assert json.loads(captured.out) == {"ok": True}
    assert "PROGRESS-MESSAGE" in captured.err
    assert "WARNING-MESSAGE" in captured.err


@pytest.mark.parametrize("argv", [["adsb", "diagnostics"], ["adsb", "listen"]])
def test_logs_stay_on_stdout_otherwise(argv, monkeypatch, capsys) -> None:
    monkeypatch.setattr(
        "neo_adsb.commands.diagnostics.run_diagnostics_cmd", _logging_command
    )
    monkeypatch.setattr("neo_adsb.commands.listen.run_listen", _logging_command)

    cli.main(argv)

    assert "PROGRESS-MESSAGE" in capsys.readouterr().out


def _report(**_: object) -> adsb_checks.DiagnosticsReport:
    return adsb_checks.DiagnosticsReport(
        checks=[
            adsb_checks.DiagnosticResult("one", "OK", "fine"),
            adsb_checks.DiagnosticResult("two", "WARNING", "hmm"),
            adsb_checks.DiagnosticResult("three", "ERROR", "bad"),
        ]
    )


def test_real_adsb_diagnostics_json_is_parseable(monkeypatch, capsys) -> None:
    monkeypatch.setattr(adsb_diagnostics, "run_diagnostics", _report)

    cli.main(["adsb", "diagnostics", "--json"])

    captured = capsys.readouterr()
    assert json.loads(captured.out)["status"] == "ERROR"
    assert "Running ADS-B diagnostics" in captured.err


def test_real_wspr_diagnostics_json_is_parseable(capsys) -> None:
    cli.main(["wspr", "diagnostics", "--json"])

    captured = capsys.readouterr()
    assert "upconverter_hint" in json.loads(captured.out)
    assert "Requested WSPR diagnostics" in captured.err


def test_find_devices_json_errors_do_not_reach_stdout(monkeypatch, capsys) -> None:
    monkeypatch.setattr(
        "neo_adsb.commands.find_devices.shutil.which", lambda name: None
    )

    assert cli.main(["adsb", "find-devices", "--json"]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "rtl_test not found" in captured.err


def test_find_devices_errors_stay_on_stdout_without_json(monkeypatch, capsys) -> None:
    monkeypatch.setattr(
        "neo_adsb.commands.find_devices.shutil.which", lambda name: None
    )

    assert cli.main(["adsb", "find-devices"]) == 1

    assert "rtl_test not found" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("terminal", "no_color_option", "no_color_env", "coloured"),
    [
        (True, False, None, True),
        (True, True, None, False),
        (True, False, "1", False),
        (False, False, None, False),
        (False, True, "1", False),
    ],
)
def test_adsb_diagnostics_colour(
    terminal: bool,
    no_color_option: bool,
    no_color_env: str | None,
    coloured: bool,
    monkeypatch,
    capsys,
) -> None:
    monkeypatch.setattr(adsb_diagnostics, "run_diagnostics", _report)
    if no_color_env:
        monkeypatch.setenv("NO_COLOR", no_color_env)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: terminal)

    adsb_diagnostics.run_diagnostics_cmd(Namespace(no_color=no_color_option))

    output = capsys.readouterr().out
    assert ("\x1b[" in output) is coloured
    for status in ("OK", "WARNING", "ERROR"):
        assert status in output
