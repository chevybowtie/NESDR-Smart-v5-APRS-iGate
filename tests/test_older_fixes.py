"""KISS framing, APRS-IS login, WSPR setup questions, MQTT send results."""

from __future__ import annotations

import io
from pathlib import Path
from types import SimpleNamespace

import pytest

from neo_aprs.aprs.aprsis_client import APRSISClient, APRSISClientError, APRSISConfig
from neo_aprs.aprs.kiss_client import KISSClient, KISSCommand, _kiss_escape
from neo_aprs.commands import setup
from neo_core import config as config_module
from neo_core.config import StationConfig
from neo_telemetry.mqtt_publisher import MqttPublisher

# -- KISS ----------------------------------------------------------------------


def _frames(data: bytes) -> list:
    client = KISSClient()
    client._buffer.extend(data)
    frames = []
    while (frame := client._extract_frame()) is not None:
        frames.append(frame)
    return frames


@pytest.mark.parametrize("port", range(16))
def test_kiss_type_byte_has_port_high_and_command_low(port: int) -> None:
    # Ports 12 and 13 give type bytes that must be escaped on the wire.
    (frame,) = _frames(b"\xc0" + _kiss_escape(bytes([port << 4]) + b"data") + b"\xc0")

    assert (frame.port, frame.command, frame.payload) == (
        port,
        KISSCommand.DATA,
        b"data",
    )


@pytest.mark.parametrize("port", range(16))
@pytest.mark.parametrize("command", list(KISSCommand))
def test_kiss_sent_frames_are_read_back(port: int, command: KISSCommand) -> None:
    sent = bytearray()
    client = KISSClient()
    client._socket = SimpleNamespace(sendall=sent.extend)  # type: ignore[assignment]

    client.send_frame(b"\xc0\xdbdata", port=port, command=command)

    assert sent.count(0xC0) == 2  # only the delimiters
    (frame,) = _frames(bytes(sent))
    assert (frame.port, frame.command, frame.payload) == (
        port,
        command,
        b"\xc0\xdbdata",
    )


def test_kiss_command_is_read_from_the_low_nibble() -> None:
    (frame,) = _frames(b"\xc0\x21x\xc0")

    assert (frame.port, frame.command) == (2, KISSCommand.TX_DELAY)


def test_kiss_unknown_command_is_skipped() -> None:
    frames = _frames(b"\xc0\x07bad\xc0\xc0\x00good\xc0")

    assert [f.payload for f in frames] == [b"good"]


@pytest.mark.parametrize(
    "data",
    [
        b"\xc0\xc0\x00one\xc0\xc0\xc0\x00two\xc0",  # repeated delimiters
        b"\xc0\x00one\xc0\x00two\xc0",  # one delimiter shared between frames
        b"noise\xc0\x00one\xc0\xc0\x00two\xc0",
    ],
)
def test_kiss_delimiters_do_not_drop_frames(data: bytes) -> None:
    assert [f.payload for f in _frames(data)] == [b"one", b"two"]


def test_kiss_frame_split_across_reads() -> None:
    client = KISSClient()
    client._buffer.extend(b"\xc0\xc0\x00par")
    assert client._extract_frame() is None
    client._buffer.extend(b"tial\xc0")

    frame = client._extract_frame()

    assert frame is not None and frame.payload == b"partial"


# -- APRS-IS login -------------------------------------------------------------


def _login(response: str) -> None:
    client = APRSISClient(APRSISConfig("h", 1, "N0CALL-10", "1"))
    client._reader = io.BytesIO(response.encode() + b"\r\n")  # type: ignore[assignment]
    client._await_logresp()


@pytest.mark.parametrize(
    "response",
    [
        "# logresp N0CALL-10 verified, server T2BADEN",
        "# logresp N5BAD-10 verified, server T2TEXAS",
        "# logresp N0CALL-10 verified, server REJECTOR",
        "# logresp N0CALL-10 verified",
        "# logresp N0CALL-10 ok",
    ],
)
def test_login_accepted(response: str) -> None:
    _login(response)


@pytest.mark.parametrize(
    "response",
    [
        "# logresp N0CALL-10 unverified, server T2OK",
        "# logresp VERIFIED-1 unverified, server T2VERIFIED",
        "# logresp N0CALL-10 invalid",
        "# logresp N0CALL-10 rejected, server X",
        "# logresp N0CALL-10 bad",
    ],
)
def test_login_refused(response: str) -> None:
    with pytest.raises(APRSISClientError, match="login failed"):
        _login(response)


# -- WSPR setup questions -------------------------------------------------------


@pytest.mark.parametrize("keyring", [True, False])
@pytest.mark.parametrize(
    ("existing", "asked"),
    [
        (None, False),
        ({}, False),
        ({"wspr_enabled": True}, True),
        ({"wspr_grid": "EM10"}, True),
        ({"wspr_uploader_enabled": True}, True),
    ],
)
def test_wspr_questions_depend_only_on_existing_settings(
    monkeypatch, keyring: bool, existing: dict | None, asked: bool
) -> None:
    prompts: list[str] = []

    def answer(prompt: str) -> str:
        prompts.append(prompt)
        return "N0CALL-10" if prompt.startswith("APRS callsign") else ""

    monkeypatch.setattr("builtins.input", answer)
    monkeypatch.setattr(setup, "getpass", lambda _: "12345")
    monkeypatch.setattr(config_module, "keyring_supported", lambda: keyring)
    monkeypatch.setattr(config_module, "delete_passcode_from_keyring", lambda *_: None)
    config = (
        None
        if existing is None
        else StationConfig(callsign="N0CALL-10", passcode="12345", **existing)
    )

    result = setup._interactive_prompt(config)

    assert any("WSPR" in prompt for prompt in prompts) is asked
    for name, value in (existing or {}).items():
        assert getattr(result, name) == value


# -- MQTT send results -----------------------------------------------------------


class FlakyPaho:
    """Reports failure (paho's "no connection" code) after some successes."""

    def __init__(self, succeed: int) -> None:
        self.succeed = succeed
        self.sent: list[str] = []

    def publish(self, topic: str, body: str) -> SimpleNamespace:
        if len(self.sent) >= self.succeed:
            return SimpleNamespace(rc=4)
        self.sent.append(topic)
        return SimpleNamespace(rc=0)


def _publisher(tmp_path: Path, client: object) -> MqttPublisher:
    publisher = MqttPublisher(buffer_dir=tmp_path)
    publisher._client = client
    publisher._connected = True
    return publisher


def test_unsent_live_message_is_queued(tmp_path: Path) -> None:
    publisher = _publisher(tmp_path, FlakyPaho(succeed=0))

    publisher.publish("t/live", {"n": 1})

    assert len(publisher._queue.list()) == 1


def test_drain_keeps_unsent_messages_in_order(tmp_path: Path) -> None:
    client = FlakyPaho(succeed=1)
    publisher = _publisher(tmp_path, client)
    for number in range(3):
        publisher._queue.enqueue({"topic": f"t/{number}", "body": "{}"})

    publisher._drain_buffer()

    assert client.sent == ["t/0"]
    assert len(publisher._queue.list()) == 2

    client.succeed = 99
    publisher._drain_buffer()
    assert client.sent == ["t/0", "t/1", "t/2"]
    assert publisher._queue.list() == []


def test_real_paho_client_without_a_connection_keeps_messages(
    tmp_path: Path,
) -> None:
    # The publisher still believes it is connected, but paho knows it is not.
    publisher = MqttPublisher(buffer_dir=tmp_path)
    publisher._connected = True
    publisher._queue.enqueue({"topic": "t/queued", "body": "{}"})

    publisher.publish("t/live", {})
    publisher._drain_buffer()

    assert len(publisher._queue.list()) == 2


# -- Direwolf template -----------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    ["src/neo_aprs/templates/direwolf.conf", "docs/templates/direwolf.conf"],
)
def test_direwolf_template_has_no_rejected_command(path: str) -> None:
    root = Path(__file__).resolve().parents[1]

    assert "KISSMASK" not in (root / path).read_text(encoding="utf-8")
