"""Terminal helpers for optional colorized output and keyboard input."""

from __future__ import annotations

import atexit
import os
import sys
import threading
from collections.abc import Callable, Mapping
from queue import Queue, Empty
from typing import Any, Literal

ColorLevel = Literal["ok", "warning", "error", "info"]

_ANSI = {
    "reset": "\x1b[0m",
    "green": "\x1b[32m",
    "yellow": "\x1b[33m",
    "red": "\x1b[31m",
    "blue": "\x1b[34m",
}


def supports_color() -> bool:
    """Return True if output should be coloured: not ``NO_COLOR``, and a terminal."""
    if os.getenv("NO_COLOR"):
        return False
    return sys.stdout.isatty()


def _color_wrap(text: str, code: str, enabled: bool) -> str:
    if not enabled or code not in _ANSI:
        return text
    return f"{_ANSI[code]}{text}{_ANSI['reset']}"


def status_label(level: ColorLevel, *, enabled: bool = True) -> str:
    """Return a fixed-width label such as ``[OK     ]`` for ``level``, coloured if ``enabled``."""
    normalized = level.lower()
    if normalized == "ok":
        return _color_wrap("[OK     ]", "green", enabled)
    if normalized == "warning":
        return _color_wrap("[WARNING]", "yellow", enabled)
    if normalized == "error":
        return _color_wrap("[ERROR  ]", "red", enabled)
    return _color_wrap("[INFO   ]", "blue", enabled)


def start_keyboard_listener(
    stop_event: threading.Event,
    command_queue: Queue[str],
    *,
    name: str = "neo-rx-keyboard",
) -> threading.Thread | None:
    """Start a background thread that reads single keypress characters from stdin.

    Returns None if stdin is not a TTY, required modules are unavailable,
    or terminal setup fails. Otherwise returns the started thread.

    The worker thread runs until stop_event is set, reading keypresses with
    select() and pushing them to command_queue. Terminal settings are restored
    when the thread exits, or when the program exits while it is still running.

    Args:
        stop_event: Signal to stop the listener thread.
        command_queue: Queue to receive single-character keypresses.
        name: Thread name for debugging.

    Returns:
        Started thread, or None if keyboard listening is not possible.
    """
    # Guard against test monkeypatching that removes Event.wait
    try:
        if not hasattr(threading.Event(), "wait"):
            return None
    except Exception:
        return None

    if not sys.stdin.isatty():
        return None

    terminal = _enter_cbreak_mode()
    if terminal is None:
        return None
    select_module, restore_terminal = terminal

    def worker() -> None:
        try:
            _forward_keypresses(select_module, stop_event, command_queue)
        finally:
            restore_terminal()
            atexit.unregister(restore_terminal)

    # The worker is a daemon thread, so its cleanup is skipped if the program
    # exits while it is still running; this covers that case.
    atexit.register(restore_terminal)
    thread = threading.Thread(target=worker, name=name, daemon=True)
    thread.start()
    return thread


def _enter_cbreak_mode() -> tuple[Any, Callable[[], None]] | None:
    """Put stdin in cbreak mode, so single keypresses can be read.

    Returns the ``select`` module and a function that restores the terminal, or
    None if the modules are unavailable or the terminal cannot be set up.
    """
    try:
        import select
        import termios
        import tty
    except ImportError:
        return None

    try:
        fd = sys.stdin.fileno()
        old_settings = termios.tcgetattr(fd)
        tty.setcbreak(fd)
    except (OSError, ValueError, termios.error):
        return None

    def restore_terminal() -> None:
        try:
            termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)
        except termios.error:
            pass

    return select, restore_terminal


def _forward_keypresses(
    select_module: Any, stop_event: threading.Event, command_queue: Queue[str]
) -> None:
    """Read keypresses from stdin into ``command_queue`` until ``stop_event`` is set."""
    while not stop_event.is_set():
        try:
            readable, _, _ = select_module.select([sys.stdin], [], [], 0.1)
        except (OSError, ValueError):
            break
        if sys.stdin in readable:
            try:
                ch = sys.stdin.read(1)
            except (OSError, ValueError):
                break
            if ch:
                command_queue.put(ch)


def process_commands(
    queue: Queue[str],
    handlers: Mapping[str, Callable[[], object]],
    *,
    default: Callable[[], object] | None = None,
) -> None:
    """Drain queue and dispatch to handlers by single-character key.

    Args:
        queue: Source of keypress strings.
        handlers: Mapping of lowercased keys to no-arg callables.
        default: Optional callable invoked when no handler exists for a key.
    """
    while True:
        try:
            cmd = queue.get_nowait()
        except Empty:
            break
        key = cmd.lower()
        fn = handlers.get(key)
        if fn is not None:
            try:
                fn()
            except Exception:
                # Swallow exceptions from handlers to avoid crashing the loop
                pass
        elif default is not None:
            try:
                default()
            except Exception:
                pass
