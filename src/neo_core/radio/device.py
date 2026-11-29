"""Choosing an RTL-SDR by serial number or index."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Sequence

from neo_core.config import load_devices, save_device

LOG = logging.getLogger(__name__)

_MODE_NAMES = {"aprs": "APRS", "wspr": "WSPR", "adsb": "ADS-B"}


@dataclass(frozen=True, slots=True)
class DeviceChoice:
    """The RTL-SDR that one mode should use."""

    device: str | None  # None if nothing was chosen: the first device
    saved: bool = False  # True if the choice came from the configuration
    shared_with: tuple[str, ...] = ()  # other modes saved with this device

    @property
    def sharing_warning(self) -> str | None:
        """Explain the clash if another mode is saved with the same device."""
        if not self.shared_with:
            return None
        others = " and ".join(_MODE_NAMES[mode] for mode in self.shared_with)
        return (
            f"RTL-SDR {self.device!r} is also saved for {others}; "
            "only one program can use it at a time"
        )


def choose_device(
    mode: str, requested: str | None, config_path: str | Path | None = None
) -> DeviceChoice:
    """Return ``requested`` (``--device-id``), else the device saved for ``mode``.

    Saved values are compared as written, so an index and a serial number that
    name the same dongle are not recognised as shared. Raises ValueError if the
    saved choice is needed but cannot be read.
    """
    try:
        saved = load_devices(config_path)
    except ValueError:
        if requested is None:
            raise
        saved = {}
    device = requested if requested is not None else saved.get(mode)
    shared_with = tuple(
        other for other, value in saved.items() if other != mode and value == device
    )
    return DeviceChoice(
        device,
        saved=requested is None and device is not None,
        shared_with=shared_with,
    )


def save_chosen_device(
    mode: str, device: str, config_path: str | Path | None = None
) -> bool:
    """Save ``device`` for ``mode`` and report it. Return False on failure."""
    try:
        path = save_device(mode, device, config_path)
    except (OSError, ValueError) as exc:
        LOG.error("Could not save the RTL-SDR choice: %s", exc)
        return False
    LOG.info("Saved RTL-SDR %r for %s in %s", device, _MODE_NAMES[mode], path)
    warning = choose_device(mode, device, config_path).sharing_warning
    if warning:
        LOG.warning("%s", warning)
    return True


def list_serials(driver: Any) -> list[str]:
    """Return the serial numbers that the ``pyrtlsdr`` class ``driver`` sees."""
    return [
        serial.decode() if isinstance(serial, bytes) else str(serial)
        for serial in driver.get_device_serial_addresses()
    ]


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
