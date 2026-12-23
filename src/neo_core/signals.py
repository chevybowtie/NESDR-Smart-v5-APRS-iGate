"""Turning shutdown signals into an ordinary interrupt."""

from __future__ import annotations

import signal
import threading
from contextlib import contextmanager
from typing import Callable, Iterator


@contextmanager
def shutdown_signals(stop_event: threading.Event) -> Iterator[Callable[[], None]]:
    """Turn SIGINT and SIGTERM into ``KeyboardInterrupt`` while active.

    Without this, ``kill`` or ``systemctl stop`` ends the process at once, so
    nothing is cleaned up and a terminal in single-key mode stays that way.

    Only the first signal raises: a repeat would otherwise interrupt the cleanup
    the first one started. Call the yielded function when cleanup begins for any
    other reason, so that a signal arriving then does not interrupt it either.
    Every signal sets ``stop_event``. Previous handlers are restored on exit. Signal
    handlers can only be set from the main thread; elsewhere this does nothing.
    """
    if threading.current_thread() is not threading.main_thread():
        yield lambda: None
        return

    previous = {
        signal.SIGINT: signal.getsignal(signal.SIGINT),
        signal.SIGTERM: signal.getsignal(signal.SIGTERM),
    }

    cleaning_up = False

    def _begin_cleanup() -> None:
        nonlocal cleaning_up
        cleaning_up = True

    def _handle_shutdown(signum, frame):  # type: ignore[no-untyped-def]
        stop_event.set()
        if cleaning_up:
            return
        _begin_cleanup()
        raise KeyboardInterrupt

    for sig in previous:
        signal.signal(sig, _handle_shutdown)
    try:
        yield _begin_cleanup
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
