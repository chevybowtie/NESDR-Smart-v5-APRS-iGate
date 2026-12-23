"""Tests for how ``scripts/release.py`` builds and uploads the packages.

Nothing is built or uploaded: the commands the script would run are recorded.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "release.py"


@pytest.fixture
def release() -> ModuleType:
    spec = importlib.util.spec_from_file_location("release_script", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def commands(release, monkeypatch) -> list[list[str]]:
    """Record commands; imitate "python -m build" by creating a wheel."""
    recorded: list[list[str]] = []

    def fake_run(command, cwd=None, capture=True) -> str:
        recorded.append(command)
        if command[1:3] == ["-m", "build"]:
            source = Path(command[3])
            # Like the real tool, default to <source>/dist.
            if "--outdir" in command:
                outdir = Path(command[command.index("--outdir") + 1])
            else:
                outdir = source / "dist"
            outdir.mkdir(parents=True, exist_ok=True)
            (outdir / f"{source.name}-1.0-py3-none-any.whl").touch()
        return ""

    monkeypatch.setattr(release, "run_command", fake_run)
    # Pretend the build and upload tools are installed.
    monkeypatch.setattr(release.importlib.util, "find_spec", lambda name: object())
    return recorded


def test_every_package_is_built_into_one_directory(
    release, commands, tmp_path: Path, capsys
) -> None:
    release.build_packages(tmp_path, dry_run=False)

    assert len(commands) == len(release.PACKAGES) == 6
    assert len(list((tmp_path / "dist").glob("*.whl"))) == 6
    assert list(tmp_path.glob("src/*/dist")) == []
    assert "Built 6 wheels" in capsys.readouterr().out


def test_upload_covers_the_directory_that_was_built(
    release, commands, tmp_path: Path
) -> None:
    release.upload_to_pypi(tmp_path, dry_run=False)

    assert [command[1:] for command in commands] == [
        ["-m", "twine", "upload", "dist/*"]
    ]


@pytest.mark.parametrize("step", ["build_packages", "upload_to_pypi"])
def test_dry_run_runs_nothing(release, commands, tmp_path: Path, step: str) -> None:
    getattr(release, step)(tmp_path, dry_run=True)

    assert commands == []
    assert list(tmp_path.iterdir()) == []
