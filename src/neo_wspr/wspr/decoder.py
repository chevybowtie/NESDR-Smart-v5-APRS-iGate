"""WSPR decoder wrapper.

This module wraps an external decoder (eg. ``wsprd``) and emits parsed
spot dictionaries. It provides a lightweight, well-tested subprocess
wrapper and text parser used by the CLI and unit tests. The implementation
is intentionally minimal to keep the decoding contract stable; it can be
extended for streaming input or native bindings in the future.
"""

from __future__ import annotations

import io
import logging
import os
import shutil
import subprocess
import tempfile
import threading
from typing import Iterable
from typing import Iterator, List

LOG = logging.getLogger(__name__)


def _log_input_size(path: str) -> None:
    """Log the size of the IQ file given to wsprd, and warn if it is short."""
    try:
        file_size = os.path.getsize(path)
    except Exception:
        LOG.debug("Could not stat wsprd temp file for diagnostics")
        return
    samples = file_size // 4
    inferred_secs = samples / 1_200_000.0
    LOG.info(
        "wsprd input file %s size=%d bytes -> %d complex samples (%.2f s @1.2e6)",
        path,
        file_size,
        samples,
        inferred_secs,
    )
    if inferred_secs < 100:
        LOG.warning(
            "wsprd input duration seems short (%.2fs). wsprd expects ~119s input for WSPR; this may explain missing decodes.",
            inferred_secs,
        )


def _log_stderr(pipe) -> None:
    """Copy wsprd's stderr lines to the debug log until the pipe closes."""
    try:
        if pipe is None:
            return
        for sline in io.TextIOWrapper(pipe, encoding="utf-8", errors="replace"):
            sline = sline.rstrip("\n")
            if sline:
                LOG.debug("wsprd[stderr]: %s", sline)
    except Exception:
        LOG.exception("Error reading wsprd stderr")


def _make_temp_dir(keep_temp: bool):
    """Create wsprd's temp directory; return its path and the object that cleans it up.

    With ``keep_temp`` the directory is kept for debugging, so there is no such object.
    """
    if keep_temp:
        return tempfile.mkdtemp(), None
    ctx = tempfile.TemporaryDirectory()
    return ctx.name, ctx


def _write_iq_file(temp_dir: str, iq_data: bytes) -> str:
    """Write the IQ samples to a file in ``temp_dir`` and return its path."""
    with tempfile.NamedTemporaryFile(
        delete=False, suffix=".c2", dir=temp_dir
    ) as temp_file:
        temp_file.write(iq_data)
        return temp_file.name


def _remove_temp_dir(temp_dir: str, ctx, keep_temp: bool) -> None:
    """Delete wsprd's temp directory, unless it is kept for debugging."""
    if keep_temp:
        LOG.info("Preserved wsprd temp dir for debugging: %s", temp_dir)
        return
    try:
        if ctx is not None:
            ctx.cleanup()
        else:
            shutil.rmtree(temp_dir, ignore_errors=True)
    except Exception:
        LOG.exception("Failed to cleanup wsprd temp dir: %s", temp_dir)


class WsprDecoder:
    """Runs the ``wsprd`` decoder on IQ samples and parses its output into spots."""

    def __init__(self, options: dict | None = None) -> None:
        self.options = options or {}
        self.wsprd_path = self._find_wsprd()

    def _find_wsprd(self) -> str | None:
        """Find the wsprd binary, preferring bundled over system."""
        # Check bundled
        bundled = os.path.join(os.path.dirname(__file__), "bin", "wsprd")
        if os.path.exists(bundled):
            return bundled
        # Check system
        system = shutil.which("wsprd")
        if system:
            return system
        return None

    def _parse_line(self, line: str) -> dict | None:
        """Parse a single line of (simulated) wsprd output into a spot dict.

        Expected (fixture) format:
          YYYY-MM-DD HH:MM:SS <freq_hz> <call> <grid> <snr_db> [<drift>]

        This parser is intentionally permissive to allow minor format
        differences in upstream decoder output while providing a stable
        structure for tests.
        """
        import re

        line = line.strip()
        if not line:
            return None

        pattern = re.compile(
            r"(?P<date>\d{4}-\d{2}-\d{2})\s+"
            r"(?P<time>\d{2}:\d{2}:\d{2})\s+"
            r"(?P<freq>\d+)\s+"
            r"(?P<call>\S+)\s+"
            r"(?P<grid>\S+)\s+"
            r"(?P<snr>-?\d+)(?:\s+(?P<drift>[-+]?\d+(?:\.\d+)?))?"
        )
        m = pattern.match(line)
        if not m:
            LOG.debug("Unrecognized wsprd line: %s", line)
            return None

        gd = m.groupdict()
        ts = f"{gd['date']}T{gd['time']}Z"
        try:
            freq_hz = int(gd["freq"])
        except (TypeError, ValueError):
            freq_hz = 0

        spot = {
            "timestamp": ts,
            "freq_hz": freq_hz,
            "call": gd.get("call"),
            "grid": gd.get("grid"),
            "snr_db": int(gd["snr"]),
            "drift": float(gd["drift"]) if gd.get("drift") else None,
        }
        return spot

    def decode_stream(self, line_iter: Iterable[bytes | str]) -> Iterable[dict]:
        """Consume an iterable of bytes/strings (decoder stdout) and yield spot dicts.

        For production we will run `wsprd` as a subprocess and feed its
        stdout lines into this method; for unit tests we accept fixture
        lines.
        """
        for chunk in line_iter:
            if isinstance(chunk, bytes):
                try:
                    text = chunk.decode("utf-8", errors="replace")
                except Exception:
                    text = str(chunk)
            else:
                text = str(chunk)

            for raw_line in text.splitlines():
                parsed = self._parse_line(raw_line)
                if parsed is not None:
                    yield parsed

    def run_wsprd_subprocess(
        self,
        iq_data: bytes,
        band_hz: int,
        cmd: List[str] | None = None,
        keep_temp: bool = False,
    ) -> Iterator[dict]:
        """Run `wsprd` as a subprocess, feed IQ data via temp file, and yield parsed spots.

        This function writes the provided IQ data to a temporary file, runs `wsprd`
        on it, and parses stdout for spots.

        If the command is not found or the subprocess cannot be started, it logs
        and returns without raising.

        Args:
            iq_data: IQ samples as bytes (int16 little-endian).
            band_hz: The band frequency in Hz.
            cmd: Optional command list; defaults to [wsprd_path, '-f', str(band_hz / 1e6), temp_file].
        """
        if self.wsprd_path is None:
            LOG.warning("wsprd binary not found")
            return

        temp_dir, temp_dir_ctx = _make_temp_dir(keep_temp)
        temp_file_path = _write_iq_file(temp_dir, iq_data)

        try:
            if cmd is None:
                cmd = [
                    self.wsprd_path,
                    "-a",
                    temp_dir,
                    "-f",
                    str(band_hz / 1e6),
                    temp_file_path,
                ]

            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=0,  # Unbuffered
            )

            LOG.debug("Started wsprd: %s", cmd)
            LOG.debug("wsprd temp file: %s", temp_file_path)
            _log_input_size(temp_file_path)

            # Log wsprd's stderr from a background thread
            stderr_thread = threading.Thread(
                target=_log_stderr, args=(proc.stderr,), daemon=True
            )
            stderr_thread.start()

            assert proc.stdout is not None
            try:
                # Read stdout as text and parse lines for spots
                for line in io.TextIOWrapper(
                    proc.stdout, encoding="utf-8", errors="replace"
                ):
                    parsed = self._parse_line(line)
                    if parsed is not None:
                        yield parsed
            finally:
                try:
                    proc.terminate()
                except Exception:
                    pass
                try:
                    stderr_thread.join(timeout=0.2)
                except Exception:
                    pass
        finally:
            _remove_temp_dir(temp_dir, temp_dir_ctx, keep_temp)
