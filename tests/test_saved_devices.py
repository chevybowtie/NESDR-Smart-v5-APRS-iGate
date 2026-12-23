"""Each mode can have its own RTL-SDR saved in the configuration."""

from __future__ import annotations

import argparse
import json
import logging
import stat
import tomllib
from pathlib import Path
from typing import Iterator

import pytest

from neo_adsb.adsb import capture as adsb_capture
from neo_adsb.adsb import diagnostics as adsb_checks
from neo_adsb.commands import listen as adsb_listen
from neo_adsb.commands import setup as adsb_setup
from neo_aprs.commands import diagnostics as aprs_diagnostics
from neo_aprs.commands import listen as aprs_listen
from neo_aprs.commands import setup as aprs_setup
from neo_core import cli
from neo_core import config as config_module
from neo_core.config import StationConfig
from neo_core.radio.device import choose_device
from neo_wspr.commands import diagnostics as wspr_diagnostics
from neo_wspr.wspr import capture as wspr_capture


REAL_SUPPORT_CHECK = adsb_checks._readsb_supports_rtlsdr


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch) -> Iterator[None]:
    for name in ("XDG_DATA_HOME", "XDG_STATE_HOME"):
        monkeypatch.setenv(name, str(tmp_path / name))
    for name in ("NEO_RX_DATA_DIR", "NEO_RX_INSTANCE_ID"):
        monkeypatch.delenv(name, raising=False)
    # Never read this machine's decoder configuration or ask its decoder.
    monkeypatch.setattr(adsb_checks, "READSB_CONFIG", tmp_path / "readsb")
    monkeypatch.setattr(adsb_checks, "_readsb_supports_rtlsdr", lambda: True)
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    yield
    for handler in root.handlers:
        if handler not in handlers:
            handler.close()
    root.handlers, root.level = handlers, level


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "config.toml"


@pytest.fixture
def station(path: Path) -> Path:
    config_module.save_config(
        StationConfig(callsign="N0CALL-10", passcode="12345"), path=path
    )
    (path.parent / "direwolf.conf").write_text("KISSPORT 8001\n", encoding="utf-8")
    return path


def _run(command: str, path: Path, *options: str) -> int:
    return cli.main([*command.split(), "--config", str(path), *options])


# -- Storage ---------------------------------------------------------------------


def test_saving_a_device_needs_no_station_settings(path: Path) -> None:
    config_module.save_device("adsb", "1090-roof", path)

    assert config_module.load_devices(path) == {"adsb": "1090-roof"}
    assert config_module.holds_only_devices(path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_saving_a_device_keeps_every_other_setting(station: Path) -> None:
    text = station.read_text() + "\n[custom]\nkept = true\n"
    station.write_text(text)
    before = tomllib.loads(text)

    config_module.save_device("wspr", "hf", station)
    config_module.save_device("aprs", "vhf", station)

    after = tomllib.loads(station.read_text())
    assert after.pop("devices") == {"wspr": "hf", "aprs": "vhf"}
    assert after == before


def test_saving_station_settings_keeps_the_devices(station: Path) -> None:
    config_module.save_device("adsb", "1090-roof", station)

    config_module.save_config(config_module.load_config(station), path=station)

    assert config_module.load_devices(station) == {"adsb": "1090-roof"}


def test_an_unreadable_file_is_not_overwritten(path: Path) -> None:
    path.write_text("not [valid", encoding="utf-8")

    with pytest.raises(ValueError, match="Cannot read"):
        config_module.save_device("aprs", "1", path)

    assert path.read_text(encoding="utf-8") == "not [valid"


@pytest.mark.parametrize(
    "text",
    ['devices = "1"\n', "[devices]\naprs = true\n", "[devices]\naprs = [1]\n"],
)
def test_malformed_device_settings_are_reported(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")

    with pytest.raises(ValueError, match="devices"):
        config_module.load_devices(path)


def test_indexes_may_be_written_as_numbers(path: Path) -> None:
    path.write_text('[devices]\naprs = 1\nwspr = " "\n', encoding="utf-8")

    assert config_module.load_devices(path) == {"aprs": "1"}


# -- Choosing --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("mode", "requested", "device", "saved", "shared"),
    [
        ("aprs", None, "A", True, ()),
        ("aprs", "B", "B", False, ("wspr", "adsb")),
        ("wspr", None, "B", True, ("adsb",)),
        ("aprs", "C", "C", False, ()),
    ],
)
def test_choose_device(
    path: Path, mode, requested, device, saved: bool, shared
) -> None:
    for name, value in (("aprs", "A"), ("wspr", "B"), ("adsb", "B")):
        config_module.save_device(name, value, path)

    choice = choose_device(mode, requested, path)

    assert (choice.device, choice.saved, choice.shared_with) == (device, saved, shared)
    assert bool(choice.sharing_warning) == bool(shared)


def test_nothing_saved_means_the_first_device(path: Path) -> None:
    choice = choose_device("aprs", None, path)

    assert (choice.device, choice.saved, choice.shared_with) == (None, False, ())


def test_a_named_device_works_despite_an_unreadable_file(path: Path) -> None:
    path.write_text("not [valid", encoding="utf-8")

    assert choose_device("aprs", "1", path).device == "1"
    with pytest.raises(ValueError):
        choose_device("aprs", None, path)


# -- Setup -----------------------------------------------------------------------


def test_adsb_setup_saves_the_device(path: Path, capsys) -> None:
    status = _run("adsb setup", path, "--non-interactive", "--device-id", "1090")

    assert status == 0
    assert config_module.load_devices(path) == {"adsb": "1090"}


def test_adsb_setup_asks_before_saving_when_configured(
    station: Path, monkeypatch, capsys
) -> None:
    monkeypatch.setattr("builtins.input", lambda _prompt: "n")

    assert _run("adsb setup", station, "--device-id", "1090") == 0

    assert config_module.load_devices(station) == {}


@pytest.mark.parametrize("options", [("--non-interactive",), ()])
def test_adsb_setup_saves_for_an_existing_station(
    station: Path, monkeypatch, capsys, options
) -> None:
    monkeypatch.setattr("builtins.input", lambda prompt: "y" if "?" in prompt else "")
    monkeypatch.setattr(adsb_setup, "_report_adsbexchange", lambda: None)

    assert _run("adsb setup", station, "--device-id", "1090", *options) == 0

    assert config_module.load_devices(station) == {"adsb": "1090"}
    assert config_module.load_config(station).callsign == "N0CALL-10"


def test_wspr_setup_saves_the_device(path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(
        wspr_diagnostics, "_find_sdr", lambda _device: ("ok", "mock", {})
    )

    status = _run("wspr setup", path, "--device-id", "hf", "--json")

    assert status == 0
    assert config_module.load_devices(path) == {"wspr": "hf"}
    report = json.loads(capsys.readouterr().out)
    assert report["config"]["status"] == "warning"


def test_setup_fails_if_the_device_cannot_be_saved(path: Path, capsys) -> None:
    path.write_text("not [valid", encoding="utf-8")

    assert _run("wspr setup", path, "--device-id", "hf") == 1
    assert _run("adsb setup", path, "--non-interactive", "--device-id", "1") == 1


@pytest.mark.parametrize(
    ("options", "saved"),
    [
        (("--non-interactive",), {"aprs": "vhf"}),
        (("--non-interactive", "--dry-run"), {}),
    ],
)
def test_aprs_setup_non_interactive(station: Path, options, saved) -> None:
    assert _run("aprs setup", station, "--device-id", "vhf", *options) == 0

    assert config_module.load_devices(station) == saved


@pytest.mark.parametrize(
    ("options", "checked", "saved"),
    [
        (("--device-id", "new"), "new", {"aprs": "new", "adsb": "1090"}),
        ((), "old", {"aprs": "old", "adsb": "1090"}),
    ],
)
def test_aprs_wizard_saves_and_checks_the_device(
    station: Path, monkeypatch, options, checked: str, saved: dict
) -> None:
    config_module.save_device("aprs", "old", station)
    config_module.save_device("adsb", "1090", station)
    devices: list[str | None] = []
    monkeypatch.setattr(
        aprs_setup,
        "_interactive_prompt",
        lambda existing, **_: existing,
    )
    monkeypatch.setattr(aprs_setup, "_prompt_radio_settings", lambda config, *_: config)
    monkeypatch.setattr(aprs_setup, "_maybe_render_direwolf_config", lambda *_: None)
    monkeypatch.setattr(
        aprs_setup,
        "_offer_hardware_validation",
        lambda _config, device: devices.append(device),
    )

    assert _run("aprs setup", station, *options) == 0

    assert devices == [checked]
    assert config_module.load_devices(station) == saved


def test_aprs_reset_says_which_choices_it_removes(
    station: Path, monkeypatch, caplog
) -> None:
    config_module.save_device("adsb", "1090", station)
    monkeypatch.setattr(
        aprs_setup,
        "_interactive_prompt",
        lambda *a, **k: (_ for _ in ()).throw(KeyboardInterrupt()),
    )
    args = cli.build_parser().parse_args(
        ["aprs", "setup", "--reset", "--config", str(station)]
    )
    aprs_setup.logger.addHandler(caplog.handler)
    try:
        aprs_setup.run_setup(args)
    finally:
        aprs_setup.logger.removeHandler(caplog.handler)

    assert "adsb=1090" in caplog.text


# -- Listen ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("options", "device"), [((), "vhf"), (("--device-id", "x"), "x")]
)
def test_aprs_listen_uses_the_saved_device(station: Path, options, device) -> None:
    config_module.save_device("aprs", "vhf", station)
    args = cli.build_parser().parse_args(
        ["aprs", "listen", "--config", str(station), *options]
    )

    settings = aprs_listen._load_listen_settings(args)

    assert settings is not None
    assert settings.device == device


@pytest.mark.parametrize(
    ("options", "device"), [((), "hf"), (("--device-id", "x"), "x")]
)
def test_wspr_listen_uses_the_saved_device(
    path: Path, monkeypatch, options, device
) -> None:
    config_module.save_device("wspr", "hf", path)
    devices: list[str | None] = []

    class Capture:
        unexpected_stop = False

        def __init__(self, **kwargs) -> None:
            devices.append(kwargs["device"])

        def start(self) -> None:
            raise KeyboardInterrupt

        def stop(self) -> None:
            return None

        def is_running(self) -> bool:
            return False

    monkeypatch.setattr(wspr_capture, "WsprCapture", Capture)

    try:
        _run("wspr listen", path, *options)
    except KeyboardInterrupt:
        pass

    assert devices == [device]


def test_wspr_listen_refuses_to_guess(path: Path, monkeypatch) -> None:
    path.write_text("[devices]\nwspr = true\n", encoding="utf-8")
    monkeypatch.setattr(
        wspr_capture, "WsprCapture", lambda **_: pytest.fail("capture was started")
    )

    assert _run("wspr listen", path) == 1


# -- Diagnostics -----------------------------------------------------------------


class FakeRtlSdr:
    @staticmethod
    def get_device_serial_addresses() -> list[str]:
        return ["vhf", "hf"]


@pytest.mark.parametrize(
    ("saved", "status", "code"),
    [
        ({"wspr": "hf"}, "ok", 0),
        ({"wspr": "gone"}, "error", 1),
        ({"wspr": "hf", "aprs": "hf"}, "warning", 0),
        ({}, "ok", 0),
    ],
)
def test_wspr_diagnostics_check_the_device(
    station: Path, monkeypatch, capsys, saved: dict, status: str, code: int
) -> None:
    for mode, device in saved.items():
        config_module.save_device(mode, device, station)
    monkeypatch.setattr(wspr_diagnostics, "_rtlsdr_class", lambda: FakeRtlSdr)

    result = _run("wspr diagnostics", station, "--json")

    report = json.loads(capsys.readouterr().out)
    assert (result, report["sdr"]["status"]) == (code, status)


def test_wspr_diagnostics_without_the_library(monkeypatch) -> None:
    def missing():
        raise ImportError("no pyrtlsdr")

    monkeypatch.setattr(wspr_diagnostics, "_rtlsdr_class", missing)

    assert wspr_diagnostics._find_sdr("hf")[0] == "warning"


@pytest.mark.parametrize(
    ("saved", "status"),
    [
        ({"aprs": "hf"}, "ok"),
        ({"aprs": "gone"}, "error"),
        ({"aprs": "hf", "adsb": "hf"}, "warning"),
    ],
)
def test_aprs_diagnostics_check_the_saved_device(
    path: Path, monkeypatch, saved: dict, status: str
) -> None:
    for mode, device in saved.items():
        config_module.save_device(mode, device, path)
    monkeypatch.setattr(aprs_diagnostics, "_prepare_rtlsdr", lambda: None)
    monkeypatch.setitem(
        __import__("sys").modules, "rtlsdr", argparse.Namespace(RtlSdr=FakeRtlSdr)
    )

    section = aprs_diagnostics._check_chosen_sdr(None, path)

    assert section.status == status
    assert section.details["saved_device"] == saved["aprs"]


def test_aprs_config_check_accepts_a_file_with_only_devices(path: Path) -> None:
    config_module.save_device("adsb", "1090", path)

    section, config = aprs_diagnostics._check_config(path)

    assert (section.status, config) == ("warning", None)


RTL = "--device-type rtlsdr"


@pytest.mark.parametrize(
    ("line", "status", "changed"),
    [
        (f'X="{RTL} --device 1090"', "OK", None),
        (f'X="{RTL} --device=1090 --gain 35"', "OK", None),
        (
            f'X="{RTL} --device 0 --gain 35"',
            "WARNING",
            f'X="{RTL} --device 1090 --gain 35"',
        ),
        (
            f"X=\"{RTL} --device='old' --gain 35\"",
            "WARNING",
            f"X=\"{RTL} --device='1090' --gain 35\"",
        ),
        (f'X="{RTL}"', "WARNING", "Add --device 1090 to RECEIVER_OPTIONS"),
        (
            f'# X="{RTL} --device 1090"\nX="{RTL}"',
            "WARNING",
            "Add --device 1090",
        ),
        ('X="--gain 35"', "WARNING", f"{RTL} --device 1090"),
        ('X="--device 1090"', "WARNING", f"{RTL} --device 1090"),
        (f'# X="{RTL} --device 1090"', "WARNING", f"{RTL} --device 1090"),
        ('X="--device-type modesbeast"', "WARNING", f"{RTL} --device 1090"),
    ],
)
def test_compare_with_readsb(line: str, status: str, changed: str | None) -> None:
    adsb_checks.READSB_CONFIG.write_text(line + "\n", encoding="utf-8")

    result = adsb_checks.check_readsb_device("1090")

    assert result is not None
    assert result.status == status
    if changed:
        assert changed in result.details["hint"]


def test_readsb_naming_no_device_uses_the_first() -> None:
    adsb_checks.READSB_CONFIG.write_text(f'X="{RTL} --gain 35"\n', encoding="utf-8")

    result = adsb_checks.check_readsb_device("0")

    assert result is not None
    assert result.status == "OK"


@pytest.mark.parametrize("line", ['X="--gain 35"', f'X="{RTL} --device 0"'])
def test_a_readsb_that_cannot_open_the_sdr_never_matches(
    monkeypatch, line: str
) -> None:
    monkeypatch.setattr(adsb_checks, "_readsb_supports_rtlsdr", lambda: False)
    adsb_checks.READSB_CONFIG.write_text(line + "\n", encoding="utf-8")

    result = adsb_checks.check_readsb_device("0")

    assert result is not None
    assert result.status == "WARNING"
    assert "RTL-SDR support" in result.details["hint"]


@pytest.mark.parametrize(
    ("line", "supported", "status", "message"),
    [
        (f'X="{RTL} --device 22222222 --gain 35"', True, "OK", "looks good"),
        (f'X="{RTL} --gain 35"', None, "OK", "looks good"),
        (f'X="{RTL} --gain 35"', False, "ERROR", "no RTL-SDR support"),
        ('X="--gain 35"', True, "WARNING", "no --device-type"),
        ('X="--gain 35"', False, "WARNING", "also has no RTL-SDR support"),
        (f'# {RTL}\nX="--gain 35"', True, "WARNING", "no --device-type"),
        ('X="--net-only"', False, "OK", "network only"),
        ('X="--device-type none"', False, "OK", "network only"),
        ('X="--device-type=modesbeast"', False, "OK", "looks good"),
        ('X="--gain auto"', True, "WARNING", "and 1 other issue"),
    ],
)
def test_readsb_config_says_whether_it_can_receive(
    monkeypatch, line: str, supported, status: str, message: str
) -> None:
    monkeypatch.setattr(adsb_checks, "_readsb_supports_rtlsdr", lambda: supported)
    adsb_checks.READSB_CONFIG.write_text(line + "\n", encoding="utf-8")

    result = adsb_checks.check_readsb_config()

    assert result.status == status
    assert message in result.message
    assert ("hint" in result.details) == (status != "OK")


def test_no_readsb_config_means_nothing_to_compare() -> None:
    assert adsb_checks.check_readsb_device("1090") is None


def test_adsb_diagnostics_compare_the_saved_device(
    path: Path, monkeypatch, capsys
) -> None:
    config_module.save_device("adsb", "1090", path)
    config_module.save_device("aprs", "1090", path)
    adsb_checks.READSB_CONFIG.write_text(
        'X="--device-type rtlsdr --device 0"\n', encoding="utf-8"
    )
    commands: list[list[str]] = []

    def run(cmd, **_):
        commands.append(cmd)
        return argparse.Namespace(returncode=0, stdout="", stderr="Found 1 device(s)")

    monkeypatch.setattr(adsb_checks.shutil, "which", lambda name: name)
    monkeypatch.setattr(adsb_checks.subprocess, "run", run)

    _run("adsb diagnostics", path, "--json", "--no-adsbexchange")

    checks = {c["name"]: c for c in json.loads(capsys.readouterr().out)["checks"]}
    assert checks["adsb_device"]["status"] == "WARNING"
    assert checks["device_sharing"]["details"]["shared_with"] == ["aprs"]
    assert ["rtl_test", "-d", "1090", "-t"] in commands


def test_adsb_setup_shows_the_line_to_change(path: Path, capsys) -> None:
    adsb_checks.READSB_CONFIG.write_text(
        'X="--device-type rtlsdr --device 0"\n', encoding="utf-8"
    )

    _run("adsb setup", path, "--non-interactive", "--device-id", "1090")

    assert 'X="--device-type rtlsdr --device 1090"' in capsys.readouterr().out


@pytest.mark.parametrize(
    ("help_text", "supported"),
    [
        (
            "RTL-SDR options:\n use with --device-type rtlsdr\n --device-type=<type>",
            True,
        ),
        ("Beast options, use with --device-type modesbeast:", False),
        ("something else", None),
    ],
)
def test_readsb_support_is_read_from_its_help(
    monkeypatch, help_text: str, supported: bool | None
) -> None:
    commands: list[list[str]] = []

    def run(cmd, **_):
        commands.append(cmd)
        return argparse.Namespace(returncode=0, stdout=help_text, stderr="")

    monkeypatch.setattr(adsb_checks.shutil, "which", lambda name: name)
    monkeypatch.setattr(adsb_checks.subprocess, "run", run)

    assert REAL_SUPPORT_CHECK() is supported
    assert commands == [["readsb", "--help"]]


# -- aircraft.json ---------------------------------------------------------------


def test_listen_never_reads_a_different_file(
    tmp_path: Path, monkeypatch, caplog
) -> None:
    other = tmp_path / "other.json"
    other.write_text('{"aircraft": []}', encoding="utf-8")
    monkeypatch.setattr(adsb_listen, "_find_aircraft_json", lambda: str(other))
    monkeypatch.setattr(
        adsb_capture, "AdsbCapture", lambda **_: pytest.fail("capture was started")
    )
    missing = str(tmp_path / "missing.json")
    adsb_listen.LOG.addHandler(caplog.handler)
    try:
        status = cli.main(["adsb", "listen", "--json-path", missing])
    finally:
        adsb_listen.LOG.removeHandler(caplog.handler)

    assert status == 1
    assert f"aircraft.json not found at {missing}" in caplog.text


def test_listen_detects_the_file_when_none_is_named(monkeypatch) -> None:
    monkeypatch.setattr(adsb_listen, "_find_aircraft_json", lambda: "/found.json")
    args = cli.build_parser().parse_args(["adsb", "listen"])

    assert adsb_listen._resolve_json_path(args, None) == "/found.json"


def test_diagnostics_check_only_the_named_file(tmp_path: Path, monkeypatch) -> None:
    # Pretend that only readsb's usual file exists.
    named = "/run/dump1090-mutability/aircraft.json"
    monkeypatch.setattr(
        Path,
        "exists",
        lambda path: str(path) == "/run/readsb/aircraft.json",
    )

    result = adsb_checks.check_dump1090_json(named)

    assert result.status == "ERROR"
    assert result.details["path"] == named


@pytest.mark.parametrize(
    ("options", "is_index"),
    [
        ("--device 0", True),
        ("--device=1", True),
        ("--device 12345678", False),
        ("--device 1090", False),
        ("--device 0123abcd", False),
        ("--device-type rtlsdr", False),
    ],
)
def test_only_a_short_number_is_called_a_device_index(
    monkeypatch, options: str, is_index: bool
) -> None:
    monkeypatch.setattr(adsb_checks, "_readsb_supports_rtlsdr", lambda: True)
    adsb_checks.READSB_CONFIG.write_text(
        f'X="--device-type rtlsdr {options} --gain 35"\n', encoding="utf-8"
    )

    result = adsb_checks.check_readsb_config()

    assert (
        any("device index" in i for i in result.details.get("issues", [])) == is_index
    )
