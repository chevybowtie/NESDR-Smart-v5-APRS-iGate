"""ADS-B diagnostics helpers.

This module provides diagnostic checks for ADS-B functionality:
- readsb/dump1090 installation and status
- ADS-B Exchange feedclient status
- RTL-SDR availability for 1090 MHz
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from neo_core import config as config_module
from neo_core.diagnostics_helpers import check_disk_space as _check_disk_space

LOG = logging.getLogger(__name__)

READSB_CONFIG = Path("/etc/default/readsb")
# "--device X" or "--device=X", but not "--device-type".
_READSB_DEVICE = re.compile(r"""--device(?:=|\s+)["']?([^\s"']+)""")
_READSB_DEVICE_TYPE = re.compile(r"""--device-type(?:=|\s+)["']?([\w-]+)""")
_READSB_RESTART = "then run: sudo systemctl restart readsb"
_READSB_NEEDS_SUPPORT = (
    "Install a readsb built with RTL-SDR support, or another decoder "
    "such as dump1090-fa"
)


def _looks_like_index(device: str) -> bool:
    """Return True for a short number such as ``0`` or ``1``, which is an index."""
    return device.isdigit() and len(device) <= 2


@dataclass
class DiagnosticResult:
    """Result of a single diagnostic check."""

    name: str
    status: str  # "OK", "WARNING", "ERROR"
    message: str
    details: dict[str, Any] = field(default_factory=dict)


@dataclass
class DiagnosticsReport:
    """Complete diagnostics report for ADS-B functionality."""

    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    checks: list[DiagnosticResult] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """Return True if all checks passed."""
        return all(c.status == "OK" for c in self.checks)

    @property
    def has_errors(self) -> bool:
        """Return True if any check has ERROR status."""
        return any(c.status == "ERROR" for c in self.checks)

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        return {
            "timestamp": self.timestamp.isoformat(),
            "status": "OK" if self.ok else ("ERROR" if self.has_errors else "WARNING"),
            "checks": [
                {
                    "name": c.name,
                    "status": c.status,
                    "message": c.message,
                    "details": c.details,
                }
                for c in self.checks
            ],
        }


def check_dump1090_installed() -> DiagnosticResult:
    """Check if readsb or dump1090 is installed (prefer readsb)."""
    # Prefer readsb
    readsb = shutil.which("readsb")
    if readsb:
        return DiagnosticResult(
            name="decoder",
            status="OK",
            message="readsb is installed",
            details={"path": readsb, "variant": "readsb"},
        )

    # Alternatives
    dump1090_fa = shutil.which("dump1090-fa")
    if dump1090_fa:
        return DiagnosticResult(
            name="decoder",
            status="OK",
            message="dump1090-fa is installed",
            details={"path": dump1090_fa, "variant": "dump1090-fa"},
        )

    dump1090_mut = shutil.which("dump1090-mutability")
    if dump1090_mut:
        return DiagnosticResult(
            name="decoder",
            status="OK",
            message="dump1090-mutability is installed",
            details={"path": dump1090_mut, "variant": "dump1090-mutability"},
        )

    dump1090 = shutil.which("dump1090")
    if dump1090:
        return DiagnosticResult(
            name="decoder",
            status="OK",
            message="dump1090 is installed",
            details={"path": dump1090, "variant": "dump1090"},
        )

    return DiagnosticResult(
        name="decoder",
        status="ERROR",
        message="No ADS-B decoder found (readsb or dump1090)",
        details={
            "install_hint": "Install readsb (recommended): https://github.com/wiedehopf/adsb-scripts/wiki/Automatic-installation-for-readsb",
            "alternatives": ["dump1090-fa", "dump1090-mutability", "dump1090"],
        },
    )


def check_dump1090_running() -> DiagnosticResult:
    """Check if readsb/dump1090 service is running (prefer readsb)."""
    services = [
        "readsb",
        "dump1090-fa",
        "dump1090",
        "dump1090-mutability",
    ]

    for service in services:
        try:
            result = subprocess.run(
                ["systemctl", "is-active", service],
                capture_output=True,
                text=True,
                errors="replace",
                timeout=5,
            )
            if result.returncode == 0:
                return DiagnosticResult(
                    name="dump1090_service",
                    status="OK",
                    message=f"{service} service is running",
                    details={"service": service, "state": "active"},
                )
        except (subprocess.SubprocessError, FileNotFoundError):
            continue

    # Check if there's a service in failure state (hint at root cause)
    failure_details = {
        "checked_services": services,
        "hint": "Enable and start readsb: sudo systemctl enable --now readsb",
    }

    # Check if readsb is in failure state and check logs
    try:
        result = subprocess.run(
            ["systemctl", "show", "readsb", "-p", "Result", "-p", "UnitFileState"],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=5,
        )
        if "Result=failure" in result.stdout or "Result=exit-code" in result.stdout:
            failure_details["probe_status"] = "Service is failing to start"
            failure_details["hint"] = (
                "Service is crashing on startup. Possible causes:\n"
                "  1. RTL-SDR device not connected (try different USB ports)\n"
                "  2. Device is in use by another process\n"
                "  3. Check with: rtl_test -t, lsusb, or systemctl status readsb"
            )
    except (subprocess.SubprocessError, FileNotFoundError):
        pass

    return DiagnosticResult(
        name="decoder_service",
        status="ERROR",
        message="No ADS-B decoder service is running",
        details=failure_details,
    )


_DEFAULT_JSON_PATHS = (
    "/run/readsb/aircraft.json",
    "/run/dump1090-fa/aircraft.json",
    "/run/dump1090/aircraft.json",
    "/run/dump1090-mutability/aircraft.json",
)


def _locate_aircraft_json(json_path: str | Path | None) -> Path | DiagnosticResult:
    """Return the file to check, or the error result if there is none."""
    if json_path is not None:
        path = Path(json_path)
        if path.exists():
            return path
        return DiagnosticResult(
            name="dump1090_json",
            status="ERROR",
            message="aircraft.json not found",
            details={
                "path": str(path),
                "hint": "Check the specified path or ensure decoder is running",
            },
        )
    for candidate in _DEFAULT_JSON_PATHS:
        if Path(candidate).exists():
            return Path(candidate)
    return DiagnosticResult(
        name="dump1090_json",
        status="ERROR",
        message="aircraft.json not found",
        details={
            "checked_paths": list(_DEFAULT_JSON_PATHS),
            "hint": "Ensure readsb or dump1090 is running",
        },
    )


def check_dump1090_json(json_path: str | Path | None = None) -> DiagnosticResult:
    """Check if decoder JSON output is available and valid (prefer readsb).

    Without ``json_path``, the usual decoder locations are searched. A named
    file is the only one checked.
    """
    located = _locate_aircraft_json(json_path)
    if isinstance(located, DiagnosticResult):
        return located
    path = located

    try:
        with path.open("r", encoding="utf-8") as f:
            data = json.load(f)
        aircraft_count = len(data.get("aircraft", []))
        now_timestamp = data.get("now", 0)

        return DiagnosticResult(
            name="dump1090_json",
            status="OK",
            message=f"aircraft.json available with {aircraft_count} aircraft",
            details={
                "path": str(path),
                "aircraft_count": aircraft_count,
                "timestamp": now_timestamp,
            },
        )
    except json.JSONDecodeError as exc:
        return DiagnosticResult(
            name="decoder_json",
            status="ERROR",
            message=f"Invalid JSON in decoder output: {exc}",
            details={"path": str(path)},
        )
    except OSError as exc:
        return DiagnosticResult(
            name="decoder_json",
            status="ERROR",
            message=f"Cannot read decoder JSON: {exc}",
            details={"path": str(path)},
        )


def check_rtl_sdr(device: str | None = None) -> DiagnosticResult:
    """Check if RTL-SDR is available.

    ``device`` names a particular one by serial number or index.
    """
    rtl_test = shutil.which("rtl_test")
    if not rtl_test:
        return DiagnosticResult(
            name="rtl_sdr",
            status="WARNING",
            message="rtl_test not found; cannot verify SDR availability",
            details={"install_hint": "Install rtl-sdr: sudo apt install rtl-sdr"},
        )

    try:
        # Run rtl_test with timeout to detect device
        selection = [] if device is None else ["-d", device]
        result = subprocess.run(
            ["rtl_test", *selection, "-t"],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=5,
        )
    except subprocess.TimeoutExpired:
        return DiagnosticResult(
            name="rtl_sdr",
            status="WARNING",
            message="RTL-SDR check timed out (device may be in use)",
            details={"hint": "If dump1090 is running, this is expected"},
        )
    except subprocess.SubprocessError as exc:
        return DiagnosticResult(
            name="rtl_sdr",
            status="WARNING",
            message=f"RTL-SDR check failed: {exc}",
            details={},
        )

    # rtl_test returns 0 even when finding device, check stderr for device info
    output = result.stdout + result.stderr
    if device is not None and "No matching devices" in output:
        # rtl_test lists what it found first, so check this before "Found".
        return DiagnosticResult(
            name="rtl_sdr",
            status="ERROR",
            message=f"RTL-SDR {device!r} not found",
            details={"output": output[:200]},
        )
    if "Found" in output and "device" in output.lower():
        return DiagnosticResult(
            name="rtl_sdr",
            status="OK",
            message="RTL-SDR device detected",
            details={"output": output[:200]},
        )
    if "No supported" in output or "No device" in output:
        return _rtl_sdr_not_opened(output)
    return DiagnosticResult(
        name="rtl_sdr",
        status="WARNING",
        message="RTL-SDR status unknown",
        details={},
    )


def _rtl_sdr_not_opened(output: str) -> DiagnosticResult:
    """Explain why ``rtl_test`` found no device: in use, or not connected."""
    lsusb_info = _check_lsusb_for_rtl()
    if lsusb_info:
        # Device is in lsusb but rtl_test can't access it
        return DiagnosticResult(
            name="rtl_sdr",
            status="WARNING",
            message="RTL-SDR device found but not accessible (may be in use)",
            details={
                "lsusb": lsusb_info,
                "hint": "Device appears in lsusb but rtl_test cannot access it.\n"
                "  Likely causes:\n"
                "  1. Device is in use by dump1090/readsb (expected)\n"
                "  2. Need to run with sudo or adjust USB permissions",
            },
        )
    return DiagnosticResult(
        name="rtl_sdr",
        status="ERROR",
        message="No RTL-SDR device found",
        details={
            "output": output[:200],
            "hint": "RTL-SDR device not detected.\n"
            "  Troubleshooting steps:\n"
            "  1. Check physical connection to USB port\n"
            "  2. Try different USB ports (especially root hub ports)\n"
            "  3. Run 'lsusb' to see if device appears there\n"
            "  4. Check dmesg for device enumeration messages:\n"
            "     sudo dmesg | tail -30",
        },
    )


def _check_lsusb_for_rtl() -> str | None:
    """Check if RTL-SDR device appears in lsusb output.

    Returns device info if found, None otherwise.
    """
    lsusb = shutil.which("lsusb")
    if not lsusb:
        return None

    try:
        result = subprocess.run(
            ["lsusb"],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=5,
        )
        output = result.stdout

        # Look for common RTL-SDR USB IDs
        # RTL2832U common IDs: 0bda:2832
        # Nooelec Smart: often appears with vendor-specific IDs
        rtl_patterns = ["2832", "RTL", "NESDR", "DVB"]

        for line in output.split("\n"):
            if any(pattern in line for pattern in rtl_patterns):
                return line.strip()
    except (subprocess.SubprocessError, FileNotFoundError):
        pass

    return None


def check_adsbexchange_installed() -> DiagnosticResult:
    """Check if ADS-B Exchange feedclient is installed."""
    adsbx_path = Path("/usr/local/share/adsbexchange")
    config_path = Path("/etc/default/adsbexchange")

    if adsbx_path.exists() or config_path.exists():
        uuid_path = adsbx_path / "adsbx-uuid"
        uuid = None
        if uuid_path.exists():
            try:
                uuid = uuid_path.read_text().strip()
            except OSError:
                pass

        return DiagnosticResult(
            name="adsbexchange",
            status="OK",
            message="ADS-B Exchange feedclient is installed",
            details={
                "path": str(adsbx_path),
                "config_exists": config_path.exists(),
                "uuid": uuid[:8] + "..." if uuid else None,
            },
        )

    return DiagnosticResult(
        name="adsbexchange",
        status="WARNING",
        message="ADS-B Exchange feedclient not installed",
        details={
            "install_hint": "curl -L -o /tmp/axfeed.sh https://adsbexchange.com/feed.sh && sudo bash /tmp/axfeed.sh"
        },
    )


def check_adsbexchange_services() -> DiagnosticResult:
    """Check if ADS-B Exchange services are running."""
    services = {
        "adsbexchange-feed": False,
        "adsbexchange-mlat": False,
    }

    for service in services:
        try:
            result = subprocess.run(
                ["systemctl", "is-active", service],
                capture_output=True,
                text=True,
                errors="replace",
                timeout=5,
            )
            services[service] = result.returncode == 0
        except (subprocess.SubprocessError, FileNotFoundError):
            pass

    if all(services.values()):
        return DiagnosticResult(
            name="adsbexchange_services",
            status="OK",
            message="ADS-B Exchange services are running",
            details=services,
        )
    elif any(services.values()):
        return DiagnosticResult(
            name="adsbexchange_services",
            status="WARNING",
            message="Some ADS-B Exchange services not running",
            details={
                **services,
                "hint": "Start services: sudo systemctl start adsbexchange-feed adsbexchange-mlat",
            },
        )
    else:
        return DiagnosticResult(
            name="adsbexchange_services",
            status="WARNING",
            message="ADS-B Exchange services not running",
            details={
                **services,
                "hint": "Start services: sudo systemctl start adsbexchange-feed adsbexchange-mlat",
            },
        )


def _readsb_options(text: str) -> list[str]:
    """Return the configuration lines that are not comments."""
    return [line for line in text.splitlines() if not line.lstrip().startswith("#")]


def _readsb_sdr_type(lines: list[str]) -> str | None:
    """Return the ``--device-type`` readsb is given; it has no default."""
    found = [
        match.group(1).lower()
        for line in lines
        for match in _READSB_DEVICE_TYPE.finditer(line)
    ]
    return found[-1] if found else None


def _readsb_supports_rtlsdr() -> bool | None:
    """Whether the installed readsb was built to use an RTL-SDR, if known.

    Only its help text is requested, which never starts the decoder.
    """
    readsb = shutil.which("readsb")
    if not readsb:
        return None
    try:
        result = subprocess.run(
            [readsb, "--help"],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    output = result.stdout + result.stderr
    if "--device-type" not in output:
        return None
    return re.search(r"--device-type[ =]rtlsdr", output) is not None


def _check_readsb_reception(lines: list[str]) -> tuple[str, str, str] | None:
    """Find out whether readsb is unable to receive from an RTL-SDR.

    Returns the status, problem, and remedy, or None if there is no problem,
    including when readsb is deliberately set up for another source.
    """
    sdr_type = _readsb_sdr_type(lines)
    if sdr_type not in (None, "rtlsdr"):
        return None
    if sdr_type is None and any("--net-only" in line for line in lines):
        return None

    supported = _readsb_supports_rtlsdr()
    if sdr_type == "rtlsdr":
        if supported is not False:
            return None
        return (
            "ERROR",
            "readsb is set to use an RTL-SDR, but the installed program has no "
            "RTL-SDR support",
            _READSB_NEEDS_SUPPORT,
        )

    problem = (
        "readsb has no --device-type, so it opens no SDR and receives only "
        "from the network"
    )
    remedy = (
        f"add --device-type rtlsdr to the start of RECEIVER_OPTIONS in "
        f"{READSB_CONFIG}, {_READSB_RESTART}"
    )
    if supported is False:
        problem += "; the installed program also has no RTL-SDR support"
        return "WARNING", problem, f"{_READSB_NEEDS_SUPPORT}, and {remedy}"
    return "WARNING", problem, remedy[0].upper() + remedy[1:]


def check_readsb_config() -> DiagnosticResult:
    """Check readsb configuration for common issues.

    Validates:
    - Whether it can receive from an SDR at all
    - Device addressing (serial number vs index)
    - Gain settings (auto vs fixed)
    """
    config_path = READSB_CONFIG
    if not config_path.exists():
        return DiagnosticResult(
            name="readsb_config",
            status="OK",
            message="No readsb config found (using defaults)",
            details={},
        )

    try:
        config_content = config_path.read_text()
    except OSError as exc:
        return DiagnosticResult(
            name="readsb_config",
            status="WARNING",
            message=f"Cannot read readsb config: {exc}",
            details={},
        )

    details: dict[str, Any] = {"issues": []}
    for issue in (
        _device_index_issue(config_content, details),
        _auto_gain_issue(config_content, details),
    ):
        if issue:
            details["issues"].append(issue)
    status = "WARNING" if details["issues"] else "OK"

    lines = _readsb_options(config_content)
    reception = _check_readsb_reception(lines)
    if reception:
        status, problem, details["hint"] = reception
        others = len(details["issues"])
        details["issues"].insert(0, problem)
        if others:
            problem += f" (and {others} other issue(s))"
        return DiagnosticResult(
            name="readsb_config", status=status, message=problem, details=details
        )

    if details["issues"]:
        return DiagnosticResult(
            name="readsb_config",
            status=status,
            message=f"readsb config: {len(details['issues'])} issue(s) found",
            details=details,
        )
    message = "readsb config looks good"
    if _readsb_sdr_type(lines) in (None, "none"):
        message += " (network only: it opens no SDR)"
    return DiagnosticResult(
        name="readsb_config", status="OK", message=message, details=details
    )


def _device_index_issue(config_content: str, details: dict[str, Any]) -> str | None:
    """Return a warning if readsb names its SDR by index, which is fragile."""
    configured = _READSB_DEVICE.search(config_content)
    if configured and _looks_like_index(configured.group(1)):
        return (
            f"Using device index (--device {configured.group(1)}) instead of serial number. "
            "Device indexing is fragile and breaks after USB re-enumeration or thermal events. "
            "Use --device=<SERIAL> instead (e.g., --device=67411606)."
        )
    if "--device=" in config_content and "'--device=" not in config_content:
        # Likely using serial number
        details["device_addressing"] = "serial_number (robust)"
    return None


def _auto_gain_issue(config_content: str, details: dict[str, Any]) -> str | None:
    """Return a warning for ``--gain auto``; otherwise note a fixed gain."""
    if "--gain auto" in config_content:
        return (
            "Using auto gain (--gain auto) which can cause excessive power draw and thermal issues. "
            "Consider fixed gain for stability: --gain 35 or --gain 40 (typical values 20-48)."
        )
    for line in config_content.split("\n"):
        if "--gain" in line and "=" in line:
            details["gain_setting"] = line.split("--gain")[-1].split()[0]
            break
    return None


def _readsb_cannot_open(
    device: str, uses_rtlsdr: bool, supported: bool | None, details: dict[str, Any]
) -> DiagnosticResult:
    """Warn that readsb will not open ``device``, and show how to fix that."""
    message = (
        f"The installed readsb has no RTL-SDR support, so it cannot open {device!r}"
        if uses_rtlsdr
        else f"readsb is not set to use an RTL-SDR, so it does not open {device!r}"
    )
    remedy = (
        f"set --device-type rtlsdr --device {device} in RECEIVER_OPTIONS in "
        f"{READSB_CONFIG}, {_READSB_RESTART}"
    )
    details["hint"] = (
        f"{_READSB_NEEDS_SUPPORT}, and {remedy}"
        if supported is False
        else remedy[0].upper() + remedy[1:]
    )
    return DiagnosticResult(
        name="adsb_device", status="WARNING", message=message, details=details
    )


def _readsb_names_no_device(device: str, details: dict[str, Any]) -> DiagnosticResult:
    """readsb has no ``--device``, so it opens the first SDR."""
    if device == "0":
        return DiagnosticResult(
            name="adsb_device",
            status="OK",
            message="readsb names no device, so it uses the first, as chosen",
            details=details,
        )
    details["hint"] = (
        f"Add --device {device} to RECEIVER_OPTIONS in {READSB_CONFIG}, "
        f"{_READSB_RESTART}"
    )
    return DiagnosticResult(
        name="adsb_device",
        status="WARNING",
        message=f"readsb names no device, but the ADS-B device is {device!r}",
        details=details,
    )


def check_readsb_device(device: str) -> DiagnosticResult | None:
    """Compare the ADS-B RTL-SDR with the one readsb is configured to open.

    ``neo-rx`` does not open the SDR for ADS-B, so it can only report a
    difference and show what to change. Returns None if there is no readsb
    configuration to compare.
    """
    if not READSB_CONFIG.exists():
        return None
    try:
        text = READSB_CONFIG.read_text()
    except (OSError, UnicodeError) as exc:
        return DiagnosticResult(
            name="adsb_device",
            status="WARNING",
            message=f"Cannot read {READSB_CONFIG}: {exc}",
        )

    lines = _readsb_options(text)
    details: dict[str, Any] = {"device": device, "readsb_config": str(READSB_CONFIG)}
    uses_rtlsdr = _readsb_sdr_type(lines) == "rtlsdr"
    supported = _readsb_supports_rtlsdr()
    if not uses_rtlsdr or supported is False:
        return _readsb_cannot_open(device, uses_rtlsdr, supported, details)

    # If the option is repeated, the last one counts.
    found = [(line, match) for line in lines for match in _READSB_DEVICE.finditer(line)]
    if not found:
        return _readsb_names_no_device(device, details)

    line, match = found[-1]
    configured = match.group(1)
    details["readsb_device"] = configured
    if configured == device:
        return DiagnosticResult(
            name="adsb_device",
            status="OK",
            message=f"readsb is configured for RTL-SDR {device!r}",
            details=details,
        )
    changed = line[: match.start(1)] + device + line[match.end(1) :]
    details["hint"] = (
        f"In {READSB_CONFIG} change\n"
        f"      {line.strip()}\n"
        f"    to\n"
        f"      {changed.strip()}\n"
        "    then run: sudo systemctl restart readsb"
    )
    return DiagnosticResult(
        name="adsb_device",
        status="WARNING",
        message=(
            f"readsb uses --device {configured}, but the ADS-B device is {device!r}"
        ),
        details=details,
    )


def check_disk_space() -> DiagnosticResult:
    """Check free disk space on the ADS-B data directory (HARDENING.md #10)."""
    data_dir = config_module.get_mode_data_dir("adsb")
    result = _check_disk_space(data_dir)
    return DiagnosticResult(
        name="disk_space",
        status=result.status.upper(),
        message=result.message,
        details=result.details,
    )


def run_diagnostics(
    check_adsbexchange: bool = True,
    json_path: str | Path | None = None,
    device: str | None = None,
) -> DiagnosticsReport:
    """Run all ADS-B diagnostics checks.

    Args:
        check_adsbexchange: Include ADS-B Exchange checks
        json_path: Custom path to dump1090 aircraft.json
        device: RTL-SDR to check, by serial number or index

    Returns:
        DiagnosticsReport with all check results
    """
    report = DiagnosticsReport()

    # Core checks
    report.checks.append(check_dump1090_installed())
    report.checks.append(check_dump1090_running())
    report.checks.append(check_readsb_config())
    if json_path:
        report.checks.append(check_dump1090_json(json_path))
    else:
        report.checks.append(check_dump1090_json())
    report.checks.append(check_rtl_sdr(device))
    if device is not None:
        comparison = check_readsb_device(device)
        if comparison:
            report.checks.append(comparison)
    report.checks.append(check_disk_space())

    # ADS-B Exchange checks
    if check_adsbexchange:
        report.checks.append(check_adsbexchange_installed())
        report.checks.append(check_adsbexchange_services())

    return report
