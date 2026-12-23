"""Follow the APRS listener's log as it grows, like ``tail -f``.

``neo-rx aprs listen`` writes everything it prints to ``neo-rx.log``. When the
listener runs as a service nobody sees that output, so this command shows the
end of the log and then each new line as it is written.

The command prints its own output directly and never logs: a line logged here
would be written to the very file being followed.
"""

from __future__ import annotations

import os
import re
import sys
import time
from argparse import Namespace
from collections import deque
from pathlib import Path
from typing import Callable, TextIO

from neo_core import config as config_module

#: How often to look for new lines, in seconds.
POLL_INTERVAL_S = 0.5

# A decoded frame is logged as "<time>Z [000123] port=0 SRC>DEST,PATH:info".
_FRAME_LINE = re.compile(r"^\S+ \[\d+\] port=")


def _clean(line: str) -> str:
    """Drop NUL bytes, which a log can contain after a crash or a copy."""
    return line.replace("\0", "")


def _wanted(line: str, frames_only: bool) -> bool:
    return bool(line.strip()) and (not frames_only or bool(_FRAME_LINE.match(line)))


def _open(path: Path) -> TextIO | None:
    try:
        return path.open("r", encoding="utf-8", errors="replace")
    except OSError:
        return None


def _identity(stat: os.stat_result) -> tuple[int, int]:
    return stat.st_dev, stat.st_ino


def follow_log(
    path: Path,
    out: TextIO,
    *,
    lines: int = 20,
    frames_only: bool = False,
    poll_interval: float = POLL_INTERVAL_S,
    sleep: Callable[[float], None] = time.sleep,
    should_stop: Callable[[], bool] = lambda: False,
    notice: TextIO | None = None,
) -> None:
    """Print the last ``lines`` lines of ``path``, then each line added to it.

    Only decoded frames are shown if ``frames_only``. A log that does not exist
    yet is waited for. A log that is rotated (renamed, with a new file in its
    place) or truncated is followed from its start. Returns when
    ``should_stop()`` is true, which is checked between polls.
    """
    notice = notice if notice is not None else sys.stderr
    handle: TextIO | None = None
    identity: tuple[int, int] | None = None
    pending = ""
    first_open = True
    waiting_said = False
    try:
        while True:
            if handle is None:
                handle = _open(path)
                if handle is None:
                    if not waiting_said:
                        print(f"Waiting for {path} ...", file=notice, flush=True)
                        waiting_said = True
                else:
                    waiting_said = False
                    identity = _identity(os.fstat(handle.fileno()))
                    # The first time, show only the end; after a rotation, all.
                    limit = lines if first_open else None
                    first_open = False
                    shown: deque[str] = deque(maxlen=limit)
                    for raw in iter(handle.readline, ""):
                        if raw.endswith("\n"):
                            line = _clean(raw)
                            if _wanted(line, frames_only):
                                shown.append(line)
                        else:
                            pending = raw
                    out.writelines(shown)
                    out.flush()
            if handle is not None:
                wrote = False
                for raw in iter(handle.readline, ""):
                    pending += raw
                    if not pending.endswith("\n"):
                        continue  # half a line: wait for the rest
                    line = _clean(pending)
                    pending = ""
                    if _wanted(line, frames_only):
                        out.write(line)
                        wrote = True
                if wrote:
                    out.flush()
                handle, identity = _check_rotation(path, handle, identity)
                if handle is None:
                    pending = ""
            if should_stop():
                return
            sleep(poll_interval)
    finally:
        if handle is not None:
            handle.close()


def _check_rotation(
    path: Path, handle: TextIO, identity: tuple[int, int] | None
) -> tuple[TextIO | None, tuple[int, int] | None]:
    """Reopen the log if it was replaced; rewind it if it was truncated.

    Returns the handle to keep reading (None to reopen the path on the next poll).
    """
    try:
        current = path.stat()
    except OSError:
        return handle, identity  # renamed away, and the new file is not there yet
    if _identity(current) != identity:
        handle.close()
        return None, None
    if current.st_size < handle.tell():
        handle.seek(0)
    return handle, identity


def run_follow(args: Namespace) -> int:
    """Follow the APRS log until interrupted."""
    log_path = config_module.get_logs_dir("aprs") / "neo-rx.log"
    # Setting up logging creates an empty log, so say what is being waited for.
    try:
        if log_path.stat().st_size == 0:
            print(
                f"{log_path} is empty; waiting for the listener to write to it ...",
                file=sys.stderr,
                flush=True,
            )
    except OSError:
        pass  # follow_log says that it is waiting for the file
    try:
        follow_log(
            log_path,
            sys.stdout,
            lines=args.lines,
            frames_only=args.frames,
        )
    except KeyboardInterrupt:
        print()
    except BrokenPipeError:
        # The reader of our output (such as ``head``) has gone. Point stdout at
        # /dev/null so that closing it at exit does not fail again.
        try:
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        except (OSError, ValueError):
            pass
    return 0
