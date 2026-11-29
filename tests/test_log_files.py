"""Every ``neo-rx.log`` must live in the right directory and rotate."""

from __future__ import annotations

import logging
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path
from typing import Iterator

import pytest

from neo_adsb.commands import listen as adsb_listen
from neo_core import cli
from neo_core import config as config_module


@pytest.fixture(autouse=True)
def isolated_logging(tmp_path: Path, monkeypatch) -> Iterator[None]:
    """Run in a temporary directory and restore logging and environment after."""
    for name in ("NEO_RX_DATA_DIR", "NEO_RX_INSTANCE_ID"):
        # Set first, so that values written by the CLI are removed afterwards.
        monkeypatch.setenv(name, "placeholder")
        monkeypatch.delenv(name)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    monkeypatch.chdir(tmp_path)
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    root.handlers = []
    yield
    for handler in root.handlers:
        handler.close()
    root.handlers, root.level = handlers, level


def _file_handlers() -> list[logging.FileHandler]:
    return [
        handler
        for handler in logging.getLogger().handlers
        if isinstance(handler, logging.FileHandler)
    ]


@pytest.mark.parametrize(
    ("options", "directory"),
    [
        ([], "xdg/neo-rx/logs/adsb"),
        (["--instance-id", "rig"], "xdg/neo-rx/instances/rig/logs/adsb"),
        (["--data-dir", "data"], "data/logs/adsb"),
        (
            ["--data-dir", "data", "--instance-id", "rig"],
            "data/instances/rig/logs/adsb",
        ),
        (
            ["--data-dir", "{tmp}/abs", "--instance-id", "rig"],
            "abs/instances/rig/logs/adsb",
        ),
    ],
)
def test_adsb_listen_has_exactly_one_rotating_log(
    options: list[str], directory: str, tmp_path: Path, monkeypatch
) -> None:
    seen: list[list[logging.FileHandler]] = []

    def fake_listen(args) -> int:
        adsb_listen._ensure_file_logging()
        logging.getLogger("test").warning("ONE-LINE")
        seen.append(_file_handlers())
        return 0

    monkeypatch.setattr(adsb_listen, "run_listen", fake_listen)
    argv = [option.replace("{tmp}", str(tmp_path)) for option in options]

    assert cli.main(["adsb", "listen", *argv]) == 0

    (handler,) = seen[0]
    assert isinstance(handler, TimedRotatingFileHandler)
    log_file = tmp_path / directory / "neo-rx.log"
    assert Path(handler.baseFilename) == log_file
    assert log_file.read_text(encoding="utf-8").count("ONE-LINE") == 1
    # Commands that read the log look in the same place.
    assert config_module.get_logs_dir("adsb").resolve() == log_file.parent
    assert list(tmp_path.rglob("neo-rx.log")) == [log_file]


def test_adsb_fallback_log_rotates_with_the_configured_retention(
    monkeypatch,
) -> None:
    """Without the command line having set up logging, the listener does."""
    monkeypatch.setenv("NEO_RX_LOG_RETENTION_WEEKS", "3")

    adsb_listen._ensure_file_logging()
    adsb_listen._ensure_file_logging()

    (handler,) = _file_handlers()
    assert isinstance(handler, TimedRotatingFileHandler)
    assert (handler.when, handler.backupCount, handler.utc) == ("W0", 3, True)
    assert handler.formatter is not None
    assert handler.formatter._fmt == "%(asctime)sZ %(message)s"
