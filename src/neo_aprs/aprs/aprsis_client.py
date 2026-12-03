"""Minimal APRS-IS client for uploading packets."""

from __future__ import annotations
import io
import select
import socket
import struct
import time
from dataclasses import dataclass
from typing import Callable, Optional
import logging

try:
    from neo_core import __version__
except ImportError:
    __version__ = "0.2.2"


_LOGIN_REFUSED = frozenset({"unverified", "invalid", "reject", "rejected", "bad"})
_LOGIN_ACCEPTED = frozenset({"verified", "ok"})


class APRSISClientError(RuntimeError):
    """Raised when the APRS-IS connection, login or send fails."""

    pass


@dataclass(slots=True)
class APRSISConfig:
    """Server, login and timeout settings for an APRS-IS connection."""

    host: str
    port: int
    callsign: str
    passcode: str
    software_name: str = "neo-rx"
    software_version: str = __version__
    filter_string: str | None = None
    timeout: float = 5.0
    # Servers send a keepalive comment about every 20 seconds, so a link that
    # stays silent this long is treated as dead.
    idle_timeout: float = 90.0


logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())


class RetryBackoff:
    """Delay between reconnect attempts, doubling after each failure up to a maximum."""

    def __init__(
        self,
        *,
        base_delay: float = 2.0,
        max_delay: float = 120.0,
        multiplier: float = 2.0,
        clock: Optional[Callable[[], float]] = None,
    ) -> None:
        if base_delay <= 0:
            raise ValueError("base_delay must be positive")
        if max_delay < base_delay:
            raise ValueError("max_delay must be >= base_delay")
        if multiplier < 1.0:
            raise ValueError("multiplier must be >= 1.0")
        self._base = base_delay
        self._max = max_delay
        self._multiplier = multiplier
        self._clock = clock or time.monotonic
        self._current = base_delay
        self._next_attempt = 0.0

    @property
    def current_delay(self) -> float:
        """The delay the next failure will wait, in seconds."""
        return self._current

    def ready(self) -> bool:
        """Return True once the delay since the last failure has passed."""
        return self._clock() >= self._next_attempt

    def record_failure(self) -> float:
        """Start waiting after a failure; return the delay and lengthen the next one."""
        delay = self._current
        self._next_attempt = self._clock() + delay
        self._current = min(self._current * self._multiplier, self._max)
        return delay

    def record_success(self) -> None:
        """Forget earlier failures after a successful attempt."""
        self.reset()

    def reset(self) -> None:
        """Return to the shortest delay and allow an attempt now."""
        self._current = self._base
        self._next_attempt = 0.0


class APRSISClient:
    """A client for one APRS-IS session: log in, send packets, and detect a stalled link."""

    def __init__(
        self, config: APRSISConfig, *, clock: Callable[[], float] | None = None
    ) -> None:
        self._config = config
        self._clock = clock or time.monotonic
        self._last_received = 0.0
        self._socket: Optional[socket.socket] = None
        self._reader: Optional[io.BufferedReader] = None
        self._writer: Optional[io.BufferedWriter] = None

    def connect(self) -> None:
        """Open the connection and log in; do nothing if a session is already open."""
        if self._socket is not None:
            logger.debug(
                "APRS-IS session already active for %s:%s",
                self._config.host,
                self._config.port,
            )
            return
        logger.debug(
            "Opening APRS-IS session to %s:%s as %s",
            self._config.host,
            self._config.port,
            self._config.callsign,
        )
        try:
            sock = socket.create_connection(
                (self._config.host, self._config.port), timeout=self._config.timeout
            )
        except OSError as exc:
            raise APRSISClientError(
                f"Unable to connect to APRS-IS server {self._config.host}:{self._config.port}: {exc}"
            ) from exc
        sock.settimeout(self._config.timeout)
        self._socket = sock
        self._reader = sock.makefile("rb")
        self._writer = sock.makefile("wb")
        try:
            login = self._build_login_line().encode("ascii") + b"\n"
            writer = self._require_writer()
            writer.write(login)
            writer.flush()
            self._await_logresp()
            self._last_received = self._clock()
            logger.info(
                "Connected to APRS-IS %s:%s as %s",
                self._config.host,
                self._config.port,
                self._config.callsign,
            )
        except Exception:
            self.close()
            raise

    def send_packet(self, packet: str | bytes) -> None:
        """Send one packet, as text or bytes, ending it with a newline."""
        writer = self._require_writer()
        packet_bytes = (
            packet.encode("ascii", errors="replace")
            if isinstance(packet, str)
            else bytes(packet)
        )
        packet_bytes = packet_bytes.rstrip(b"\r\n") + b"\n"
        try:
            writer.write(packet_bytes)
            writer.flush()
        except OSError as exc:
            self._discard_unsent_on_close()
            raise APRSISClientError(f"Failed to send packet to APRS-IS: {exc}") from exc

    def check_connection(self) -> None:
        """Consume pending server data and verify the link is still alive.

        Call this regularly. It never blocks. It raises ``APRSISClientError``
        if the server closed the connection or has been silent for longer than
        ``idle_timeout``; ``close()`` then drops any packets not yet delivered.
        """
        sock = self._socket
        if sock is None:
            raise APRSISClientError("APRS-IS connection not established")
        try:
            # Bounded, so a very busy server cannot keep the caller here.
            for _ in range(64):
                if not select.select([sock], [], [], 0)[0]:
                    break
                if not sock.recv(4096):
                    self._discard_unsent_on_close()
                    raise APRSISClientError("APRS-IS server closed the connection")
                self._last_received = self._clock()
        except (OSError, ValueError) as exc:
            self._discard_unsent_on_close()
            raise APRSISClientError(f"Failed to read from APRS-IS: {exc}") from exc
        silent_for = self._clock() - self._last_received
        if silent_for > self._config.idle_timeout:
            self._discard_unsent_on_close()
            raise APRSISClientError(
                f"No data from APRS-IS server for {silent_for:.0f}s"
            )

    def close(self) -> None:
        """Close the connection; safe to call when it is already closed."""
        had = any(c is not None for c in (self._writer, self._reader, self._socket))
        if self._writer is not None:
            try:
                self._writer.close()
            except OSError:
                pass
            self._writer = None
        if self._reader is not None:
            try:
                self._reader.close()
            except OSError:
                pass
            self._reader = None
        if self._socket is not None:
            try:
                self._socket.close()
            except OSError:
                pass
            self._socket = None
        if had:
            logger.info(
                "Closed APRS-IS connection to %s:%s",
                self._config.host,
                self._config.port,
            )
        else:
            logger.debug(
                "APRS-IS close requested with no active session for %s:%s",
                self._config.host,
                self._config.port,
            )

    def __enter__(self) -> "APRSISClient":
        self.connect()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def _await_logresp(self) -> None:
        reader = self._require_reader()
        for _ in range(5):
            try:
                line = reader.readline()
            except OSError as exc:
                raise APRSISClientError(
                    f"Error reading APRS-IS response: {exc}"
                ) from exc
            if not line:
                raise APRSISClientError("APRS-IS server closed connection during login")
            decoded = line.decode("utf-8", errors="replace").strip().lower()
            if decoded.startswith("# logresp"):
                # "# logresp CALL STATUS, server NAME": judge only the status,
                # so that neither the callsign nor the server name can match.
                status = decoded.partition(", server")[0].split()[3:]
                words = {word.strip(",.;:") for word in status}
                if words & _LOGIN_REFUSED:
                    raise APRSISClientError(f"APRS-IS login failed: {decoded}")
                if words & _LOGIN_ACCEPTED:
                    return
        raise APRSISClientError("APRS-IS login response not received")

    def _build_login_line(self) -> str:
        base = f"user {self._config.callsign} pass {self._config.passcode} vers {self._config.software_name} {self._config.software_version}"
        if self._config.filter_string:
            base += f" filter {self._config.filter_string}"
        return base

    def _discard_unsent_on_close(self) -> None:
        """Make ``close()`` abort the connection instead of flushing it.

        Otherwise the operating system keeps trying to deliver queued packets,
        which would reach APRS-IS late, after other iGates have reported them.
        """
        if self._socket is None:
            return
        try:
            # SO_LINGER with a zero timeout: reset the connection on close.
            self._socket.setsockopt(
                socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0)
            )
        except OSError as exc:
            logger.debug("Unable to set APRS-IS socket to abort on close: %s", exc)

    def _require_reader(self) -> io.BufferedReader:
        if self._reader is None:
            raise APRSISClientError("APRS-IS connection not established")
        return self._reader

    def _require_writer(self) -> io.BufferedWriter:
        if self._writer is None:
            raise APRSISClientError("APRS-IS connection not established")
        return self._writer
