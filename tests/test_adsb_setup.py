"""The ADS-B setup wizard: prompts, saved device, feeder and MLAT checks."""

from __future__ import annotations

import logging
import subprocess
import sys
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace

import pytest

from neo_adsb.commands import setup


def _args(**options) -> Namespace:
    values = {"non_interactive": False, "reset": False, "config": None}
    values.update(options)
    return Namespace(**values)


def _answers(monkeypatch, *replies: str) -> list[str]:
    """Feed ``input`` the replies in order, and record the prompts shown."""
    prompts: list[str] = []
    remaining = list(replies)

    def fake_input(prompt: str = "") -> str:
        prompts.append(prompt)
        return remaining.pop(0)

    monkeypatch.setattr("builtins.input", fake_input)
    return prompts


@pytest.fixture(autouse=True)
def _quiet_device(monkeypatch):
    """By default, no device is chosen and the feeder is absent."""
    monkeypatch.setattr(
        setup,
        "choose_device",
        lambda mode, requested, cfg: SimpleNamespace(device=None),
    )
    monkeypatch.setattr(setup, "_load_existing", lambda cfg: None)


class _Reporter:
    installed = False
    status = SimpleNamespace(
        feed_service_active=True, mlat_service_active=False, username="feeder1"
    )

    def is_installed(self) -> bool:
        return self.installed

    def get_status(self):
        return self.status


@pytest.fixture
def reporter(monkeypatch):
    from neo_adsb.adsb import reporter as reporter_module

    monkeypatch.setattr(reporter_module, "AdsbExchangeReporter", _Reporter)
    _Reporter.installed = False
    return _Reporter


# -- The wizard ---------------------------------------------------------------


def test_the_wizard_uses_the_default_json_path_on_enter(
    monkeypatch, capsys, reporter
) -> None:
    prompts = _answers(monkeypatch, "")

    assert setup.run_setup(_args()) == 0

    out = capsys.readouterr().out
    assert f"Using JSON path: {setup._DEFAULT_JSON_PATH}" in out
    assert "[" + setup._DEFAULT_JSON_PATH + "]" in prompts[0]
    assert "ADS-B setup complete!" in out
    assert "ADS-B Exchange feedclient is not installed." in out


def test_the_wizard_takes_a_typed_json_path(monkeypatch, capsys, reporter) -> None:
    _answers(monkeypatch, "  /run/readsb/aircraft.json ")

    assert setup.run_setup(_args()) == 0

    assert "Using JSON path: /run/readsb/aircraft.json" in capsys.readouterr().out


def test_the_wizard_offers_the_saved_json_path_as_the_default(
    monkeypatch, capsys, reporter
) -> None:
    saved = SimpleNamespace(adsb_json_path="/data/aircraft.json")
    monkeypatch.setattr(setup, "_load_existing", lambda cfg: saved)
    prompts = _answers(monkeypatch, "y", "")

    setup.run_setup(_args())

    assert "[/data/aircraft.json]" in prompts[1]
    assert "Using JSON path: /data/aircraft.json" in capsys.readouterr().out


def test_declining_to_rerun_setup_changes_nothing(monkeypatch, capsys) -> None:
    monkeypatch.setattr(setup, "_load_existing", lambda cfg: SimpleNamespace())
    _answers(monkeypatch, "n")
    called: list[str] = []
    monkeypatch.setattr(setup, "_apply_device", lambda args: called.append("x") or 0)

    assert setup.run_setup(_args()) == 0

    assert "Setup cancelled." in capsys.readouterr().out
    assert called == []


def test_reset_skips_the_existing_configuration_question(
    monkeypatch, capsys, reporter
) -> None:
    monkeypatch.setattr(setup, "_load_existing", lambda cfg: SimpleNamespace())
    prompts = _answers(monkeypatch, "")

    setup.run_setup(_args(reset=True))

    assert len(prompts) == 1  # only the JSON path


def test_a_device_that_cannot_be_saved_fails_the_wizard(monkeypatch, reporter) -> None:
    monkeypatch.setattr(setup, "save_chosen_device", lambda *a: False)
    _answers(monkeypatch, "")

    assert setup.run_setup(_args(device_id="nope")) == 1


# -- Saving and checking the device -------------------------------------------


def test_apply_device_saves_the_requested_device(monkeypatch) -> None:
    saved: list[tuple] = []
    monkeypatch.setattr(setup, "save_chosen_device", lambda *a: saved.append(a) or True)

    assert setup._apply_device(_args(device_id="67411606", config="c.toml")) == 0

    assert saved == [("adsb", "67411606", "c.toml")]


def test_apply_device_warns_when_the_saved_device_cannot_be_read(
    monkeypatch, caplog
) -> None:
    def broken(mode, requested, cfg):
        raise ValueError("bad [devices] table")

    monkeypatch.setattr(setup, "choose_device", broken)

    with caplog.at_level(logging.WARNING, logger=setup.LOG.name):
        assert setup._apply_device(_args()) == 0

    assert "Cannot read the saved RTL-SDR: bad [devices] table" in caplog.text


def test_apply_device_prints_the_readsb_comparison_and_hint(
    monkeypatch, capsys
) -> None:
    monkeypatch.setattr(
        setup, "choose_device", lambda *a: SimpleNamespace(device="67411606")
    )
    monkeypatch.setattr(
        setup,
        "check_readsb_device",
        lambda device: SimpleNamespace(
            status="WARN",
            message="readsb uses another device",
            details={"hint": "Edit /etc/default/readsb"},
        ),
    )

    setup._apply_device(_args())

    out = capsys.readouterr().out
    assert "readsb uses another device" in out
    assert "Edit /etc/default/readsb" in out


def test_apply_device_stays_quiet_when_readsb_matches(monkeypatch, capsys) -> None:
    monkeypatch.setattr(
        setup, "choose_device", lambda *a: SimpleNamespace(device="67411606")
    )
    monkeypatch.setattr(
        setup,
        "check_readsb_device",
        lambda device: SimpleNamespace(
            status="OK", message="readsb uses this device", details={"hint": "x"}
        ),
    )

    setup._apply_device(_args())

    out = capsys.readouterr().out
    assert "readsb uses this device" in out
    assert "x" not in out.replace("readsb uses this device", "")


def test_load_existing_returns_none_when_loading_fails(monkeypatch) -> None:
    monkeypatch.undo()  # drop the autouse stub for this helper

    def broken(*args):
        raise OSError("unreadable")

    monkeypatch.setattr(setup.config_module, "load_config", broken)

    assert setup._load_existing(None) is None
    assert setup._load_existing("some.toml") is None


def test_load_existing_passes_the_path_through(monkeypatch) -> None:
    monkeypatch.undo()
    seen: list[object] = []
    monkeypatch.setattr(
        setup.config_module, "load_config", lambda *a: seen.append(a) or "cfg"
    )

    assert setup._load_existing("some.toml") == "cfg"
    assert setup._load_existing(None) == "cfg"
    assert seen == [("some.toml",), ()]


# -- The ADS-B Exchange feeder --------------------------------------------------


def test_an_installed_feeder_shows_its_services(monkeypatch, capsys, reporter) -> None:
    reporter.installed = True
    monkeypatch.setattr(setup, "_check_mlat_environment", lambda: None)

    setup._report_adsbexchange()

    out = capsys.readouterr().out
    assert "feedclient is installed" in out
    assert "Feed service: active" in out
    assert "MLAT service: inactive" in out
    assert "Username: feeder1" in out


def test_a_feeder_without_a_username_omits_the_line(capsys) -> None:
    setup._print_feeder_status(
        SimpleNamespace(feed_service_active=False, mlat_service_active=False)
    )

    out = capsys.readouterr().out
    assert "Feed service: inactive" in out
    assert "Username" not in out


def test_a_missing_reporter_module_is_skipped(monkeypatch, capsys) -> None:
    monkeypatch.setitem(sys.modules, "neo_adsb.adsb.reporter", None)

    setup._report_adsbexchange()

    assert "Reporter module unavailable" in capsys.readouterr().out


@pytest.mark.parametrize("version", [(3, 11), (3, 13)])
def test_install_help_mentions_python_only_on_newer_versions(
    monkeypatch, capsys, version
) -> None:
    monkeypatch.setattr(setup.sys, "version_info", version + (0, "final", 0))

    setup._print_install_help()

    out = capsys.readouterr().out
    assert "adsbexchange.com/feed.sh" in out
    assert ("MLAT requires Python 3.11" in out) is (version >= (3, 12))


# -- The MLAT environment ---------------------------------------------------------


def _fake_run(responses: dict[str, tuple[int, str]]):
    def run(command, **kwargs):
        if command[1:] == ["--version"]:
            code, out = responses["version"]
        else:
            module = command[-1].split()[-1]
            code, out = responses[module], ""
        return subprocess.CompletedProcess(command, code, stdout=out)

    return run


def _venv(monkeypatch, tmp_path: Path) -> None:
    python = tmp_path / "venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text("")
    monkeypatch.setattr(setup, "_ADSBX_DIR", str(tmp_path))


def test_no_mlat_venv_means_nothing_to_check(monkeypatch, tmp_path, capsys) -> None:
    monkeypatch.setattr(setup, "_ADSBX_DIR", str(tmp_path))

    setup._check_mlat_environment()

    assert capsys.readouterr().out == ""


def test_a_venv_with_asyncore_is_fine(monkeypatch, tmp_path, capsys) -> None:
    _venv(monkeypatch, tmp_path)
    monkeypatch.setattr(
        setup.subprocess,
        "run",
        _fake_run({"version": (0, "Python 3.13.5"), "asyncore": 0, "pyasyncore": 1}),
    )

    setup._check_mlat_environment()

    assert capsys.readouterr().out == ""


def test_a_venv_without_asyncore_gets_the_fix(monkeypatch, tmp_path, capsys) -> None:
    _venv(monkeypatch, tmp_path)
    monkeypatch.setattr(
        setup.subprocess,
        "run",
        _fake_run({"version": (0, "Python 3.13.5"), "asyncore": 1, "pyasyncore": 1}),
    )

    setup._check_mlat_environment()

    out = capsys.readouterr().out
    assert "MLAT venv uses Python 3.13.5" in out
    assert "pip install pyasyncore" in out
    assert "python3.11 -m venv" in out


def test_an_unknown_venv_version_is_reported_as_unknown(
    monkeypatch, tmp_path, capsys
) -> None:
    _venv(monkeypatch, tmp_path)
    monkeypatch.setattr(
        setup.subprocess,
        "run",
        _fake_run({"version": (1, ""), "asyncore": 1, "pyasyncore": 1}),
    )

    setup._check_mlat_environment()

    out = capsys.readouterr().out
    assert "MLAT venv uses unknown" in out
    assert "pip install pyasyncore" not in out  # no advice without a version


def test_a_failing_venv_probe_is_ignored(monkeypatch, tmp_path, capsys) -> None:
    _venv(monkeypatch, tmp_path)

    def boom(*args, **kwargs):
        raise subprocess.TimeoutExpired("python", 5)

    monkeypatch.setattr(setup.subprocess, "run", boom)

    setup._check_mlat_environment()

    assert capsys.readouterr().out == ""


def test_can_import_reflects_the_exit_status(monkeypatch) -> None:
    monkeypatch.setattr(
        setup.subprocess,
        "run",
        lambda command, **kw: subprocess.CompletedProcess(command, 0),
    )
    assert setup._can_import(Path("/x/python"), "asyncore")

    monkeypatch.setattr(
        setup.subprocess,
        "run",
        lambda command, **kw: subprocess.CompletedProcess(command, 1),
    )
    assert not setup._can_import(Path("/x/python"), "asyncore")


# -- Defaults ---------------------------------------------------------------------


def test_the_saved_defaults_are_described(capsys) -> None:
    setup._save_adsb_defaults(None)

    out = capsys.readouterr().out
    assert "Default ADS-B configuration:" in out
    assert f"JSON path: {setup._DEFAULT_JSON_PATH}" in out
    assert "neo-rx adsb diagnostics" in out
