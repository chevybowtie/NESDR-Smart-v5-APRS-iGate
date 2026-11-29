"""The ADS-B summary quietens logging briefly and must always restore it."""

from __future__ import annotations

import logging
from typing import Iterator

import pytest

from neo_adsb.commands import listen


class FakeTimer:
    """A timer that fires only when the test says so."""

    created: list["FakeTimer"] = []

    def __init__(self, seconds: float, function, args=()) -> None:
        self.seconds, self.function, self.args = seconds, function, args
        self.started = self.cancelled = self.daemon = False
        FakeTimer.created.append(self)

    def start(self) -> None:
        self.started = True

    def cancel(self) -> None:
        self.cancelled = True

    def fire(self) -> None:
        self.function(*self.args)


@pytest.fixture(autouse=True)
def timers(monkeypatch) -> Iterator[list[FakeTimer]]:
    FakeTimer.created = []
    monkeypatch.setattr(listen.threading, "Timer", FakeTimer)
    root = logging.getLogger()
    level = root.level
    root.setLevel(logging.INFO)
    yield FakeTimer.created
    root.setLevel(level)


def _level() -> int:
    return logging.getLogger().level


def test_summary_twice_restores_the_original_level(timers) -> None:
    monitor = listen._TrafficMonitor(quiet=True)

    monitor.show_summary()
    monitor.show_summary()

    assert _level() == logging.WARNING
    first, second = timers
    assert first.cancelled and second.started and second.daemon
    second.fire()
    assert _level() == logging.INFO


def test_superseded_timer_does_not_end_the_new_pause(timers) -> None:
    pause = listen._LoggingPause()
    pause.start(5.0)
    pause.start(5.0)

    # The first timer fired just as it was being replaced.
    timers[0].fire()

    assert _level() == logging.WARNING


def test_closing_the_monitor_ends_a_pause(timers) -> None:
    monitor = listen._TrafficMonitor(quiet=True)
    monitor.show_summary()

    monitor.close()

    assert _level() == logging.INFO
    assert timers[0].cancelled
    # A late timer and a second close change nothing.
    logging.getLogger().setLevel(logging.DEBUG)
    timers[0].fire()
    monitor.close()
    assert _level() == logging.DEBUG


@pytest.mark.parametrize("level", [logging.ERROR, logging.CRITICAL])
def test_pause_never_makes_logging_more_talkative(timers, level: int) -> None:
    logging.getLogger().setLevel(level)
    pause = listen._LoggingPause()

    pause.start(5.0)

    assert _level() == level
    timers[0].fire()
    assert _level() == level


def test_a_new_pause_after_expiry_remembers_the_current_level(timers) -> None:
    pause = listen._LoggingPause()
    pause.start(5.0)
    timers[0].fire()
    logging.getLogger().setLevel(logging.DEBUG)

    pause.start(5.0)
    timers[1].fire()

    assert _level() == logging.DEBUG
