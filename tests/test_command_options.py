"""Every option a command accepts must do something."""

from __future__ import annotations

import argparse
import json
import logging
import subprocess
from pathlib import Path
from typing import Iterator

import pytest

from neo_adsb.adsb import diagnostics as adsb_checks
from neo_aprs.aprs.direwolf_config import set_kiss_port
from neo_aprs.commands import diagnostics as aprs_diagnostics
from neo_aprs.commands import listen as aprs_listen
from neo_aprs.commands import setup as aprs_setup
from neo_core import cli
from neo_core import config as config_module
from neo_core.config import StationConfig
from neo_core.radio.capture import RtlFmAudioCapture, RtlFmConfig
from neo_core.radio.device import find_device_index
from neo_wspr.wspr import capture as wspr_capture

COMMON = {"--instance-id", "--data-dir", "--log-level", "--no-color"}

# What each command accepts, besides the options common to all of them.
OPTIONS = {
    "aprs setup": "--config --device-id --reset --non-interactive --dry-run",
    "aprs listen": "--config --device-id --kiss-host --kiss-port --once "
    "--no-aprsis --frequency-hz --verbose",
    "aprs diagnostics": "--config --device-id --kiss-host --kiss-port --json --verbose",
    "aprs find-devices": "--json",
    "wspr setup": "--config --json",
    "wspr listen": "--config --device-id --band --duration",
    "wspr scan": "--config --json",
    "wspr calibrate": "--config --json --samples",
    "wspr upload": "--config --json --input",
    "wspr diagnostics": "--config --json --band --verbose",
    "wspr find-devices": "--json",
    "adsb setup": "--config --reset --non-interactive",
    "adsb listen": "--config --json-path --poll-interval --quiet",
    "adsb diagnostics": "--device-id --json --json-path --no-adsbexchange --verbose",
    "adsb find-devices": "--json",
}


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch) -> Iterator[None]:
    for name in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME"):
        monkeypatch.setenv(name, str(tmp_path / name))
    for name in ("NEO_RX_DATA_DIR", "NEO_RX_INSTANCE_ID", "NEO_RX_CONFIG_PATH"):
        monkeypatch.delenv(name, raising=False)
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    yield
    for handler in root.handlers:
        if handler not in handlers:
            handler.close()
    root.handlers, root.level = handlers, level


def _leaf_parsers() -> Iterator[tuple[str, argparse.ArgumentParser]]:
    def walk(parser, path):
        nested = [
            action
            for action in parser._actions
            if isinstance(action, argparse._SubParsersAction)
        ]
        if not nested:
            yield " ".join(path), parser
        for action in nested:
            for name, child in action.choices.items():
                yield from walk(child, (*path, name))

    yield from walk(cli.build_parser(), ())


def test_each_command_accepts_exactly_its_options() -> None:
    accepted = {
        name: {a.option_strings[-1] for a in parser._actions} - {"--help"} - COMMON
        for name, parser in _leaf_parsers()
    }

    assert accepted == {name: set(text.split()) for name, text in OPTIONS.items()}


@pytest.mark.parametrize(
    "argv",
    [
        "adsb listen --device-id 1",
        "adsb listen --json",
        "adsb setup --device-id 1",
        "adsb diagnostics --config c.toml",
        "aprs listen --json",
        "aprs setup --json",
        "aprs find-devices --device-id 1",
        "wspr scan --schedule s.toml",
        "wspr scan --device-id 1",
        "wspr listen --json",
        "wspr listen --duration 0",
        "aprs listen --kiss-port 70000",
        "aprs listen --device-id=",
    ],
)
def test_options_that_would_do_nothing_are_rejected(argv: str) -> None:
    with pytest.raises(SystemExit) as excinfo:
        cli.build_parser().parse_args(argv.split())

    assert excinfo.value.code == 2


# -- Device selection ------------------------------------------------------------

SERIALS = ["00000001", "67411606", "AB-roof"]


@pytest.mark.parametrize(
    ("selector", "index"),
    [
        ("0", 0),
        ("2", 2),
        ("67411606", 1),  # a number too large to be an index
        ("00000001", 1),  # reads as index 1, as it does for rtl_fm
        ("AB-roof", 2),
        ("AB", 2),  # prefix
        ("roof", 2),  # suffix
        ("3", None),
        ("missing", None),
    ],
)
def test_find_device_index(selector: str, index: int | None) -> None:
    assert find_device_index(selector, len(SERIALS), lambda: SERIALS) == index


def test_serials_are_not_read_for_an_index() -> None:
    def fail() -> list[str]:
        raise AssertionError("serials were read")

    assert find_device_index("1", 2, fail) == 1


@pytest.mark.parametrize("device", [0, "67411606"])
def test_rtl_fm_is_told_which_device(monkeypatch, device: int | str) -> None:
    commands: list[list[str]] = []

    def popen(cmd, **_):
        commands.append(cmd)
        raise OSError("stop here")

    monkeypatch.setattr("shutil.which", lambda name: name)
    monkeypatch.setattr(subprocess, "Popen", popen)

    with pytest.raises(Exception, match="stop here"):
        RtlFmAudioCapture(RtlFmConfig(frequency_hz=1.0, device=device)).start()

    assert commands[0][1:3] == ["-d", str(device)]


# -- APRS listen -----------------------------------------------------------------


@pytest.fixture
def aprs_config(tmp_path: Path) -> Path:
    path = tmp_path / "config.toml"
    config_module.save_config(
        StationConfig(
            callsign="N0CALL-10",
            passcode="12345",
            kiss_host="192.0.2.1",
            kiss_port=8001,
        ),
        path=path,
    )
    (tmp_path / "direwolf.conf").write_text("KISSPORT 8001\n", encoding="utf-8")
    return path


def _listen_settings(config: Path, *options: str):
    args = cli.build_parser().parse_args(
        ["aprs", "listen", "--config", str(config), *options]
    )
    settings = aprs_listen._load_listen_settings(args)
    assert settings is not None
    return settings


def test_listen_uses_configured_values_without_options(aprs_config: Path) -> None:
    settings = _listen_settings(aprs_config)

    station = settings.station
    assert (station.kiss_host, station.kiss_port) == ("192.0.2.1", 8001)
    assert (settings.device, settings.kiss_port_override) == (None, None)


def test_listen_options_override_the_configuration(
    aprs_config: Path, tmp_path: Path, monkeypatch
) -> None:
    settings = _listen_settings(
        aprs_config,
        "--kiss-host",
        "127.0.0.2",
        "--kiss-port",
        "9001",
        "--device-id",
        "roof",
    )
    commands: list[list[str]] = []
    monkeypatch.setattr(
        aprs_listen.subprocess,
        "Popen",
        lambda cmd, **_: commands.append(cmd),
    )
    pipeline = aprs_listen._ModemPipeline(
        settings,
        tmp_path / "run",
        verbose=False,
        stop_event=None,  # type: ignore[arg-type]
    )

    pipeline._spawn_direwolf()

    station = settings.station
    assert (station.kiss_host, station.kiss_port) == ("127.0.0.2", 9001)
    assert pipeline._rtl_config.device == "roof"
    # Direwolf is made to listen where neo-rx will connect.
    modem_conf = Path(commands[0][2]).read_text(encoding="utf-8")
    assert "KISSPORT 9001" in modem_conf
    assert "KISSPORT 8001" not in modem_conf


@pytest.mark.parametrize(
    "text",
    [
        "MYCALL N0CALL\nKISSPORT 8001\n",
        "kissport 8001\n  KISSPORT 8002 1\nMYCALL N0CALL",
        "MYCALL N0CALL\n\n# KISSPORT in a comment\n",
    ],
)
def test_set_kiss_port_leaves_one_port(text: str) -> None:
    lines = set_kiss_port(text, 9001).splitlines()

    ports = [
        line
        for line in lines
        if line.split()[:1] != [] and line.split()[0].upper() == "KISSPORT"
    ]
    assert ports == ["KISSPORT 0", "KISSPORT 9001"]
    assert "MYCALL N0CALL" in lines


def test_listen_reports_why_the_audio_stopped(
    aprs_config: Path, tmp_path: Path, monkeypatch, caplog
) -> None:
    pipeline = aprs_listen._ModemPipeline(
        _listen_settings(aprs_config),
        tmp_path,
        verbose=False,
        stop_event=None,  # type: ignore[arg-type]
    )
    monkeypatch.setattr(pipeline, "_restart", lambda: True)
    pipeline.audio_errors.put(RuntimeError("No matching devices found."))
    aprs_listen.logger.addHandler(caplog.handler)
    try:
        pipeline.recover("rtl_fm/Direwolf process died")
    finally:
        aprs_listen.logger.removeHandler(caplog.handler)

    assert "Audio pipeline error: No matching devices found." in caplog.text


# -- APRS diagnostics and setup --------------------------------------------------


class FakeRtlSdr:
    """Like the installed pyrtlsdr, this lists serials but has no device count."""

    serials = SERIALS

    @classmethod
    def get_device_serial_addresses(cls) -> list[str]:
        return cls.serials


@pytest.mark.parametrize(
    ("device", "status"),
    [("2", "ok"), ("67411606", "ok"), ("missing", "error")],
)
def test_aprs_diagnostics_check_the_requested_device(
    monkeypatch, device: str, status: str
) -> None:
    monkeypatch.setattr(aprs_diagnostics, "_prepare_rtlsdr", lambda: None)
    monkeypatch.setitem(
        __import__("sys").modules,
        "rtlsdr",
        argparse.Namespace(RtlSdr=FakeRtlSdr),
    )

    section = aprs_diagnostics._check_sdr(device)

    assert section.status == status
    if device == "67411606":
        assert section.details["device_index"] == 1


@pytest.mark.parametrize("with_config", [True, False])
def test_aprs_diagnostics_use_the_kiss_options(
    monkeypatch, aprs_config: Path, tmp_path: Path, capsys, with_config: bool
) -> None:
    probed: list[tuple[str, int]] = []

    def probe(host: str, port: int, timeout: float = 1.0):
        probed.append((host, port))
        return argparse.Namespace(success=True, latency_ms=1.0, error=None)

    monkeypatch.setattr(aprs_diagnostics, "probe_tcp_endpoint", probe)
    monkeypatch.setattr(aprs_diagnostics.shutil, "which", lambda name: name)
    monkeypatch.setattr(
        aprs_diagnostics,
        "_check_sdr",
        lambda *_: aprs_diagnostics.Section("SDR", "ok", "mock", {}),
    )
    config = aprs_config if with_config else tmp_path / "absent.toml"

    cli.main(
        [
            "aprs",
            "diagnostics",
            "--json",
            "--config",
            str(config),
            "--kiss-port",
            "9001",
        ]
    )

    report = json.loads(capsys.readouterr().out)
    expected_host = "192.0.2.1" if with_config else "127.0.0.1"
    assert (expected_host, 9001) in probed
    assert report["direwolf"]["status"] == "ok"


def test_setup_hardware_check_uses_the_device(monkeypatch) -> None:
    commands: list[list[str]] = []

    def run(cmd, **_):
        commands.append(cmd)
        return argparse.Namespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(aprs_setup.shutil, "which", lambda name: name)
    monkeypatch.setattr(aprs_setup.subprocess, "run", run)
    monkeypatch.setattr(
        aprs_setup,
        "probe_tcp_endpoint",
        lambda *a, **k: argparse.Namespace(success=True, latency_ms=1.0, error=None),
    )
    monkeypatch.setattr(aprs_setup, "_report_direwolf_log_summary", lambda: None)
    monkeypatch.setattr(aprs_setup, "_prompt_yes_no", lambda *a, **k: True)
    conf = config_module.get_config_dir() / "direwolf.conf"
    conf.parent.mkdir(parents=True, exist_ok=True)
    conf.write_text("MYCALL N0CALL\n", encoding="utf-8")
    monkeypatch.setattr(
        aprs_setup,
        "_run_direwolf_probe",
        lambda rtl_cmd, *_: commands.append(rtl_cmd),
    )

    aprs_setup._run_hardware_validation(
        StationConfig(callsign="N0CALL-10", passcode="12345"), "67411606"
    )

    rtl_test, rtl_fm = commands[0], commands[-1]
    assert rtl_test == ["rtl_test", "-p", "-d", "67411606"]
    assert rtl_fm[0] == "rtl_fm"
    assert rtl_fm[rtl_fm.index("-d") + 1] == "67411606"


def test_setup_says_when_the_device_is_not_used(
    aprs_config: Path, monkeypatch, caplog
) -> None:
    monkeypatch.setattr(aprs_setup, "_run_non_interactive", lambda _path: 0)
    args = cli.build_parser().parse_args(
        [
            "aprs",
            "setup",
            "--non-interactive",
            "--device-id",
            "1",
            "--config",
            str(aprs_config),
        ]
    )
    caplog.set_level(logging.WARNING, logger=aprs_setup.logger.name)
    aprs_setup.logger.addHandler(caplog.handler)
    try:
        assert aprs_setup.run_setup(args) == 0
    finally:
        aprs_setup.logger.removeHandler(caplog.handler)

    assert "--device-id only applies to the hardware check" in caplog.text


# -- ADS-B diagnostics -----------------------------------------------------------


@pytest.mark.parametrize(
    ("output", "status"),
    [
        ("Found 1 device(s):\n  0: Dongle\n\nNo matching devices found.\n", "ERROR"),
        ("Found 1 device(s):\n  0: Dongle\nUsing device 0: Dongle\n", "OK"),
    ],
)
def test_adsb_diagnostics_check_the_requested_device(
    monkeypatch, capsys, output: str, status: str
) -> None:
    commands: list[list[str]] = []

    def run(cmd, **_):
        commands.append(cmd)
        return argparse.Namespace(returncode=0, stdout="", stderr=output)

    monkeypatch.setattr(adsb_checks.shutil, "which", lambda name: name)
    monkeypatch.setattr(adsb_checks.subprocess, "run", run)

    cli.main(
        [
            "adsb",
            "diagnostics",
            "--json",
            "--no-adsbexchange",
            "--device-id",
            "67411606",
        ]
    )

    checks = json.loads(capsys.readouterr().out)["checks"]
    (sdr,) = [c for c in checks if c["name"] == "rtl_sdr"]
    assert sdr["status"] == status
    assert ["rtl_test", "-d", "67411606", "-t"] in commands


# -- WSPR ------------------------------------------------------------------------


class FakeDriver(FakeRtlSdr):
    opened: list[dict] = []

    def __init__(self, **kwargs: object) -> None:
        FakeDriver.opened.append(kwargs)


@pytest.mark.parametrize(
    ("device", "kwargs"),
    [(None, {}), ("2", {"device_index": 2}), ("67411606", {"device_index": 1})],
)
def test_wspr_opens_the_requested_device(device: str | None, kwargs: dict) -> None:
    FakeDriver.opened = []

    wspr_capture._open_device(FakeDriver, device)

    assert FakeDriver.opened == [kwargs]


def test_wspr_capture_fails_if_the_device_is_missing(
    monkeypatch, tmp_path: Path, caplog
) -> None:
    FakeDriver.opened = []
    monkeypatch.setattr(wspr_capture, "_load_sdr_driver", lambda: FakeDriver)
    capture = wspr_capture.WsprCapture(data_dir=tmp_path, device="missing")

    capture._capture_loop()

    assert capture.unexpected_stop
    assert FakeDriver.opened == []
    assert "RTL-SDR 'missing' not found" in caplog.text


class RunningCapture:
    """Runs until stopped."""

    unexpected_stop = False
    created: list["RunningCapture"] = []

    def __init__(self, **kwargs: object) -> None:
        self.kwargs = kwargs
        self.running = False
        RunningCapture.created.append(self)

    def start(self) -> None:
        self.running = True

    def stop(self) -> None:
        self.running = False

    def is_running(self) -> bool:
        return self.running


@pytest.fixture
def wspr_listener(monkeypatch) -> list[RunningCapture]:
    from neo_wspr.commands import listen

    RunningCapture.created = []
    clock = [1000.0]
    monkeypatch.setattr(wspr_capture, "WsprCapture", RunningCapture)
    monkeypatch.setattr(listen, "start_keyboard_listener", lambda *a, **k: None)
    monkeypatch.setattr(listen.time, "monotonic", lambda: clock[0])

    def sleep(seconds: float) -> None:
        clock[0] += seconds
        assert clock[0] < 1100, "the listener did not stop"

    monkeypatch.setattr(listen.time, "sleep", sleep)
    return RunningCapture.created


def test_wspr_listen_stops_after_the_duration(wspr_listener) -> None:
    assert cli.main(["wspr", "listen", "--duration", "30"]) == 0

    (capture,) = wspr_listener
    assert not capture.running
    from neo_wspr.commands import listen

    assert listen.time.monotonic() == 1030.0


def test_wspr_listen_passes_on_band_and_device(wspr_listener) -> None:
    argv = ["wspr", "listen", "--duration", "1", "--band", "40m"]

    assert cli.main([*argv, "--device-id", "67411606"]) == 0

    (capture,) = wspr_listener
    assert capture.kwargs["bands_hz"] == [7_038_600]
    assert capture.kwargs["device"] == "67411606"


@pytest.mark.parametrize("verb", ["listen", "diagnostics"])
def test_wspr_unknown_band_is_an_error(wspr_listener, capsys, verb: str) -> None:
    assert cli.main(["wspr", verb, "--band", "99m"]) == 1

    assert "Unknown band '99m'" in capsys.readouterr().out
    assert wspr_listener == []


def _write_spots(path: Path, *spots: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(s) + "\n" for s in spots), encoding="utf-8")


def _diagnostics(capsys, *options: str) -> tuple[int, str]:
    status = cli.main(["wspr", "diagnostics", *options])
    return status, capsys.readouterr().out


def test_wspr_diagnostics_band_limits_the_spots(capsys) -> None:
    _write_spots(
        config_module.get_mode_data_dir("wspr") / "wspr_spots.jsonl",
        {"freq_hz": 14_095_700, "dial_freq_hz": 14_095_600},
        {"freq_hz": 7_038_700, "dial_freq_hz": 7_038_600},
        {"freq_hz": 7_038_650, "dial_freq_hz": 7_038_600},
    )

    everything = json.loads(_diagnostics(capsys, "--json")[1])
    one_band = json.loads(_diagnostics(capsys, "--json", "--band", "40m")[1])

    assert (everything["spots_analyzed"], everything["band"]) == (3, None)
    assert (one_band["spots_analyzed"], one_band["band"]) == (2, "40m")


def test_wspr_diagnostics_verbose_shows_details(capsys) -> None:
    quiet = _diagnostics(capsys)[1]
    verbose = _diagnostics(capsys, "--verbose")[1]

    assert "Spots file:" not in quiet
    assert "Spots file:" in verbose
    assert "    path:" in verbose and "    path:" not in quiet


def test_wspr_diagnostics_config(aprs_config: Path, tmp_path: Path, capsys) -> None:
    status, out = _diagnostics(capsys, "--json")
    assert (status, json.loads(out)["config"]["status"]) == (0, "warning")

    status, out = _diagnostics(capsys, "--json", "--config", str(aprs_config))
    report = json.loads(out)["config"]
    assert (status, report["status"]) == (0, "ok")
    assert report["details"]["path"] == str(aprs_config)

    missing = str(tmp_path / "typo.toml")
    status, out = _diagnostics(capsys, "--json", "--config", missing)
    assert (status, json.loads(out)["config"]["status"]) == (1, "error")


def test_wspr_calibrate_json(tmp_path: Path, capsys) -> None:
    spots = tmp_path / "spots.jsonl"
    _write_spots(spots, {"freq_hz": 14_095_700, "snr_db": -10})

    assert cli.main(["wspr", "calibrate", "--json", "--samples", str(spots)]) == 0

    result = json.loads(capsys.readouterr().out)
    assert (result["count"], result["median_observed_freq_hz"]) == (1, 14_095_700)


@pytest.fixture
def uploader(monkeypatch) -> list[Path]:
    from neo_wspr.wspr import uploader as uploader_module

    queues: list[Path] = []

    class FakeUploader:
        def __init__(self, *, queue_path: Path) -> None:
            queues.append(queue_path)

        def drain(self) -> dict:
            return {"attempted": 0, "succeeded": 0, "failed": 0}

    monkeypatch.setattr(uploader_module, "WsprUploader", FakeUploader)
    monkeypatch.setattr(
        config_module,
        "load_config",
        lambda *_: StationConfig(
            callsign="N0CALL", passcode="1", wspr_uploader_enabled=True
        ),
    )
    return queues


def test_wspr_upload_input_selects_the_queue(uploader, tmp_path: Path) -> None:
    queue = tmp_path / "run" / "wspr_upload_queue.jsonl"
    _write_spots(queue)

    assert cli.main(["wspr", "upload", "--input", str(queue.parent)]) == 0

    assert uploader == [queue]


def test_wspr_upload_input_without_a_queue_fails(uploader, tmp_path: Path) -> None:
    assert cli.main(["wspr", "upload", "--input", str(tmp_path)]) == 1

    assert uploader == []
