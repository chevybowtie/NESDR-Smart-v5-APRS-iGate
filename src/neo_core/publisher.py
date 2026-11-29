"""What the capture loops need in order to publish messages."""

from __future__ import annotations

from typing import Any, Protocol


class Publisher(Protocol):
    """Sends messages to a broker, as ``neo_telemetry``'s MQTT publisher does."""

    def publish(self, topic: str, payload: dict[str, Any]) -> None:
        """Send ``payload`` to ``topic``."""
