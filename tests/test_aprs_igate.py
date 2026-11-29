"""Tests for the RF to APRS-IS gating rules."""

from __future__ import annotations

import pytest

from neo_aprs.aprs.igate import evaluate_for_gating


@pytest.mark.parametrize(
    "packet",
    [
        b"N0CALL>APRS:>status",
        b"N0CALL-9>APRS,WIDE1-1*,WIDE2-1:!3000.00N/09700.00W>mobile",
        # Blocked words only matter in the header, not in the message text.
        b"N0CALL>APRS:>NOGATE RFONLY TCPIP",
        # ... and only as a whole header entry.
        b"N0CALL>APRS,NOGATE2:>status",
    ],
)
def test_ordinary_packets_are_gated_unchanged(packet: bytes) -> None:
    decision = evaluate_for_gating(packet)

    assert decision.packet == packet
    assert decision.reason is None


@pytest.mark.parametrize("entry", ["TCPIP", "TCPXX", "NOGATE", "RFONLY"])
@pytest.mark.parametrize("form", ["{}", "{}*", "WIDE1-1*,{}", "{},WIDE2-1"])
def test_blocked_path_entries_are_not_gated(entry: str, form: str) -> None:
    path = form.format(entry)

    decision = evaluate_for_gating(f"N0CALL>APRS,{path}:>status".encode())

    assert decision.packet is None
    assert decision.reason == f"{entry} in packet header"


def test_blocked_entries_are_matched_case_insensitively() -> None:
    assert evaluate_for_gating(b"N0CALL>APRS,nogate:>x").packet is None


@pytest.mark.parametrize("info", [b"?APRS?", b"?IGATE?"])
def test_queries_are_not_gated(info: bytes) -> None:
    decision = evaluate_for_gating(b"N0CALL>APRS:" + info)

    assert decision.packet is None
    assert decision.reason == "query packet"


def test_third_party_packet_is_unwrapped() -> None:
    packet = b"N0CALL>APRS,WIDE1-1*:}W1AW>APRS,WIDE2-1:>relayed"

    assert evaluate_for_gating(packet).packet == b"W1AW>APRS,WIDE2-1:>relayed"


def test_nested_third_party_packet_is_fully_unwrapped() -> None:
    packet = b"A1A>APRS:}B2B>APRS:}C3C>APRS:>deep"

    assert evaluate_for_gating(packet).packet == b"C3C>APRS:>deep"


@pytest.mark.parametrize(
    "packet",
    [
        # The enclosed packet came from the Internet.
        b"N0CALL>APRS:}W1AW>APRS,TCPIP,N0CALL*:>from-is",
        b"N0CALL>APRS:}W1AW>APRS,TCPXX*:>from-is",
        # The RF header itself forbids gating.
        b"N0CALL>APRS,NOGATE:}W1AW>APRS:>relayed",
        # A query does not become gateable by being wrapped.
        b"N0CALL>APRS:}W1AW>APRS:?APRS?",
        # Nothing usable inside the wrapper.
        b"N0CALL>APRS:}garbage",
    ],
)
def test_blocked_third_party_packets_are_not_gated(packet: bytes) -> None:
    assert evaluate_for_gating(packet).packet is None


@pytest.mark.parametrize("separator", [b"\r", b"\n", b"\r\n"])
def test_packet_is_cut_at_first_line_break(separator: bytes) -> None:
    packet = b"N0CALL>APRS:>one" + separator + b"W1AW>APRS,NOGATE:>two"

    assert evaluate_for_gating(packet).packet == b"N0CALL>APRS:>one"


@pytest.mark.parametrize(
    "packet", [b"", b"no header", b"N0CALL>APRS", b">APRS:x", b"N0CALL>:x"]
)
def test_malformed_packets_are_not_gated(packet: bytes) -> None:
    decision = evaluate_for_gating(packet)

    assert decision.packet is None
    assert decision.reason == "malformed packet header"


def test_text_input_returns_text() -> None:
    assert evaluate_for_gating("N0CALL>APRS:>text").packet == "N0CALL>APRS:>text"


def test_binary_information_field_is_preserved() -> None:
    packet = b"N0CALL>APRS:`\x1c\xff\x00data"

    assert evaluate_for_gating(packet).packet == packet
