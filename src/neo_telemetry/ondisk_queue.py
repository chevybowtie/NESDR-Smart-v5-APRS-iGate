"""Simple on-disk FIFO queue for small JSON messages.

Design goals:
- Durable across process restarts (files persisted in a queue directory).
- Atomic enqueue via write+rename.
- Dequeue by consuming the oldest file (lexicographic by name).
"""

from __future__ import annotations

import json
import logging
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path

LOG = logging.getLogger(__name__)


def _utc_ts() -> str:
    # include microseconds to ensure filenames generated within the same
    # second sort in enqueue order
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")


class OnDiskQueue:
    """A queue of JSON records kept as one file each in a directory, so it survives restarts."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.mkdir(parents=True, exist_ok=True)

    def enqueue(self, record: dict) -> None:
        """Persist a record atomically to the queue directory."""
        # Write to a temp file then rename
        fname = f"{_utc_ts()}-{uuid.uuid4().hex}.json"
        tmp = self.path / (fname + ".tmp")
        final = self.path / fname
        try:
            tmp.write_text(json.dumps(record, default=str), encoding="utf-8")
            os.replace(tmp, final)
            LOG.debug("Enqueued message to %s", final)
        except Exception:
            LOG.exception("Failed to enqueue message to %s", self.path)
            try:
                if tmp.exists():
                    tmp.unlink()
            except Exception:
                pass

    def list(self) -> list[Path]:
        """Return the queued files, oldest first."""
        files = [p for p in self.path.iterdir() if p.is_file() and p.suffix == ".json"]
        return sorted(files)

    def remove(self, p: Path) -> None:
        """Delete one queued file, logging (not raising) if that fails."""
        try:
            p.unlink()
        except Exception:
            LOG.exception("Failed to remove queued file %s", p)

    def size(self) -> int:
        """Return the number of queued records."""
        return len(self.list())
