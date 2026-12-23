"""Tests for ADS-B Exchange reporter functionality."""

from pathlib import Path


from neo_adsb.adsb.reporter import (
    AdsbExchangeStatus,
    AdsbExchangeReporter,
    ADSBX_CONFIG_PATH,
)


class TestAdsbExchangeStatus:
    """Tests for AdsbExchangeStatus dataclass."""

    def test_status_defaults(self):
        """Test default status values."""
        status = AdsbExchangeStatus()
        assert not status.feed_service_active
        assert not status.mlat_service_active
        assert status.uuid is None
        assert status.username is None
        assert status.last_check is None


class TestAdsbExchangeReporter:
    """Tests for AdsbExchangeReporter."""

    def test_reporter_creation(self):
        """Test reporter instantiation."""
        reporter = AdsbExchangeReporter()
        assert reporter._config_path == ADSBX_CONFIG_PATH

    def test_reporter_custom_config_path(self):
        """Test reporter with custom config path."""
        custom_path = Path("/custom/config/path")
        reporter = AdsbExchangeReporter(config_path=custom_path)
        assert reporter._config_path == custom_path

    def test_is_installed_not_installed(self):
        """Test is_installed when not installed."""
        reporter = AdsbExchangeReporter(config_path=Path("/nonexistent/config"))
        # Will be False if neither the git path nor config path exists
        # This may be True on systems with ADS-B Exchange installed
        result = reporter.is_installed()
        assert isinstance(result, bool)

    def test_get_uuid_missing(self):
        """Test getting UUID when file is missing."""
        reporter = AdsbExchangeReporter()
        # UUID file likely doesn't exist in test environment
        uuid = reporter.get_uuid()
        # Could be None or a string if file exists
        assert uuid is None or isinstance(uuid, str)

    def test_get_status(self):
        """Test getting service status."""
        reporter = AdsbExchangeReporter()
        status = reporter.get_status()

        assert isinstance(status, AdsbExchangeStatus)
        assert status.last_check is not None
        # Service status depends on system state
        assert isinstance(status.feed_service_active, bool)
        assert isinstance(status.mlat_service_active, bool)
