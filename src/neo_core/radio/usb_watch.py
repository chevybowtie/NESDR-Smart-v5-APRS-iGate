"""Notice when an SDR drops off the USB bus and comes back.

A dongle that re-enumerates (a knocked cable, a power glitch) gets a new
USB device number. A running ``rtl_fm`` keeps its handle to the old one and
neither fails nor receives anything. Linux exposes each device's number in
sysfs, so comparing it over time reveals the change without root or extra
libraries.
"""

from __future__ import annotations

import enum
import logging
import time
from pathlib import Path

logger = logging.getLogger(__name__)

SYSFS_USB_DEVICES = Path("/sys/bus/usb/devices")
_DEFAULT_POLL_INTERVAL_S = 5.0


class UsbEvent(enum.Enum):
    """What a poll found."""

    GONE = "gone"
    REAPPEARED = "reappeared"


class UsbDeviceWatch:
    """Watch one USB device, found by serial number, for re-enumeration."""

    def __init__(
        self,
        device: int | str | None,
        *,
        root: Path = SYSFS_USB_DEVICES,
        poll_interval_s: float = _DEFAULT_POLL_INTERVAL_S,
    ) -> None:
        self._serial = device if isinstance(device, str) else None
        self._root = root
        self._poll_interval_s = poll_interval_s
        self._next_poll = 0.0
        self._known: tuple[str, str] | None = None  # (port path, device number)
        self._missing = False
        self.disabled_reason: str | None = None

    @property
    def active(self) -> bool:
        """True once the device was found and is being watched."""
        return self._known is not None

    def arm(self) -> bool:
        """Locate the device and remember its number; return whether it works.

        On False, ``disabled_reason`` says why the watch cannot run, and
        ``poll`` does nothing.
        """
        self.disabled_reason = None
        self._known = None
        self._missing = False
        if self._serial is None:
            self.disabled_reason = "the device is chosen by index, not serial number"
            return False
        matches = self._matches()
        if not matches:
            self.disabled_reason = f"no USB device has serial {self._serial}"
        elif len(matches) > 1:
            self.disabled_reason = (
                f"{len(matches)} USB devices share serial {self._serial}"
            )
        else:
            self._known = matches[0]
        return self._known is not None

    def resync(self) -> None:
        """Accept the device's current number, after the caller restarted it."""
        if self._known is None:
            return
        matches = self._matches()
        if len(matches) == 1:
            self._known = matches[0]
            self._missing = False
        elif not matches:
            self._missing = True

    def poll(self) -> UsbEvent | None:
        """Report GONE once when the device vanishes, and REAPPEARED once when
        it returns under a different number. Rate-limited; most calls return
        None immediately.
        """
        if self._known is None:
            return None
        now = time.monotonic()
        if now < self._next_poll:
            return None
        self._next_poll = now + self._poll_interval_s

        matches = self._matches()
        if not matches:
            if self._missing:
                return None
            self._missing = True
            return UsbEvent.GONE
        if len(matches) > 1:
            return None
        current = matches[0]
        self._missing = False
        if current != self._known:
            self._known = current
            return UsbEvent.REAPPEARED
        return None

    def _matches(self) -> list[tuple[str, str]]:
        found: list[tuple[str, str]] = []
        try:
            entries = sorted(self._root.iterdir())
        except OSError:
            return found
        for entry in entries:
            try:
                serial = (entry / "serial").read_text().strip()
                number = (entry / "devnum").read_text().strip()
            except OSError:
                continue
            if serial == self._serial:
                found.append((entry.name, number))
        return found
