"""ADS-B Exchange feedclient status checks.

Feeding data to ADS-B Exchange is done by its own feedclient, not by neo-rx.

For full ADS-B Exchange integration, users should install the official
feedclient from: https://github.com/adsbexchange/feedclient

This module only reports whether the feedclient is installed and running.
"""

from __future__ import annotations

import logging
import subprocess
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

LOG = logging.getLogger(__name__)

# Default ADS-B Exchange configuration paths
ADSBX_CONFIG_PATH = Path("/etc/default/adsbexchange")
ADSBX_UUID_PATH = Path("/usr/local/share/adsbexchange/adsbx-uuid")
ADSBX_GIT_PATH = Path("/usr/local/share/adsbexchange/git")


@dataclass
class AdsbExchangeStatus:
    """Status of ADS-B Exchange services."""

    feed_service_active: bool = False
    mlat_service_active: bool = False
    uuid: str | None = None
    username: str | None = None
    last_check: datetime | None = None


class AdsbExchangeReporter:
    """Check on an installed ADS-B Exchange feedclient.

    Data feeding is handled by the official adsbexchange-feed service, which
    must be installed separately.
    """

    def __init__(self, config_path: Path | None = None) -> None:
        self._config_path = config_path or ADSBX_CONFIG_PATH

    def is_installed(self) -> bool:
        """Check if ADS-B Exchange feedclient is installed."""
        return ADSBX_GIT_PATH.exists() or self._config_path.exists()

    def get_uuid(self) -> str | None:
        """Read the ADS-B Exchange feeder UUID if available."""
        if ADSBX_UUID_PATH.exists():
            try:
                return ADSBX_UUID_PATH.read_text().strip()
            except OSError:
                pass
        return None

    def get_status(self) -> AdsbExchangeStatus:
        """Check the status of ADS-B Exchange services.

        This checks:
        - Whether the feed service is running
        - Whether the MLAT service is running
        - Current configuration
        """
        status = AdsbExchangeStatus(last_check=datetime.now(timezone.utc))

        # Check feed service status
        try:
            result = subprocess.run(
                ["systemctl", "is-active", "adsbexchange-feed"],
                capture_output=True,
                text=True,
                errors="replace",
                timeout=5,
            )
            status.feed_service_active = result.returncode == 0
        except (subprocess.SubprocessError, FileNotFoundError):
            status.feed_service_active = False

        # Check MLAT service status
        try:
            result = subprocess.run(
                ["systemctl", "is-active", "adsbexchange-mlat"],
                capture_output=True,
                text=True,
                errors="replace",
                timeout=5,
            )
            status.mlat_service_active = result.returncode == 0
        except (subprocess.SubprocessError, FileNotFoundError):
            status.mlat_service_active = False

        # Read UUID and username from config
        status.uuid = self.get_uuid()
        if self._config_path.exists():
            try:
                config_text = self._config_path.read_text()
                for line in config_text.splitlines():
                    if line.startswith("USER="):
                        status.username = line.split("=", 1)[1].strip('"')
                        break
            except OSError:
                pass

        return status
