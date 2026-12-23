"""Running and reading ``rtl_test``.

``rtl_test -t`` identifies the attached dongles and exits by itself. It writes
everything to standard error. ``rtl_test -p`` measures the sample clock's error
until it is stopped, and writes its readings to standard output.
"""

from __future__ import annotations

import re
import shutil
import signal
import subprocess
from dataclasses import dataclass, field

_GAINS = re.compile(r"Supported gain values \(\d+\):([^\n]*)")
_TUNER = re.compile(r"Found (.+?) tuner")
_CUMULATIVE_PPM = re.compile(r"cumulative PPM:\s*(-?\d+)")

#: How long ``measure_ppm`` listens by default. The estimate starts out noisy
#: (tens of ppm) and settles over a few minutes.
DEFAULT_MEASURE_SECONDS = 180

#: How long ``measure_ppm`` waits for the tool to exit after SIGINT before killing it.
_STOP_GRACE_SECONDS = 15


def parse_devices(output: str) -> list[dict[str, str]]:
    """Read the devices from ``rtl_test`` output.

    Each has ``index`` and ``name``, and ``serial`` if it has one. A damaged
    EEPROM can leave the serial empty; then there is none.
    """
    devices = []
    for line in output.split("\n"):
        if line.startswith("Found") and "device(s)" in line:
            continue
        if line.startswith("  ") and ":" in line:
            # Device line: "  0:  Nooelec, NESDR SMArt v5, SN: 67411606"
            idx, _, description = line.partition(":")
            device = {"index": idx.strip(), "name": description.strip()}
            serial = (
                device["name"].split("SN:")[-1].strip()
                if "SN:" in device["name"]
                else ""
            )
            if serial:
                device["serial"] = serial
            devices.append(device)
    return devices


@dataclass(frozen=True, slots=True)
class SdrProbe:
    """What ``rtl_test -t`` found."""

    devices: list[dict[str, str]] = field(default_factory=list)
    tuner: str | None = None
    gains: tuple[float, ...] = ()
    problem: str | None = None  # why nothing could be read, if so

    @property
    def serials(self) -> list[str]:
        """The serial numbers of the devices that have one."""
        return [device["serial"] for device in self.devices if "serial" in device]


def parse_probe(output: str) -> SdrProbe:
    """Read the devices, tuner and gain steps from ``rtl_test -t`` output."""
    tuner = _TUNER.search(output)
    gains: list[float] = []
    found = _GAINS.search(output)
    if found:
        for token in found.group(1).split():
            try:
                gains.append(float(token))
            except ValueError:
                continue
    return SdrProbe(
        devices=parse_devices(output),
        tuner=tuner.group(1) if tuner else None,
        gains=tuple(gains),
    )


def probe_sdr(device: str | None = None, *, timeout: float = 15.0) -> SdrProbe:
    """Run ``rtl_test -t`` and report what it found; never raises."""
    if not shutil.which("rtl_test"):
        return SdrProbe(problem="rtl_test is not installed (sudo apt install rtl-sdr)")
    command = ["rtl_test", "-t"]
    if device is not None:
        command += ["-d", device]
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return SdrProbe(
            problem="rtl_test did not finish (is another program using it?)"
        )
    except OSError as exc:
        return SdrProbe(problem=f"rtl_test could not run ({exc})")
    probe = parse_probe(result.stdout + result.stderr)
    if not probe.devices:
        return SdrProbe(
            problem="no RTL-SDR found (is it plugged in, or in use by another program?)"
        )
    return probe


def parse_cumulative_ppm(output: str) -> tuple[int | None, int]:
    """Return the last cumulative reading of ``rtl_test -p`` and how many there were."""
    readings = _CUMULATIVE_PPM.findall(output)
    return (int(readings[-1]) if readings else None), len(readings)


def measure_ppm(
    device: str | None, seconds: float = DEFAULT_MEASURE_SECONDS
) -> int | None:
    """Run ``rtl_test -p`` for ``seconds`` and return its last cumulative ppm.

    The program is stopped with SIGINT so that it exits cleanly. Returns None if
    it could not run, gave too few readings (under two) or was interrupted.
    """
    command = ["rtl_test", "-p"]
    if device is not None:
        command += ["-d", device]
    try:
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            errors="replace",
        )
    except OSError:
        return None
    try:
        try:
            output, _ = process.communicate(timeout=seconds)
        except subprocess.TimeoutExpired:
            process.send_signal(signal.SIGINT)
            output, _ = process.communicate(timeout=_STOP_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        process.kill()
        output, _ = process.communicate()
    except KeyboardInterrupt:
        process.kill()
        process.communicate()
        return None
    value, count = parse_cumulative_ppm(output or "")
    return value if count >= 2 else None
