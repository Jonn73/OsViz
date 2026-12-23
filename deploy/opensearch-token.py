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

"""Create an OpenSearch API key for the osviz log search tool.

Prompts for an OpenSearch username and password (a security administrator:
only they may create API keys), creates a read-only key for the log indices
with the Security plugin's API key API (OpenSearch 3.7 or later, with
``api_tokens`` enabled), checks that the key can search, and prints the key
or writes a complete osviz OpenSearch configuration file:

    deploy/opensearch-token.py https://opensearch.example.com:9200 --index 'logs-*' \\
        --output opensearch.yaml
    sudo deploy/install.sh --opensearch-config opensearch.yaml

Uses only the Python standard library, so it runs without the osviz virtualenv.
"""

import argparse
import base64
import datetime
import getpass
import json
import os
import re
import socket
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request

API = "/_plugins/_security/api/apitokens"
DEFAULT_DAYS = 90  # the Security plugin's default max_duration_seconds


def parse_args(argv=None):
    p = argparse.ArgumentParser(
        description="Create an OpenSearch API key for the osviz log search tool.",
        epilog="The username and password are prompted for, never taken from the command line.")
    p.add_argument("url", help="OpenSearch API URL, e.g. https://opensearch.example.com:9200")
    p.add_argument("--index", action="append", metavar="PATTERN",
                   help="index pattern the key may read (repeatable; default: logs-*)")
    p.add_argument("--name", help="key name, letters, digits, _ and - only "
                                  "(default: osviz-<this host>-<date>)")
    p.add_argument("--days", type=int, default=DEFAULT_DAYS,
                   help=f"how long the key is valid (default: {DEFAULT_DAYS}, the usual maximum)")
    p.add_argument("--cacert", metavar="FILE", help="CA bundle to verify OpenSearch's certificate")
    p.add_argument("--insecure", action="store_true", help="don't verify OpenSearch's certificate")
    p.add_argument("--username", help="OpenSearch user (prompted for if not given)")
    p.add_argument("--output", metavar="FILE",
                   help="write an osviz opensearch.yaml here (mode 0600) instead of printing the key")
    p.add_argument("--force", action="store_true", help="overwrite --output if it exists")
    args = p.parse_args(argv)
    args.url = args.url.rstrip("/")
    if not re.match(r"^https?://[^/]+", args.url):
        p.error("url must start with http:// or https://")
    args.index = args.index or ["logs-*"]
    if args.name is None:
        host = re.sub(r"[^A-Za-z0-9_-]", "-", socket.gethostname().split(".")[0])
        args.name = f"osviz-{host}-{datetime.date.today():%Y%m%d}"
    if not re.fullmatch(r"[A-Za-z0-9_-]+", args.name):
        p.error("--name may only contain letters, digits, _ and -")
    if args.days < 1:
        p.error("--days must be at least 1")
    if args.cacert and args.insecure:
        p.error("--cacert and --insecure don't go together")
    if args.cacert and not os.path.isfile(args.cacert):
        p.error(f"--cacert {args.cacert} does not exist")
    if args.output and os.path.exists(args.output) and not args.force:
        p.error(f"{args.output} exists (use --force to overwrite)")
    return args


def tls_context(args):
    if args.insecure:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    return ssl.create_default_context(cafile=args.cacert)


def request(method, url, ctx, auth, body=None):
    """``(status, parsed JSON or text)`` for one HTTP request."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Authorization": auth, "Content-Type": "application/json",
                                          "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, context=ctx, timeout=30) as r:
            status, raw = r.status, r.read()
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read()
    text = raw.decode(errors="replace")
    try:
        return status, json.loads(text)
    except ValueError:
        return status, text


def reason(payload):
    """A short explanation from an OpenSearch error response."""
    if isinstance(payload, dict):
        err = payload.get("error", payload)
        if isinstance(err, dict):
            causes = err.get("root_cause") or []
            if causes and isinstance(causes[0], dict) and causes[0].get("reason"):
                return causes[0]["reason"]
            return err.get("reason") or err.get("message") or json.dumps(err)
        return str(err if err != payload else payload.get("message") or payload)
    return str(payload).strip()[:300]


def create_key(args, ctx, username, password):
    basic = "Basic " + base64.b64encode(f"{username}:{password}".encode()).decode()
    body = {
        "name": args.name,
        "duration_seconds": args.days * 86400,
        # Read-only: search the log indices; cluster_composite_ops_ro covers multi-index searches.
        "cluster_permissions": ["cluster_composite_ops_ro"],
        "index_permissions": [{"index_pattern": args.index, "allowed_actions": ["read"]}],
    }
    status, payload = request("POST", args.url + API, ctx, basic, body)
    if status == 200 and isinstance(payload, dict) and payload.get("token"):
        return payload
    hints = {
        401: "the username or password is wrong",
        403: "this user may not create API keys (security administrators only; the "
             "cluster:admin/plugins/security/api_token permission)",
        404: "this OpenSearch has no API key API: it needs OpenSearch 3.7 or later",
        400: "OpenSearch rejected the request (a key with this name may already exist: use --name, "
             "or API keys may be disabled: set api_tokens.enabled in the Security plugin's config.yml)",
    }
    sys.exit(f"error: creating the API key failed ({status}): {hints.get(status, 'unexpected response')}\n"
             f"       {reason(payload)}")


def check_key(args, ctx, token):
    """Search the indices with the new key; returns a one-line result."""
    index = ",".join(args.index)
    status, payload = request("POST", f"{args.url}/{urllib.parse.quote(index, safe='*,-_.')}/_search?size=0",
                              ctx, f"ApiKey {token}", {"query": {"match_all": {}}})
    if status == 200 and isinstance(payload, dict):
        total = (payload.get("hits") or {}).get("total") or {}
        value = total.get("value", total) if isinstance(total, dict) else total
        more = "+" if isinstance(total, dict) and total.get("relation") == "gte" else ""
        return True, f"the key can search {index} ({value}{more} documents)"
    return False, f"searching {index} with the key failed ({status}): {reason(payload)}"


def yaml_str(value):
    return json.dumps(value)  # a JSON string is a valid YAML scalar


def config_text(args, token, key_id, expires):
    verify = "false" if args.insecure else yaml_str(os.path.abspath(args.cacert)) if args.cacert else "true"
    return (
        f"# osviz log search: /etc/osviz/opensearch.yaml (root:osviz 0640)\n"
        f"# API key {args.name!r} (id {key_id}), created {datetime.date.today()}, expires {expires:%Y-%m-%d}.\n"
        f"# Revoke it with: DELETE {API}/{key_id}\n"
        f"url: {yaml_str(args.url)}\n"
        f"api_key: {yaml_str(token)}\n"
        f"index: {yaml_str(','.join(args.index))}\n"
        f"verify: {verify}\n"
        f"# The fields to use; see deploy/opensearch.yaml.example.\n"
        f"fields:\n"
        f"  timestamp: \"@timestamp\"\n"
        f"  host: host.name\n"
        f"  message: message\n"
    )


def main(argv=None):
    args = parse_args(argv)
    if not sys.stdin.isatty():
        sys.exit("error: run this from a terminal; it prompts for the password")
    print(f"Creating API key {args.name!r} on {args.url} (read-only: {', '.join(args.index)}; "
          f"{args.days} days).", file=sys.stderr)
    username = args.username or input("OpenSearch username: ").strip()
    password = getpass.getpass(f"Password for {username}: ")
    if not username or not password:
        sys.exit("error: a username and password are required")
    ctx = tls_context(args)
    try:
        created = create_key(args, ctx, username, password)
        ok, check = check_key(args, ctx, created["token"])
    except (urllib.error.URLError, OSError) as e:
        sys.exit(f"error: couldn't reach {args.url}: {getattr(e, 'reason', e)}")
    expires = datetime.date.today() + datetime.timedelta(days=args.days)
    print(f"{'Checked' if ok else 'Warning'}: {check}", file=sys.stderr)
    if args.output:
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | (0 if args.force else os.O_EXCL)
        with os.fdopen(os.open(args.output, flags, 0o600), "w") as f:
            f.write(config_text(args, created["token"], created.get("id"), expires))
        os.chmod(args.output, 0o600)
        print(f"Wrote {args.output}. Install it with:\n"
              f"  sudo deploy/install.sh --opensearch-config {args.output}", file=sys.stderr)
    else:
        print(f"Key id {created.get('id')} (to revoke it: DELETE {API}/{created.get('id')}), "
              f"expires {expires:%Y-%m-%d}. Put this in /etc/osviz/opensearch.yaml as api_key:",
              file=sys.stderr)
        print(created["token"])
    return 0 if ok else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
