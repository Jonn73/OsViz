import contextlib

import pytest


@pytest.fixture(autouse=True)
def _private_cache_dir(tmp_path, monkeypatch):
    """Keep every test's cache files (e.g. instance search results) out of ~/.cache and apart."""
    monkeypatch.setenv("OSVIZ_CACHE_DIR", str(tmp_path / "cache"))
    # SNMP stays off unless a test configures it (never read /etc/osviz/snmp.yaml).
    monkeypatch.setenv("OSVIZ_SNMP_CONFIG", str(tmp_path / "snmp.yaml"))
    # The kernel history too (never ~/.local/state/osviz).
    monkeypatch.setenv("OSVIZ_STATE_DIR", str(tmp_path / "state"))


class FakeClient:
    """Stands in for osviz.client.OpenStackClient: hands backends a fake SDK connection."""

    def __init__(self, conn=None, cloud="test-cloud", region=None):
        self.conn = conn
        self.resets = 0
        self.cloud, self.region = cloud, region

    def describe(self):
        return self.cloud, self.region

    def reset(self):
        self.resets += 1

    @contextlib.contextmanager
    def timed(self, subject, summarise):
        yield
