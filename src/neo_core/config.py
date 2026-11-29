"""Configuration loading and persistence helpers.

This module also resolves XDG-style data/config directories. At runtime,
two environment variables can influence data directory resolution:

- ``NEO_RX_DATA_DIR``: Absolute path to the base data directory. If set,
  it overrides XDG defaults.
- ``NEO_RX_INSTANCE_ID``: When set to a short identifier (e.g. "rig1",
  "test-a"), all data paths will be namespaced under an ``instances/<id>``
  directory. This enables concurrent runs with separate state/log trees.
"""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from typing import List

import tomli_w  # type: ignore[import]

try:  # Python 3.11+
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - fallback for <3.11
    import tomli as tomllib  # type: ignore[no-redef]

try:  # Optional dependency for secure credential storage
    import keyring as _keyring  # type: ignore[import]
    from keyring.errors import KeyringError  # type: ignore[import]
except ImportError:  # pragma: no cover - keyring not installed
    _keyring = None  # type: ignore[assignment]
    KeyringError = Exception  # type: ignore[assignment,misc]

CONFIG_VERSION = 1
CONFIG_ENV_VAR = "NEO_RX_CONFIG_PATH"
CONFIG_DIR_NAME = "neo-rx"
CONFIG_FILENAME = "config.toml"
KEYRING_SERVICE = "neo-rx"
KEYRING_SENTINEL = "__KEYRING__"
LEGACY_CONFIG_ENV_VAR = "NEO_IGATE_CONFIG_PATH"
LEGACY_CONFIG_DIR_NAME = "neo-igate"
LEGACY_KEYRING_SERVICE = "neo-igate"
DATA_DIR_ENV_VAR = "NEO_RX_DATA_DIR"
INSTANCE_ENV_VAR = "NEO_RX_INSTANCE_ID"
# Modes that can have an RTL-SDR saved for them, in the ``[devices]`` table.
DEVICE_MODES = ("aprs", "wspr", "adsb")
DEVICES_TABLE = "devices"


def _xdg_path(env_var: str, default: Path) -> Path:
    value = os.environ.get(env_var)
    if value:
        return Path(value).expanduser()
    return default


def _preferred_config_dir() -> Path:
    default = Path.home() / ".config"
    return _xdg_path("XDG_CONFIG_HOME", default) / CONFIG_DIR_NAME


def _legacy_config_dir() -> Path:
    default = Path.home() / ".config"
    return _xdg_path("XDG_CONFIG_HOME", default) / LEGACY_CONFIG_DIR_NAME


def get_config_dir() -> Path:
    """Return the directory containing configuration files, preferring the new name."""
    preferred = _preferred_config_dir()
    legacy = _legacy_config_dir()
    if preferred.exists() or not legacy.exists():
        return preferred
    return legacy


def _preferred_data_dir() -> Path:
    default = Path.home() / ".local" / "share"
    return _xdg_path("XDG_DATA_HOME", default) / CONFIG_DIR_NAME


def _sanitize_instance_id(value: str) -> str:
    """Return a filesystem-friendly instance id (letters, digits, . _ -).

    Invalid characters are stripped. Returns an empty string if nothing valid
    remains. This prevents path traversal or accidental directory nesting.
    """
    allowed = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-")
    cleaned = "".join(ch for ch in value if ch in allowed)
    # Keep ids reasonably short to avoid deep/long paths
    return cleaned[:64]


def get_data_dir() -> Path:
    """Return the directory for runtime data/log files.

    Resolution order:
    1) If ``NEO_RX_DATA_DIR`` is set, use it (expanded) as the base.
    2) Else prefer the new XDG path (``~/.local/share/neo-rx``). If it does not
       exist, it will be created. The legacy path is no longer used for new
       runtime data/logs.
    3) If ``NEO_RX_INSTANCE_ID`` is set to a non-empty, sanitized value, append
       ``instances/<id>`` to the selected base directory.
    """
    # 1) Explicit override via env var
    env_data = os.environ.get(DATA_DIR_ENV_VAR)
    if env_data:
        base = Path(env_data).expanduser()
    else:
        # 2) Always use the new path, creating it if necessary
        preferred = _preferred_data_dir()
        preferred.mkdir(parents=True, exist_ok=True)
        base = preferred

    # 3) Optional per-instance namespacing
    instance_raw = os.environ.get(INSTANCE_ENV_VAR)
    if instance_raw:
        instance_id = _sanitize_instance_id(instance_raw)
        if instance_id:
            base = base / "instances" / instance_id

    return base


def get_mode_data_dir(mode: str | None = None) -> Path:
    """Return the data directory for a specific mode.

    When ``mode`` is provided (e.g. "aprs" or "wspr"), the mode is appended to
    the base data directory. The base already includes any instance namespacing
    when ``NEO_RX_INSTANCE_ID`` is set, so the resulting layout becomes:

    ``<base>/[instances/<id>/]<mode>``

    This preserves backward compatibility with tests that monkeypatch
    ``get_data_dir`` while introducing per-mode organization.
    """
    root = get_data_dir()
    return root / mode if mode else root


def get_logs_dir(mode: str | None = None) -> Path:
    """Return the logs directory, optionally namespaced by mode.

    The logs directory is derived from the resolved data directory to honor
    overrides and instance namespacing. The structure is:

    ``<base>/[instances/<id>/]logs[/<mode>]``

    where ``<base>`` follows ``get_data_dir()`` rules.
    """
    base = get_data_dir() / "logs"
    return base / mode if mode else base


def get_wspr_runs_dir(run_label: str | None = None) -> Path:
    """Return the WSPR runs directory path.

    Layout: ``get_mode_data_dir("wspr") / "runs" / <label>``

    - If ``run_label`` is provided, it is used directly (not sanitized).
    - Else if ``NEO_RX_INSTANCE_ID`` is set, the sanitized instance id is used.
    - Otherwise a UTC timestamp label ``YYYYMMDD-HHMMSS`` is generated.
    """
    base = get_mode_data_dir("wspr") / "runs"
    if run_label:
        return base / run_label
    instance_raw = os.environ.get(INSTANCE_ENV_VAR)
    if instance_raw:
        instance_id = _sanitize_instance_id(instance_raw)
        if instance_id:
            return base / instance_id
    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    return base / ts


def resolve_config_path(path: str | Path | None = None) -> Path:
    """Resolve the configuration file path, honouring overrides."""
    if path is not None:
        return Path(path).expanduser()
    env_path = os.environ.get(CONFIG_ENV_VAR)
    if env_path:
        return Path(env_path).expanduser()
    legacy_env_path = os.environ.get(LEGACY_CONFIG_ENV_VAR)
    if legacy_env_path:
        return Path(legacy_env_path).expanduser()
    return get_config_dir() / CONFIG_FILENAME


@dataclass(slots=True)
class StationConfig:
    """Contains station identity, APRS-IS credentials, and radio defaults."""

    callsign: str
    passcode: str
    passcode_in_keyring: bool = False
    aprs_server: str = "noam.aprs2.net"
    aprs_port: int = 14580
    latitude: float | None = None
    longitude: float | None = None
    altitude_m: float | None = None
    beacon_comment: str | None = None
    software_tocall: str | None = None
    kiss_host: str = "127.0.0.1"
    kiss_port: int = 8001
    center_frequency_hz: float = 144_390_000.0
    sample_rate_sps: float = 250_000.0
    gain: float | str | None = None
    ppm_correction: int | None = None
    # WSPR and extension-specific configuration
    wspr_enabled: bool = False
    wspr_auto_upload: bool = False
    wspr_bands_hz: list[int] | None = None
    wspr_capture_duration_s: int = 119
    wspr_grid: str | None = None
    wspr_power_dbm: int = 37
    wspr_uploader_enabled: bool = False
    upconverter_enabled: bool = False
    upconverter_lo_offset_hz: int | None = 125_000_000
    mqtt_enabled: bool = False
    mqtt_host: str | None = None
    mqtt_port: int | None = None
    mqtt_topic: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Convert the configuration to a TOML-serialisable dictionary."""
        return {
            "version": CONFIG_VERSION,
            "station": _drop_none(
                {
                    "callsign": self.callsign,
                    "passcode": KEYRING_SENTINEL
                    if self.passcode_in_keyring
                    else self.passcode,
                    "latitude": self.latitude,
                    "longitude": self.longitude,
                    "altitude_m": self.altitude_m,
                    "beacon_comment": self.beacon_comment,
                    "software_tocall": self.software_tocall,
                }
            ),
            "aprs": _drop_none(
                {
                    "server": self.aprs_server,
                    "port": self.aprs_port,
                }
            ),
            "radio": _drop_none(
                {
                    "center_frequency_hz": self.center_frequency_hz,
                    "sample_rate_sps": self.sample_rate_sps,
                    "gain": self.gain,
                    "ppm_correction": self.ppm_correction,
                }
            ),
            "wspr": _drop_none(
                {
                    "enabled": self.wspr_enabled,
                    "auto_upload": self.wspr_auto_upload,
                    "bands_hz": self.wspr_bands_hz,
                    "capture_duration_s": self.wspr_capture_duration_s,
                    "grid": self.wspr_grid,
                    "power_dbm": self.wspr_power_dbm,
                    "uploader_enabled": self.wspr_uploader_enabled,
                }
            ),
            "upconverter": _drop_none(
                {
                    "enabled": self.upconverter_enabled,
                    "lo_offset_hz": self.upconverter_lo_offset_hz,
                }
            ),
            "mqtt": _drop_none(
                {
                    "enabled": self.mqtt_enabled,
                    "host": self.mqtt_host,
                    "port": self.mqtt_port,
                    "topic": self.mqtt_topic,
                }
            ),
            "direwolf": _drop_none(
                {
                    "kiss_host": self.kiss_host,
                    "kiss_port": self.kiss_port,
                }
            ),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> StationConfig:
        """Construct from a dictionary (typically parsed from TOML)."""
        version = data.get("version", 1)
        if version != CONFIG_VERSION:
            raise ValueError(f"Unsupported config version: {version}")

        station = data.get("station", {})
        aprs = data.get("aprs", {})
        radio = data.get("radio", {})
        direwolf = data.get("direwolf", {})
        wspr = data.get("wspr", {})
        upconverter = data.get("upconverter", {})
        mqtt = data.get("mqtt", {})

        wspr_power = _optional_int(wspr.get("power_dbm"))
        if wspr_power is None:
            wspr_power = 37

        callsign = station.get("callsign")
        passcode = station.get("passcode")
        if not callsign or not passcode:
            raise ValueError("Configuration missing required callsign/passcode")

        passcode_in_keyring = False
        if isinstance(passcode, str) and passcode == KEYRING_SENTINEL:
            passcode = _retrieve_passcode_from_keyring(str(callsign))
            passcode_in_keyring = True

        return cls(
            callsign=str(callsign),
            passcode=str(passcode),
            passcode_in_keyring=passcode_in_keyring,
            aprs_server=str(aprs.get("server", "noam.aprs2.net")),
            aprs_port=int(aprs.get("port", 14580)),
            latitude=_optional_float(station.get("latitude")),
            longitude=_optional_float(station.get("longitude")),
            altitude_m=_optional_float(station.get("altitude_m")),
            beacon_comment=station.get("beacon_comment"),
            software_tocall=station.get("software_tocall"),
            kiss_host=str(direwolf.get("kiss_host", "127.0.0.1")),
            kiss_port=int(direwolf.get("kiss_port", 8001)),
            center_frequency_hz=float(radio.get("center_frequency_hz", 144_390_000.0)),
            sample_rate_sps=float(radio.get("sample_rate_sps", 250_000.0)),
            gain=radio.get("gain"),
            ppm_correction=_optional_int(radio.get("ppm_correction")),
            wspr_enabled=bool(wspr.get("enabled", False)),
            wspr_auto_upload=bool(wspr.get("auto_upload", False)),
            wspr_bands_hz=wspr.get("bands_hz"),
            wspr_capture_duration_s=int(wspr.get("capture_duration_s", 119)),
            wspr_grid=wspr.get("grid"),
            wspr_power_dbm=wspr_power,
            wspr_uploader_enabled=bool(wspr.get("uploader_enabled", False)),
            upconverter_enabled=bool(upconverter.get("enabled", False)),
            upconverter_lo_offset_hz=_optional_int(upconverter.get("lo_offset_hz"))
            or 125_000_000,
            mqtt_enabled=bool(mqtt.get("enabled", False)),
            mqtt_host=mqtt.get("host"),
            mqtt_port=_optional_int(mqtt.get("port")),
            mqtt_topic=mqtt.get("topic"),
        )


def _optional_float(value: Any) -> float | None:
    if value in (None, ""):
        return None
    return float(value)


def _optional_int(value: Any) -> int | None:
    if value in (None, ""):
        return None
    return int(value)


def _drop_none(mapping: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in mapping.items() if value is not None}


def load_config(path: str | Path | None = None) -> StationConfig:
    """Load persisted configuration."""
    config_path = resolve_config_path(path)
    with config_path.open("rb") as handle:
        data = tomllib.load(handle)
    return StationConfig.from_dict(data)


def save_config(config: StationConfig, path: str | Path | None = None) -> Path:
    """Persist configuration to disk and return the file path."""
    if config.passcode_in_keyring:
        _store_passcode_in_keyring(config.callsign, config.passcode)
    config_path = resolve_config_path(path)
    data = config.to_dict()
    # Saved devices are not station settings, so carry them over.
    try:
        devices = _read_document(config_path).get(DEVICES_TABLE)
    except ValueError:  # an unreadable file is being replaced
        devices = None
    if devices:
        data[DEVICES_TABLE] = devices
    _write_document(config_path, data)
    return config_path


def load_devices(path: str | Path | None = None) -> dict[str, str]:
    """Return the RTL-SDR saved for each mode, from the ``[devices]`` table.

    The table is read on its own, so it works in a file with no station
    settings. A missing file means nothing is saved. Raises ValueError if the
    file or the table cannot be used.
    """
    config_path = resolve_config_path(path)
    table = _read_document(config_path).get(DEVICES_TABLE, {})
    if not isinstance(table, dict):
        raise ValueError(f"[{DEVICES_TABLE}] in {config_path} must be a table")

    devices: dict[str, str] = {}
    for mode in DEVICE_MODES:
        value = table.get(mode, "")
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            raise ValueError(
                f"[{DEVICES_TABLE}] {mode} in {config_path} must be a serial "
                "number or index"
            )
        if str(value).strip():
            devices[mode] = str(value).strip()
    return devices


def save_device(mode: str, device: str, path: str | Path | None = None) -> Path:
    """Save the RTL-SDR for ``mode``, leaving every other setting as it was.

    Raises ValueError, without writing, if the existing file cannot be read.
    """
    if mode not in DEVICE_MODES:
        raise ValueError(f"Unknown mode: {mode}")
    config_path = resolve_config_path(path)
    data = _read_document(config_path) or {"version": CONFIG_VERSION}
    table = data.setdefault(DEVICES_TABLE, {})
    if not isinstance(table, dict):
        raise ValueError(f"[{DEVICES_TABLE}] in {config_path} must be a table")
    table[mode] = device
    _write_document(config_path, data)
    return config_path


def holds_only_devices(path: Path) -> bool:
    """True if the file saves devices but has no station settings yet."""
    try:
        data = _read_document(path)
    except ValueError:
        return False
    return DEVICES_TABLE in data and "station" not in data


def _read_document(path: Path) -> dict[str, Any]:
    """Return the parsed file, or an empty dictionary if there is none."""
    try:
        with path.open("rb") as handle:
            return tomllib.load(handle)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise ValueError(f"Cannot read {path}: {exc}") from exc


def _write_document(path: Path, data: dict[str, Any]) -> None:
    """Write the file, readable by its owner only."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(tomli_w.dumps(data), encoding="utf-8")
    try:
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    except PermissionError:  # pragma: no cover - some FS disallow chmod
        pass


def config_summary(config: StationConfig) -> str:
    """Generate a human-readable summary of key settings."""
    location = "not set"
    if config.latitude is not None and config.longitude is not None:
        location = f"{config.latitude:.4f}, {config.longitude:.4f}"
    return (
        f"  Callsign : {config.callsign}\n"
        f"  APRS-IS : {config.aprs_server}:{config.aprs_port}\n"
        f"  Location : {location}\n"
        f"  KISS     : {config.kiss_host}:{config.kiss_port}\n"
        f"  Radio    : {config.center_frequency_hz / 1e6:.3f} MHz @ {config.sample_rate_sps:.0f} sps"
    )


def keyring_supported() -> bool:
    """Return True if a keyring backend is available."""
    return _keyring is not None


def store_passcode_in_keyring(callsign: str, passcode: str) -> None:
    """Persist the APRS-IS passcode in the system keyring."""
    _store_passcode_in_keyring(callsign, passcode)


def delete_passcode_from_keyring(callsign: str) -> None:
    """Remove the APRS-IS passcode from the system keyring if present."""
    if _keyring is None:
        return
    try:
        _keyring.delete_password(KEYRING_SERVICE, callsign)
    except KeyringError:  # pragma: no cover - backend quirks
        pass
    try:
        _keyring.delete_password(LEGACY_KEYRING_SERVICE, callsign)
    except KeyringError:  # pragma: no cover - backend quirks
        pass


def _store_passcode_in_keyring(callsign: str, passcode: str) -> None:
    if _keyring is None:
        raise ValueError("Keyring backend not available; install 'keyring' package")
    try:
        _keyring.set_password(KEYRING_SERVICE, callsign, passcode)
        try:
            _keyring.delete_password(LEGACY_KEYRING_SERVICE, callsign)
        except KeyringError:  # pragma: no cover - best-effort cleanup
            pass
    except KeyringError as exc:  # pragma: no cover - backend dependent
        raise ValueError(f"Failed to store passcode in keyring: {exc}") from exc


def _retrieve_passcode_from_keyring(callsign: str) -> str:
    if _keyring is None:
        raise ValueError("Keyring backend not available for stored passcode")
    services_to_try: List[str] = [KEYRING_SERVICE]
    if LEGACY_KEYRING_SERVICE not in services_to_try:
        services_to_try.append(LEGACY_KEYRING_SERVICE)
    last_error: Exception | None = None
    for service in services_to_try:
        try:
            value = _keyring.get_password(service, callsign)
        except KeyringError as exc:  # pragma: no cover - backend dependent
            last_error = exc
            continue
        if value:
            if service != KEYRING_SERVICE:
                try:
                    _keyring.set_password(KEYRING_SERVICE, callsign, value)
                except KeyringError:  # pragma: no cover - best-effort migration
                    pass
            return value
    if last_error:
        raise ValueError(
            f"Failed to read passcode from keyring: {last_error}"
        ) from last_error
    raise ValueError("No APRS-IS passcode stored in keyring; rerun setup")
