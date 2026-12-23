"""The APRS setup wizard's SDR steps: finding it, saving it, gain and ppm.

The ``rtl_test`` output here was captured from a real dongle (an RTL2838UHIDIR
with an FC0013 tuner). ``rtl_test -t`` writes all of it to standard error and
exits by itself; ``rtl_test -p`` writes its readings to standard output and
runs until it is interrupted.
"""

from __future__ import annotations

import stat
from pathlib import Path

import pytest

from neo_aprs.commands import setup
from neo_core.config import StationConfig
from neo_core.radio import rtl_test
from neo_core.radio.rtl_test import SdrProbe

PROBE_OUTPUT = """Found 1 device(s):
  0:  Realtek, RTL2838UHIDIR, SN: 00000001

Using device 0: Generic RTL2832U OEM
Found Fitipower FC0013 tuner
Supported gain values (23): -9.9 -7.3 -6.5 -6.3 -6.0 -5.8 -5.4 5.8 6.1 6.3 6.5 6.7 6.8 7.0 7.1 17.9 18.1 18.2 18.4 18.6 18.8 19.1 19.7 
Sampling at 2048000 S/s.
No E4000 tuner found, aborting.
"""

PPM_OUTPUT = """lost at least 76 bytes
real sample rate: 2047825 current PPM: -85 cumulative PPM: -85
real sample rate: 2048036 current PPM: 18 cumulative PPM: -33
real sample rate: 2047994 current PPM: -3 cumulative PPM: -16
"""

_FAKE = """#!/usr/bin/env python3
import signal, sys, time
if "-p" in sys.argv:
    # Like the real one: readings on stdout, runs until it is interrupted.
    signal.signal(signal.SIGINT, lambda *_: (sys.exit(0)))
    for line in {readings!r}:
        print(line, flush=True)
    time.sleep(30)
else:
    sys.stderr.write({probe!r})
"""


def _fake_rtl_test(tmp_path: Path, monkeypatch, readings: list[str]) -> None:
    script = tmp_path / "rtl_test"
    script.write_text(_FAKE.format(readings=readings, probe=PROBE_OUTPUT))
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")


def test_parse_probe_reads_the_device_tuner_and_gains() -> None:
    probe = rtl_test.parse_probe(PROBE_OUTPUT)

    assert probe.serials == ["00000001"]
    assert probe.tuner == "Fitipower FC0013"
    assert probe.gains[0] == -9.9 and probe.gains[-1] == 19.7
    assert len(probe.gains) == 23


def test_parse_cumulative_ppm_takes_the_last_reading() -> None:
    assert rtl_test.parse_cumulative_ppm(PPM_OUTPUT) == (-16, 3)
    assert rtl_test.parse_cumulative_ppm("nothing here") == (None, 0)


def test_probe_sdr_reads_stderr_and_exits_by_itself(tmp_path, monkeypatch) -> None:
    _fake_rtl_test(tmp_path, monkeypatch, [])

    probe = rtl_test.probe_sdr()

    assert probe.problem is None
    assert probe.serials == ["00000001"]


def test_probe_sdr_explains_a_missing_tool(monkeypatch) -> None:
    monkeypatch.setenv("PATH", "/nonexistent")

    assert "not installed" in (rtl_test.probe_sdr().problem or "")


def test_probe_sdr_says_when_no_device_is_found(tmp_path, monkeypatch) -> None:
    script = tmp_path / "rtl_test"
    script.write_text("#!/bin/sh\necho 'No supported devices found.' >&2\nexit 1\n")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")

    assert "no RTL-SDR found" in (rtl_test.probe_sdr().problem or "")


def test_measure_ppm_stops_the_tool_and_returns_the_last_reading(
    tmp_path, monkeypatch
) -> None:
    _fake_rtl_test(tmp_path, monkeypatch, PPM_OUTPUT.splitlines()[1:])

    assert rtl_test.measure_ppm("00000001", seconds=1) == -16


def test_measure_ppm_needs_two_readings(tmp_path, monkeypatch) -> None:
    _fake_rtl_test(tmp_path, monkeypatch, PPM_OUTPUT.splitlines()[1:2])

    assert rtl_test.measure_ppm(None, seconds=1) is None


def test_measure_ppm_without_the_tool_gives_none(monkeypatch) -> None:
    monkeypatch.setenv("PATH", "/nonexistent")

    assert rtl_test.measure_ppm(None, seconds=1) is None


# -- Choosing the device to save ---------------------------------------------------


def _probe(*serials: str | None) -> SdrProbe:
    devices = []
    for index, serial in enumerate(serials):
        name = f"Realtek, Dongle {index}" + (f", SN: {serial}" if serial else "")
        device = {"index": str(index), "name": name}
        if serial:
            device["serial"] = serial
        devices.append(device)
    return SdrProbe(devices=devices)


def test_one_dongle_is_saved_when_the_user_agrees(monkeypatch) -> None:
    monkeypatch.setattr(setup, "_prompt_yes_no", lambda *_a, **_k: True)

    assert setup._choose_device_to_save(_probe("00000001")) == "00000001"


def test_one_dongle_is_not_saved_when_the_user_declines(monkeypatch) -> None:
    monkeypatch.setattr(setup, "_prompt_yes_no", lambda *_a, **_k: False)

    assert setup._choose_device_to_save(_probe("00000001")) is None


def test_nothing_is_saved_when_no_dongle_is_found(caplog) -> None:
    setup.logger.addHandler(caplog.handler)
    try:
        assert setup._choose_device_to_save(SdrProbe(problem="unplugged")) is None
    finally:
        setup.logger.removeHandler(caplog.handler)

    assert "unplugged" in caplog.text


@pytest.mark.parametrize("serials", [("1", "1"), ("1", None)])
def test_nothing_is_saved_when_serials_are_shared_or_missing(
    serials, caplog, monkeypatch
) -> None:
    monkeypatch.setattr(setup, "_prompt_yes_no", lambda *_a, **_k: pytest.fail("asked"))
    setup.logger.addHandler(caplog.handler)
    try:
        assert setup._choose_device_to_save(_probe(*serials)) is None
    finally:
        setup.logger.removeHandler(caplog.handler)

    assert "unique serial" in caplog.text


@pytest.mark.parametrize(
    ("answers", "chosen"),
    [
        (["2"], "B"),
        (
            [
                "",
            ],
            None,
        ),
        (["9", "1"], "A"),
    ],
)
def test_several_dongles_ask_which_one(monkeypatch, answers, chosen) -> None:
    replies = iter(answers)
    monkeypatch.setattr("builtins.input", lambda _prompt: next(replies))

    assert setup._choose_device_to_save(_probe("A", "B")) == chosen


# -- Gain and ppm --------------------------------------------------------------------


def _config(**fields) -> StationConfig:
    return StationConfig(callsign="N0CALL-10", passcode="12345", **fields)


def _answers(monkeypatch, *replies: str) -> list[str]:
    asked: list[str] = []
    queue = iter(replies)

    def reply(prompt: str) -> str:
        asked.append(prompt)
        return next(queue)

    monkeypatch.setattr("builtins.input", reply)
    return asked


def _probe_with_tuner(tuner: str) -> SdrProbe:
    base = _probe("00000001")
    return SdrProbe(devices=base.devices, tuner=tuner, gains=(0.9, 19.7, 7.0))


def test_the_fc0013_tuner_suggests_its_highest_gain(monkeypatch) -> None:
    monkeypatch.setattr(setup, "_prompt_yes_no", lambda *_a, **_k: False)
    asked = _answers(monkeypatch, "", "")

    result = setup._prompt_radio_settings(
        _config(), "00000001", _probe_with_tuner("Fitipower FC0013")
    )

    assert "[19.7]" in asked[0]
    assert result.gain == 19.7
    assert result.ppm_correction is None


def test_other_tuners_default_to_automatic_gain(monkeypatch) -> None:
    monkeypatch.setattr(setup, "_prompt_yes_no", lambda *_a, **_k: False)
    _answers(monkeypatch, "", "")

    result = setup._prompt_radio_settings(
        _config(), None, _probe_with_tuner("Rafael Micro R820T")
    )

    assert result.gain is None


def test_answers_are_saved_and_existing_values_are_the_defaults(monkeypatch) -> None:
    monkeypatch.setattr(setup, "_prompt_yes_no", lambda *_a, **_k: pytest.fail("asked"))
    asked = _answers(monkeypatch, "30.5", "")

    result = setup._prompt_radio_settings(
        _config(gain=12.0, ppm_correction=-3), None, _probe("1")
    )

    assert "[12.0]" in asked[0] and "[-3]" in asked[1]
    assert (result.gain, result.ppm_correction) == (30.5, -3)


def test_a_text_gain_is_kept_without_asking(monkeypatch) -> None:
    asked = _answers(monkeypatch, "")
    monkeypatch.setattr(setup, "_prompt_yes_no", lambda *_a, **_k: False)

    result = setup._prompt_radio_settings(_config(gain="auto"), None, _probe("1"))

    assert result.gain == "auto"
    assert len(asked) == 1  # only the ppm question


def test_measuring_offers_the_result_as_the_ppm_default(monkeypatch) -> None:
    monkeypatch.setattr(setup, "_prompt_yes_no", lambda *_a, **_k: True)
    seen: list[str | None] = []
    monkeypatch.setattr(
        setup, "measure_ppm", lambda device, _seconds: seen.append(device) or -3
    )
    asked = _answers(monkeypatch, "", "")

    result = setup._prompt_radio_settings(_config(), "00000001", _probe("00000001"))

    assert seen == ["00000001"]
    assert "[-3]" in asked[1]
    assert result.ppm_correction == -3


def test_a_failed_measurement_leaves_the_ppm_blank(monkeypatch) -> None:
    monkeypatch.setattr(setup, "_prompt_yes_no", lambda *_a, **_k: True)
    monkeypatch.setattr(setup, "measure_ppm", lambda *_a: None)
    _answers(monkeypatch, "", "")

    assert (
        setup._prompt_radio_settings(_config(), None, _probe("1")).ppm_correction
        is None
    )


def test_no_measurement_is_offered_without_a_dongle(monkeypatch) -> None:
    monkeypatch.setattr(setup, "_prompt_yes_no", lambda *_a, **_k: pytest.fail("asked"))
    _answers(monkeypatch, "", "")

    setup._prompt_radio_settings(_config(), None, SdrProbe(problem="none"))


# -- The wizard as a whole -----------------------------------------------------------


def test_setup_saves_the_only_attached_dongle(tmp_path, monkeypatch) -> None:
    from argparse import Namespace

    from neo_core import config as config_module

    config_path = tmp_path / "config.toml"
    monkeypatch.setattr(setup, "probe_sdr", lambda *_a, **_k: _probe("00000001"))
    monkeypatch.setattr(setup, "_interactive_prompt", lambda *_a, **_k: _config())
    monkeypatch.setattr(setup, "_prompt_yes_no", lambda *_a, **_k: True)
    monkeypatch.setattr(setup, "measure_ppm", lambda *_a: -3)
    _answers(monkeypatch, "19.7", "")
    monkeypatch.setattr(setup, "_maybe_render_direwolf_config", lambda *_: None)
    monkeypatch.setattr(setup, "_offer_hardware_validation", lambda *_: None)
    args = Namespace(
        config=str(config_path),
        reset=False,
        non_interactive=False,
        dry_run=False,
        device_id=None,
    )

    assert setup.run_setup(args) == 0

    assert config_module.load_devices(config_path) == {"aprs": "00000001"}
    saved = config_module.load_config(config_path)
    assert (saved.gain, saved.ppm_correction) == (19.7, -3)


# -- Error paths and wizard behaviour ------------------------------------------------


def test_parse_probe_skips_gain_values_it_cannot_read() -> None:
    probe = rtl_test.parse_probe("Supported gain values (3): 1.5 oops 7.0\n")

    assert probe.gains == (1.5, 7.0)


def test_probe_sdr_reports_a_run_that_does_not_finish(monkeypatch) -> None:
    import subprocess

    monkeypatch.setattr(rtl_test.shutil, "which", lambda _name: "/usr/bin/rtl_test")

    def hang(*_a, **_k):
        raise subprocess.TimeoutExpired("rtl_test", 15)

    monkeypatch.setattr(rtl_test.subprocess, "run", hang)

    assert "did not finish" in (rtl_test.probe_sdr().problem or "")


def test_probe_sdr_reports_a_tool_that_cannot_run(monkeypatch) -> None:
    monkeypatch.setattr(rtl_test.shutil, "which", lambda _name: "/usr/bin/rtl_test")

    def broken(*_a, **_k):
        raise PermissionError("denied")

    monkeypatch.setattr(rtl_test.subprocess, "run", broken)

    assert "could not run" in (rtl_test.probe_sdr().problem or "")


def test_measure_ppm_kills_a_tool_that_ignores_the_interrupt(
    tmp_path, monkeypatch
) -> None:
    script = tmp_path / "rtl_test"
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import signal, time\n"
        "signal.signal(signal.SIGINT, signal.SIG_IGN)\n"
        "print('real sample rate: 1 current PPM: 1 cumulative PPM: 1', flush=True)\n"
        "time.sleep(60)\n"
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    monkeypatch.setattr(rtl_test, "_STOP_GRACE_SECONDS", 1)

    assert rtl_test.measure_ppm(None, seconds=1) is None  # only one reading


def test_interrupting_the_measurement_skips_it(monkeypatch) -> None:
    class Interrupted:
        calls = 0
        killed = False

        def communicate(self, timeout=None):
            self.calls += 1
            if self.calls == 1:
                raise KeyboardInterrupt
            return "", None

        def kill(self) -> None:
            self.killed = True

    process = Interrupted()
    monkeypatch.setattr(rtl_test.subprocess, "Popen", lambda *_a, **_k: process)

    assert rtl_test.measure_ppm(None, seconds=1) is None
    assert process.killed


def test_ppm_answer_must_be_a_whole_number(monkeypatch, caplog) -> None:
    replies = iter(["abc", "-4"])
    prompt = setup._Prompt(None, input_func=lambda _p: next(replies))

    assert prompt.optional_integer("ppm") == -4


def test_a_saved_device_is_used_without_offering_to_save(tmp_path, monkeypatch) -> None:
    from argparse import Namespace

    from neo_core import config as config_module

    config_path = tmp_path / "config.toml"
    config_module.save_config(_config(), path=config_path)
    config_module.save_device("aprs", "55555555", config_path)
    monkeypatch.setattr(setup, "probe_sdr", lambda *_a, **_k: _probe("00000001"))
    monkeypatch.setattr(setup, "_interactive_prompt", lambda *_a, **_k: _config())
    monkeypatch.setattr(setup, "_prompt_yes_no", lambda *_a, **_k: pytest.fail("asked"))
    monkeypatch.setattr(setup, "_prompt_radio_settings", lambda config, *_: config)
    monkeypatch.setattr(setup, "_maybe_render_direwolf_config", lambda *_: None)
    monkeypatch.setattr(setup, "_offer_hardware_validation", lambda *_: None)
    args = Namespace(
        config=str(config_path),
        reset=False,
        non_interactive=False,
        dry_run=False,
        device_id=None,
    )

    assert setup.run_setup(args) == 0

    assert config_module.load_devices(config_path) == {"aprs": "55555555"}


def test_a_dry_run_does_not_offer_to_save_a_device(tmp_path, monkeypatch) -> None:
    from argparse import Namespace

    monkeypatch.setattr(setup, "probe_sdr", lambda *_a, **_k: _probe("00000001"))
    monkeypatch.setattr(setup, "_interactive_prompt", lambda *_a, **_k: _config())
    monkeypatch.setattr(setup, "_prompt_yes_no", lambda *_a, **_k: pytest.fail("asked"))
    monkeypatch.setattr(setup, "_prompt_radio_settings", lambda config, *_: config)
    args = Namespace(
        config=str(tmp_path / "config.toml"),
        reset=False,
        non_interactive=False,
        dry_run=True,
        device_id=None,
    )

    assert setup.run_setup(args) == 0
    assert not (tmp_path / "config.toml").exists()


def test_cancelling_at_the_radio_questions_saves_nothing(tmp_path, monkeypatch) -> None:
    from argparse import Namespace

    monkeypatch.setattr(setup, "_interactive_prompt", lambda *_a, **_k: _config())

    def cancel(*_a):
        raise KeyboardInterrupt

    monkeypatch.setattr(setup, "_prompt_radio_settings", cancel)
    args = Namespace(
        config=str(tmp_path / "config.toml"),
        reset=False,
        non_interactive=False,
        dry_run=False,
        device_id=None,
    )

    assert setup.run_setup(args) == 1
    assert not (tmp_path / "config.toml").exists()
