from pathlib import Path

from neo_wspr.wspr.capture import WsprCapture
from neo_wspr.wspr.decoder import WsprDecoder


class MockPublisher:
    def __init__(self):
        self.publishes = []
        self.topic = "neo_rx/wspr/spots"

    def connect(self):
        pass

    def publish(self, topic, payload):
        self.publishes.append((topic, payload))

    def close(self):
        pass


def fake_capture_fn(band_hz: int, duration_s: int):
    return [
        "2025-11-08 12:34:00 14080000 K1ABC FN42 -12 0.5\n",
    ]


def test_capture_publishes(tmp_path: Path):
    publisher = MockPublisher()
    cap = WsprCapture(
        bands_hz=[14080000],
        capture_duration_s=10,
        data_dir=tmp_path,
        publisher=publisher,
    )
    cap.start()
    spots = [
        cap._handle_spot(spot, 14080000)
        for spot in WsprDecoder().decode_stream(fake_capture_fn(14080000, 10))
    ]
    cap.stop()

    assert len(spots) == 1
    assert len(publisher.publishes) == 1
    topic, payload = publisher.publishes[0]
    assert topic == "neo_rx/wspr/spots"
    assert payload["call"] == "K1ABC"
