"""The station's own position beacon, sent directly to APRS-IS."""

from __future__ import annotations

import logging
import re
import time
from typing import Callable

from neo_core.config import StationConfig

# APRS "tocall" identifying packets created by this software. The registered
# allocation is APNEO? (https://github.com/aprsorg/aprs-deviceid/issues/245),
# so a sixth character is required.
SOFTWARE_TOCALL = "APNEO1"

BEACON_INITIAL_DELAY_S = 30.0
BEACON_INTERVAL_S = 30 * 60.0

# Map symbol: "#" (digipeater/gateway star) with an "I" overlay, for an iGate.
_SYMBOL_TABLE = "I"
_SYMBOL_CODE = "#"
_TOCALL_PATTERN = re.compile(r"[A-Z0-9]{1,6}")

logger = logging.getLogger(__name__)


def build_position_beacon(config: StationConfig) -> bytes | None:
    """Return the station's position packet in TNC2 form.

    Returns ``None`` when the configuration has no usable latitude and
    longitude, because there is then no position to report.
    """
    latitude, longitude = config.latitude, config.longitude
    if latitude is None or longitude is None:
        return None
    if not (-90.0 <= latitude <= 90.0 and -180.0 <= longitude <= 180.0):
        return None
    comment = config.beacon_comment or f"{config.callsign} Neo iGate"
    packet = (
        f"{config.callsign}>{resolve_tocall(config.software_tocall)},TCPIP*:!"
        f"{_format_angle(latitude, degree_digits=2, hemispheres='NS')}"
        f"{_SYMBOL_TABLE}"
        f"{_format_angle(longitude, degree_digits=3, hemispheres='EW')}"
        f"{_SYMBOL_CODE}"
        f"{' '.join(comment.splitlines())}"
    )
    return packet.encode("utf-8")


def resolve_tocall(configured: str | None) -> str:
    """Return the configured tocall if valid, otherwise the software's own."""
    if not configured:
        return SOFTWARE_TOCALL
    candidate = configured.strip().upper()
    if _TOCALL_PATTERN.fullmatch(candidate):
        return candidate
    logger.warning(
        "Ignoring invalid software_tocall %r; using %s", configured, SOFTWARE_TOCALL
    )
    return SOFTWARE_TOCALL


class BeaconSchedule:
    """Track when the next beacon should be sent.

    A beacon that falls due while there is no connection stays due, and is
    built and sent once when the connection returns; nothing is queued.
    """

    def __init__(
        self,
        *,
        initial_delay: float = BEACON_INITIAL_DELAY_S,
        interval: float = BEACON_INTERVAL_S,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._clock = clock or time.monotonic
        self._interval = interval
        self._next = self._clock() + initial_delay

    def due(self) -> bool:
        """True once the next beacon time has been reached."""
        return self._clock() >= self._next

    def mark_sent(self) -> None:
        """Schedule the following beacon one interval from now."""
        self._next = self._clock() + self._interval


def _format_angle(value: float, *, degree_digits: int, hemispheres: str) -> str:
    """Format decimal degrees as APRS ``DDMM.mmH`` / ``DDDMM.mmH``."""
    # Work in whole hundredths of a minute so rounding can never yield "60.00".
    degrees, hundredths = divmod(round(abs(value) * 6000), 6000)
    minutes, fraction = divmod(hundredths, 100)
    hemisphere = hemispheres[0] if value >= 0 else hemispheres[1]
    return f"{degrees:0{degree_digits}d}{minutes:02d}.{fraction:02d}{hemisphere}"
