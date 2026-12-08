import contextlib

import pytest


@pytest.fixture(autouse=True)
def _private_cache_dir(tmp_path, monkeypatch):
    """Keep every test's cache files (e.g. instance search results) out of ~/.cache and apart."""
    monkeypatch.setenv("OSVIZ_CACHE_DIR", str(tmp_path / "cache"))
    # SNMP stays off unless a test configures it (never read /etc/osviz/snmp.yaml).
    monkeypatch.setenv("OSVIZ_SNMP_CONFIG", str(tmp_path / "snmp.yaml"))
    # Nor /etc/osviz/osviz.yaml (the suite's settings, e.g. the network tool's defaults).
    monkeypatch.setenv("OSVIZ_CONFIG", str(tmp_path / "osviz.yaml"))
    # The kernel history too (never ~/.local/state/osviz).
    monkeypatch.setenv("OSVIZ_STATE_DIR", str(tmp_path / "state"))
    # Fake connections can't negotiate microversions: the shared hypervisors dataset asks for 2.87.
    monkeypatch.setattr("osviz.shared.hypervisor_microversion", lambda conn: "2.87")
    # Nor ask whether flavour lists carry extra specs (2.61); tests that care patch it again.
    try:
        from openstack import utils
    except ImportError:
        pass
    else:
        monkeypatch.setattr(utils, "supports_microversion", lambda adapter, version: True)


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
