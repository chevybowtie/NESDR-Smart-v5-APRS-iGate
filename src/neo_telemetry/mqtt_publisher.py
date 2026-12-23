"""MQTT publisher implementation using paho-mqtt.

This module provides a concrete Publisher suitable for lightweight
dashboarding and message-bus publication. The import of `paho.mqtt.client`
is optional; the module will raise ImportError at construction time if the
dependency is missing. This keeps the core project free of hard dependency
unless MQTT is used.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Optional
from pathlib import Path
import threading
import time as _time

from .ondisk_queue import OnDiskQueue

try:
    import paho.mqtt.client as mqtt  # type: ignore[import]
except Exception:  # pragma: no cover - optional dependency
    mqtt = None  # type: ignore[assignment]


LOG = logging.getLogger(__name__)


class MqttPublisher:
    """Publishes JSON messages to an MQTT broker, buffering them on disk while it is unreachable."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 1883,
        buffer_dir: Optional[Path] = None,
        max_buffer_size: int = 10000,
        connect_wait_s: float = 5.0,
    ) -> None:
        if mqtt is None:
            raise ImportError("paho-mqtt is required for MqttPublisher")
        self._host = host
        self._port = port
        self._client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        self._time = _time
        self._connected = False
        self._connected_event = threading.Event()
        self._connect_wait_s = connect_wait_s
        self.topic: Optional[str] = None  # Default topic for publishing
        # wire basic callbacks to track connection state
        self._client.on_connect = self._on_connect
        self._client.on_disconnect = self._on_disconnect

        # on-disk FIFO queue (durable)
        self._buffer_dir = buffer_dir or self._default_buffer_dir()
        self._queue_dir = self._buffer_dir / "queue"
        self._max_buffer_size = max_buffer_size
        self._queue = OnDiskQueue(self._queue_dir)
        # ensure on-disk queue directory exists
        self._ensure_buffer_dir()

    def connect(self) -> bool:
        """Start connecting in the background and wait briefly for the broker.

        The paho network thread makes the connection and keeps retrying, with
        increasing delays, whenever it is down. Returns ``True`` if the broker
        accepted within ``connect_wait_s``. Otherwise returns ``False``, and
        published messages are queued on disk until a connection is made.
        """
        LOG.debug("Connecting to MQTT broker %s:%s", self._host, self._port)
        self._client.connect_async(self._host, self._port)
        self._client.loop_start()
        if self._connected_event.wait(self._connect_wait_s):
            return True
        LOG.warning(
            "MQTT not connected to %s:%s after %.0fs; still trying, and queuing "
            "messages until then",
            self._host,
            self._port,
            self._connect_wait_s,
        )
        return False

    def publish(self, topic: str, payload: dict) -> None:
        """Send a message, or queue it on disk if it cannot be sent now."""
        body = json.dumps(payload, default=str)
        LOG.debug("Publishing to %s: %s", topic, body)
        if not self._connected:
            LOG.warning(
                "MQTT client not connected; enqueueing message to on-disk queue"
            )
            self._enqueue_message(topic, body)
            return

        try:
            if self._send(topic, body):
                return
            LOG.warning("MQTT client did not send the message; buffering it")
        except Exception:
            LOG.exception("Publish failed; buffering message")
        self._enqueue_message(topic, body)

    def _send(self, topic: str, body: str) -> bool:
        """Hand a message to paho; return False if it reports a failure.

        Messages are sent without acknowledgment (QoS 0), so ``True`` means
        paho accepted the message, not that the broker has received it.
        """
        return self._client.publish(topic, body).rc == mqtt.MQTT_ERR_SUCCESS

    def close(self) -> None:
        """Stop the network loop and disconnect, ignoring errors."""
        try:
            try:
                self._client.loop_stop()
            except Exception:
                pass
            self._client.disconnect()
        except Exception:  # pragma: no cover - best-effort cleanup
            LOG.exception("Failed to disconnect MQTT client")

    def _on_connect(
        self,
        client: Any,
        userdata: Any,
        flags: Any,
        reason_code: Any,
        properties: Any = None,
    ) -> None:
        """Handle the broker's reply to a connection attempt."""
        if reason_code == 0:
            LOG.info("MQTT connected to %s:%s", self._host, self._port)
            self._connected = True
            # Release connect() before draining, which may take a while.
            self._connected_event.set()
            # drain buffer on successful connection
            self._drain_buffer()
        else:
            LOG.warning("MQTT connection refused: %s", reason_code)

    def _on_disconnect(
        self,
        client: Any,
        userdata: Any,
        flags: Any,
        reason_code: Any,
        properties: Any = None,
    ) -> None:
        """Record that the broker connection has ended."""
        LOG.info("MQTT disconnected: %s", reason_code)
        self._connected = False
        self._connected_event.clear()

    def _default_buffer_dir(self) -> Path:
        """Return default buffer directory using XDG_STATE_HOME or fallback."""
        import os

        xdg_state = os.environ.get("XDG_STATE_HOME")
        if xdg_state:
            return Path(xdg_state) / "neo_rx" / "mqtt"
        home = Path.home()
        return home / ".local" / "state" / "neo_rx" / "mqtt"

    def _ensure_buffer_dir(self) -> None:
        """Ensure buffer directory exists."""
        try:
            self._buffer_dir.mkdir(parents=True, exist_ok=True)
            self._queue_dir.mkdir(parents=True, exist_ok=True)
        except Exception:
            LOG.exception("Failed to create buffer directory %s", self._buffer_dir)

    def _enqueue_message(self, topic: str, body: str) -> None:
        try:
            if self._queue.size() >= self._max_buffer_size:
                LOG.warning(
                    "MQTT queue at capacity (%d messages); dropping oldest",
                    self._max_buffer_size,
                )
                # remove oldest file to make room
                files = self._queue.list()
                if files:
                    try:
                        self._queue.remove(files[0])
                    except Exception:
                        LOG.exception("Failed to drop oldest queued message")
            record = {"topic": topic, "body": body, "ts": self._time.time()}
            self._queue.enqueue(record)
        except Exception:
            LOG.exception("Failed to enqueue message to on-disk queue")

    def _drain_buffer(self) -> None:
        """Attempt to send all buffered messages."""
        files = self._queue.list()
        if not files:
            return
        try:
            LOG.info("Draining %d queued MQTT messages", len(files))
            failed = []
            for p in files:
                try:
                    text = p.read_text(encoding="utf-8")
                    record = json.loads(text)
                    topic = record.get("topic")
                    body = record.get("body")
                    if not topic:
                        # Can never be delivered, so do not retry it forever.
                        LOG.warning("Discarding queued message with no topic: %s", p)
                        self._queue.remove(p)
                        continue
                    if not self._send(topic, body):
                        # The connection is unusable; try again on the next one.
                        LOG.warning(
                            "MQTT client did not send %s; keeping the rest of "
                            "the queue",
                            p,
                        )
                        failed.extend(files[files.index(p) :])
                        break
                    # remove on success
                    self._queue.remove(p)
                except Exception:
                    LOG.exception(
                        "Failed to publish queued message %s; leaving in queue", p
                    )
                    failed.append(p)
            if failed:
                LOG.info("Left %d messages in queue after drain", len(failed))
            else:
                LOG.info("Queue drained successfully")
        except Exception:
            LOG.exception("Failed to drain on-disk queue")


__all__ = ["MqttPublisher"]
