"""Additional tests for the listen command error handling and helpers."""

from __future__ import annotations

import io
import logging
import signal
from argparse import Namespace
from queue import Queue
from types import SimpleNamespace
from typing import Any, cast
import wave

import pytest

from neo_aprs.commands import listen
from neo_core.config import StationConfig
from neo_core.radio.capture import AudioCaptureError
from neo_aprs.aprs.aprsis_client import APRSISClientError
from neo_aprs.aprs.kiss_client import KISSClientError


def _patch_signal(monkeypatch: pytest.MonkeyPatch) -> None:
    class _SignalState:
        handlers: dict[int, Any] = {}
        default = object()

    def fake_getsignal(sig: int):  # type: ignore[no-untyped-def]
        return _SignalState.handlers.get(sig, _SignalState.default)

    def fake_signal(sig: int, handler: Any):  # type: ignore[no-untyped-def]
        previous = _SignalState.handlers.get(sig, _SignalState.default)
        _SignalState.handlers[sig] = handler
        return previous

    monkeypatch.setattr(signal, "getsignal", fake_getsignal)
    monkeypatch.setattr(signal, "signal", fake_signal)


def test_direwolf_output_reader_logs_process_output(caplog) -> None:
    caplog.set_level(logging.INFO, logger="neo_aprs.commands.listen")
    process = cast(
        Any, SimpleNamespace(stdout=io.BytesIO(b"audio level = 52\n"))
    )

    thread = listen._start_direwolf_output_reader(process)
    assert thread is not None
    thread.join(timeout=1)

    assert "Direwolf: audio level = 52" in caplog.text


def test_pcm_square_sum_handles_signed_16_bit_samples() -> None:
    assert listen._pcm_square_sum(b"\x00\x00\x00\x40\x00\xc0") == (
        2 * (16_384**2),
        3,
    )
    assert listen._pcm_square_sum(b"\x01") == (0, 0)


def test_open_audio_recording_writes_pcm_wav(tmp_path, monkeypatch) -> None:
    path = tmp_path / "aprs-audio.wav"
    monkeypatch.setenv("NEO_RX_APRS_AUDIO_RECORD", str(path))

    recording = listen._open_audio_recording()
    assert recording is not None
    recording.writeframesraw(b"\x01\x00\x02\x00")
    recording.close()

    with wave.open(str(path), "rb") as wav:
        assert wav.getnchannels() == 1
        assert wav.getsampwidth() == 2
        assert wav.getframerate() == listen.AUDIO_SAMPLE_RATE
        assert wav.readframes(2) == b"\x01\x00\x02\x00"


def test_open_audio_recording_is_disabled_by_default(monkeypatch) -> None:
    monkeypatch.delenv("NEO_RX_APRS_AUDIO_RECORD", raising=False)

    assert listen._open_audio_recording() is None


def test_resolve_direwolf_config_prefers_local(tmp_path) -> None:
    local = tmp_path / "direwolf.conf"
    local.write_text("local", encoding="utf-8")
    assert listen._resolve_direwolf_config(tmp_path) == local


def test_resolve_direwolf_config_fallback(tmp_path, monkeypatch) -> None:
    fallback_dir = tmp_path / "fallback"
    fallback_dir.mkdir()
    fallback = fallback_dir / "direwolf.conf"
    fallback.write_text("fallback", encoding="utf-8")
    monkeypatch.setattr(listen.config_module, "get_config_dir", lambda: fallback_dir)
    assert listen._resolve_direwolf_config(tmp_path) == fallback


def test_wait_for_kiss_success_after_retry(monkeypatch) -> None:
    attempts: list[int] = []

    class DummyClient:
        def __init__(self) -> None:
            self.calls = 0

        def connect(self) -> None:
            attempts.append(self.calls)
            if self.calls < 2:
                self.calls += 1
                raise KISSClientError("fail")
            self.calls += 1

    dummy = DummyClient()
    result = listen._wait_for_kiss(
        cast(listen.KISSClient, dummy), attempts=3, delay=0.0
    )
    assert result is True
    assert dummy.calls == 3


def test_wait_for_kiss_exhausts_attempts() -> None:
    class DummyClient:
        def connect(self) -> None:
            raise KISSClientError("still failing")

    dummy = DummyClient()
    result = listen._wait_for_kiss(
        cast(listen.KISSClient, dummy), attempts=2, delay=0.0
    )
    assert result is False


def test_display_frame_truncates_output(caplog) -> None:
    caplog.set_level(logging.INFO, logger="neo_aprs.commands.listen")
    caplog.clear()
    payload = "A" * 200
    listen._display_frame(5, 1, payload)
    assert "[000005]" in caplog.text
    assert payload[:117] in caplog.text
    assert payload not in caplog.text


def test_report_audio_error_logs_message(caplog) -> None:
    caplog.set_level(logging.ERROR, logger="neo_aprs.commands.listen")
    caplog.clear()
    queue: Queue[Exception] = Queue()
    queue.put(RuntimeError("oops"))
    listen._report_audio_error(queue)
    assert "Audio pipeline error" in caplog.text


def test_run_listen_config_missing(monkeypatch, tmp_path, caplog) -> None:
    caplog.set_level(logging.INFO, logger="neo_aprs.commands.listen")
    caplog.clear()
    _patch_signal(monkeypatch)
    config_path = tmp_path / "config.toml"

    monkeypatch.setattr(
        listen.config_module, "resolve_config_path", lambda *_: config_path
    )

    def fake_load(_path):  # type: ignore[no-untyped-def]
        raise FileNotFoundError("missing")

    monkeypatch.setattr(listen.config_module, "load_config", fake_load)

    exit_code = listen.run_listen(Namespace(config=None))

    assert exit_code == 1
    assert "Config not found" in caplog.text


def test_run_listen_config_invalid(monkeypatch, tmp_path, caplog) -> None:
    caplog.set_level(logging.INFO, logger="neo_aprs.commands.listen")
    caplog.clear()
    _patch_signal(monkeypatch)
    config_path = tmp_path / "config.toml"
    monkeypatch.setattr(
        listen.config_module, "resolve_config_path", lambda *_: config_path
    )

    def fake_load(_path):  # type: ignore[no-untyped-def]
        raise ValueError("bad")

    monkeypatch.setattr(listen.config_module, "load_config", fake_load)

    exit_code = listen.run_listen(Namespace(config=None))

    assert exit_code == 1
    assert "Config invalid" in caplog.text


def test_run_listen_missing_direwolf_config(monkeypatch, tmp_path, caplog) -> None:
    caplog.set_level(logging.INFO, logger="neo_aprs.commands.listen")
    caplog.clear()
    _patch_signal(monkeypatch)
    config_path = tmp_path / "config.toml"
    config_dir = config_path.parent
    monkeypatch.setattr(
        listen.config_module, "resolve_config_path", lambda *_: config_path
    )
    monkeypatch.setattr(
        listen.config_module,
        "load_config",
        lambda *_: StationConfig(callsign="N0CALL-10", passcode="12345"),
    )
    monkeypatch.setattr(
        listen.config_module, "get_config_dir", lambda: tmp_path / "global"
    )

    exit_code = listen.run_listen(Namespace(config=None))

    assert exit_code == 1
    assert "Direwolf configuration missing" in caplog.text
    assert config_dir == config_path.parent


def test_run_listen_audio_capture_failure(monkeypatch, tmp_path, caplog) -> None:
    caplog.set_level(logging.INFO, logger="neo_aprs.commands.listen")
    caplog.clear()
    _patch_signal(monkeypatch)
    config_path = tmp_path / "config.toml"
    config_dir = config_path.parent
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "direwolf.conf").write_text("test", encoding="utf-8")

    cfg = StationConfig(callsign="N0CALL-10", passcode="12345")

    monkeypatch.setattr(
        listen.config_module, "resolve_config_path", lambda *_: config_path
    )
    monkeypatch.setattr(listen.config_module, "load_config", lambda *_: cfg)

    class FailingCapture:
        def __init__(self, _cfg):
            self.stopped = False

        def start(self) -> None:
            raise AudioCaptureError("device not found")

        def stop(self) -> None:
            self.stopped = True

    monkeypatch.setattr(listen, "RtlFmAudioCapture", FailingCapture)

    exit_code = listen.run_listen(Namespace(config=None))

    assert exit_code == 1
    assert "Audio capture failed" in caplog.text


def test_run_listen_direwolf_launch_failure(monkeypatch, tmp_path, caplog) -> None:
    caplog.set_level(logging.INFO, logger="neo_aprs.commands.listen")
    caplog.clear()
    _patch_signal(monkeypatch)
    config_path = tmp_path / "config.toml"
    config_dir = config_path.parent
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "direwolf.conf").write_text("test", encoding="utf-8")

    cfg = StationConfig(callsign="N0CALL-10", passcode="12345")

    class DummyCapture:
        def __init__(self, _cfg):
            self.started = False
            self.stopped = False

        def start(self) -> None:
            self.started = True

        def stop(self) -> None:
            self.stopped = True

    monkeypatch.setattr(listen, "RtlFmAudioCapture", DummyCapture)
    monkeypatch.setattr(
        listen.config_module, "resolve_config_path", lambda *_: config_path
    )
    monkeypatch.setattr(listen.config_module, "load_config", lambda *_: cfg)

    def fake_popen(*_args, **_kwargs):  # type: ignore[no-untyped-def]
        raise OSError("boom")

    monkeypatch.setattr(listen.subprocess, "Popen", fake_popen)

    exit_code = listen.run_listen(Namespace(config=None))

    assert exit_code == 1
    assert "Failed to start Direwolf" in caplog.text


def test_run_listen_kiss_unreachable(monkeypatch, tmp_path, caplog) -> None:
    caplog.set_level(logging.INFO, logger="neo_aprs.commands.listen")
    caplog.clear()
    _patch_signal(monkeypatch)
    config_path = tmp_path / "config.toml"
    config_dir = config_path.parent
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "direwolf.conf").write_text("test", encoding="utf-8")

    cfg = StationConfig(
        callsign="N0CALL-10", passcode="12345", kiss_host="127.0.0.1", kiss_port=9001
    )

    monkeypatch.setattr(
        listen.config_module, "resolve_config_path", lambda *_: config_path
    )
    monkeypatch.setattr(listen.config_module, "load_config", lambda *_: cfg)

    capture_instances: list[Any] = []

    class DummyCapture:
        def __init__(self, _cfg):
            self.started = False
            self.stopped = False
            capture_instances.append(self)

        def start(self) -> None:
            self.started = True

        def stop(self) -> None:
            self.stopped = True

        def read(self, _size: int) -> bytes:
            return b""

    class FakeThread:
        def __init__(self, *_args, **_kwargs):
            self.started = False

        def start(self) -> None:
            self.started = True

        def is_alive(self) -> bool:
            return False

        def join(self, *_args, **_kwargs) -> None:
            return None

    class DummyProc:
        def __init__(self, *_args, **_kwargs):
            self.pid = 1234
            self.stdin = io.BytesIO()
            self.terminated = False

        def terminate(self) -> None:
            self.terminated = True

        def wait(self, *_args, **_kwargs) -> int:
            return 0

        def poll(self) -> int | None:
            return None

    class DummyKISSClient:
        def __init__(self, *_args, **_kwargs):
            self.closed = False

        def connect(self) -> None:
            return None

        def close(self) -> None:
            self.closed = True

    monkeypatch.setattr(listen, "RtlFmAudioCapture", DummyCapture)
    monkeypatch.setattr(listen.threading, "Thread", FakeThread)
    monkeypatch.setattr(listen.subprocess, "Popen", lambda *_a, **_k: DummyProc())
    monkeypatch.setattr(listen, "KISSClient", DummyKISSClient)
    monkeypatch.setattr(listen, "_wait_for_kiss", lambda *_args, **_kwargs: False)

    exit_code = listen.run_listen(Namespace(config=None, no_aprsis=True))

    assert exit_code == 1
    assert "Unable to connect to Direwolf KISS" in caplog.text
    assert capture_instances and capture_instances[0].stopped is True


def test_run_listen_receive_only_once(monkeypatch, tmp_path, caplog) -> None:
    caplog.set_level(logging.INFO, logger="neo_aprs.commands.listen")
    caplog.clear()
    _patch_signal(monkeypatch)

    config_path = tmp_path / "config.toml"
    config_dir = config_path.parent
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "direwolf.conf").write_text("test", encoding="utf-8")

    cfg = StationConfig(
        callsign="N0CALL-10",
        passcode="12345",
        aprs_server="test.aprs.net",
        aprs_port=14580,
        kiss_host="127.0.0.1",
        kiss_port=9001,
        center_frequency_hz=144_390_000.0,
    )

    monkeypatch.setattr(
        listen.config_module, "resolve_config_path", lambda *_: config_path
    )
    monkeypatch.setattr(listen.config_module, "load_config", lambda *_: cfg)

    class DummyCapture:
        def __init__(self, *_: object, **__: object) -> None:
            self.started = False
            self.stopped = False

        def start(self) -> None:
            self.started = True

        def read(self, num_bytes: int) -> bytes:
            return b"\x00" * num_bytes

        def stop(self) -> None:
            self.stopped = True

    class DummyProcess:
        def __init__(self, *_: object, **__: object) -> None:
            self.pid = 4321
            import io

            self.stdin = io.BytesIO()
            self.stdout = io.BytesIO()
            self.stderr = io.BytesIO()
            self.terminated = False

        def terminate(self) -> None:
            self.terminated = True

        def wait(self, timeout: float | None = None) -> int:
            return 0

        def kill(self) -> None:
            self.terminated = True

        def poll(self) -> int | None:
            return None

    from neo_aprs.aprs.kiss_client import KISSFrame, KISSCommand

    class DummyKISSClient:
        def __init__(self, *_: object, **__: object) -> None:
            self.closed = False
            self._frames = [b"TEST"]

        def connect(self) -> None:
            return None

        def read_frame(self, timeout: float | None = None) -> KISSFrame:
            if self._frames:
                payload = self._frames.pop(0)
                return KISSFrame(port=0, command=KISSCommand.DATA, payload=payload)
            raise TimeoutError

        def close(self) -> None:
            self.closed = True

    class ForbiddenAPRSClient:
        def __init__(self, *_: object, **__: object) -> None:
            raise AssertionError(
                "APRS client should not be instantiated in receive-only mode"
            )

    monkeypatch.setattr(listen, "RtlFmAudioCapture", DummyCapture)
    monkeypatch.setattr(listen.subprocess, "Popen", lambda *a, **k: DummyProcess())
    monkeypatch.setattr(listen, "KISSClient", DummyKISSClient)
    monkeypatch.setattr(listen, "APRSISClient", ForbiddenAPRSClient)
    monkeypatch.setattr(
        listen, "kiss_payload_to_tnc2", lambda *_: "N0CALL-10>APRS:TEST"
    )

    exit_code = listen.run_listen(
        Namespace(config=str(config_path), no_aprsis=True, once=True)
    )

    assert exit_code == 0
    assert "APRS-IS uplink disabled" in caplog.text
    assert "Frames processed: 1" in caplog.text


def test_gated_packet_destination_is_not_rewritten(monkeypatch, tmp_path, caplog) -> None:
    caplog.set_level(logging.INFO, logger="neo_aprs.commands.listen")
    caplog.clear()
    _patch_signal(monkeypatch)

    config_path = tmp_path / "config.toml"
    config_dir = config_path.parent
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "direwolf.conf").write_text("test", encoding="utf-8")

    cfg = StationConfig(
        callsign="N0CALL-10",
        passcode="12345",
        aprs_server="test.aprs.net",
        aprs_port=14580,
        kiss_host="127.0.0.1",
        kiss_port=9001,
        center_frequency_hz=144_390_000.0,
        software_tocall="APNEO1",
    )

    monkeypatch.setattr(
        listen.config_module, "resolve_config_path", lambda *_: config_path
    )
    monkeypatch.setattr(listen.config_module, "load_config", lambda *_: cfg)

    class DummyCapture:
        def __init__(self, *_: object, **__: object) -> None:
            self.started = False
            self.stopped = False

        def start(self) -> None:
            self.started = True

        def read(self, num_bytes: int) -> bytes:
            return b"\x00" * num_bytes

        def stop(self) -> None:
            self.stopped = True

    class DummyProcess:
        def __init__(self, *_: object, **__: object) -> None:
            self.pid = 4321
            import io

            self.stdin = io.BytesIO()
            self.stdout = io.BytesIO()
            self.stderr = io.BytesIO()
            self.terminated = False

        def terminate(self) -> None:
            self.terminated = True

        def wait(self, timeout: float | None = None) -> int:
            return 0

        def kill(self) -> None:
            self.terminated = True

        def poll(self) -> int | None:
            return None

    from neo_aprs.aprs.kiss_client import KISSFrame, KISSCommand

    class DummyKISSClient:
        def __init__(self, *_: object, **__: object) -> None:
            self.closed = False
            self._frames = [b"TEST"]

        def connect(self) -> None:
            return None

        def read_frame(self, timeout: float | None = None) -> KISSFrame:
            if self._frames:
                payload = self._frames.pop(0)
                return KISSFrame(port=0, command=KISSCommand.DATA, payload=payload)
            raise TimeoutError

        def close(self) -> None:
            self.closed = True

    sent_packets: list[str] = []

    class CapturingAPRSClient:
        def __init__(self, *_: object, **__: object) -> None:
            pass

        def connect(self) -> None:
            return None

        def check_connection(self) -> None:
            return None

        def send_packet(self, packet: str) -> None:
            sent_packets.append(packet)

        def close(self) -> None:
            return None

    monkeypatch.setattr(listen, "RtlFmAudioCapture", DummyCapture)
    monkeypatch.setattr(listen.subprocess, "Popen", lambda *a, **k: DummyProcess())
    monkeypatch.setattr(listen, "KISSClient", DummyKISSClient)
    monkeypatch.setattr(listen, "APRSISClient", CapturingAPRSClient)
    monkeypatch.setattr(
        listen, "kiss_payload_to_tnc2", lambda *_: "N0CALL-10>APRS:TEST"
    )

    exit_code = listen.run_listen(
        Namespace(config=str(config_path), no_aprsis=False, once=True)
    )

    assert exit_code == 0
    # Gated packets keep their destination even with a software TOCALL set.
    assert sent_packets == ["N0CALL-10>APRS,qAO,N0CALL-10:TEST"]


def test_run_listen_aprs_connect_failure(monkeypatch, tmp_path, caplog) -> None:
    caplog.set_level(logging.INFO, logger="neo_aprs.commands.listen")
    caplog.clear()
    _patch_signal(monkeypatch)

    config_path = tmp_path / "config.toml"
    config_dir = config_path.parent
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "direwolf.conf").write_text("test", encoding="utf-8")

    cfg = StationConfig(
        callsign="N0CALL-10",
        passcode="12345",
        aprs_server="test.aprs.net",
        aprs_port=14580,
        kiss_host="127.0.0.1",
        kiss_port=9001,
    )

    monkeypatch.setattr(
        listen.config_module, "resolve_config_path", lambda *_: config_path
    )
    monkeypatch.setattr(listen.config_module, "load_config", lambda *_: cfg)
    monkeypatch.setattr(listen.config_module, "get_data_dir", lambda: tmp_path)

    created_events: list[Any] = []

    class StubEvent:
        def __init__(self) -> None:
            self._flag = False
            created_events.append(self)

        def set(self) -> None:
            self._flag = True

        def is_set(self) -> bool:
            return self._flag

    monkeypatch.setattr(listen.threading, "Event", StubEvent)

    class ImmediateThread:
        def __init__(self, *, target: Any, name: str, daemon: bool) -> None:
            self._target = target
            self._alive = False

        def start(self) -> None:
            self._alive = True
            try:
                self._target()
            finally:
                self._alive = False

        def is_alive(self) -> bool:
            return self._alive

        def join(self, timeout: float | None = None) -> None:
            self._alive = False

    monkeypatch.setattr(listen.threading, "Thread", ImmediateThread)

    class DummyCapture:
        def __init__(self, *_: object, **__: object) -> None:
            self.calls = 0

        def start(self) -> None:
            return None

        def read(self, _num_bytes: int) -> bytes:
            self.calls += 1
            if self.calls == 1:
                return b""
            if self.calls == 2:
                return b"audio"
            created_events[0].set()
            return b""

        def stop(self) -> None:
            return None

    class DummyProc:
        def __init__(self, *_: object, **__: object) -> None:
            self.pid = 999
            self.stdin: Any = None

        def terminate(self) -> None:
            return None

        def wait(self, *_: object, **__: object) -> int:
            return 0

        def kill(self) -> None:
            return None

        def poll(self) -> int | None:
            return None

    class DummyKISSClient:
        def __init__(self, *_: object, **__: object) -> None:
            self.closed = False

        def connect(self) -> None:
            return None

        def read_frame(self, timeout: float | None = None):  # type: ignore[no-untyped-def]
            raise KeyboardInterrupt

        def close(self) -> None:
            self.closed = True

    class FailingAPRSClient:
        def __init__(self, *_: object, **__: object) -> None:
            self.closed = False

        def connect(self) -> None:
            raise APRSISClientError("unavailable")

        def close(self) -> None:
            self.closed = True

    monkeypatch.setattr(listen, "RtlFmAudioCapture", DummyCapture)
    monkeypatch.setattr(listen.subprocess, "Popen", lambda *_a, **_k: DummyProc())
    monkeypatch.setattr(listen, "KISSClient", DummyKISSClient)
    monkeypatch.setattr(listen, "APRSISClient", FailingAPRSClient)

    exit_code = listen.run_listen(Namespace(config=None))

    assert exit_code == 0
    assert "APRS-IS connection failed" in caplog.text


def test_run_listen_timeout_triggers_polling(monkeypatch, tmp_path, caplog) -> None:
    caplog.set_level(logging.INFO, logger="neo_aprs.commands.listen")
    caplog.clear()
    _patch_signal(monkeypatch)

    config_path = tmp_path / "config.toml"
    config_dir = config_path.parent
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "direwolf.conf").write_text("test", encoding="utf-8")

    cfg = StationConfig(callsign="N0CALL-10", passcode="12345")

    monkeypatch.setattr(
        listen.config_module, "resolve_config_path", lambda *_: config_path
    )
    monkeypatch.setattr(listen.config_module, "load_config", lambda *_: cfg)
    monkeypatch.setattr(listen.config_module, "get_data_dir", lambda: tmp_path)

    class DummyCapture:
        def __init__(self, *_: object, **__: object) -> None:
            pass

        def start(self) -> None:
            return None

        def read(self, _num_bytes: int) -> bytes:
            return b"audio"

        def stop(self) -> None:
            return None

    class DummyProc:
        def __init__(self, *_: object, **__: object) -> None:
            self.pid = 123
            import io

            self.stdin = io.BytesIO()

        def terminate(self) -> None:
            return None

        def wait(self, *_: object, **__: object) -> int:
            return 0

        def kill(self) -> None:
            return None

        def poll(self) -> int | None:
            return None

    class DummyKISSClient:
        def __init__(self, *_: object, **__: object) -> None:
            self.calls = 0

        def connect(self) -> None:
            return None

        def read_frame(self, timeout: float | None = None):  # type: ignore[no-untyped-def]
            if self.calls == 0:
                self.calls += 1
                raise TimeoutError
            raise KeyboardInterrupt

        def close(self) -> None:
            return None

    report_calls: list[str] = []
    handle_calls: list[str] = []

    monkeypatch.setattr(listen, "RtlFmAudioCapture", DummyCapture)
    monkeypatch.setattr(listen.subprocess, "Popen", lambda *_a, **_k: DummyProc())
    monkeypatch.setattr(listen, "KISSClient", DummyKISSClient)
    monkeypatch.setattr(
        listen, "_report_audio_error", lambda queue: report_calls.append("called")
    )
    monkeypatch.setattr(
        listen,
        "_handle_keyboard_commands",
        lambda queue, path, *_args, **_kwargs: handle_calls.append("called"),
    )

    exit_code = listen.run_listen(Namespace(config=None, no_aprsis=True))

    assert exit_code == 0
    assert report_calls == ["called"]
    assert handle_calls == ["called"]


def test_run_listen_kiss_client_error(monkeypatch, tmp_path, caplog) -> None:
    caplog.set_level(logging.DEBUG, logger="neo_aprs.commands.listen")
    caplog.clear()
    _patch_signal(monkeypatch)

    config_path = tmp_path / "config.toml"
    config_dir = config_path.parent
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "direwolf.conf").write_text("test", encoding="utf-8")

    cfg = StationConfig(callsign="N0CALL-10", passcode="12345")

    monkeypatch.setattr(
        listen.config_module, "resolve_config_path", lambda *_: config_path
    )
    monkeypatch.setattr(listen.config_module, "load_config", lambda *_: cfg)

    class DummyCapture:
        def __init__(self, *_: object, **__: object) -> None:
            pass

        def start(self) -> None:
            return None

        def read(self, _num_bytes: int) -> bytes:
            return b"audio"

        def stop(self) -> None:
            return None

    class DummyProc:
        def __init__(self, *_: object, **__: object) -> None:
            self.pid = 321
            import io

            self.stdin = io.BytesIO()

        def terminate(self) -> None:
            return None

        def wait(self, *_: object, **__: object) -> int:
            return 0

        def kill(self) -> None:
            return None

        def poll(self) -> int | None:
            return None

    class DummyKISSClient:
        def __init__(self, *_: object, **__: object) -> None:
            pass

        def connect(self) -> None:
            return None

        def read_frame(self, timeout: float | None = None):  # type: ignore[no-untyped-def]
            raise KISSClientError("direwolf connection lost")

        def close(self) -> None:
            return None

    class PersistentThread:
        def __init__(self, *, target: Any, name: str, daemon: bool) -> None:
            self._target = target

        def start(self) -> None:
            return None

        def is_alive(self) -> bool:
            return True

        def join(self, timeout: float | None = None) -> None:
            return None

    monkeypatch.setattr(listen.threading, "Thread", PersistentThread)
    monkeypatch.setattr(listen, "RtlFmAudioCapture", DummyCapture)
    monkeypatch.setattr(listen.subprocess, "Popen", lambda *_a, **_k: DummyProc())
    monkeypatch.setattr(listen, "KISSClient", DummyKISSClient)

    exit_code = listen.run_listen(Namespace(config=None, no_aprsis=True))

    assert exit_code == 1
    assert "KISS connection error" in caplog.text
    assert "giving up" in caplog.text
    assert "Audio pump thread still running after timeout" in caplog.text


def test_run_listen_skips_bad_frame(monkeypatch, tmp_path, caplog) -> None:
    caplog.set_level(logging.INFO, logger="neo_aprs.commands.listen")
    caplog.clear()
    _patch_signal(monkeypatch)

    config_path = tmp_path / "config.toml"
    config_dir = config_path.parent
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "direwolf.conf").write_text("test", encoding="utf-8")

    cfg = StationConfig(callsign="N0CALL-10", passcode="12345")

    monkeypatch.setattr(
        listen.config_module, "resolve_config_path", lambda *_: config_path
    )
    monkeypatch.setattr(listen.config_module, "load_config", lambda *_: cfg)
    monkeypatch.setattr(listen.config_module, "get_data_dir", lambda: tmp_path)

    class DummyCapture:
        def __init__(self, *_: object, **__: object) -> None:
            pass

        def start(self) -> None:
            return None

        def read(self, _num_bytes: int) -> bytes:
            return b"audio"

        def stop(self) -> None:
            return None

    class DummyProc:
        def __init__(self, *_: object, **__: object) -> None:
            self.pid = 777
            import io

            self.stdin = io.BytesIO()

        def terminate(self) -> None:
            return None

        def wait(self, *_: object, **__: object) -> int:
            return 0

        def kill(self) -> None:
            return None

        def poll(self) -> int | None:
            return None

    from neo_aprs.aprs.kiss_client import KISSCommand, KISSFrame

    class DummyKISSClient:
        def __init__(self, *_: object, **__: object) -> None:
            self.calls = 0

        def connect(self) -> None:
            return None

        def read_frame(self, timeout: float | None = None) -> KISSFrame:
            if self.calls == 0:
                self.calls += 1
                return KISSFrame(port=0, command=KISSCommand.DATA, payload=b"RAW")
            raise KeyboardInterrupt

        def close(self) -> None:
            return None

    def fake_payload_to_tnc2(_payload: bytes) -> str:
        raise listen.AX25DecodeError("bad frame")

    monkeypatch.setattr(listen, "RtlFmAudioCapture", DummyCapture)
    monkeypatch.setattr(listen.subprocess, "Popen", lambda *_a, **_k: DummyProc())
    monkeypatch.setattr(listen, "KISSClient", DummyKISSClient)
    monkeypatch.setattr(listen, "kiss_payload_to_tnc2", fake_payload_to_tnc2)

    exit_code = listen.run_listen(Namespace(config=None, no_aprsis=True))

    assert exit_code == 0
    assert "Skipping undecodable frame" in caplog.text
