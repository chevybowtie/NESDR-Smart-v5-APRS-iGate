"""``neo-rx aprs follow``: show the APRS log as it is written."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Callable

import pytest

from neo_aprs.commands import follow
from neo_core import cli

FRAME = "2026-12-22T21:48:34Z [{n:06d}] port=0 N5RFX-7>APDR17,WA0D-1*:=3301.77N/\n"
STATUS = "2026-12-22T21:48:00Z Position beacon sent to APRS-IS\n"


def _frame(n: int) -> str:
    return FRAME.format(n=n)


def _run(
    path: Path,
    steps: list[Callable[[], None]],
    **options,
) -> str:
    """Follow ``path``, doing one of ``steps`` at each wait, then stop."""
    out = io.StringIO()
    remaining = list(steps)

    def sleep(_seconds: float) -> None:
        remaining.pop(0)()

    follow.follow_log(
        path,
        out,
        sleep=sleep,
        should_stop=lambda: not remaining,
        notice=io.StringIO(),
        **options,
    )
    return out.getvalue()


def _append(path: Path, text: str) -> Callable[[], None]:
    def step() -> None:
        with path.open("a", encoding="utf-8") as handle:
            handle.write(text)

    return step


def test_it_starts_with_the_last_lines(tmp_path: Path) -> None:
    log = tmp_path / "neo-rx.log"
    log.write_text("".join(_frame(n) for n in range(1, 8)), encoding="utf-8")

    shown = _run(log, [lambda: None], lines=3)

    assert shown == "".join(_frame(n) for n in (5, 6, 7))


def test_zero_lines_shows_only_what_is_added(tmp_path: Path) -> None:
    log = tmp_path / "neo-rx.log"
    log.write_text(_frame(1), encoding="utf-8")

    shown = _run(log, [_append(log, _frame(2)), lambda: None], lines=0)

    assert shown == _frame(2)


def test_new_lines_appear_as_they_are_written(tmp_path: Path) -> None:
    log = tmp_path / "neo-rx.log"
    log.write_text(_frame(1), encoding="utf-8")

    shown = _run(log, [_append(log, _frame(2)), _append(log, STATUS)], lines=5)

    assert shown == _frame(1) + _frame(2) + STATUS


def test_a_half_written_line_waits_for_its_end(tmp_path: Path) -> None:
    log = tmp_path / "neo-rx.log"
    log.write_text("", encoding="utf-8")
    half, rest = _frame(1)[:30], _frame(1)[30:]

    seen: list[str] = []
    out = io.StringIO()
    steps = [
        _append(log, half),
        lambda: seen.append(out.getvalue()),
        _append(log, rest),
    ]

    def sleep(_s: float) -> None:
        steps.pop(0)()

    follow.follow_log(
        log, out, sleep=sleep, should_stop=lambda: not steps, notice=io.StringIO()
    )

    assert seen == [""]  # nothing was shown for the half line
    assert out.getvalue() == _frame(1)


def test_frames_only_hides_status_messages(tmp_path: Path) -> None:
    log = tmp_path / "neo-rx.log"
    log.write_text(STATUS + _frame(1) + STATUS, encoding="utf-8")

    shown = _run(log, [_append(log, STATUS + _frame(2))], frames_only=True)

    assert shown == _frame(1) + _frame(2)


def test_it_waits_for_a_log_that_does_not_exist_yet(tmp_path: Path) -> None:
    log = tmp_path / "logs" / "neo-rx.log"
    notice = io.StringIO()
    out = io.StringIO()

    def create() -> None:
        log.parent.mkdir()
        log.write_text(_frame(1), encoding="utf-8")

    steps = [lambda: None, create, lambda: None]
    follow.follow_log(
        log,
        out,
        sleep=lambda _s: steps.pop(0)(),
        should_stop=lambda: not steps,
        notice=notice,
    )

    assert notice.getvalue().count("Waiting for") == 1
    assert out.getvalue() == _frame(1)


def test_a_rotated_log_is_followed_from_its_start(tmp_path: Path) -> None:
    log = tmp_path / "neo-rx.log"
    log.write_text(_frame(1), encoding="utf-8")

    def rotate() -> None:
        log.rename(tmp_path / "neo-rx.log.2026-12-21")
        log.write_text(_frame(2) + _frame(3), encoding="utf-8")

    shown = _run(log, [_append(log, _frame(9)), rotate, lambda: None], lines=5)

    assert shown == _frame(1) + _frame(9) + _frame(2) + _frame(3)


def test_lines_written_before_a_rotation_are_not_lost(tmp_path: Path) -> None:
    log = tmp_path / "neo-rx.log"
    log.write_text(_frame(1), encoding="utf-8")

    def rotate_after_a_write() -> None:
        _append(log, _frame(2))()
        log.rename(tmp_path / "neo-rx.log.old")
        log.write_text(_frame(3), encoding="utf-8")

    shown = _run(log, [rotate_after_a_write, lambda: None], lines=5)

    assert shown == _frame(1) + _frame(2) + _frame(3)


def test_the_gap_between_rotation_and_the_new_file_is_survived(
    tmp_path: Path,
) -> None:
    log = tmp_path / "neo-rx.log"
    log.write_text(_frame(1), encoding="utf-8")

    shown = _run(
        log,
        [
            lambda: log.rename(tmp_path / "neo-rx.log.old"),
            lambda: log.write_text(_frame(2), encoding="utf-8"),
            lambda: None,
        ],
        lines=5,
    )

    assert shown == _frame(1) + _frame(2)


def test_a_truncated_log_is_followed_from_its_start(tmp_path: Path) -> None:
    log = tmp_path / "neo-rx.log"
    log.write_text(_frame(1) + _frame(2), encoding="utf-8")

    shown = _run(
        log,
        [
            lambda: log.write_text("", encoding="utf-8"),
            lambda: None,
            _append(log, _frame(3)),
        ],
        lines=0,
    )

    assert shown == _frame(3)


def test_nul_bytes_and_bad_utf8_do_not_stop_it(tmp_path: Path) -> None:
    log = tmp_path / "neo-rx.log"
    log.write_bytes(b"\0\0" + _frame(1).encode() + b"bad \xff\xfe bytes\n")

    shown = _run(log, [lambda: None], lines=5)

    assert shown.startswith(_frame(1))
    assert "bad" in shown and "\0" not in shown


def test_blank_lines_are_skipped(tmp_path: Path) -> None:
    log = tmp_path / "neo-rx.log"
    log.write_text(_frame(1) + "\n\n" + _frame(2), encoding="utf-8")

    assert _run(log, [lambda: None]) == _frame(1) + _frame(2)


# -- The command ---------------------------------------------------------------------


def test_the_command_follows_the_aprs_log_and_leaves_quietly(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    monkeypatch.setenv("NEO_RX_DATA_DIR", str(tmp_path))
    log = tmp_path / "logs" / "aprs" / "neo-rx.log"
    log.parent.mkdir(parents=True)
    log.write_text(_frame(1) + STATUS, encoding="utf-8")

    def interrupt(_seconds: float) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(follow, "follow_log", _with_sleep(follow.follow_log, interrupt))

    status = follow.run_follow(
        cli.build_parser().parse_args(["aprs", "follow", "--frames", "-n", "5"])
    )

    assert status == 0
    assert capsys.readouterr().out == _frame(1) + "\n"


def _with_sleep(real, sleep):
    def wrapper(*args, **kwargs):
        return real(*args, sleep=sleep, **kwargs)

    return wrapper


def test_the_module_does_not_log() -> None:
    """Anything it logged would be written to the file being followed."""
    assert not hasattr(follow, "logging") and not hasattr(follow, "logger")


@pytest.mark.parametrize("value", ["-1", "x"])
def test_the_line_count_must_be_a_non_negative_number(value, capsys) -> None:
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["aprs", "follow", "-n", value])


def test_the_defaults_show_twenty_lines_and_everything() -> None:
    args = cli.build_parser().parse_args(["aprs", "follow"])

    assert (args.lines, args.frames) == (20, False)


# -- Closed pipes and a log that has nothing in it ------------------------------------


def test_a_closed_pipe_ends_the_command_quietly(tmp_path: Path) -> None:
    """``neo-rx aprs follow | head`` must not end in a traceback."""
    import os
    import subprocess
    import sys
    import time

    log = tmp_path / "logs" / "aprs" / "neo-rx.log"
    log.parent.mkdir(parents=True)
    log.write_text(_frame(1), encoding="utf-8")
    src = Path(__file__).resolve().parent.parent / "src"
    env = {**os.environ, "NEO_RX_DATA_DIR": str(tmp_path), "PYTHONPATH": str(src)}
    code = "import sys; from neo_core import cli; sys.exit(cli.main(['aprs','follow']))"
    process = subprocess.Popen(
        [sys.executable, "-c", code],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        text=True,
    )
    try:
        assert process.stdout is not None and process.stderr is not None
        assert process.stdout.readline() == _frame(1)
        process.stdout.close()  # like ``head`` exiting
        deadline = time.monotonic() + 15
        number = 2
        while process.poll() is None and time.monotonic() < deadline:
            _append(log, _frame(number))()  # writing to the closed pipe fails
            number += 1
            time.sleep(0.2)
        assert process.returncode == 0
        assert "Traceback" not in process.stderr.read()
    finally:
        process.kill()
        process.wait()
        if process.stderr is not None:
            process.stderr.close()


def test_a_broken_pipe_is_not_an_error(monkeypatch) -> None:
    def broken(*_args, **_kwargs) -> None:
        raise BrokenPipeError

    monkeypatch.setattr(follow, "follow_log", broken)

    status = follow.run_follow(cli.build_parser().parse_args(["aprs", "follow"]))

    assert status == 0


@pytest.mark.parametrize(
    ("content", "says_empty"), [("", True), (_frame(1), False), (None, False)]
)
def test_an_empty_log_says_what_is_being_waited_for(
    tmp_path: Path, monkeypatch, capsys, content: str | None, says_empty: bool
) -> None:
    monkeypatch.setenv("NEO_RX_DATA_DIR", str(tmp_path))
    log = tmp_path / "logs" / "aprs" / "neo-rx.log"
    log.parent.mkdir(parents=True)
    if content is not None:
        log.write_text(content, encoding="utf-8")
    monkeypatch.setattr(follow, "follow_log", lambda *_a, **_k: None)

    follow.run_follow(cli.build_parser().parse_args(["aprs", "follow"]))

    notice = capsys.readouterr().err
    assert ("is empty; waiting" in notice) is says_empty
