"""Tests for run_listen()'s exit code on unexpected WSPR capture failures.

See HARDENING.md item 3: a device/library init failure previously looked
like a normal shutdown to systemd because run_listen() always returned 0.
"""

from argparse import Namespace

import neo_wspr.commands.listen as listen_module
import neo_wspr.wspr.capture as capture_module


class _StubCapture:
    """Minimal WsprCapture stand-in with a controllable unexpected_stop."""

    def __init__(self, unexpected_stop: bool, **kwargs) -> None:
        self.unexpected_stop = unexpected_stop
        self._started = False

    def start(self) -> None:
        self._started = True

    def stop(self) -> None:
        return None

    def is_running(self) -> bool:
        # Exit the polling loop immediately, as if the background thread
        # already stopped (successfully or otherwise) before the first poll.
        return False


def _args() -> Namespace:
    return Namespace(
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
        band=None,
        run_label=None,
    )


def test_run_listen_returns_zero_on_clean_stop(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(
        capture_module,
        "WsprCapture",
        lambda **kwargs: _StubCapture(unexpected_stop=False, **kwargs),
    )
    monkeypatch.setattr(
        listen_module.config_module, "load_config", lambda *a, **k: None
    )
    monkeypatch.setattr(
        listen_module.config_module, "get_mode_data_dir", lambda *_a: tmp_path
    )
    monkeypatch.setattr(
        listen_module.config_module,
        "get_wspr_runs_dir",
        lambda *_a: tmp_path,
    )
    monkeypatch.setattr(
        listen_module.config_module, "get_logs_dir", lambda *_a: tmp_path
    )

    assert listen_module.run_listen(_args()) == 0


def test_run_listen_returns_nonzero_on_unexpected_stop(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(
        capture_module,
        "WsprCapture",
        lambda **kwargs: _StubCapture(unexpected_stop=True, **kwargs),
    )
    monkeypatch.setattr(
        listen_module.config_module, "load_config", lambda *a, **k: None
    )
    monkeypatch.setattr(
        listen_module.config_module, "get_mode_data_dir", lambda *_a: tmp_path
    )
    monkeypatch.setattr(
        listen_module.config_module,
        "get_wspr_runs_dir",
        lambda *_a: tmp_path,
    )
    monkeypatch.setattr(
        listen_module.config_module, "get_logs_dir", lambda *_a: tmp_path
    )

    assert listen_module.run_listen(_args()) != 0
