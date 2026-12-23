"""Tests covering MQTT connection handling and CLI wiring."""

import types
from argparse import Namespace

import neo_telemetry.mqtt_publisher as mp


def _fake_paho(factory):
    """Stand in for the paho module, whose Client takes the callback API version."""
    return types.SimpleNamespace(
        Client=lambda _api_version: factory(),
        CallbackAPIVersion=types.SimpleNamespace(VERSION2=2),
        MQTT_ERR_SUCCESS=0,
    )


class MockClient:
    """Minimal paho-mqtt client stand-in with configurable failures."""

    def __init__(self, behavior=None):
        self.on_connect = None
        self.on_disconnect = None
        self._connect_calls = 0
        self._publish_calls = []
        self._behavior = behavior or {}

    def connect_async(self, host, port):
        self._target = (host, port)

    def loop_start(self):
        self._connect_calls += 1
        if callable(self.on_connect):
            self.on_connect(self, None, None, 0)

    def loop_stop(self):
        return None

    def disconnect(self):
        return None

    def publish(self, topic, body):
        self._publish_calls.append((topic, body))
        fail_times = self._behavior.get("publish_fail_times", 0)
        if len(self._publish_calls) <= fail_times:
            raise RuntimeError("simulated publish failure")
        return types.SimpleNamespace(rc=0)


def _patch_client(monkeypatch, behavior):
    monkeypatch.setattr(mp, "mqtt", _fake_paho(lambda: MockClient(behavior=behavior)))


def test_connect_leaves_connecting_to_the_network_thread(monkeypatch, tmp_path):
    _patch_client(monkeypatch, {})

    pub = mp.MqttPublisher(host="fake", port=1883, buffer_dir=tmp_path)

    assert pub.connect() is True
    # The stand-in has no blocking connect(), so none can have been used.
    assert pub._client._target == ("fake", 1883)
    assert pub._client._connect_calls == 1


def test_publish_failure_queues_message_without_reconnecting(monkeypatch, tmp_path):
    _patch_client(monkeypatch, {"publish_fail_times": 1})
    pub = mp.MqttPublisher(host="fake", port=1883, buffer_dir=tmp_path)
    pub.connect()

    pub.publish("neo_rx/wspr/spots", {"call": "K1ABC"})

    assert len(pub._client._publish_calls) == 1
    assert pub._client._connect_calls == 1
    assert len(pub._queue.list()) == 1


def test_cli_publisher_wiring(monkeypatch):
    from neo_core import config as config_module
    from neo_wspr.commands.listen import run_listen

    cfg = config_module.StationConfig(
        callsign="N0TEST",
        passcode="P",
        mqtt_enabled=True,
        mqtt_topic="neo_rx/wspr/spots",
        wspr_bands_hz=[14_080_000],
        wspr_capture_duration_s=1,
    )
    monkeypatch.setattr(config_module, "load_config", lambda path=None: cfg)

    published = []

    def publish(topic, payload):
        published.append((topic, payload))

    mock_pub = types.SimpleNamespace(
        connect=lambda: None,
        publish=publish,
        close=lambda: None,
        topic=None,
    )
    import neo_wspr.wspr.publisher as wspr_publisher

    monkeypatch.setattr(
        wspr_publisher, "make_publisher_from_config", lambda _cfg: mock_pub
    )

    class StubCapture:
        def __init__(self, *args, **kwargs):
            self.publisher = kwargs.get("publisher")
            self.bands_hz = kwargs.get("bands_hz", [14_080_000])

        def start(self):
            # Simulate publishing spots
            from neo_wspr.wspr.decoder import WsprDecoder

            decoder = WsprDecoder()
            for spot in decoder.run_wsprd_subprocess(b"", self.bands_hz[0]):
                if self.publisher:
                    topic = getattr(self.publisher, "topic", "neo_rx/wspr/spots")
                    self.publisher.publish(topic, spot)

        def stop(self):
            return None

        def is_running(self):
            return False  # Return False so the loop exits immediately

        unexpected_stop = False

    import neo_wspr.wspr.capture as wspr_capture

    monkeypatch.setattr(wspr_capture, "WsprCapture", StubCapture)

    import neo_wspr.wspr.decoder as decoder_mod

    def fake_run(self, iq_data, band_hz):
        yield {"spot": 1}
        yield {"spot": 2}

    monkeypatch.setattr(decoder_mod.WsprDecoder, "run_wsprd_subprocess", fake_run)

    args = Namespace(
        start=True,
        config=None,
        scan=False,
        json=False,
        diagnostics=False,
        calibrate=False,
        expected_freq=None,
        apply=False,
        write_config=False,
        spots_file=None,
        upload=False,
        mqtt=None,
    )

    result = run_listen(args)

    assert result == 0
    assert len(published) == 2
    assert all(topic == cfg.mqtt_topic for topic, _payload in published)
