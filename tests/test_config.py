import os

import pytest

pytest.importorskip("openstack")
from octavia_viz.backend import config_problem  # noqa: E402

GOOD = """clouds:
  octavia-viz:
    auth_type: v3applicationcredential
    auth:
      auth_url: https://keystone.example.com:5000/v3
      application_credential_id: x
      application_credential_secret: y
"""


@pytest.fixture
def env(monkeypatch, tmp_path):
    for key in list(os.environ):
        if key.startswith("OS_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "clouds.yaml"
    path.write_text(GOOD)
    return monkeypatch, path


def test_ok(env):
    mp, path = env
    mp.setenv("OS_CLOUD", "octavia-viz")
    mp.setenv("OS_CLIENT_CONFIG_FILE", str(path))
    assert config_problem() is None


def test_env_auth_ok(env):
    mp, path = env
    path.unlink()
    mp.setenv("OS_AUTH_URL", "https://keystone.example.com:5000/v3")
    assert config_problem() is None


def test_nothing_configured(env):
    _, path = env
    path.unlink()
    assert "no cloud selected" in config_problem()


def test_missing_file(env):
    mp, path = env
    mp.setenv("OS_CLOUD", "octavia-viz")
    mp.setenv("OS_CLIENT_CONFIG_FILE", str(path) + ".missing")
    assert "does not exist" in config_problem()


def test_wrong_cloud(env):
    mp, path = env
    mp.setenv("OS_CLOUD", "prod")
    mp.setenv("OS_CLIENT_CONFIG_FILE", str(path))
    msg = config_problem()
    assert "'prod' not found" in msg and "defines: octavia-viz" in msg
    assert config_problem(cloud="octavia-viz") is None  # OCTAVIA_VIZ_CLOUD wins


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read any file")
def test_unreadable(env):
    mp, path = env
    path.chmod(0)
    mp.setenv("OS_CLOUD", "octavia-viz")
    mp.setenv("OS_CLIENT_CONFIG_FILE", str(path))
    assert "is not readable by user" in config_problem()
