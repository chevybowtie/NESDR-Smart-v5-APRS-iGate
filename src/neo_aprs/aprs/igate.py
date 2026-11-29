"""Rules deciding which packets heard on RF may be forwarded to APRS-IS.

Implements the receive-direction rules published at
https://www.aprs-is.net/IGateDetails.aspx. Frames that are not AX.25 UI frames
are already rejected by :mod:`neo_aprs.aprs.ax25` before they get here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Any of these in a packet header means the sender, or an earlier hop, does not
# want (or must not have) the packet gated to APRS-IS.
_BLOCKED_HEADER_ENTRIES = frozenset({b"TCPIP", b"TCPXX", b"NOGATE", b"RFONLY"})
_LINE_BREAK = re.compile(rb"[\r\n]")
_THIRD_PARTY_TYPE = b"}"
_QUERY_TYPE = b"?"


@dataclass(slots=True, frozen=True)
class GateDecision:
    """Outcome of checking one packet against the gating rules.

    ``packet`` is the TNC2 line to forward, or ``None`` when the packet must
    not be gated, in which case ``reason`` says why.
    """

    packet: str | bytes | None
    reason: str | None = None


def evaluate_for_gating(packet: str | bytes) -> GateDecision:
    """Decide whether a TNC2 packet heard on RF may be sent to APRS-IS.

    The returned packet has the same type (text or bytes) as the input. It is
    cut at the first CR or LF so that one frame can never inject a second line
    into the APRS-IS stream. Third-party packets are unwrapped: the RF header
    and ``}`` are stripped, and the enclosed packet is checked against the same
    rules.
    """
    if isinstance(packet, bytes):
        return _evaluate_line(packet)
    decision = _evaluate_line(packet.encode("utf-8", errors="replace"))
    if isinstance(decision.packet, bytes):
        return GateDecision(decision.packet.decode("utf-8", errors="replace"))
    return decision


def _evaluate_line(packet: bytes) -> GateDecision:
    """Apply the gating rules to a packet in its wire (bytes) form."""
    line = _LINE_BREAK.split(packet, maxsplit=1)[0]

    while True:
        header, colon, info = line.partition(b":")
        source, arrow, route = header.partition(b">")
        if not (colon and arrow and source and route):
            return GateDecision(None, "malformed packet header")
        blocked = _find_blocked_entry(route)
        if blocked is not None:
            return GateDecision(None, f"{blocked} in packet header")
        if not info.startswith(_THIRD_PARTY_TYPE):
            break
        line = info[len(_THIRD_PARTY_TYPE) :]

    if info.startswith(_QUERY_TYPE):
        return GateDecision(None, "query packet")
    return GateDecision(line)


def _find_blocked_entry(route: bytes) -> str | None:
    """Return the first blocked entry in ``DEST[,PATH...]``, if there is one."""
    for entry in route.split(b","):
        name = entry.strip().rstrip(b"*").upper()
        if name in _BLOCKED_HEADER_ENTRIES:
            return name.decode("ascii")
    return None
