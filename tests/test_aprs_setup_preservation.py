"""Tests that APRS setup does not discard or modify settings unexpectedly."""

from __future__ import annotations

from argparse import Namespace
from dataclasses import asdict
from pathlib import Path

import pytest

from neo_aprs.commands import setup
from neo_core import config as config_module
from neo_core.config import StationConfig, load_config, save_config


def _customised_config(**overrides: object) -> StationConfig:
    """A configuration in which every setting differs from its default."""
    values: dict[str, object] = dict(
        callsign="N0CALL-10",
        passcode="12345",
        passcode_in_keyring=False,
        aprs_server="custom.aprs.net",
        aprs_port=10152,
        latitude=30.5,
        longitude=-97.7,
        altitude_m=150.0,
        beacon_comment="custom",
        software_tocall="APNEO1",
        kiss_host="192.0.2.1",
        kiss_port=9001,
        center_frequency_hz=144_800_000.0,
        sample_rate_sps=1_024_000.0,
        gain=40.0,
        ppm_correction=3,
        wspr_enabled=True,
        wspr_auto_upload=True,
        wspr_bands_hz=[14_095_600],
        wspr_capture_duration_s=110,
        wspr_grid="EM10",
        wspr_power_dbm=23,
        wspr_uploader_enabled=True,
        upconverter_enabled=True,
        upconverter_lo_offset_hz=100_000_000,
        mqtt_enabled=True,
        mqtt_host="broker.local",
        mqtt_port=8883,
        mqtt_topic="station/aprs",
    )
    values.update(overrides)
    return StationConfig(**values)  # type: ignore[arg-type]


@pytest.fixture
def keyring_calls(monkeypatch) -> list[str]:
    """Replace the system keyring with a recorder of write operations."""
    calls: list[str] = []
    monkeypatch.setattr(config_module, "keyring_supported", lambda: True)
    monkeypatch.setattr(
        config_module,
        "store_passcode_in_keyring",
        lambda *_: calls.append("store"),
    )
    monkeypatch.setattr(
        config_module,
        "delete_passcode_from_keyring",
        lambda *_: calls.append("delete"),
    )
    monkeypatch.setattr(
        config_module, "_store_passcode_in_keyring", lambda *_: calls.append("store")
    )
    monkeypatch.setattr(
        config_module, "_retrieve_passcode_from_keyring", lambda *_: "12345"
    )
    return calls


def _accept_all_defaults(monkeypatch, *, yes_no: str = "") -> None:
    """Press Enter at every prompt, answering yes/no questions with ``yes_no``."""
    monkeypatch.setattr(
        "builtins.input", lambda prompt: yes_no if "keyring" in prompt else ""
    )
    monkeypatch.setattr(setup, "getpass", lambda _: "")


def _setup_args(config_path: Path, *, reset: bool, dry_run: bool) -> Namespace:
    return Namespace(
        config=str(config_path), reset=reset, non_interactive=False, dry_run=dry_run
    )


def test_rerunning_setup_keeps_every_setting(
    tmp_path: Path, monkeypatch, keyring_calls
) -> None:
    config_path = tmp_path / "config.toml"
    original = _customised_config()
    save_config(original, path=config_path)
    _accept_all_defaults(monkeypatch)
    monkeypatch.setattr(setup, "_maybe_render_direwolf_config", lambda *_: None)
    monkeypatch.setattr(setup, "_offer_hardware_validation", lambda *_: None)

    exit_code = setup.run_setup(_setup_args(config_path, reset=False, dry_run=False))

    assert exit_code == 0
    assert asdict(load_config(config_path)) == asdict(original)


def test_prompt_answers_override_only_what_was_asked(monkeypatch) -> None:
    original = _customised_config()
    monkeypatch.setattr(config_module, "keyring_supported", lambda: False)
    monkeypatch.setattr(
        "builtins.input",
        lambda prompt: "other.aprs.net" if prompt.startswith("APRS-IS server") else "",
    )
    monkeypatch.setattr(setup, "getpass", lambda _: "")

    result = setup._interactive_prompt(original)

    assert asdict(result) == {**asdict(original), "aprs_server": "other.aprs.net"}
    assert original.aprs_server == "custom.aprs.net"


def test_upconverter_is_off_unless_configured(monkeypatch) -> None:
    monkeypatch.setattr(config_module, "keyring_supported", lambda: False)
    answers = {"APRS callsign-SSID": "N0CALL-10"}
    monkeypatch.setattr(
        "builtins.input",
        lambda prompt: next(
            (v for k, v in answers.items() if prompt.startswith(k)), ""
        ),
    )
    monkeypatch.setattr(setup, "getpass", lambda _: "12345")

    result = setup._interactive_prompt(None)

    assert result.upconverter_enabled is False
    assert result.to_dict()["upconverter"]["enabled"] is False


@pytest.mark.parametrize("reset", [True, False])
@pytest.mark.parametrize("in_keyring", [True, False])
@pytest.mark.parametrize("store_answer", ["y", "n"])
def test_dry_run_changes_neither_files_nor_keyring(
    tmp_path: Path,
    monkeypatch,
    keyring_calls,
    reset: bool,
    in_keyring: bool,
    store_answer: str,
) -> None:
    config_path = tmp_path / "config.toml"
    save_config(_customised_config(passcode_in_keyring=in_keyring), path=config_path)
    keyring_calls.clear()
    before = config_path.read_bytes()
    answers = {"APRS callsign-SSID": "N0CALL-10"}
    monkeypatch.setattr(
        "builtins.input",
        lambda prompt: (
            store_answer
            if "keyring" in prompt
            else next((v for k, v in answers.items() if prompt.startswith(k)), "")
        ),
    )
    monkeypatch.setattr(setup, "getpass", lambda _: "12345")

    exit_code = setup.run_setup(_setup_args(config_path, reset=reset, dry_run=True))

    assert exit_code == 0
    assert config_path.read_bytes() == before
    assert list(tmp_path.iterdir()) == [config_path]
    assert keyring_calls == []


def test_dry_run_reset_previews_a_fresh_setup(tmp_path: Path, monkeypatch) -> None:
    config_path = tmp_path / "config.toml"
    save_config(_customised_config(), path=config_path)
    seen: list[StationConfig | None] = []

    def fake_prompt(existing, **_: object) -> StationConfig:
        seen.append(existing)
        return StationConfig(callsign="N0CALL-10", passcode="12345")

    monkeypatch.setattr(setup, "_interactive_prompt", fake_prompt)
    monkeypatch.setattr(setup, "_prompt_radio_settings", lambda config, *_: config)

    setup.run_setup(_setup_args(config_path, reset=True, dry_run=True))

    assert seen == [None]
