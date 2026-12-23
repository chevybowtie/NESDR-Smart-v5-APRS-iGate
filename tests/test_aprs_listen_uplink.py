"""Tests for what the APRS listener sends to APRS-IS, and how it keeps the link."""

from __future__ import annotations

import io
import logging
import signal
import threading
from argparse import Namespace
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from neo_aprs.aprs.aprsis_client import APRSISClientError
from neo_aprs.aprs.beacon import BeaconSchedule
from neo_aprs.aprs.direwolf_config import disable_igate
from neo_aprs.aprs.kiss_client import KISSCommand, KISSFrame
from neo_aprs.commands import listen
from neo_aprs.commands.setup import _load_direwolf_template
from neo_core.config import StationConfig

DIREWOLF_CONF = """\
MYCALL N0CALL-10
IGSERVER noam.aprs2.net 14580
IGLOGIN N0CALL-10 s3cret
PBEACON sendto=IG delay=00:30 every=30 symbol=I# \\
\tlat=10.0 long=10.0 \\
\tcomment="test"
KISSPORT 8001
"""


@dataclass
class ListenerHarness:
    """Records what the listener did with its fake radio, modem, and server."""

    config_dir: Path
    station: StationConfig
    frames: list[bytes] = field(default_factory=list)
    sent: list[bytes] = field(default_factory=list)
    direwolf_configs: list[tuple[Path, str]] = field(default_factory=list)
    connections: int = 0
    # Errors to raise, in order, from successive link checks or sends.
    link_errors: list[str] = field(default_factory=list)
    send_errors: list[str] = field(default_factory=list)
    closes: int = 0

    def run(self, *, no_aprsis: bool = False, once: bool = True) -> int:
        return listen.run_listen(
            Namespace(
                config=str(self.config_dir / "config.toml"),
                no_aprsis=no_aprsis,
                once=once,
            )
        )


@pytest.fixture
def harness(tmp_path, monkeypatch) -> ListenerHarness:
    state = ListenerHarness(
        config_dir=tmp_path,
        station=StationConfig(callsign="N0CALL-10", passcode="s3cret"),
    )
    (tmp_path / "direwolf.conf").write_text(DIREWOLF_CONF, encoding="utf-8")

    class FakeCapture:
        def __init__(self, *_: object) -> None:
            pass

        def start(self) -> None:
            pass

        def read(self, num_bytes: int) -> bytes:
            return b"\x00" * num_bytes

        def stop(self) -> None:
            pass

    class FakeDirewolf:
        pid = 1234

        def __init__(self, command: list[str], **_: object) -> None:
            config = Path(command[command.index("-c") + 1])
            state.direwolf_configs.append((config, config.read_text(encoding="utf-8")))
            self.stdin = io.BytesIO()
            self.stdout = None

        def poll(self) -> None:
            return None

        def terminate(self) -> None:
            pass

        def wait(self, timeout: float | None = None) -> int:
            return 0

    class FakeKISSClient:
        def __init__(self, *_: object) -> None:
            self._pending = list(state.frames)

        def connect(self) -> None:
            pass

        def read_frame(self, timeout: float | None = None) -> KISSFrame:
            if not self._pending:
                raise KeyboardInterrupt
            return KISSFrame(0, KISSCommand.DATA, self._pending.pop(0))

        def close(self) -> None:
            pass

    class FakeAPRSClient:
        def __init__(self, *_: object) -> None:
            pass

        def connect(self) -> None:
            state.connections += 1

        def check_connection(self) -> None:
            if state.link_errors:
                raise APRSISClientError(state.link_errors.pop(0))

        def send_packet(self, packet: bytes) -> None:
            if state.send_errors:
                raise APRSISClientError(state.send_errors.pop(0))
            state.sent.append(packet)

        def close(self) -> None:
            state.closes += 1

    monkeypatch.setattr(listen.config_module, "load_config", lambda *_: state.station)
    monkeypatch.setattr(listen.config_module, "get_data_dir", lambda: tmp_path)
    monkeypatch.setattr(signal, "signal", lambda *_: None)
    monkeypatch.setattr(listen, "start_keyboard_listener", lambda *a, **k: None)
    monkeypatch.setattr(listen, "RtlFmAudioCapture", FakeCapture)
    monkeypatch.setattr(listen.subprocess, "Popen", FakeDirewolf)
    monkeypatch.setattr(listen, "KISSClient", FakeKISSClient)
    monkeypatch.setattr(listen, "APRSISClient", FakeAPRSClient)
    # The fake frames are already TNC2 lines, so skip AX.25 decoding.
    monkeypatch.setattr(listen, "kiss_payload_to_tnc2", lambda payload: payload)
    return state


@pytest.mark.parametrize(
    "packet",
    [
        b"W1AW>APRS,NOGATE:>x",
        b"W1AW>APRS,RFONLY:>x",
        b"W1AW>APRS,TCPIP*:>x",
        b"W1AW>APRS:}K1ABC>APRS,TCPIP,W1AW*:>x",
        b"W1AW>APRS:?APRS?",
    ],
)
def test_listener_does_not_forward_blocked_packets(
    harness: ListenerHarness, caplog, packet: bytes
) -> None:
    caplog.set_level(logging.INFO, logger=listen.__name__)
    harness.frames = [packet]

    assert harness.run(no_aprsis=False) == 0

    assert harness.sent == []
    assert "not forwarded to APRS-IS" in caplog.text
    assert "APRS-IS ok=0, failed=0, filtered=1" in caplog.text


def test_listener_forwards_unwrapped_third_party_packet(
    harness: ListenerHarness,
) -> None:
    harness.frames = [b"W1AW>APRS,WIDE1-1*:}K1ABC>APRS:>relayed"]

    assert harness.run(no_aprsis=False) == 0

    assert harness.sent == [b"K1ABC>APRS,qAO,N0CALL-10:>relayed"]


@pytest.mark.parametrize("no_aprsis", [True, False])
def test_direwolf_never_gets_aprs_is_settings(
    harness: ListenerHarness, no_aprsis: bool
) -> None:
    harness.frames = [b"W1AW>APRS:>x"]

    assert harness.run(no_aprsis=no_aprsis) == 0

    path, text = harness.direwolf_configs[0]
    assert path != harness.config_dir / "direwolf.conf"
    assert text == "MYCALL N0CALL-10\nKISSPORT 8001\n"
    # The generated copy is temporary and the user's file is untouched.
    assert not path.exists()
    original = harness.config_dir / "direwolf.conf"
    assert original.read_text(encoding="utf-8") == DIREWOLF_CONF


@pytest.mark.parametrize("has_keyboard", [True, False])
def test_key_hint_is_logged_only_when_keys_are_read(
    harness: ListenerHarness, monkeypatch, caplog, has_keyboard: bool
) -> None:
    caplog.set_level(logging.INFO, logger=listen.__name__)
    if has_keyboard:
        thread = threading.Thread(target=lambda: None)
        thread.start()
        monkeypatch.setattr(listen, "start_keyboard_listener", lambda *a, **k: thread)
    harness.frames = [b"W1AW>APRS:>x"]

    assert harness.run(no_aprsis=False) == 0

    assert ("Press `s`" in caplog.text) is has_keyboard


def test_receive_only_run_sends_nothing(harness: ListenerHarness) -> None:
    harness.frames = [b"W1AW>APRS:>x"]

    assert harness.run(no_aprsis=True) == 0

    assert harness.sent == []


@pytest.mark.parametrize("no_aprsis", [True, False])
def test_run_aborts_if_modem_only_config_cannot_be_made(
    harness: ListenerHarness, monkeypatch, no_aprsis: bool
) -> None:
    def fail(*_: object, **__: object) -> Path:
        raise OSError("disk full")

    monkeypatch.setattr(listen, "write_modem_only_config", fail)

    assert harness.run(no_aprsis=no_aprsis) == 1

    # Falling back to the original config would let Direwolf upload.
    assert harness.direwolf_configs == []


def _locate(harness: ListenerHarness, monkeypatch, *, delay: float = 0.0) -> bytes:
    """Give the station a position and return the beacon it should send."""
    harness.station.latitude = 30.5
    harness.station.longitude = -97.75
    harness.station.beacon_comment = "test station"
    monkeypatch.setattr(
        listen, "BeaconSchedule", lambda: BeaconSchedule(initial_delay=delay)
    )
    return b"N0CALL-10>APNEO1,TCPIP*:!3030.00NI09745.00W#test station"


def test_listener_sends_its_own_position_beacon(
    harness: ListenerHarness, monkeypatch
) -> None:
    beacon = _locate(harness, monkeypatch)
    harness.frames = [b"W1AW>APRS:>x", b"W1AW>APRS:>y"]

    assert harness.run(once=False) == 0

    # Once per interval, not once per loop iteration.
    assert harness.sent == [
        beacon,
        b"W1AW>APRS,qAO,N0CALL-10:>x",
        b"W1AW>APRS,qAO,N0CALL-10:>y",
    ]


def test_listener_waits_for_the_initial_beacon_delay(
    harness: ListenerHarness, monkeypatch
) -> None:
    _locate(harness, monkeypatch, delay=3600.0)
    harness.frames = [b"W1AW>APRS:>x"]

    assert harness.run() == 0

    assert harness.sent == [b"W1AW>APRS,qAO,N0CALL-10:>x"]


def test_receive_only_run_sends_no_beacon(
    harness: ListenerHarness, monkeypatch
) -> None:
    _locate(harness, monkeypatch)
    harness.frames = [b"W1AW>APRS:>x"]

    assert harness.run(no_aprsis=True) == 0

    assert harness.sent == []
    assert harness.connections == 0


def test_listener_warns_when_it_has_no_position_to_beacon(
    harness: ListenerHarness, monkeypatch, caplog
) -> None:
    monkeypatch.setattr(
        listen, "BeaconSchedule", lambda: BeaconSchedule(initial_delay=0.0)
    )
    harness.frames = [b"W1AW>APRS:>x"]

    assert harness.run() == 0

    assert harness.sent == [b"W1AW>APRS,qAO,N0CALL-10:>x"]
    assert "position beacon disabled" in caplog.text


def test_dead_link_is_dropped_and_missed_packets_are_not_replayed(
    harness: ListenerHarness, caplog
) -> None:
    harness.frames = [b"W1AW>APRS:>during-outage", b"W1AW>APRS:>after"]
    harness.link_errors = ["No data from APRS-IS server for 91s"]

    assert harness.run(once=False) == 0

    assert "APRS-IS link lost: No data" in caplog.text
    assert harness.connections == 2
    assert harness.sent == [b"W1AW>APRS,qAO,N0CALL-10:>after"]


def test_failed_beacon_drops_link_and_is_rebuilt_after_reconnect(
    harness: ListenerHarness, monkeypatch
) -> None:
    beacon = _locate(harness, monkeypatch)
    harness.frames = [b"W1AW>APRS:>during-outage", b"W1AW>APRS:>after"]
    harness.send_errors = ["broken pipe"]

    assert harness.run(once=False) == 0

    assert harness.connections == 2
    assert harness.sent == [beacon, b"W1AW>APRS,qAO,N0CALL-10:>after"]


def test_listener_keeps_destination_of_own_callsign_packets(
    harness: ListenerHarness,
) -> None:
    harness.station.software_tocall = "APNEO1"
    harness.frames = [b"N0CALL-10>APRS:>heard on RF"]

    assert harness.run() == 0

    assert harness.sent == [b"N0CALL-10>APRS,qAO,N0CALL-10:>heard on RF"]


def test_disable_igate_on_shipped_template() -> None:
    template = _load_direwolf_template()
    assert template is not None

    result = disable_igate(template)

    directives = [
        line.split()[0]
        for line in result.splitlines()
        if line.strip() and not line.startswith("#")
    ]
    assert directives == [
        "ADEVICE",
        "ARATE",
        "MODEM",
        "MYCALL",
        "KISSPORT",
        "AGWPORT",
        "LOGDIR",
    ]
    assert "{{PASSCODE}}" not in result


@pytest.mark.parametrize(
    "entry",
    [
        "igserver host 14580\n",
        "  IGLOGIN N0CALL 12345\n",
        "IGTXVIA 0 WIDE1-1\n",
        "IGFILTER m/50\n",
        "IBEACON sendto=IG\n",
        "pbeacon SENDTO=ig lat=1 long=1\n",
        "CBEACON delay=1 \\\n  sendto=IG info=x\n",
        "OBEACON sendto=IG objname=X",
    ],
)
def test_disable_igate_removes_aprs_is_entries(entry: str) -> None:
    assert disable_igate("MYCALL N0CALL\n" + entry) == "MYCALL N0CALL\n"


@pytest.mark.parametrize(
    "entry",
    [
        "PBEACON via=WIDE1-1 lat=1 long=1\n",
        "PBEACON sendto=0 \\\n  lat=1 long=1\n",
        "# IGLOGIN N0CALL 12345\n",
        "\n",
    ],
)
def test_disable_igate_keeps_other_entries(entry: str) -> None:
    assert disable_igate(entry) == entry
