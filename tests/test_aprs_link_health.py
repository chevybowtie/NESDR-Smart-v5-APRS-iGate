"""Tests for detecting and aborting a dead APRS-IS link, using loopback sockets."""

from __future__ import annotations

import select
import socket
from typing import Iterator

import pytest

from neo_aprs.aprs.aprsis_client import APRSISClient, APRSISClientError, APRSISConfig


class LoopbackServer:
    """A minimal APRS-IS server that accepts one logged-in client."""

    def __init__(self) -> None:
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port = self._listener.getsockname()[1]
        self.peer: socket.socket | None = None

    def accept(self) -> None:
        self.peer, _ = self._listener.accept()
        self.peer.settimeout(2.0)
        assert self.peer.recv(500).startswith(b"user ")

    def close(self) -> None:
        if self.peer is not None:
            self.peer.close()
        self._listener.close()


@pytest.fixture
def server() -> Iterator[LoopbackServer]:
    instance = LoopbackServer()
    yield instance
    instance.close()


@pytest.fixture
def clock() -> list[float]:
    return [1000.0]


@pytest.fixture
def client(
    server: LoopbackServer, clock: list[float], monkeypatch
) -> Iterator[APRSISClient]:
    instance = APRSISClient(
        APRSISConfig("127.0.0.1", server.port, "N0CALL-10", "12345"),
        clock=lambda: clock[0],
    )
    # The server must answer the login while connect() is waiting for it.
    original = instance._await_logresp

    def answer_login() -> None:
        server.accept()
        assert server.peer is not None
        server.peer.sendall(b"# logresp N0CALL-10 verified, server TEST\r\n")
        original()

    monkeypatch.setattr(instance, "_await_logresp", answer_login)
    instance.connect()
    yield instance
    instance.close()


def _deliver(client: APRSISClient, server: LoopbackServer, data: bytes) -> None:
    """Send from the server and wait until the client can read it."""
    assert server.peer is not None and client._socket is not None
    server.peer.sendall(data)
    assert select.select([client._socket], [], [], 2.0)[0]


def test_quiet_link_is_healthy_within_the_idle_timeout(
    client: APRSISClient, clock: list[float]
) -> None:
    clock[0] += 90.0

    client.check_connection()


def test_silent_link_is_reported_dead(client: APRSISClient, clock: list[float]) -> None:
    clock[0] += 91.0

    with pytest.raises(APRSISClientError, match="No data from APRS-IS server for 91s"):
        client.check_connection()


def test_server_keepalives_keep_the_link_alive(
    client: APRSISClient, server: LoopbackServer, clock: list[float]
) -> None:
    for _ in range(5):
        clock[0] += 80.0
        _deliver(client, server, b"# keepalive\r\n")
        client.check_connection()


def test_server_data_is_consumed(client: APRSISClient, server: LoopbackServer) -> None:
    _deliver(client, server, b"# keepalive\r\n" * 2000)

    client.check_connection()

    assert client._socket is not None
    assert not select.select([client._socket], [], [], 0)[0]


def test_server_closing_the_link_is_reported(
    client: APRSISClient, server: LoopbackServer
) -> None:
    assert server.peer is not None and client._socket is not None
    server.peer.shutdown(socket.SHUT_WR)
    assert select.select([client._socket], [], [], 2.0)[0]

    with pytest.raises(APRSISClientError, match="closed the connection"):
        client.check_connection()


def test_dead_link_is_aborted_on_close(
    client: APRSISClient, server: LoopbackServer, clock: list[float]
) -> None:
    client.send_packet(b"W1AW>APRS,qAO,N0CALL-10:>stale")
    clock[0] += 91.0
    with pytest.raises(APRSISClientError):
        client.check_connection()

    client.close()

    # A reset, rather than an orderly end of stream, means the operating system
    # threw the connection away instead of continuing to deliver queued data.
    assert server.peer is not None
    with pytest.raises(ConnectionResetError):
        while server.peer.recv(4096):
            pass


def test_healthy_link_is_closed_cleanly(
    client: APRSISClient, server: LoopbackServer
) -> None:
    client.send_packet(b"W1AW>APRS,qAO,N0CALL-10:>last")

    client.close()

    assert server.peer is not None
    received = bytearray()
    while chunk := server.peer.recv(4096):
        received.extend(chunk)
    assert received == b"W1AW>APRS,qAO,N0CALL-10:>last\n"


def test_check_requires_a_connection() -> None:
    client = APRSISClient(APRSISConfig("127.0.0.1", 1, "N0CALL-10", "12345"))

    with pytest.raises(APRSISClientError, match="not established"):
        client.check_connection()
