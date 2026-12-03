"""``kill`` and ``systemctl stop`` must shut the listeners down cleanly."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import neo_core
from neo_core.signals import shutdown_signals

pty = pytest.importorskip("pty")
termios = pytest.importorskip("termios")


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_signal_becomes_keyboard_interrupt(signum: signal.Signals) -> None:
    stop = threading.Event()
    before = signal.getsignal(signum)

    with pytest.raises(KeyboardInterrupt):
        with shutdown_signals(stop):
            os.kill(os.getpid(), signum)
            time.sleep(1)

    assert stop.is_set()
    assert signal.getsignal(signum) is before


def test_repeated_signal_does_not_interrupt_cleanup() -> None:
    cleaned: list[str] = []

    with pytest.raises(KeyboardInterrupt):
        with shutdown_signals(threading.Event()):
            try:
                os.kill(os.getpid(), signal.SIGTERM)
                time.sleep(1)
            finally:
                os.kill(os.getpid(), signal.SIGTERM)
                os.kill(os.getpid(), signal.SIGINT)
                time.sleep(0.1)
                cleaned.append("done")

    assert cleaned == ["done"]


def test_signal_during_other_cleanup_does_not_interrupt_it() -> None:
    stop = threading.Event()

    with shutdown_signals(stop) as begin_cleanup:
        begin_cleanup()
        os.kill(os.getpid(), signal.SIGTERM)
        time.sleep(0.1)

    assert stop.is_set()


def test_does_nothing_outside_the_main_thread() -> None:
    outcome: list[str] = []

    def worker() -> None:
        with shutdown_signals(threading.Event()) as begin_cleanup:
            begin_cleanup()
            outcome.append("ran")

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join(timeout=5)

    assert outcome == ["ran"]


# Runs a real listen command with a capture that needs no hardware.
_LISTENER = """
import sys, time
from neo_core import cli

class Capture:
    unexpected_stop = False
    def __init__(self, **_): self.running = False
    def add_callback(self, _): pass
    def start(self): self.running = True; print("READY", flush=True)
    def stop(self):
        if self.running:
            print("STOPPING", flush=True)
            time.sleep(1)  # long enough for a second signal to arrive
            print("CAPTURE-STOPPED", flush=True)
        self.running = False
    def is_running(self): return self.running

import neo_adsb.adsb.capture, neo_wspr.wspr.capture
neo_adsb.adsb.capture.AdsbCapture = Capture
neo_wspr.wspr.capture.WsprCapture = Capture
sys.exit(cli.main(sys.argv[1:]))
"""


@pytest.mark.skipif(sys.platform != "linux", reason="needs a Linux terminal")
@pytest.mark.parametrize("mode", ["adsb", "wspr"])
def test_killed_listener_cleans_up_and_restores_terminal(
    mode: str, tmp_path: Path
) -> None:
    import fcntl

    source = tmp_path / "aircraft.json"
    source.write_text('{"aircraft": []}', encoding="utf-8")
    argv = [mode, "listen", "--data-dir", str(tmp_path / "data")]
    if mode == "adsb":
        argv += ["--json-path", str(source)]
    controller, terminal = pty.openpty()
    output = bytearray()

    def drain() -> None:
        try:
            while data := os.read(controller, 4096):
                output.extend(data)
        except OSError:
            pass

    def make_controlling_terminal() -> None:
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)

    reader = threading.Thread(target=drain, daemon=True)
    reader.start()
    process = subprocess.Popen(
        [sys.executable, "-c", _LISTENER, *argv],
        stdin=terminal,
        stdout=terminal,
        stderr=terminal,
        env={
            **os.environ,
            "PYTHONPATH": str(Path(neo_core.__file__).parents[1]),
            "XDG_CONFIG_HOME": str(tmp_path / "config"),
        },
        start_new_session=True,
        preexec_fn=make_controlling_terminal,
    )
    try:
        deadline = time.monotonic() + 15
        while b"READY" not in output and time.monotonic() < deadline:
            time.sleep(0.05)
        assert b"READY" in output, output.decode(errors="replace")
        assert not termios.tcgetattr(terminal)[3] & termios.ECHO

        process.send_signal(signal.SIGTERM)
        while b"STOPPING" not in output and time.monotonic() < deadline:
            time.sleep(0.05)
        process.send_signal(signal.SIGTERM)

        assert process.wait(timeout=15) == 0
        assert termios.tcgetattr(terminal)[3] & termios.ECHO
    finally:
        if process.poll() is None:
            process.kill()
        os.close(terminal)
        reader.join(timeout=2)
        os.close(controller)
    assert b"CAPTURE-STOPPED" in output
