"""Shared helpers for connectivity and resource diagnostics."""

from __future__ import annotations

import os
import shutil
import socket
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

CheckStatus = Literal["ok", "warning", "error"]


@dataclass(slots=True)
class ConnectivityResult:
    """Represents the outcome of probing a TCP endpoint."""

    success: bool
    latency_ms: float | None = None
    error: str | None = None


def probe_tcp_endpoint(
    host: str, port: int, timeout: float = 1.0
) -> ConnectivityResult:
    """Attempt to connect to a TCP endpoint, returning latency or error information."""
    start = time.perf_counter()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            latency = round((time.perf_counter() - start) * 1000, 1)
        return ConnectivityResult(success=True, latency_ms=latency)
    except OSError as exc:
        return ConnectivityResult(success=False, error=str(exc))


# Free-space thresholds (percent free) below which `check_disk_space` reports
# a warning/error. Long-running deployments accumulate rotated logs and
# JSON-lines capture files, so running low on space is a more likely failure
# mode than most connectivity issues once a station has been up for months
# (see HARDENING.md item 10). Overridable per-deployment via env vars.
DISK_WARN_PERCENT_ENV_VAR = "NEO_RX_DISK_WARN_PERCENT_FREE"
DISK_ERROR_PERCENT_ENV_VAR = "NEO_RX_DISK_ERROR_PERCENT_FREE"
DEFAULT_DISK_WARN_PERCENT_FREE = 10.0
DEFAULT_DISK_ERROR_PERCENT_FREE = 3.0


@dataclass(slots=True)
class DiskSpaceResult:
    """Represents the outcome of a free-disk-space check."""

    status: CheckStatus
    message: str
    details: dict[str, Any] = field(default_factory=dict)


def _resolve_percent_threshold(env_var: str, default: float) -> float:
    raw = os.environ.get(env_var)
    if raw:
        try:
            value = float(raw.strip())
        except ValueError:
            value = -1.0
        if 0.0 < value < 100.0:
            return value
    return default


def check_disk_space(
    path: str | Path,
    *,
    warn_percent_free: float | None = None,
    error_percent_free: float | None = None,
) -> DiskSpaceResult:
    """Check free disk space on the filesystem containing `path`.

    Thresholds default to 10% (warning) / 3% (error) free and can be
    overridden per call or via `NEO_RX_DISK_WARN_PERCENT_FREE` /
    `NEO_RX_DISK_ERROR_PERCENT_FREE`.
    """
    warn_threshold = (
        warn_percent_free
        if warn_percent_free is not None
        else _resolve_percent_threshold(
            DISK_WARN_PERCENT_ENV_VAR, DEFAULT_DISK_WARN_PERCENT_FREE
        )
    )
    error_threshold = (
        error_percent_free
        if error_percent_free is not None
        else _resolve_percent_threshold(
            DISK_ERROR_PERCENT_ENV_VAR, DEFAULT_DISK_ERROR_PERCENT_FREE
        )
    )

    target = Path(path)
    probe = target
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent

    try:
        usage = shutil.disk_usage(probe)
    except OSError as exc:
        return DiskSpaceResult(
            status="warning",
            message=f"Could not determine free disk space for {target}: {exc}",
            details={"path": str(target)},
        )

    percent_free = (usage.free / usage.total * 100) if usage.total else 100.0
    details = {
        "path": str(target),
        "total_bytes": usage.total,
        "free_bytes": usage.free,
        "percent_free": round(percent_free, 1),
    }

    status: CheckStatus
    if percent_free <= error_threshold:
        status = "error"
    elif percent_free <= warn_threshold:
        status = "warning"
    else:
        status = "ok"

    message = f"{percent_free:.1f}% free on {target}"
    if status != "ok":
        threshold = error_threshold if status == "error" else warn_threshold
        message += f" (below {threshold:.0f}% {status} threshold)"

    return DiskSpaceResult(status=status, message=message, details=details)


# Item counts above which `check_queue_depth` reports a warning/error. A
# durable on-disk queue (e.g. the WSPR upload queue) that keeps growing is a
# sign of an unreachable upstream or a stuck uploader — something that would
# otherwise only surface as unbounded disk growth or a silent data gap (see
# HARDENING.md item 10). Overridable per-deployment via env vars.
QUEUE_WARN_COUNT_ENV_VAR = "NEO_RX_WSPR_QUEUE_WARN_COUNT"
QUEUE_ERROR_COUNT_ENV_VAR = "NEO_RX_WSPR_QUEUE_ERROR_COUNT"
DEFAULT_QUEUE_WARN_COUNT = 100
DEFAULT_QUEUE_ERROR_COUNT = 500


@dataclass(slots=True)
class QueueDepthResult:
    """Represents the outcome of a backed-up-queue depth check."""

    status: CheckStatus
    message: str
    details: dict[str, Any] = field(default_factory=dict)


def _resolve_count_threshold(env_var: str, default: int) -> int:
    raw = os.environ.get(env_var)
    if raw:
        try:
            value = int(raw.strip())
        except ValueError:
            value = -1
        if value > 0:
            return value
    return default


def check_queue_depth(
    path: str | Path,
    *,
    warn_count: int | None = None,
    error_count: int | None = None,
    label: str = "queue",
) -> QueueDepthResult:
    """Count backed-up items in a durable on-disk JSON-lines queue.

    Thresholds default to 100 (warning) / 500 (error) queued items and can
    be overridden per call or via `NEO_RX_WSPR_QUEUE_WARN_COUNT` /
    `NEO_RX_WSPR_QUEUE_ERROR_COUNT`. A missing queue file counts as zero
    items rather than an error, since it means nothing has ever been queued.
    """
    warn_threshold = (
        warn_count
        if warn_count is not None
        else _resolve_count_threshold(
            QUEUE_WARN_COUNT_ENV_VAR, DEFAULT_QUEUE_WARN_COUNT
        )
    )
    error_threshold = (
        error_count
        if error_count is not None
        else _resolve_count_threshold(
            QUEUE_ERROR_COUNT_ENV_VAR, DEFAULT_QUEUE_ERROR_COUNT
        )
    )

    target = Path(path)
    if not target.exists():
        return QueueDepthResult(
            status="ok",
            message=f"0 item(s) queued in {label}",
            details={"path": str(target), "count": 0},
        )

    count = 0
    try:
        with target.open("r", encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    count += 1
    except OSError as exc:
        return QueueDepthResult(
            status="warning",
            message=f"Could not read {label} at {target}: {exc}",
            details={"path": str(target)},
        )

    details = {"path": str(target), "count": count}

    status: CheckStatus
    if count >= error_threshold:
        status = "error"
    elif count >= warn_threshold:
        status = "warning"
    else:
        status = "ok"

    message = f"{count} item(s) queued in {label}"
    if status != "ok":
        threshold = error_threshold if status == "error" else warn_threshold
        message += f" (at or above {threshold} {status} threshold)"

    return QueueDepthResult(status=status, message=message, details=details)
