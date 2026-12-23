# SPDX-License-Identifier: GPL-3.0-or-later
# This file is part of OpenStack Visualiser (osviz).
#
# osviz is free software: you can redistribute it and/or modify it under the terms of the
# GNU General Public License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.
#
# osviz is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without
# even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details. You should have received a copy of it in the
# LICENSE file; if not, see <https://www.gnu.org/licenses/>.

"""deploy/okta_config.py: oauth2-proxy's configuration from okta.yaml (install.sh --okta-config)."""

import importlib.util
import io
import json
import os
import urllib.error
import tomllib
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

DEPLOY = Path(__file__).resolve().parent.parent / "deploy"
spec = importlib.util.spec_from_file_location("okta_config", DEPLOY / "okta_config.py")
okta_config = importlib.util.module_from_spec(spec)
spec.loader.exec_module(okta_config)

SECRET = "S7HS98vPn1b1-D8BdwWHldxVbnYC7ZLkf6AdNnA4qRE="   # 32 bytes, URL-safe base64


def example(**changes):
    data = yaml.safe_load((DEPLOY / "okta.yaml.example").read_text())
    data.update(issuer_url="https://acme.okta.com/oauth2/default", client_id="0oa1",
                client_secret='se"cret', cookie_secret=SECRET)
    data.update(changes)
    return data


def test_the_example_needs_real_values():
    data = yaml.safe_load((DEPLOY / "okta.yaml.example").read_text())
    with pytest.raises(okta_config.OktaConfigError) as e:
        okta_config.settings(data, "viz.test")
    msg = str(e.value)
    for key in ("client_id", "client_secret", "cookie_secret"):
        assert f"{key} is still REPLACE_ME" in msg
    assert "issuer_url still has the placeholder domain" in msg and "your Okta domain" in msg


def test_render_is_valid_toml_with_the_okta_settings():
    cfg = tomllib.loads(okta_config.render(example(), "viz.test"))
    assert cfg["provider"] == "oidc" and cfg["oidc_issuer_url"] == "https://acme.okta.com/oauth2/default"
    assert cfg["client_secret"] == 'se"cret' and cfg["cookie_secret"] == SECRET
    assert cfg["redirect_url"] == "https://viz.test/oauth2/callback"
    assert cfg["upstreams"] == ["static://202"] and cfg["http_address"] == "127.0.0.1:4180"
    assert cfg["email_domains"] == ["*"] and cfg["cookie_secure"] is True
    assert "allowed_groups" not in cfg and "cookie_refresh" not in cfg and "backend_logout_url" not in cfg


def test_optional_settings():
    cfg = tomllib.loads(okta_config.render(example(
        allowed_groups=["osviz-users"], email_domains="example.com", cookie_refresh="1h",
        redirect_url="https://ops.example.com/osviz/oauth2/callback", listen="127.0.0.1:4181",
        logout_url="https://acme.okta.com/oauth2/default/v1/logout?id_token_hint={id_token}",
        extra={"proxy_prefix": "/osviz/oauth2", "cookie_expire": "8h", "skip_auth_routes": ["GET=^/x$"]},
    ), "viz.test"))
    assert cfg["allowed_groups"] == ["osviz-users"] and cfg["oidc_groups_claim"] == "groups"
    assert cfg["email_domains"] == ["example.com"] and cfg["cookie_refresh"] == "1h"
    assert cfg["redirect_url"].startswith("https://ops.example.com/") and cfg["http_address"] == "127.0.0.1:4181"
    assert cfg["backend_logout_url"].endswith("{id_token}")
    assert cfg["proxy_prefix"] == "/osviz/oauth2" and cfg["cookie_expire"] == "8h"   # extra wins
    assert cfg["skip_auth_routes"] == ["GET=^/x$"]


@pytest.mark.parametrize("changes, problem", [
    ({"issuer_url": "http://acme.okta.com"}, "https://"),
    ({"issuer_url": "https://acme.okta.com/oauth2/default/"}, "end with /"),
    ({"issuer_url": "https://example.okta.com/oauth2/default"}, "example domain (example.okta.com)"),
    ({"logout_url": "https://REPLACE_ME.okta.com/oauth2/default/v1/logout"}, "use the one in issuer_url"),
    ({"cookie_secret": "too short"}, "16, 24 or 32 bytes"),
    ({"email_domains": []}, "email_domains must not be empty"),
    ({"scope": "email"}, "openid"),
    ({"cookie_expire": "a day"}, "duration"),
    ({"listen": "4180"}, "address:port"),
    ({"extra": {"Bad-Name": 1}}, "setting name"),
    ({"extra": {"x": {"nested": 1}}}, "must be a string"),
    ({"client_secret": None}, "client_secret is missing"),
    ({"scop": "openid"}, "unknown setting(s): scop"),
])
def test_problems(changes, problem):
    with pytest.raises(okta_config.OktaConfigError) as e:
        okta_config.settings(example(**changes), "viz.test")
    assert problem in str(e.value)


def test_only_the_example_domain_itself_is_refused():
    cfg = okta_config.settings(example(issuer_url="https://myexample.okta.com/oauth2/default"), "viz.test")
    assert cfg["oidc_issuer_url"] == "https://myexample.okta.com/oauth2/default"
    with pytest.raises(okta_config.OktaConfigError):
        okta_config.settings(example(issuer_url="https://EXAMPLE.okta.com"), "viz.test")


def test_cookie_secret_lengths():
    assert okta_config.secret_length(SECRET) == 32
    assert okta_config.secret_length("0123456789abcdef") == 16       # used as is
    assert okta_config.secret_length("x" * 20) == 20


def test_main_writes_a_private_file_and_prints_the_address(tmp_path, capsys):
    src = tmp_path / "okta.yaml"
    src.write_text(yaml.safe_dump(example()))
    out = tmp_path / "oauth2-proxy.cfg"
    assert okta_config.main([str(src), "--server-name", "viz.test", "--output", str(out),
                             "--source", "/etc/osviz/okta.yaml"]) == 0
    assert capsys.readouterr().out.strip() == "127.0.0.1:4180"
    assert oct(os.stat(out).st_mode & 0o777) == "0o600"
    assert "from /etc/osviz/okta.yaml" in out.read_text()

    src.write_text("client_id: [")
    assert okta_config.main([str(src), "--server-name", "x", "--output", str(tmp_path / "no")]) == 1
    assert not (tmp_path / "no").exists()


def test_nginx_snippets_match_the_site():
    site = (DEPLOY / "nginx-osviz.conf").read_text()
    # install.sh switches these on; keep the literal lines.
    assert "\n    #include /etc/nginx/osviz-okta.conf;\n" in site
    assert "\n        #include /etc/nginx/osviz-okta-auth.conf;\n" in site
    server = (DEPLOY / "nginx-osviz-okta.conf").read_text()
    auth = (DEPLOY / "nginx-osviz-okta-auth.conf").read_text()
    assert "location = /oauth2/auth" in server and "location = /healthz" in server
    assert "auth_request /oauth2/auth;" in auth and "error_page 401 = /oauth2/sign_in;" in auth
    assert server.count("http://127.0.0.1:4180;") == 3
    # An Okta-dashboard sign-in (?iss= only) is restarted, not passed to oauth2-proxy (a 500).
    assert 'location = /oauth2/callback' in server and 'if ($arg_state = "")' in server
    unit = (DEPLOY / "osviz-oauth2-proxy.service").read_text()
    assert "LoadCredential=oauth2-proxy.cfg:/etc/osviz/oauth2-proxy.cfg" in unit
    assert "ExecStart=/usr/local/bin/oauth2-proxy " in unit


ISSUER = "https://acme.okta.com/oauth2/default"


def opener(status=200, body=None):
    def open_(url, timeout):
        assert url == ISSUER + "/.well-known/openid-configuration"
        if status == "down":
            raise urllib.error.URLError("Name or service not known")
        text = json.dumps(body) if not isinstance(body, str) else body
        if status != 200:
            raise urllib.error.HTTPError(url, status, "x", {}, io.BytesIO(text.encode()))
        return io.BytesIO(text.encode())
    return open_


def test_discovery_problems():
    good = {"issuer": ISSUER, "authorization_endpoint": ISSUER + "/v1/authorize"}
    assert okta_config.discover(ISSUER, opener(body=good)) is None
    # No API Access Management: the custom authorisation server is refused.
    msg = okta_config.discover(ISSUER, opener(401, {"errorCode": "E0000015", "errorSummary": "You do not have permission"}))
    assert "E0000015" in msg and msg.endswith("issuer_url: https://acme.okta.com")
    assert "HTTP 404" in okta_config.discover(ISSUER, opener(404, "not found"))
    assert "exactly the issuer" in okta_config.discover(ISSUER, opener(body={**good, "issuer": "https://acme.okta.com"}))
    assert "discovery document" in okta_config.discover(ISSUER, opener(body="{}"))
    with pytest.raises(okta_config.Unreachable):
        okta_config.discover(ISSUER, opener("down"))


def test_main_check_refuses_before_writing(tmp_path, monkeypatch, capsys):
    src = tmp_path / "okta.yaml"
    src.write_text(yaml.safe_dump(example()))
    out = tmp_path / "oauth2-proxy.cfg"
    args = [str(src), "--server-name", "viz.test", "--output", str(out), "--check"]
    monkeypatch.setattr(okta_config, "discover", lambda issuer: "refused")
    assert okta_config.main(args) == 1 and not out.exists()
    assert "refused" in capsys.readouterr().err

    def unreachable(issuer):
        raise okta_config.Unreachable("no route")
    monkeypatch.setattr(okta_config, "discover", unreachable)
    assert okta_config.main(args) == 0 and out.exists()   # only a warning
    assert "warning: no route" in capsys.readouterr().err
