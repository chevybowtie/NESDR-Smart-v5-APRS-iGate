"""Shared test setup."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Iterator

import pytest


@pytest.fixture(autouse=True)
def isolated_user_files(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Path]:
    """Keep tests away from the developer's own configuration, data, and logs.

    Every test gets an empty home directory. Log handlers that a command adds
    are removed afterwards, so that later tests do not keep writing to them.
    """
    home: Path = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    for name, folder in (
        ("XDG_CONFIG_HOME", ".config"),
        ("XDG_DATA_HOME", ".local/share"),
        ("XDG_STATE_HOME", ".local/state"),
    ):
        monkeypatch.setenv(name, str(home / folder))
    for name in (
        "NEO_RX_CONFIG_PATH",
        "NEO_RX_DATA_DIR",
        "NEO_RX_INSTANCE_ID",
    ):
        monkeypatch.delenv(name, raising=False)

    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    yield home
    for handler in list(root.handlers):
        # pytest's own handlers are subclasses of these, or were there before.
        added = handler not in handlers
        ours = type(handler) is logging.StreamHandler or (
            isinstance(handler, logging.FileHandler)
            and Path(handler.baseFilename).name == "neo-rx.log"
        )
        if added and ours:
            root.removeHandler(handler)
            handler.close()
    root.setLevel(level)


@pytest.fixture(autouse=True)
def no_attached_sdr(monkeypatch):
    """Keep the setup wizard from running ``rtl_test`` on a real dongle."""
    from neo_aprs.commands import setup
    from neo_core.radio.rtl_test import SdrProbe

    monkeypatch.setattr(
        setup, "probe_sdr", lambda *_a, **_k: SdrProbe(problem="no SDR in the tests")
    )
