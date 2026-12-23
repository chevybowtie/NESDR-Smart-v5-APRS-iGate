"""Onboarding command implementation."""

from __future__ import annotations

import logging
import importlib.resources as resources
import os
import re
import shutil
import subprocess
import tempfile
from argparse import Namespace
from collections import deque
from dataclasses import replace
from getpass import getpass
from pathlib import Path
from typing import Any, Callable, cast

from neo_aprs.aprs.direwolf_config import write_modem_only_config
from neo_core import config as config_module
from neo_core.config import StationConfig
from neo_core.diagnostics_helpers import probe_tcp_endpoint
from neo_core.radio.device import choose_device, save_chosen_device
from neo_core.radio.rtl_test import (
    DEFAULT_MEASURE_SECONDS,
    SdrProbe,
    measure_ppm,
    probe_sdr,
)

CALLSIGN_PATTERN = re.compile(r"^[A-Z0-9]{1,6}-[0-9]{1,2}$")


logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())


def run_setup(args: Namespace) -> int:
    """Run the onboarding workflow."""
    config_path = config_module.resolve_config_path(args.config)
    dry_run = bool(args.dry_run)

    if args.reset and dry_run:
        logger.info("Dry run: existing configuration at %s is kept", config_path)
    elif args.reset and config_path.exists():
        try:
            existing_config = config_module.load_config(config_path)
        except Exception:  # pragma: no cover - best effort cleanup
            existing_config = None
        if existing_config and existing_config.passcode_in_keyring:
            config_module.delete_passcode_from_keyring(existing_config.callsign)
        _warn_about_saved_devices(config_path)
        config_path.unlink()
        logger.info("Removed existing configuration at %s", config_path)

    device = getattr(args, "device_id", None)
    if device is not None and dry_run:
        logger.info("Dry run: RTL-SDR %r is not saved", device)

    if args.non_interactive:
        status = _run_non_interactive(config_path)
        if status == 0 and device is not None and not dry_run:
            return 0 if save_chosen_device("aprs", device, config_path) else 1
        return status

    try:
        # A reset starts from scratch, including when a dry run left the file.
        existing = None if args.reset else _load_existing(config_path)
    except ValueError as exc:
        logger.warning("Existing configuration invalid (%s); starting fresh", exc)
        existing = None

    to_save = device
    try:
        new_config = _interactive_prompt(existing, update_keyring=not dry_run)
        probe = probe_sdr()
        active = _device_to_check(device, config_path)
        if device is None and active is None and not dry_run:
            to_save = _choose_device_to_save(probe)
            active = to_save
        new_config = _prompt_radio_settings(new_config, active, probe)
    except KeyboardInterrupt:
        logger.info("Setup cancelled by user")
        return 1

    if dry_run:
        logger.info("Dry run: configuration not written")
        logger.info("%s", config_module.config_summary(new_config))
        return 0

    saved_path = config_module.save_config(new_config, path=config_path)
    logger.info("Configuration saved to %s", saved_path)
    logger.info("%s", config_module.config_summary(new_config))
    if to_save is not None and not save_chosen_device("aprs", to_save, saved_path):
        return 1
    _maybe_render_direwolf_config(new_config, saved_path.parent)
    _offer_hardware_validation(new_config, _device_to_check(to_save, saved_path))
    return 0


def _warn_about_saved_devices(config_path: Path) -> None:
    """Say which saved RTL-SDR choices removing the file will discard."""
    try:
        devices = config_module.load_devices(config_path)
    except ValueError:
        return
    if devices:
        listing = ", ".join(f"{mode}={value}" for mode, value in devices.items())
        logger.warning(
            "Reset also removes the saved RTL-SDR choices (%s); save them again "
            "with `setup --device-id`",
            listing,
        )


def _device_to_check(requested: str | None, config_path: Path) -> str | None:
    """Return the RTL-SDR for the hardware check: named, saved, or the first."""
    try:
        return choose_device("aprs", requested, config_path).device
    except ValueError as exc:
        logger.warning("Cannot read the saved RTL-SDR: %s", exc)
        return None


def _choose_device_to_save(probe: SdrProbe) -> str | None:
    """Ask which attached RTL-SDR to save for APRS; return its serial or None.

    Saving the serial lets the listener notice if the dongle drops off the bus
    and returns, which it cannot do for a device chosen by index.
    """
    if not probe.devices:
        logger.warning(
            "No RTL-SDR to save: %s. Save one later with `setup --device-id`",
            probe.problem or "none found",
        )
        return None
    serials = probe.serials
    if len(serials) != len(probe.devices) or len(set(serials)) != len(serials):
        logger.warning(
            "Not saving an RTL-SDR: not every attached one has a unique serial "
            "number. Give each its own with `rtl_eeprom -s`, then save one with "
            "`setup --device-id`"
        )
        return None
    if len(serials) == 1:
        question = f"Use RTL-SDR {serials[0]!r} for APRS (save its serial number)?"
        return serials[0] if _prompt_yes_no(question, default=True) else None
    for number, device in enumerate(probe.devices, start=1):
        logger.info("  %d: %s", number, device["name"])
    prompt = _Prompt(None)
    while True:
        choice = prompt.optional_integer(
            "Which RTL-SDR for APRS? (number, blank to skip)"
        )
        if choice is None:
            return None
        if 1 <= choice <= len(serials):
            return serials[choice - 1]
        logger.warning("Enter a number from 1 to %d", len(serials))


def _suggest_gain(probe: SdrProbe) -> float | None:
    """Suggest the highest gain step for a tuner that is known to need it."""
    if probe.tuner and "FC0013" in probe.tuner and probe.gains:
        return max(probe.gains)
    return None


def _prompt_radio_settings(
    config: StationConfig, device: str | None, probe: SdrProbe
) -> StationConfig:
    """Ask for the SDR's gain and ppm correction, which setup used to leave unset."""
    prompt = _Prompt(config)
    gain = config.gain
    if not isinstance(gain, str):  # a text value such as "auto" is kept as it is
        suggestion = _suggest_gain(probe)
        if gain is None and suggestion is not None:
            logger.info(
                "This SDR has a %s tuner; suggesting its highest gain step", probe.tuner
            )
        gain = prompt.optional_float(
            "RTL-SDR gain in dB (blank for automatic)",
            default=gain if gain is not None else suggestion,
        )
    ppm = config.ppm_correction
    if (
        ppm is None
        and probe.devices
        and _prompt_yes_no(
            "Measure the SDR's frequency error now? Nothing else may be using it, "
            f"and it takes about {DEFAULT_MEASURE_SECONDS // 60} minutes",
            default=False,
        )
    ):
        logger.info("Measuring (Ctrl-C to skip)...")
        ppm = measure_ppm(device, DEFAULT_MEASURE_SECONDS)
        if ppm is None:
            logger.warning("No measurement was made")
        else:
            logger.info(
                "Measured %d ppm. This estimate is approximate; an offset against "
                "a known signal is more exact (see docs/hardware.md)",
                ppm,
            )
    ppm = prompt.optional_integer(
        "RTL-SDR ppm correction (blank for none)", default=ppm
    )
    return replace(config, gain=gain, ppm_correction=ppm)


def _run_non_interactive(config_path: Path) -> int:
    try:
        config = config_module.load_config(config_path)
    except FileNotFoundError:
        logger.error(
            "Configuration not found at %s; run interactive setup first", config_path
        )
        return 1
    except ValueError as exc:
        logger.error("Configuration invalid: %s", exc)
        return 1

    logger.info("Configuration OK:")
    logger.info("%s", config_module.config_summary(config))
    return 0


def _load_existing(config_path: Path) -> StationConfig | None:
    if not config_path.exists():
        return None
    try:
        return config_module.load_config(config_path)
    except (FileNotFoundError, ValueError):
        return None


def _ask_keyring(
    existing: StationConfig | None,
    callsign: str,
    passcode: str,
    update_keyring: bool,
) -> bool:
    """Ask whether to keep the passcode in the system keyring; return the answer."""
    use_keyring = bool(getattr(existing, "passcode_in_keyring", False))
    if config_module.keyring_supported():
        if not _prompt_yes_no(
            "Store APRS-IS passcode in system keyring?",
            default=use_keyring,
        ):
            if use_keyring and update_keyring:
                config_module.delete_passcode_from_keyring(callsign)
            return False
        try:
            if update_keyring:
                config_module.store_passcode_in_keyring(callsign, passcode)
        except ValueError as exc:
            logger.warning("Keyring unavailable: %s", exc)
            return False
        return True
    if use_keyring:
        logger.warning(
            "Existing configuration referenced keyring-stored passcode, but keyring backend is unavailable. Keeping passcode in config file."
        )
    return False


def _interactive_prompt(
    existing: StationConfig | None, *, update_keyring: bool = True
) -> StationConfig:
    """Ask for station settings and return the resulting configuration.

    Settings that are not asked about keep their values from ``existing``.
    With ``update_keyring`` false the system keyring is left untouched.
    """
    prompt = _Prompt(existing)

    callsign = prompt.string(
        "APRS callsign-SSID",
        default=_default(existing, "callsign"),
        transform=str.upper,
        validator=_validate_callsign,
    )
    passcode = prompt.secret(
        "APRS-IS passcode",
        default=_default(existing, "passcode"),
    )
    use_keyring = _ask_keyring(existing, callsign, passcode, update_keyring)

    aprs_server = prompt.string(
        "APRS-IS server",
        default=_default(existing, "aprs_server", fallback="noam.aprs2.net"),
    )
    aprs_port = prompt.integer(
        "APRS-IS port",
        default=_default(existing, "aprs_port", fallback=14580),
        minimum=1,
        maximum=65535,
    )
    latitude = prompt.optional_float(
        "Station latitude",
        default=_default(existing, "latitude"),
    )
    longitude = prompt.optional_float(
        "Station longitude",
        default=_default(existing, "longitude"),
    )
    beacon_comment = prompt.optional_string(
        "Beacon comment",
        default=_default(existing, "beacon_comment"),
    )

    kiss_host = prompt.string(
        "Direwolf KISS host",
        default=_default(existing, "kiss_host", fallback="127.0.0.1"),
    )
    kiss_port = prompt.integer(
        "Direwolf KISS port",
        default=_default(existing, "kiss_port", fallback=8001),
        minimum=1,
        maximum=65535,
    )

    base = existing or StationConfig(callsign=callsign, passcode=passcode)
    config = replace(
        base,
        callsign=callsign,
        passcode=passcode,
        passcode_in_keyring=use_keyring,
        aprs_server=aprs_server,
        aprs_port=aprs_port,
        latitude=latitude,
        longitude=longitude,
        beacon_comment=beacon_comment,
        kiss_host=kiss_host,
        kiss_port=kiss_port,
    )
    # WSPR is experimental, so its questions are asked only if it is already
    # configured. Otherwise the existing (or default) values are left alone.
    if _has_wspr_settings(config):
        config = _prompt_wspr_settings(prompt, config)
    return config


def _has_wspr_settings(config: StationConfig) -> bool:
    """True if any WSPR setting shows that the station uses WSPR."""
    return bool(config.wspr_enabled or config.wspr_grid or config.wspr_uploader_enabled)


def _prompt_wspr_settings(prompt: _Prompt, config: StationConfig) -> StationConfig:
    """Ask for the WSPR reporting settings, offering the current values."""
    return replace(
        config,
        wspr_grid=prompt.optional_string(
            "WSPR reporter grid (Maidenhead, e.g. EM12ab)",
            default=config.wspr_grid,
        ),
        wspr_power_dbm=prompt.integer(
            "Reported WSPR transmit power (dBm)",
            default=config.wspr_power_dbm,
        ),
        wspr_uploader_enabled=_prompt_yes_no(
            "Enable WSPR uploader queue (collect spots for later upload)?",
            default=config.wspr_uploader_enabled,
        ),
    )


def _default(
    config: StationConfig | None, attr: str, fallback: object | None = None
) -> object | None:
    if config is None:
        return fallback
    value: object = getattr(config, attr)
    return value


def _validate_callsign(value: str) -> None:
    if not CALLSIGN_PATTERN.match(value):
        raise ValueError("Enter callsign-SSID like N0CALL-10")


class _Prompt:
    """Utility helpers for prompting user input with validation."""

    def __init__(
        self,
        existing: StationConfig | None,
        *,
        input_func: Callable[[str], str] | None = None,
        echo: Callable[[str], None] | None = None,
        secret_func: Callable[[str], str] | None = None,
    ) -> None:
        self._existing = existing
        self._input = input_func or input
        self._echo = echo or (lambda msg: logger.warning("%s", msg))
        self._secret = secret_func or getpass

    def string(
        self,
        label: str,
        default: object | None = None,
        *,
        transform: Callable[[str], str] | None = None,
        validator: Callable[[str], None] | None = None,
    ) -> str:
        """Ask until a non-empty (and valid) answer is given; an empty answer keeps ``default``."""
        while True:
            prompt = _format_prompt(label, default)
            raw = self._input(prompt).strip()
            if not raw and default is not None:
                value = str(default)
            else:
                value = raw
            if not value:
                self._echo("Value required")
                continue
            if transform is not None:
                value = transform(value)
            if validator is not None:
                try:
                    validator(value)
                except ValueError as exc:
                    self._echo(str(exc))
                    continue
            return value

    def optional_string(self, label: str, default: object | None = None) -> str | None:
        """Ask for text; an empty answer keeps ``default``, or gives None if there is none."""
        prompt = _format_prompt(label, default)
        raw = self._input(prompt).strip()
        if not raw:
            return None if default is None else str(default)
        return raw

    def integer(
        self,
        label: str,
        default: object | None = None,
        *,
        minimum: int | None = None,
        maximum: int | None = None,
    ) -> int:
        """Ask until the answer is an integer within ``minimum`` and ``maximum``."""
        while True:
            prompt = _format_prompt(label, default)
            raw = self._input(prompt).strip()
            if not raw and default is not None:
                value = _parse_int(default)
            else:
                value = _parse_int(raw)
            if value is None:
                self._echo("Enter a valid integer")
                continue
            if minimum is not None and value < minimum:
                self._echo(f"Value must be >= {minimum}")
                continue
            if maximum is not None and value > maximum:
                self._echo(f"Value must be <= {maximum}")
                continue
            return value

    def optional_integer(self, label: str, default: object | None = None) -> int | None:
        """Ask for a whole number; an empty answer keeps ``default``, or gives None."""
        while True:
            prompt = _format_prompt(label, default)
            raw = self._input(prompt).strip()
            if not raw:
                return None if default is None else _parse_int(default)
            parsed = _parse_int(raw)
            if parsed is None:
                self._echo("Enter a whole number or leave blank")
                continue
            return parsed

    def optional_float(self, label: str, default: object | None = None) -> float | None:
        """Ask for a number; an empty answer keeps ``default``, or gives None if there is none."""
        while True:
            prompt = _format_prompt(label, default)
            raw = self._input(prompt).strip()
            if not raw:
                return None if default is None else _parse_float(default)
            parsed = _parse_float(raw)
            if parsed is None:
                self._echo("Enter a numeric value or leave blank")
                continue
            return parsed

    def secret(self, label: str, default: object | None = None) -> str:
        """Ask for a secret without echoing it, and for confirmation; empty keeps ``default``."""
        while True:
            if default is not None:
                prompt = f"{label} [leave blank to keep existing]: "
            else:
                prompt = f"{label}: "
            value = self._secret(prompt)
            if not value and default is not None:
                return str(default)
            if not value:
                self._echo("Value required")
                continue
            confirm = self._secret("Confirm passcode: ")
            if value != confirm:
                self._echo("Passcodes do not match; try again")
                continue
            return value


def _format_prompt(label: str, default: object | None) -> str:
    suffix = f" [{default}]" if default not in (None, "") else ""
    return f"{label}{suffix}: "


def _parse_int(raw: object) -> int | None:
    try:
        return int(cast(Any, raw))
    except (TypeError, ValueError):
        return None


def _parse_float(raw: object) -> float | None:
    try:
        return float(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _maybe_render_direwolf_config(config: StationConfig, target_dir: Path) -> None:
    template = _load_direwolf_template()
    if template is None:
        logger.warning("Direwolf template unavailable; skipping auto-render")
        return

    target_dir.mkdir(parents=True, exist_ok=True)
    dest_path = target_dir / "direwolf.conf"

    if dest_path.exists():
        message = f"Overwrite existing Direwolf config at {dest_path}?"
        proceed = _prompt_yes_no(message, default=False)
        if not proceed:
            logger.info("Keeping existing Direwolf configuration")
            return
    else:
        message = f"Create Direwolf config at {dest_path}?"
        proceed = _prompt_yes_no(message, default=True)
        if not proceed:
            logger.info("Skipping Direwolf configuration rendering")
            return

    log_dir = config_module.get_logs_dir("aprs")
    log_dir.mkdir(parents=True, exist_ok=True)

    replacements = {
        "AUDIO_SAMPLE_RATE": "22050",
        "CALLSIGN": config.callsign,
        "KISSPORT": str(config.kiss_port),
        "LOGDIR": str(log_dir),
    }

    rendered = template
    for placeholder, value in replacements.items():
        rendered = rendered.replace(f"{{{{{placeholder}}}}}", value)

    dest_path.write_text(rendered, encoding="utf-8")
    try:
        os.chmod(dest_path, 0o600)
    except PermissionError:  # pragma: no cover - some FS disallow chmod
        pass

    logger.info("Direwolf configuration written to %s", dest_path)


def _load_direwolf_template() -> str | None:
    try:
        return (
            resources.files("neo_aprs.templates")
            .joinpath("direwolf.conf")
            .read_text(encoding="utf-8")
        )
    except (FileNotFoundError, OSError):  # pragma: no cover - defensive
        return None


def _prompt_yes_no(message: str, *, default: bool) -> bool:
    suffix = " [Y/n]" if default else " [y/N]"
    while True:
        response = input(f"{message}{suffix}: ").strip().lower()
        if not response:
            return default
        if response in {"y", "yes"}:
            return True
        if response in {"n", "no"}:
            return False
        logger.warning("Please answer 'y' or 'n'")


def _offer_hardware_validation(
    config: StationConfig, device: str | None = None
) -> None:
    message = "Run a quick SDR/Direwolf validation now?"
    if not _prompt_yes_no(message, default=False):
        return
    _run_hardware_validation(config, device)


def _check_commands() -> None:
    """Report which of the radio tools are on the PATH."""
    command_checks = {
        "rtl_fm": "RTL-SDR capture utility",
        "rtl_test": "RTL-SDR self-test",
        "direwolf": "Direwolf modem",
    }
    for command, description in command_checks.items():
        path = shutil.which(command)
        if path:
            logger.info("[OK     ] %s: found (%s)", command, description)
        else:
            logger.warning("[WARNING] %s: not found in PATH (%s)", command, description)


def _check_sdr(device: str | None) -> None:
    """Report whether the RTL-SDR can be found and read."""
    probe = probe_sdr(device)
    if probe.problem:
        logger.warning("[WARNING] SDR: %s", probe.problem)
        return
    name = probe.devices[0]["name"]
    tuner = f", {probe.tuner} tuner" if probe.tuner else ""
    logger.info("[OK     ] SDR: %s%s", name, tuner)


def _check_endpoint(label: str, host: str, port: int, timeout: float) -> None:
    """Report whether a TCP endpoint accepts a connection."""
    result = probe_tcp_endpoint(host, port, timeout=timeout)
    if result.success:
        logger.info("[OK     ] %s: reachable at %s:%s", label, host, port)
    else:
        logger.warning(
            "[WARNING] %s: unable to reach %s:%s (%s)", label, host, port, result.error
        )


def _run_hardware_validation(config: StationConfig, device: str | None = None) -> None:
    logger.info("Running hardware validation...")

    _check_commands()
    _check_sdr(device)
    _check_endpoint("KISS", config.kiss_host, config.kiss_port, timeout=1.0)
    _check_endpoint("APRS-IS", config.aprs_server, config.aprs_port, timeout=2.0)

    _report_direwolf_log_summary()

    if _can_launch_direwolf():
        if _prompt_yes_no(
            "Launch Direwolf for a 15-second live capture?", default=False
        ):
            _launch_direwolf_probe(config, device)

    logger.info("Hardware validation complete. Review warnings above for follow-up.")


def _report_direwolf_log_summary() -> None:
    # Prefer mode-specific logs dir, but fall back to legacy location to keep
    # backward compatibility with existing setups and tests.
    primary_dir = config_module.get_logs_dir("aprs")
    legacy_dir = config_module.get_data_dir() / "logs"
    primary_file = primary_dir / "direwolf.log"
    legacy_file = legacy_dir / "direwolf.log"

    if primary_file.exists():
        log_file = primary_file
    elif legacy_file.exists():
        log_file = legacy_file
    else:
        # Report primary path for guidance
        logger.warning(
            "[WARNING] Direwolf log not found at %s. Run `neo-rx listen` to generate logs.",
            primary_file,
        )
        return

    try:
        recent_lines = _tail_file(log_file, lines=6)
    except OSError as exc:
        logger.warning("[WARNING] Unable to read Direwolf log %s: %s", log_file, exc)
        return

    logger.info("[OK     ] Direwolf log found at %s", log_file)
    if recent_lines:
        logger.info("    Recent log entries:")
        for line in recent_lines:
            logger.info("      %s", line)


def _tail_file(path: Path, *, lines: int) -> list[str]:
    with path.open("r", encoding="utf-8", errors="ignore") as handle:
        buffer = deque(handle, maxlen=lines)
    return [entry.rstrip("\n") for entry in buffer]


def _can_launch_direwolf() -> bool:
    return shutil.which("rtl_fm") is not None and shutil.which("direwolf") is not None


def _launch_direwolf_probe(config: StationConfig, device: str | None = None) -> None:
    log_dir = config_module.get_logs_dir("aprs")
    log_dir.mkdir(parents=True, exist_ok=True)
    temp_log = log_dir / "direwolf_probe.log"

    rtl_cmd = [
        "rtl_fm",
        "-f",
        str(int(config.center_frequency_hz)),
        "-M",
        "fm",
        "-s",
        "22050",
        "-E",
        "deemp",
        "-A",
        "fast",
        "-F",
        "9",
    ]
    if device is not None:
        rtl_cmd.extend(["-d", device])
    if config.gain is not None:
        rtl_cmd.extend(["-g", str(config.gain)])
    if config.ppm_correction is not None:
        rtl_cmd.extend(["-p", str(config.ppm_correction)])

    direwolf_conf = config_module.get_config_dir() / "direwolf.conf"
    if not direwolf_conf.exists():
        logger.warning(
            "[WARNING] Cannot launch Direwolf probe: direwolf.conf not found"
        )
        return

    with tempfile.TemporaryDirectory(prefix="neo-rx-probe-") as runtime_dir:
        try:
            # The probe checks the radio and modem; it must not use APRS-IS.
            modem_conf = write_modem_only_config(direwolf_conf, Path(runtime_dir))
        except OSError as exc:
            logger.warning("[WARNING] Cannot prepare Direwolf probe config: %s", exc)
            return
        _run_direwolf_probe(rtl_cmd, modem_conf, temp_log)


def _run_direwolf_probe(rtl_cmd: list[str], modem_conf: Path, temp_log: Path) -> None:
    """Pipe rtl_fm into Direwolf for 15 seconds and report the end of its log."""
    direwolf_cmd = [
        "direwolf",
        "-c",
        str(modem_conf),
        "-r",
        "22050",
        "-t",
        "0",
        "-",
    ]

    rtl_proc: subprocess.Popen[bytes] | None = None
    try:
        rtl_proc = subprocess.Popen(
            rtl_cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
    except OSError as exc:
        logger.warning("[WARNING] Failed to start rtl_fm for probe: %s", exc)
        return

    try:
        with open(temp_log, "w", encoding="utf-8") as log_handle:
            direwolf_proc = subprocess.Popen(
                direwolf_cmd,
                stdin=rtl_proc.stdout,
                stdout=log_handle,
                stderr=subprocess.STDOUT,
            )
            try:
                direwolf_proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                direwolf_proc.terminate()
                direwolf_proc.wait(timeout=5)
    except OSError as exc:
        logger.warning("[WARNING] Failed to start Direwolf for probe: %s", exc)
    finally:
        if rtl_proc is not None:
            rtl_proc.terminate()
            try:
                rtl_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                rtl_proc.kill()

    try:
        probe_lines = _tail_file(temp_log, lines=5)
    except OSError as exc:
        logger.warning("[WARNING] Unable to read probe log %s: %s", temp_log, exc)
        return

    if probe_lines:
        logger.info("[OK     ] Direwolf probe log:")
        for line in probe_lines:
            logger.info("      %s", line)
    else:
        logger.warning(
            "[WARNING] Direwolf probe did not produce output; check connections."
        )
