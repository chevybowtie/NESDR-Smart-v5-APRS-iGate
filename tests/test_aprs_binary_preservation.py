"""Packet data must reach APRS-IS exactly as heard on RF.

Altered copies of a packet defeat APRS-IS duplicate detection. See "Packets
modified by iGates" and the sections following it in
https://github.com/hessu/aprsc/blob/main/doc/IGATE-HINTS.md
"""

from __future__ import annotations

import io

import pytest

from neo_aprs.aprs.aprsis_client import APRSISClient, APRSISConfig
from neo_aprs.aprs.ax25 import kiss_payload_to_tnc2
from neo_aprs.aprs.igate import evaluate_for_gating
from neo_aprs.aprs.kiss_client import KISSClient, _kiss_escape
from neo_aprs.commands.listen import _append_q_construct

_HEADER = b"W1AW>APRS,qAO,N0CALL-10:"


def _ax25_frame(info: bytes) -> bytes:
    """Build a UI frame from W1AW to APRS carrying ``info``."""

    def address(callsign: str, *, last: bool) -> bytes:
        shifted = bytes(ord(char) << 1 for char in callsign.ljust(6))
        return shifted + bytes([0x60 | int(last)])

    return address("APRS", last=False) + address("W1AW", last=True) + b"\x03\xf0" + info


def _uplink(info: bytes) -> bytes:
    """Carry a frame from the KISS socket buffer to the APRS-IS socket."""
    kiss = KISSClient()
    kiss._buffer.extend(b"\xc0\x00" + _kiss_escape(_ax25_frame(info)) + b"\xc0")
    frame = kiss._extract_frame()
    assert frame is not None
    decision = evaluate_for_gating(kiss_payload_to_tnc2(frame.payload))
    assert isinstance(decision.packet, bytes)

    server_side = io.BytesIO()
    client = APRSISClient(APRSISConfig("unused", 1, "N0CALL-10", "12345"))
    client._writer = server_side  # type: ignore[assignment]
    client.send_packet(_append_q_construct(decision.packet, "N0CALL-10"))
    return server_side.getvalue()


@pytest.mark.parametrize(
    "info",
    [
        pytest.param(b">a\x00b\x00\x00c", id="nul-bytes"),
        pytest.param("hi".encode("utf-16-le"), id="utf-16"),
        pytest.param(b"`\x1c\x1dxyz", id="mic-e-control-bytes"),
        pytest.param(b">\xff\xfe\x80", id="invalid-utf-8"),
        pytest.param(b">\xc0\xdb\xdc\xdd", id="kiss-special-bytes"),
        pytest.param(b">trailing spaces   ", id="trailing-spaces"),
        pytest.param(b">tabs\t\t", id="trailing-tabs"),
        pytest.param(
            b">" + bytes(value for value in range(256) if value not in (10, 13)),
            id="every-byte-but-cr-and-lf",
        ),
    ],
)
def test_information_field_is_sent_unchanged(info: bytes) -> None:
    assert _uplink(info) == _HEADER + info + b"\n"


@pytest.mark.parametrize(
    "info",
    [b">keep\rdrop", b">keep\ndrop", b">keep\r\ndrop", b">keep\ndrop\rdrop"],
)
def test_only_the_first_line_is_sent(info: bytes) -> None:
    assert _uplink(info) == _HEADER + b">keep\n"
