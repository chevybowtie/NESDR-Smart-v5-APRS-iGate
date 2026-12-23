"""The keyboard listener must never leave the terminal with echo turned off.

Each test runs a real child process attached to a pseudo-terminal, because the
failure only appears when the interpreter exits.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from argparse import Namespace
from pathlib import Path

import pytest

import neo_core
from neo_adsb.commands import listen as adsb_listen
from neo_wspr.commands import listen as wspr_listen

pty = pytest.importorskip("pty")
termios = pytest.importorskip("termios")

_START = """
import queue, sys, threading
from neo_core.term import start_keyboard_listener
stop = threading.Event()
thread = start_keyboard_listener(stop, queue.Queue())
assert thread is not None
import termios
assert not termios.tcgetattr(sys.stdin.fileno())[3] & termios.ECHO
"""


@pytest.mark.parametrize(
    ("ending", "exit_code"),
    [
        pytest.param("", 0, id="exit-without-stopping"),
        pytest.param("thread.join(timeout=0.3)", 0, id="join-without-stopping"),
        pytest.param("raise SystemExit(1)", 1, id="early-failure"),
        pytest.param("raise RuntimeError('boom')", 1, id="crash"),
        pytest.param("raise KeyboardInterrupt", -2, id="ctrl-c"),
        pytest.param("stop.set(); thread.join()", 0, id="normal-stop"),
    ],
)
def test_terminal_is_restored(ending: str, exit_code: int) -> None:
    controller, terminal = pty.openpty()
    try:
        assert termios.tcgetattr(terminal)[3] & termios.ECHO
        source_root = str(Path(neo_core.__file__).parents[1])

        result = subprocess.run(
            [sys.executable, "-c", _START + ending],
            stdin=terminal,
            capture_output=True,
            env={**os.environ, "PYTHONPATH": source_root},
            timeout=20,
        )

        # A KeyboardInterrupt exits as 130 or by SIGINT, depending on Python.
        expected = {-2, 130} if exit_code == -2 else {exit_code}
        assert result.returncode in expected, result.stderr.decode()
        flags = termios.tcgetattr(terminal)[3]
        assert flags & termios.ECHO and flags & termios.ICANON
    finally:
        os.close(controller)
        os.close(terminal)


@pytest.mark.parametrize("module", [adsb_listen, wspr_listen], ids=["adsb", "wspr"])
def test_listener_stops_keyboard_thread_on_ctrl_c(
    module, tmp_path: Path, monkeypatch
) -> None:
    stop_events: list[threading.Event] = []

    class InterruptedCapture:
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
            raise KeyboardInterrupt

    monkeypatch.setenv("NEO_RX_DATA_DIR", str(tmp_path))
    monkeypatch.setattr("neo_adsb.adsb.capture.AdsbCapture", InterruptedCapture)
    monkeypatch.setattr("neo_wspr.wspr.capture.WsprCapture", InterruptedCapture)
    monkeypatch.setattr(module.config_module, "load_config", lambda *_: None)
    monkeypatch.setattr(
        module,
        "start_keyboard_listener",
        lambda stop_event, *_, **__: stop_events.append(stop_event),
    )
    source = tmp_path / "aircraft.json"
    source.write_text('{"aircraft": []}', encoding="utf-8")

    assert module.run_listen(Namespace(config=None, json_path=str(source))) == 0

    assert [event.is_set() for event in stop_events] == [True]
