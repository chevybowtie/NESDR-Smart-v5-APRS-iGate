"""The test suite must not touch the developer's own files."""

from __future__ import annotations

import logging
import os
import pwd
from pathlib import Path

from neo_core import cli
from neo_core import config as config_module


def test_tests_use_a_temporary_home(isolated_user_files: Path) -> None:
    real_home = Path(pwd.getpwuid(os.getuid()).pw_dir)

    for path in (
        Path.home(),
        config_module.get_config_dir(),
        config_module.get_data_dir(),
        config_module.get_logs_dir("aprs"),
    ):
        assert path.is_relative_to(isolated_user_files)
        assert not path.is_relative_to(real_home)


def test_a_command_logs_under_the_temporary_home(
    isolated_user_files: Path, monkeypatch
) -> None:
    monkeypatch.setattr(
        "neo_aprs.commands.diagnostics.run_diagnostics", lambda _args: 0
    )

    cli.main(["aprs", "diagnostics"])

    logs = [
        Path(handler.baseFilename)
        for handler in logging.getLogger().handlers
        if isinstance(handler, logging.FileHandler)
        and Path(handler.baseFilename).name == "neo-rx.log"
    ]
    assert logs
    assert all(log.is_relative_to(isolated_user_files) for log in logs)
