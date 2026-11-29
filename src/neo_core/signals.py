"""Turning shutdown signals into an ordinary interrupt."""

from __future__ import annotations

import signal
import threading
from contextlib import contextmanager
from typing import Iterator


@contextmanager
def shutdown_signals(stop_event: threading.Event) -> Iterator[None]:
    """Turn SIGINT and SIGTERM into ``KeyboardInterrupt`` while active.

    Without this, ``kill`` or ``systemctl stop`` ends the process at once, so
    nothing is cleaned up and a terminal in single-key mode stays that way.
    ``stop_event`` is set first. Previous handlers are restored on exit. Signal
    handlers can only be set from the main thread; elsewhere this does nothing.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    previous = {
        signal.SIGINT: signal.getsignal(signal.SIGINT),
        signal.SIGTERM: signal.getsignal(signal.SIGTERM),
    }

    def _handle_shutdown(signum, frame):  # type: ignore[no-untyped-def]
        stop_event.set()
        raise KeyboardInterrupt

    for sig in previous:
        signal.signal(sig, _handle_shutdown)
    try:
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
