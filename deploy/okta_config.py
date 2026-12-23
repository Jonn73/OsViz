#!/usr/bin/env python3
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

"""Render oauth2-proxy's configuration from okta.yaml (see okta.yaml.example).

Used by install.sh --okta-config: it checks the file, writes the oauth2-proxy
configuration (TOML) to --output and prints the address oauth2-proxy listens
on, which the nginx snippets point at. A problem is printed to stderr with
exit status 1, and nothing is written.

With --check it also fetches the issuer's OpenID discovery document, as
oauth2-proxy will when it starts (it won't start if that fails): an error
answer from Okta is a problem; an unreachable Okta only a warning, since
the host may reach it differently from the service.

    okta_config.py /etc/osviz/okta.yaml --server-name osviz.example.com --output oauth2-proxy.cfg --check

The settings follow OKTA.md ("3. Configure oauth2-proxy"). Needs PyYAML.
"""

import argparse
import base64
import binascii
import json
import os
import re
import sys
import urllib.error
import urllib.request
from urllib.parse import urlsplit

PLACEHOLDER = "REPLACE_ME"
EXAMPLE_DOMAIN = "example.okta.com"
REQUIRED = ("issuer_url", "client_id", "client_secret", "cookie_secret")
DEFAULTS = {
    "redirect_url": None,          # https://<server name>/oauth2/callback
    "email_domains": ["*"],
    "allowed_groups": [],
    "groups_claim": "groups",
    "scope": "openid email profile",
    "cookie_expire": "12h",
    "cookie_refresh": None,
    "logout_url": None,
    "listen": "127.0.0.1:4180",
    "extra": {},
}
DURATION_RE = re.compile(r"^(\d+(\.\d+)?(h|m|s|ms))+$")
LISTEN_RE = re.compile(r"^(\d{1,3}(\.\d{1,3}){3}|\[[0-9a-fA-F:]+\]|localhost):\d{1,5}$")
OPTION_RE = re.compile(r"^[a-z][a-z0-9_]*$")


class OktaConfigError(ValueError):
    pass


def secret_length(secret):
    """The cookie secret's length in bytes, as oauth2-proxy reads it (base64 if that decodes to a valid size)."""
    try:
        decoded = base64.urlsafe_b64decode(secret + "=" * (-len(secret) % 4))
        if len(decoded) in (16, 24, 32):
            return len(decoded)
    except (binascii.Error, ValueError):
        pass
    return len(secret.encode())


def _string(data, key, problems):
    value = data.get(key)
    if value is None or value == "":
        problems.append(f"{key} is missing")
    elif not isinstance(value, str):
        problems.append(f"{key} must be a string")
    elif PLACEHOLDER in value and key == "issuer_url":
        problems.append(f"issuer_url still has the placeholder domain ({value}): "
                        f"replace {PLACEHOLDER}.okta.com with your Okta domain")
    elif PLACEHOLDER in value:
        problems.append(f"{key} is still {PLACEHOLDER}")
    else:
        return value.strip()
    return None


def _strings(value, key, problems):
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        problems.append(f"{key} must be a list of names")
        return []
    return value


def settings(data, server_name):
    """The oauth2-proxy settings (an ordered dict) for okta.yaml's ``data``; raises OktaConfigError."""
    if not isinstance(data, dict):
        raise OktaConfigError("okta.yaml must be a mapping of settings")
    problems = []
    unknown = sorted(set(data) - set(REQUIRED) - set(DEFAULTS))
    if unknown:
        problems.append("unknown setting(s): " + ", ".join(unknown) + " (other oauth2-proxy settings go under extra:)")
    values = {key: _string(data, key, problems) for key in REQUIRED}
    opts = {**DEFAULTS, **{k: v for k, v in data.items() if k in DEFAULTS and v is not None}}

    issuer = values["issuer_url"]
    if issuer:
        if not issuer.startswith("https://"):
            problems.append("issuer_url must start with https://")
        elif _host(issuer) == EXAMPLE_DOMAIN:
            problems.append(f"issuer_url still has the example domain ({EXAMPLE_DOMAIN}): "
                            "replace it with your Okta domain")
        if issuer.endswith("/"):
            problems.append("issuer_url must not end with /")
    secret = values["cookie_secret"]
    if secret and secret_length(secret) not in (16, 24, 32):
        problems.append("cookie_secret must be 16, 24 or 32 bytes "
                        "(make one with: openssl rand -base64 32 | tr -- '+/' '-_')")

    redirect = opts["redirect_url"] or f"https://{server_name}/oauth2/callback"
    if not isinstance(redirect, str) or not redirect.startswith("https://"):
        problems.append("redirect_url must start with https://")
    email_domains = _strings(opts["email_domains"], "email_domains", problems)
    if not email_domains:
        problems.append('email_domains must not be empty (use ["*"] to accept everyone Okta lets in)')
    groups = _strings(opts["allowed_groups"], "allowed_groups", problems)
    scope = opts["scope"]
    if not isinstance(scope, str) or "openid" not in scope.split():
        problems.append("scope must include openid")
    for key in ("cookie_expire", "cookie_refresh"):
        if opts[key] is not None and not DURATION_RE.match(str(opts[key])):
            problems.append(f"{key} must be a duration such as 12h or 30m")
    if opts["logout_url"] is not None:
        if not str(opts["logout_url"]).startswith("https://"):
            problems.append("logout_url must start with https://")
        elif PLACEHOLDER in str(opts["logout_url"]) or _host(str(opts["logout_url"])) == EXAMPLE_DOMAIN:
            problems.append("logout_url still has the example Okta domain: use the one in issuer_url")
    listen = str(opts["listen"])
    if not LISTEN_RE.match(listen):
        problems.append("listen must be an address:port such as 127.0.0.1:4180")
    extra = opts["extra"]
    if not isinstance(extra, dict):
        problems.append("extra must be a mapping of oauth2-proxy settings")
        extra = {}
    for key, value in extra.items():
        if not isinstance(key, str) or not OPTION_RE.match(key):
            problems.append(f"extra: {key!r} isn't an oauth2-proxy setting name (e.g. pass_access_token)")
        elif not _scalar(value) and not (isinstance(value, list) and all(_scalar(v) for v in value)):
            problems.append(f"extra: {key} must be a string, number, true/false or a list of them")
    if problems:
        raise OktaConfigError("; ".join(problems))

    out = {
        "provider": "oidc",
        "provider_display_name": "Okta",
        "oidc_issuer_url": issuer,
        "client_id": values["client_id"],
        "client_secret": values["client_secret"],
        "redirect_url": redirect,
        "code_challenge_method": "S256",
        "scope": scope,
        "email_domains": email_domains,
        "http_address": listen,
        "reverse_proxy": True,
        "upstreams": ["static://202"],
        "set_xauthrequest": True,
        "skip_provider_button": True,
        "cookie_name": "_osviz_auth",
        "cookie_secret": secret,
        "cookie_secure": True,
        "cookie_httponly": True,
        "cookie_samesite": "lax",
        "cookie_expire": str(opts["cookie_expire"]),
        "request_logging": False,
        "auth_logging": True,
        "silence_ping_logging": True,
    }
    if opts["cookie_refresh"] is not None:
        out["cookie_refresh"] = str(opts["cookie_refresh"])
    if groups:
        out["oidc_groups_claim"] = str(opts["groups_claim"])
        out["allowed_groups"] = groups
    if opts["logout_url"] is not None:
        out["backend_logout_url"] = str(opts["logout_url"])
    out.update(extra)
    return out


def _host(url):
    return (urlsplit(url).hostname or "").lower()


def _scalar(value):
    return isinstance(value, (str, bool, int, float))


def _toml(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, list):
        return "[" + ", ".join(_toml(v) for v in value) + "]"
    return json.dumps(str(value))   # a TOML basic string: JSON's escapes are valid TOML


def render(data, server_name, source="okta.yaml"):
    """oauth2-proxy's configuration file (TOML) for okta.yaml's ``data``."""
    lines = [f"# oauth2-proxy for the OpenStack Visualiser: generated by install.sh from {source}.",
             "# Edit that file and re-run install.sh instead of this one.", ""]
    lines += [f"{key} = {_toml(value)}" for key, value in settings(data, server_name).items()]
    return "\n".join(lines) + "\n"


class Unreachable(Exception):
    pass


def discover(issuer, opener=urllib.request.urlopen, timeout=10):
    """Check the issuer's discovery document: None if usable, else the problem.

    Raises Unreachable when Okta can't be reached at all.
    """
    url = issuer + "/.well-known/openid-configuration"
    try:
        with opener(url, timeout=timeout) as r:
            doc = json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace") if exc.fp else ""
        org = f"https://{urlsplit(issuer).netloc}"
        if "E0000015" in body and issuer != org:
            # Custom authorisation servers (/oauth2/<id>) need Okta's API Access Management.
            return (f"Okta refused {url} (HTTP {exc.code}, E0000015: this Okta organisation can't use the "
                    f"custom authorisation server in issuer_url). Use the org authorisation server "
                    f"instead: issuer_url: {org}")
        if exc.code == 404:
            return (f"{url} wasn't found (HTTP 404): check issuer_url's domain and path "
                    f"({org}/oauth2/default, or {org} for the org authorisation server)")
        return f"{url} answered HTTP {exc.code}: {body[:300]}"
    except (OSError, ValueError) as exc:
        raise Unreachable(f"couldn't fetch {url}: {exc}") from exc
    if not isinstance(doc, dict) or "authorization_endpoint" not in doc:
        return f"{url} isn't an OpenID discovery document"
    if doc.get("issuer") != issuer:
        return f"issuer_url must be exactly the issuer Okta reports: {doc.get('issuer')}"
    return None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("okta_yaml")
    parser.add_argument("--server-name", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--source", help="the file's name in the generated header (default: okta_yaml)")
    parser.add_argument("--check", action="store_true", help="also fetch the issuer's discovery document")
    args = parser.parse_args(argv)
    import yaml

    try:
        with open(args.okta_yaml) as f:
            data = yaml.safe_load(f)
        text = render(data, args.server_name, args.source or args.okta_yaml)
    except (OSError, yaml.YAMLError, OktaConfigError) as exc:
        print(f"{args.okta_yaml}: {exc}", file=sys.stderr)
        return 1
    if args.check:
        issuer = settings(data, args.server_name)["oidc_issuer_url"]
        try:
            problem = discover(issuer)
        except Unreachable as exc:
            print(f"warning: {exc}; oauth2-proxy needs to reach it to start", file=sys.stderr)
        else:
            if problem:
                print(f"{args.okta_yaml}: {problem}", file=sys.stderr)
                return 1
    fd = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    print(settings(data, args.server_name)["http_address"])   # for the nginx snippets
    return 0


if __name__ == "__main__":
    sys.exit(main())
