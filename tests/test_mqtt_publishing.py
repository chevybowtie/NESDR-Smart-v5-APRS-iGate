"""Tests for what the ADS-B and WSPR modes hand to the MQTT publisher."""

from __future__ import annotations

import json
import logging
import socket
import threading
import time
import warnings
from argparse import Namespace
from pathlib import Path
from typing import Callable

import pytest

from neo_adsb.adsb.capture import AdsbCapture, AircraftState
from neo_adsb.commands import listen as adsb_listen
from neo_core.config import StationConfig
from neo_telemetry import mqtt_publisher
from neo_wspr.commands import listen as wspr_listen
from neo_wspr.wspr.capture import WsprCapture


class FakePahoClient:
    """Records publishes; rejects a missing topic the way paho does."""

    def __init__(self) -> None:
        self.published: list[tuple[str, str]] = []

    def publish(self, topic: str, body: str) -> None:
        if not topic:
            raise ValueError("Invalid topic.")
        self.published.append((topic, body))


def _publisher(tmp_path: Path) -> mqtt_publisher.MqttPublisher:
    publisher = mqtt_publisher.MqttPublisher(buffer_dir=tmp_path / "mqtt")
    publisher._client = FakePahoClient()
    publisher._connected = True
    return publisher


def test_adsb_message_is_a_json_object(tmp_path: Path) -> None:
    publisher = _publisher(tmp_path)
    publisher.topic = "station/adsb"
    capture = AdsbCapture(data_dir=tmp_path, publisher=publisher)

    capture._publish_aircraft([AircraftState("ABC123", altitude_ft=1000)])

    ((topic, body),) = publisher._client.published
    assert topic == "station/adsb"
    assert json.loads(body) == {
        "hex": "ABC123",
        "flight": None,
        "altitude_ft": 1000,
        "on_ground": False,
        "latitude": None,
        "longitude": None,
    }


@pytest.mark.parametrize(
    ("mode", "expected_topic"),
    [("adsb", "neo_rx/adsb/aircraft"), ("wspr", "neo_rx/wspr/spots")],
)
def test_capture_uses_default_topic_when_publisher_has_none(
    tmp_path: Path, mode: str, expected_topic: str
) -> None:
    publisher = _publisher(tmp_path)
    assert publisher.topic is None

    if mode == "adsb":
        capture = AdsbCapture(data_dir=tmp_path, publisher=publisher)
        capture._publish_aircraft([AircraftState("ABC123")])
    else:
        WsprCapture(data_dir=tmp_path, publisher=publisher)._publish_spot({"a": 1})

    assert [topic for topic, _ in publisher._client.published] == [expected_topic]
    assert publisher._queue.list() == []


def test_queued_message_without_topic_is_discarded(tmp_path: Path, caplog) -> None:
    publisher = _publisher(tmp_path)
    publisher._queue.enqueue({"topic": None, "body": "{}"})
    publisher._queue.enqueue({"topic": "station/ok", "body": "{}"})

    publisher._drain_buffer()

    assert publisher._client.published == [("station/ok", "{}")]
    assert publisher._queue.list() == []
    assert "Discarding queued message with no topic" in caplog.text


def test_publisher_uses_the_current_paho_api(tmp_path: Path) -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        publisher = mqtt_publisher.MqttPublisher(buffer_dir=tmp_path)

    version = publisher._client.callback_api_version
    assert version == mqtt_publisher.mqtt.CallbackAPIVersion.VERSION2


class LoopbackBroker:
    """Accept MQTT connections and answer each with a fixed return code."""

    def __init__(self, return_code: int) -> None:
        self._return_code = return_code
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port = self._listener.getsockname()[1]
        self.peers: list[socket.socket] = []
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        try:
            while True:
                peer, _ = self._listener.accept()
                self.peers.append(peer)
                peer.recv(1024)  # CONNECT
                peer.sendall(bytes([0x20, 0x02, 0x00, self._return_code]))
        except OSError:
            pass

    def close(self) -> None:
        for peer in self.peers:
            peer.close()
        self._listener.close()


def _wait_until(condition: Callable[[], bool]) -> bool:
    deadline = time.monotonic() + 5.0
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.02)
    return condition()


@pytest.mark.parametrize(
    ("return_code", "connected", "message"),
    [
        (0, True, "MQTT connected to"),
        (5, False, "MQTT connection refused: Not authorized"),
    ],
)
def test_callbacks_work_with_the_real_paho_client(
    tmp_path: Path, caplog, return_code: int, connected: bool, message: str
) -> None:
    caplog.set_level(logging.INFO, logger=mqtt_publisher.__name__)
    broker = LoopbackBroker(return_code)
    publisher = mqtt_publisher.MqttPublisher(port=broker.port, buffer_dir=tmp_path)
    try:
        publisher._client.connect("127.0.0.1", broker.port)
        publisher._client.loop_start()

        assert _wait_until(lambda: message in caplog.text)
        assert publisher._connected is connected

        # The broker dropping the link must reach the disconnect callback.
        broker.close()
        assert _wait_until(lambda: "MQTT disconnected:" in caplog.text)
        assert publisher._connected is False
    finally:
        publisher.close()
        broker.close()


class RecordingPublisher:
    """Stands in for MqttPublisher inside the listen commands."""

    instances: list["RecordingPublisher"] = []

    def __init__(self, host: object, port: object) -> None:
        self.host, self.port = host, port
        self.topic: str | None = None
        RecordingPublisher.instances.append(self)

    def connect(self) -> None:
        pass


class FinishedCapture:
    """A capture that has already stopped, so the listen loop exits at once."""

    unexpected_stop = False

    def __init__(self, **_: object) -> None:
        pass

    def add_callback(self, _: object) -> None:
        pass

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def is_running(self) -> bool:
        return False


@pytest.fixture
def run_listener(tmp_path: Path, monkeypatch):
    """Run a listen command with MQTT enabled and return its publisher."""
    RecordingPublisher.instances = []
    monkeypatch.setenv("NEO_RX_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(mqtt_publisher, "MqttPublisher", RecordingPublisher)
    monkeypatch.setattr("neo_adsb.adsb.capture.AdsbCapture", FinishedCapture)
    monkeypatch.setattr("neo_wspr.wspr.capture.WsprCapture", FinishedCapture)
    for module in (adsb_listen, wspr_listen):
        monkeypatch.setattr(module, "start_keyboard_listener", lambda *a, **k: None)
    source = tmp_path / "aircraft.json"
    source.write_text('{"aircraft": []}', encoding="utf-8")

    def run(mode: str, **mqtt: object) -> RecordingPublisher:
        station = StationConfig(
            callsign="N0CALL-10", passcode="1", mqtt_enabled=True, **mqtt
        )  # type: ignore[arg-type]
        module = adsb_listen if mode == "adsb" else wspr_listen
        monkeypatch.setattr(module.config_module, "load_config", lambda *_: station)
        args = Namespace(config=None, json_path=str(source), poll_interval=1.0)
        assert module.run_listen(args) == 0
        (publisher,) = RecordingPublisher.instances
        return publisher

    return run


@pytest.mark.parametrize(
    ("mode", "default_topic"),
    [("adsb", "neo_rx/adsb/aircraft"), ("wspr", "neo_rx/wspr/spots")],
)
def test_listener_fills_in_unset_mqtt_options(
    run_listener, mode: str, default_topic: str
) -> None:
    publisher = run_listener(mode)

    assert (publisher.host, publisher.port, publisher.topic) == (
        "127.0.0.1",
        1883,
        default_topic,
    )


@pytest.mark.parametrize("mode", ["adsb", "wspr"])
def test_listener_keeps_configured_mqtt_options(run_listener, mode: str) -> None:
    publisher = run_listener(
        mode, mqtt_host="broker.local", mqtt_port=8883, mqtt_topic="station/x"
    )

    assert (publisher.host, publisher.port, publisher.topic) == (
        "broker.local",
        8883,
        "station/x",
    )
