"""USB re-enumeration watch for the SDR, and the APRS restart it triggers."""

from __future__ import annotations

import logging
from argparse import Namespace
from pathlib import Path
from queue import Queue
from types import SimpleNamespace

import pytest

from neo_aprs.commands import listen as aprs_listen
from neo_core.radio.usb_watch import UsbDeviceWatch, UsbEvent


def _add(root: Path, port: str, serial: str | None, devnum: int) -> Path:
    entry = root / port
    entry.mkdir()
    if serial is not None:
        (entry / "serial").write_text(f"{serial}\n")
    (entry / "devnum").write_text(f"{devnum}\n")
    return entry


def _remove(entry: Path) -> None:
    for child in entry.iterdir():
        child.unlink()
    entry.rmdir()


def _watch(root: Path, device: int | str | None = "00000001") -> UsbDeviceWatch:
    # An interval of zero lets every poll look at the bus.
    return UsbDeviceWatch(device, root=root, poll_interval_s=0)


def test_an_unchanged_device_reports_nothing(tmp_path: Path) -> None:
    _add(tmp_path, "1-4", "00000001", 10)
    watch = _watch(tmp_path)

    assert watch.arm()
    assert watch.poll() is None
    assert watch.poll() is None


def test_a_device_that_returns_under_a_new_number_is_reported_once(
    tmp_path: Path,
) -> None:
    entry = _add(tmp_path, "1-4", "00000001", 10)
    watch = _watch(tmp_path)
    watch.arm()

    _remove(entry)
    assert watch.poll() is UsbEvent.GONE
    assert watch.poll() is None  # still gone: not reported again

    _add(tmp_path, "1-4", "00000001", 16)
    assert watch.poll() is UsbEvent.REAPPEARED
    assert watch.poll() is None


def test_a_change_straight_to_a_new_number_is_reported(tmp_path: Path) -> None:
    entry = _add(tmp_path, "1-4", "00000001", 10)
    watch = _watch(tmp_path)
    watch.arm()

    (entry / "devnum").write_text("16\n")

    assert watch.poll() is UsbEvent.REAPPEARED


def test_a_device_that_returns_on_another_port_is_reported(tmp_path: Path) -> None:
    entry = _add(tmp_path, "1-4", "00000001", 10)
    watch = _watch(tmp_path)
    watch.arm()

    _remove(entry)
    watch.poll()
    _add(tmp_path, "1-5", "00000001", 10)

    assert watch.poll() is UsbEvent.REAPPEARED


def test_other_devices_changing_are_ignored(tmp_path: Path) -> None:
    _add(tmp_path, "1-4", "00000001", 10)
    other = _add(tmp_path, "1-5", "77771111153705700", 11)
    watch = _watch(tmp_path)
    watch.arm()

    _remove(other)
    _add(tmp_path, "1-5", "77771111153705700", 20)

    assert watch.poll() is None


def test_resync_accepts_the_current_number(tmp_path: Path) -> None:
    entry = _add(tmp_path, "1-4", "00000001", 10)
    watch = _watch(tmp_path)
    watch.arm()

    (entry / "devnum").write_text("16\n")
    watch.resync()  # the caller already restarted the device

    assert watch.poll() is None


def test_resync_while_the_device_is_absent_still_catches_its_return(
    tmp_path: Path,
) -> None:
    entry = _add(tmp_path, "1-4", "00000001", 10)
    watch = _watch(tmp_path)
    watch.arm()

    _remove(entry)
    watch.resync()
    assert watch.poll() is None  # already known to be missing
    _add(tmp_path, "1-4", "00000001", 16)

    assert watch.poll() is UsbEvent.REAPPEARED


def test_a_shared_serial_disables_the_watch(tmp_path: Path) -> None:
    _add(tmp_path, "1-4", "00000001", 10)
    _add(tmp_path, "1-5", "00000001", 11)
    watch = _watch(tmp_path)

    assert not watch.arm()
    assert "share serial" in (watch.disabled_reason or "")
    assert watch.poll() is None


@pytest.mark.parametrize("device", [0, 1, None])
def test_a_device_chosen_by_index_cannot_be_watched(
    tmp_path: Path, device: int | None
) -> None:
    _add(tmp_path, "1-4", "00000001", 10)
    watch = _watch(tmp_path, device)

    assert not watch.arm()
    assert "index" in (watch.disabled_reason or "")


def test_an_unknown_serial_disables_the_watch(tmp_path: Path) -> None:
    _add(tmp_path, "1-4", "99999999", 10)
    watch = _watch(tmp_path)

    assert not watch.arm()
    assert "no USB device" in (watch.disabled_reason or "")


def test_entries_without_a_serial_and_a_missing_bus_are_tolerated(
    tmp_path: Path,
) -> None:
    _add(tmp_path, "usb1", None, 1)
    _add(tmp_path, "1-4", "00000001", 10)
    assert _watch(tmp_path).arm()

    assert not _watch(tmp_path / "does-not-exist").arm()


def test_polls_are_rate_limited(tmp_path: Path) -> None:
    entry = _add(tmp_path, "1-4", "00000001", 10)
    watch = UsbDeviceWatch("00000001", root=tmp_path, poll_interval_s=3600)
    watch.arm()
    assert watch.poll() is None  # the first poll looks, and finds nothing new

    (entry / "devnum").write_text("16\n")

    assert watch.poll() is None  # too soon to look again


# -- The APRS pipeline's response ----------------------------------------------


def _pipeline(tmp_path: Path, monkeypatch) -> aprs_listen._ModemPipeline:
    station = SimpleNamespace(gain=19.7, ppm_correction=-3)
    settings = SimpleNamespace(
        station=station,
        direwolf_conf=tmp_path / "direwolf.conf",
        kiss_port_override=None,
        frequency_hz=144_390_000,
        device="00000001",
    )
    pipeline = aprs_listen._ModemPipeline(
        settings,  # type: ignore[arg-type]
        tmp_path,
        verbose=False,
        stop_event=None,  # type: ignore[arg-type]
    )
    monkeypatch.setattr(pipeline, "close_kiss", lambda: None)
    return pipeline


def test_a_usb_change_restarts_without_using_the_failure_budget(
    tmp_path: Path, monkeypatch, caplog
) -> None:
    pipeline = _pipeline(tmp_path, monkeypatch)
    restarts: list[str] = []
    monkeypatch.setattr(pipeline, "_restart", lambda: restarts.append("x") or True)
    monkeypatch.setattr(pipeline._usb_watch, "poll", lambda: UsbEvent.REAPPEARED)
    assert pipeline.usb_reenumerated()

    with caplog.at_level(logging.WARNING, logger=aprs_listen.logger.name):
        aprs_listen.logger.addHandler(caplog.handler)
        try:
            assert pipeline.restart_after_usb_change()
        finally:
            aprs_listen.logger.removeHandler(caplog.handler)

    assert restarts == ["x"]
    assert pipeline._failures == 0
    assert "came back on the USB bus" in caplog.text


def test_a_failed_usb_restart_falls_back_to_the_failure_budget(
    tmp_path: Path, monkeypatch
) -> None:
    pipeline = _pipeline(tmp_path, monkeypatch)
    monkeypatch.setattr(pipeline, "_restart", lambda: False)
    monkeypatch.setattr(aprs_listen.time, "sleep", lambda s: None)

    assert pipeline.restart_after_usb_change()

    assert pipeline._failures == 1


def test_a_vanished_device_is_logged_but_not_restarted(
    tmp_path: Path, monkeypatch, caplog
) -> None:
    pipeline = _pipeline(tmp_path, monkeypatch)
    monkeypatch.setattr(pipeline._usb_watch, "poll", lambda: UsbEvent.GONE)

    aprs_listen.logger.addHandler(caplog.handler)
    try:
        assert not pipeline.usb_reenumerated()
    finally:
        aprs_listen.logger.removeHandler(caplog.handler)

    assert "dropped off the USB bus" in caplog.text


def test_restarting_resyncs_the_watch(tmp_path: Path, monkeypatch) -> None:
    pipeline = _pipeline(tmp_path, monkeypatch)
    calls: list[str] = []
    monkeypatch.setattr(pipeline, "_tear_down_for_restart", lambda: None)
    monkeypatch.setattr(pipeline._usb_watch, "resync", lambda: calls.append("resync"))

    class NoDevice:
        def __init__(self, config) -> None:
            pass

        def start(self) -> None:
            raise aprs_listen.AudioCaptureError("no device")

    monkeypatch.setattr(aprs_listen, "RtlFmAudioCapture", NoDevice)

    assert not pipeline._restart()

    assert calls == ["resync"]


def test_the_receive_loop_restarts_when_the_device_returns(
    tmp_path: Path, monkeypatch
) -> None:
    import threading

    stop = threading.Event()
    seen: list[str] = []

    class FakePipeline:
        audio_errors: "Queue[Exception]" = Queue()

        def unhealthy(self) -> bool:
            return False

        def usb_reenumerated(self) -> bool:
            return not seen  # reported on the first pass only

        def restart_after_usb_change(self) -> bool:
            seen.append("restart")
            return True

        def read_frame(self, timeout: float):
            stop.set()
            raise TimeoutError

    operator = SimpleNamespace(stop_event=stop, service=lambda errors: None)
    uplink = SimpleNamespace(maintain=lambda: None)

    ok = aprs_listen._receive_frames(
        Namespace(),
        FakePipeline(),  # type: ignore[arg-type]
        uplink,  # type: ignore[arg-type]
        aprs_listen._ListenStats(),
        operator,  # type: ignore[arg-type]
    )

    assert ok
    assert seen == ["restart"]


def test_the_receive_loop_stops_when_the_restart_budget_is_spent(
    tmp_path: Path,
) -> None:
    import threading

    class FakePipeline:
        audio_errors: "Queue[Exception]" = Queue()

        def unhealthy(self) -> bool:
            return False

        def usb_reenumerated(self) -> bool:
            return True

        def restart_after_usb_change(self) -> bool:
            return False

    operator = SimpleNamespace(
        stop_event=threading.Event(), service=lambda errors: None
    )

    ok = aprs_listen._receive_frames(
        Namespace(),
        FakePipeline(),  # type: ignore[arg-type]
        SimpleNamespace(maintain=lambda: None),  # type: ignore[arg-type]
        aprs_listen._ListenStats(),
        operator,  # type: ignore[arg-type]
    )

    assert not ok
