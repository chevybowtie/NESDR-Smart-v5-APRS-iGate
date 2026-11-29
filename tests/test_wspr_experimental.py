"""WSPR mode must say that it is experimental."""

from __future__ import annotations

import pytest

from neo_core import cli


@pytest.mark.parametrize(
    ("verb", "handler"),
    [
        ("listen", "neo_wspr.commands.listen.run_listen"),
        ("scan", "neo_wspr.commands.scan.run_scan"),
        ("calibrate", "neo_wspr.commands.calibrate.run_calibrate"),
        ("upload", "neo_wspr.commands.upload.run_upload"),
        ("diagnostics", "neo_wspr.commands.diagnostics.run_diagnostics"),
        ("setup", "neo_wspr.commands.diagnostics.run_diagnostics"),
    ],
)
def test_wspr_commands_warn_on_stderr(
    verb: str, handler: str, tmp_path, monkeypatch, capsys
) -> None:
    monkeypatch.setenv("NEO_RX_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(handler, lambda args: 0)

    assert cli.main(["wspr", verb]) == 0

    captured = capsys.readouterr()
    assert cli.WSPR_EXPERIMENTAL_WARNING in captured.err
    # Machine-readable output goes to stdout and must stay clean.
    assert "experimental" not in captured.out


@pytest.mark.parametrize("argv", [["wspr", "find-devices"], ["adsb", "listen"]])
def test_other_commands_do_not_warn(argv, tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("NEO_RX_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(
        "neo_adsb.commands.find_devices.run_find_devices_cmd", lambda args: 0
    )
    monkeypatch.setattr("neo_adsb.commands.listen.run_listen", lambda args: 0)

    assert cli.main(argv) == 0

    assert "experimental" not in capsys.readouterr().err


@pytest.mark.parametrize("argv", [["--help"], ["wspr", "--help"]])
def test_help_says_experimental(argv, capsys) -> None:
    with pytest.raises(SystemExit):
        cli.main(argv)

    assert "experimental" in capsys.readouterr().out
