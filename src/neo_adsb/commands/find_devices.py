"""Find and list RTL-SDR devices command.

Helps users discover their device serial numbers for configuration.
"""

from __future__ import annotations

import logging
import json
import shutil
import subprocess
import sys
from argparse import Namespace

LOG = logging.getLogger(__name__)


def _parse_devices(output: str) -> list[dict[str, str]]:
    """Read the devices from ``rtl_test`` output."""
    devices = []
    for line in output.split("\n"):
        if line.startswith("Found") and "device(s)" in line:
            continue
        if line.startswith("  ") and ":" in line:
            # Device line: "  0:  Nooelec, NESDR SMArt v5, SN: 67411606"
            # Split on first colon only to get index
            idx, _, device_desc = line.partition(":")
            device = {"index": idx.strip(), "name": device_desc.strip()}
            # Extract serial if present (format: "Manufacturer, Model, SN: 67411606")
            # A damaged EEPROM can leave the serial empty; then there is none.
            serial = (
                device["name"].split("SN:")[-1].strip()
                if "SN:" in device["name"]
                else ""
            )
            if serial:
                device["serial"] = serial
            devices.append(device)
    return devices


def _print_devices(devices: list[dict[str, str]], output: str) -> int:
    """Print the devices for a person; return the exit status."""
    if not devices:
        print("No RTL-SDR devices found.")
        if "No supported devices" in output or "Failed to open" in output:
            print("\nNote: Device may be in use by readsb/dump1090.")
            print("Check: systemctl status readsb")
        return 1

    print(f"Found {len(devices)} RTL-SDR device(s):\n")
    for dev in devices:
        print(f"  Index {dev['index']}: {dev['name']}")
        if "serial" in dev:
            print(f"  → Use in readsb config: --device={dev['serial']}")
        print()
    return 0


def run_find_devices_cmd(args: Namespace) -> int:
    """Find and list connected RTL-SDR devices."""
    output_json = getattr(args, "json", False)
    # With --json, stdout carries only the JSON document.
    errors = sys.stderr if output_json else sys.stdout

    rtl_test = shutil.which("rtl_test")
    if not rtl_test:
        print(
            "Error: rtl_test not found. Install rtl-sdr: sudo apt install rtl-sdr",
            file=errors,
        )
        return 1

    try:
        result = subprocess.run(
            ["rtl_test", "-t"],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=10,
        )
    except subprocess.TimeoutExpired:
        print("Error: rtl_test timed out (device may be in use)", file=errors)
        return 1
    except subprocess.SubprocessError as exc:
        print(f"Error running rtl_test: {exc}", file=errors)
        return 1

    output = result.stdout + result.stderr
    devices = _parse_devices(output)
    if output_json:
        print(json.dumps({"devices": devices}, indent=2))
        return 0
    return _print_devices(devices, output)
