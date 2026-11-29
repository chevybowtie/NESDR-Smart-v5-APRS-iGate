"""WSPR setup command implementation.

There is no WSPR wizard yet: setup saves the chosen RTL-SDR, if one is named,
and then runs diagnostics.
"""

from __future__ import annotations

from argparse import Namespace

from neo_core.radio.device import save_chosen_device
from neo_wspr.commands.diagnostics import run_diagnostics


def run_setup(args: Namespace) -> int:
    """Save ``--device-id`` for WSPR and check the result."""
    device = getattr(args, "device_id", None)
    if device is not None and not save_chosen_device(
        "wspr", device, getattr(args, "config", None)
    ):
        return 1
    return run_diagnostics(args)
