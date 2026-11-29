"""Choosing an RTL-SDR by serial number or index."""

from __future__ import annotations

from typing import Callable, Sequence


def find_device_index(
    selector: str, device_count: int, read_serials: Callable[[], Sequence[str]]
) -> int | None:
    """Return the index of the device named by ``selector``, or None.

    Matches the way ``rtl_fm -d`` reads its argument, so that every mode agrees:
    a number below ``device_count`` is an index; otherwise the first serial
    equal to ``selector``, starting with it, or ending with it. Serial numbers
    are read only if needed.
    """
    if selector.isdecimal() and int(selector) < device_count:
        return int(selector)
    serials = list(read_serials())
    for matches in (str.__eq__, str.startswith, str.endswith):
        for index, serial in enumerate(serials):
            if matches(serial, selector):
                return index
    return None
