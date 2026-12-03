"""Minimal KISS TCP client for connecting to Direwolf."""

from __future__ import annotations
import logging
import socket
from collections.abc import ByteString
from dataclasses import dataclass
from enum import IntEnum
from typing import Optional

FEND = 0xC0
FESC = 0xDB
TFEND = 0xDC
TFESC = 0xDD

logger = logging.getLogger(__name__)


class KISSCommand(IntEnum):
    """KISS command codes, from the low nibble of a frame's type byte."""

    DATA = 0x00
    TX_DELAY = 0x01
    PERSISTENCE = 0x02
    SLOT_TIME = 0x03
    TX_TAIL = 0x04
    FULL_DUPLEX = 0x05
    SET_HARDWARE = 0x06
    RETURN = 0x0F


class KISSClientError(RuntimeError):
    """Raised when the KISS connection fails."""

    pass


@dataclass(slots=True)
class KISSClientConfig:
    """Host, port and timeout for the KISS connection to Direwolf."""

    host: str = "127.0.0.1"
    port: int = 8001
    timeout: float = 2.0


@dataclass(slots=True)
class KISSFrame:
    """One received KISS frame: its port, command and payload."""

    port: int
    command: KISSCommand
    payload: bytes


class KISSClient:
    """A TCP client that reads and sends KISS frames."""

    def __init__(self, config: KISSClientConfig | None = None) -> None:
        self._config = config or KISSClientConfig()
        self._socket: socket.socket | None = None
        self._buffer = bytearray()

    @property
    def is_connected(self) -> bool:
        """True while the connection is open."""
        return self._socket is not None

    def connect(self) -> None:
        """Open the connection; do nothing if it is already open."""
        if self._socket is not None:
            return
        try:
            sock = socket.create_connection(
                (self._config.host, self._config.port), timeout=self._config.timeout
            )
        except OSError as exc:
            raise KISSClientError(
                f"Unable to connect to KISS server at {self._config.host}:{self._config.port}: {exc}"
            ) from exc
        sock.settimeout(self._config.timeout)
        self._socket = sock
        self._buffer.clear()

    def read_frame(self, timeout: Optional[float] = None) -> KISSFrame:
        """Wait for the next frame; raise TimeoutError if none arrives in time."""
        sock = self._require_socket()
        sock.settimeout(timeout if timeout is not None else self._config.timeout)
        while True:
            frame = self._extract_frame()
            if frame is not None:
                return frame
            try:
                chunk = sock.recv(4096)
            except socket.timeout as exc:
                raise TimeoutError("Timed out waiting for KISS frame") from exc
            except OSError as exc:
                raise KISSClientError(
                    f"Socket error while reading frame: {exc}"
                ) from exc
            if not chunk:
                raise KISSClientError("KISS connection closed by remote host")
            self._buffer.extend(chunk)

    def send_frame(
        self,
        payload: ByteString,
        *,
        port: int = 0,
        command: KISSCommand | int = KISSCommand.DATA,
    ) -> None:
        """Send ``payload`` as a KISS frame on ``port`` with ``command``."""
        sock = self._require_socket()
        payload_bytes = bytes(payload)
        command_value = int(KISSCommand(command))
        frame = bytearray()
        frame.append(FEND)
        # Type byte: port in the high nibble, command in the low nibble. It is
        # escaped with the payload, as port 12 data would otherwise be a FEND.
        type_byte = ((port & 0x0F) << 4) | (command_value & 0x0F)
        frame.extend(_kiss_escape(bytes([type_byte]) + payload_bytes))
        frame.append(FEND)
        try:
            sock.sendall(frame)
        except OSError as exc:
            raise KISSClientError(f"Failed to send KISS frame: {exc}") from exc

    def close(self) -> None:
        """Close the connection and discard unread data."""
        if self._socket is None:
            return
        try:
            self._socket.close()
        finally:
            self._socket = None
            self._buffer.clear()

    def __enter__(self) -> "KISSClient":
        self.connect()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def _extract_frame(self) -> KISSFrame | None:
        """Take the next complete frame from the buffer, if there is one.

        Repeated delimiters and frames with unknown commands are skipped. A
        closing delimiter is kept, because it may also open the next frame.
        """
        while True:
            start = self._buffer.find(FEND)
            if start == -1:
                self._buffer.clear()
                return None
            end = self._buffer.find(FEND, start + 1)
            if end == -1:
                del self._buffer[:start]
                return None
            frame_bytes = bytes(self._buffer[start + 1 : end])
            del self._buffer[:end]
            if not frame_bytes:
                continue
            content = _kiss_unescape(frame_bytes)
            # Type byte: port in the high nibble, command in the low nibble.
            port, command_value = divmod(content[0], 16)
            try:
                command = KISSCommand(command_value)
            except ValueError:
                logger.debug("Ignoring KISS frame with command %#x", command_value)
                continue
            return KISSFrame(port=port, command=command, payload=content[1:])

    def _require_socket(self) -> socket.socket:
        if self._socket is None:
            raise KISSClientError("KISS connection not established")
        return self._socket


def _kiss_escape(payload: ByteString) -> bytes:
    """Escape a payload per the KISS protocol rules."""
    escaped = bytearray()
    for value in bytes(payload):
        if value == FEND:
            escaped.extend((FESC, TFEND))
        elif value == FESC:
            escaped.extend((FESC, TFESC))
        else:
            escaped.append(value)
    return bytes(escaped)


def _kiss_unescape(payload: bytes) -> bytes:
    """Reverse KISS-specific escape sequences within a payload."""
    decoded = bytearray()
    iterator = iter(payload)
    for value in iterator:
        if value == FESC:
            try:
                nxt = next(iterator)
            except StopIteration as exc:  # pragma: no cover - defensive
                raise KISSClientError("Truncated KISS escape sequence") from exc
            if nxt == TFEND:
                decoded.append(FEND)
            elif nxt == TFESC:
                decoded.append(FESC)
            else:  # pragma: no cover - protocol violation
                raise KISSClientError(f"Invalid KISS escape byte: {nxt:#x}")
        else:
            decoded.append(value)
    return bytes(decoded)
