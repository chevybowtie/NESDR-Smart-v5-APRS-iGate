from __future__ import annotations

import logging
import select
import termios
import threading
import tty
from datetime import datetime, timezone
from queue import Queue
from typing import cast

from neo_aprs.aprs.kiss_client import KISSClient, KISSClientError
from neo_aprs.commands import listen
from neo_core import term


def test_extract_station_from_message() -> None:
    message = "[000001] port=0 CALL1>APRS something"
    assert listen._extract_station_from_message(message) == "CALL1"
    assert listen._extract_station_from_message("no station info") is None


def test_handle_keyboard_commands_prints_summary(tmp_path, capsys) -> None:
    log_path = tmp_path / "neo-rx.log"
    now = datetime.now(timezone.utc)
    log_path.write_text(
        f"{now.strftime('%Y-%m-%dT%H:%M:%SZ')} [000001] port=0 CALL>APRS:PAYLOAD\n",
        encoding="utf-8",
    )

    queue: "Queue[str]" = Queue()
    queue.put("s")
    listen._handle_keyboard_commands(queue, log_path)

    captured = capsys.readouterr()
    assert "Station activity summary" in captured.out
    assert "CALL" in captured.out


def test_handle_keyboard_commands_ignores_other_keys(tmp_path, capsys) -> None:
    log_path = tmp_path / "neo-rx.log"
    log_path.write_text("dummy", encoding="utf-8")

    queue: "Queue[str]" = Queue()
    queue.put("x")
    listen._handle_keyboard_commands(queue, log_path)

    captured = capsys.readouterr()
    assert captured.out == ""


def test_report_audio_error_logs(caplog) -> None:
    caplog.set_level(logging.ERROR, logger="neo_aprs.commands.listen")
    queue: "Queue[Exception]" = Queue()
    queue.put(RuntimeError("boom"))

    listen._report_audio_error(queue)

    assert "Audio pipeline error" in caplog.text


def test_wait_for_kiss_retries(monkeypatch) -> None:
    calls: list[int] = []

    class FlakyClient:
        def __init__(self) -> None:
            self.invocation = 0

        def connect(self) -> None:
            self.invocation += 1
            calls.append(self.invocation)
            if self.invocation < 3:
                raise KISSClientError("boom")

    monkeypatch.setattr(listen.time, "sleep", lambda *_: None)

    client = cast(KISSClient, FlakyClient())
    assert listen._wait_for_kiss(client, attempts=5, delay=0.01) is True
    assert calls == [1, 2, 3]


def test_wait_for_kiss_exhausts_attempts(monkeypatch) -> None:
    class AlwaysFail:
        def connect(self) -> None:
            raise KISSClientError("nope")

    monkeypatch.setattr(listen.time, "sleep", lambda *_: None)

    client = cast(KISSClient, AlwaysFail())
    result = listen._wait_for_kiss(client, attempts=2, delay=0.01)
    assert result is False


def test_append_q_construct_adds_path() -> None:
    original = "CALL1>DST1,PATH1:payload"
    updated = listen._append_q_construct(original, "IGATE-10")
    assert updated == "CALL1>DST1,PATH1,qAO,IGATE-10:payload"


def test_append_q_construct_skips_existing_q() -> None:
    original = "CALL1>DST1,PATH1,qAR,OTHER:payload"
    updated = listen._append_q_construct(original, "IGATE-10")
    assert updated == original


def test_append_q_construct_handles_minimal_path() -> None:
    original = "CALL1>DST1:payload"
    updated = listen._append_q_construct(original, "igate")
    assert updated == "CALL1>DST1,qAO,IGATE:payload"


def test_start_keyboard_listener_reads_keys(monkeypatch) -> None:
    stop_event = threading.Event()
    command_queue: "Queue[str]" = Queue()

    class FakeStdin:
        def __init__(self) -> None:
            self.calls = 0

        def isatty(self) -> bool:
            return True

        def fileno(self) -> int:
            return 0

        def read(self, _size: int) -> str:
            self.calls += 1
            return "s" if self.calls == 1 else ""

    fake_stdin = FakeStdin()
    monkeypatch.setattr(term.sys, "stdin", fake_stdin)

    select_calls = {"count": 0}

    def fake_select(_inputs, *_args):  # type: ignore[no-untyped-def]
        select_calls["count"] += 1
        if select_calls["count"] == 1:
            return ([fake_stdin], [], [])
        stop_event.set()
        raise ValueError("done")

    monkeypatch.setattr(select, "select", fake_select)
    monkeypatch.setattr(termios, "tcgetattr", lambda _fd: ["orig"])
    monkeypatch.setattr(termios, "tcsetattr", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(tty, "setcbreak", lambda _fd: None)

    thread = term.start_keyboard_listener(stop_event, command_queue)
    assert thread is not None
    thread.join(timeout=1)
    assert not thread.is_alive()
    assert command_queue.get_nowait() == "s"
