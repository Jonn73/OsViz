#!/usr/bin/env bash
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

# Install or update the OpenStack Visualiser suite on this host:
#
#   code + virtualenv   /opt/osviz           (every package in TOOL_MODULES is copied)
#   credentials         /etc/osviz/clouds.yaml (root:osviz 0640; never overwritten)
#   log search          /etc/osviz/opensearch.yaml (root:osviz 0640; never overwritten)
#   SNMP                /etc/osviz/snmp.yaml (root:osviz 0640; never overwritten)
#   settings            /etc/osviz/osviz.yaml (root:osviz 0640; never overwritten)
#   service             /etc/systemd/system/osviz.service (gunicorn, user osviz)
#   nginx site          sites-available/osviz or conf.d/osviz.conf (HTTPS; port 80
#                       redirects, except ACME challenges from /var/www/letsencrypt)
#   TLS certificate     /etc/osviz/tls/{fullchain,privkey}.pem (links to the real ones,
#                       or a temporary self-signed pair until there is one)
#   Okta sign-in        optional (--okta-config): /etc/osviz/okta.yaml (root 0600, kept),
#                       oauth2-proxy as osviz-oauth2-proxy.service, nginx snippets
#                       /etc/nginx/osviz-okta{,-auth}.conf included by the site
#
# Safe to re-run: it updates the code, dependencies and service in place, then
# restarts and health-checks the service. Run from a checkout of the repository:
#
#   sudo deploy/install.sh --server-name osviz.example.com --clouds-yaml ~/clouds.yaml
#
# See --help for all options.
set -euo pipefail

SRC=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
SERVICE=osviz          # also the system user, RuntimeDirectory and CacheDirectory
PREFIX=/opt/osviz
ETC=/etc/osviz
CLOUD=osviz
SERVER_NAME=""
CLOUDS_YAML=""
OPENSEARCH_CONFIG=""
SNMP_CONFIG=""
SETTINGS=""
OKTA_CONFIG=""
NO_OKTA=0
OAUTH2_PROXY=""
NGINX_GROUP=""
TLS_CERT=""
TLS_KEY=""
TLS_DIR=$ETC/tls
ACME_ROOT=/var/www/letsencrypt
HORIZON_URL=""
TOOLS=""
PYTHON=python3
DRY_RUN=0
DESTDIR=""
FORCE_NGINX=0
SKIP_VENV=0
SKIP_NGINX=0
NO_START=0
WARNINGS=()

usage() {
  cat <<EOF
Usage: sudo $0 [options]

Installs or updates the OpenStack Visualiser (portal + every tool) with
gunicorn under systemd behind nginx. Re-run it to deploy a new version.

  --server-name NAME     nginx server_name (default: $(hostname -f 2>/dev/null || hostname))
  --clouds-yaml FILE     install FILE as $ETC/clouds.yaml (an existing one is kept
                         unless this is given; a placeholder is installed if none)
  --cloud NAME           clouds.yaml entry to use (OS_CLOUD; default: $CLOUD)
  --opensearch-config FILE
                         install FILE as $ETC/opensearch.yaml for the log search tool
                         (made by deploy/opensearch-token.py; kept like clouds.yaml)
  --snmp-config FILE     install FILE as $ETC/snmp.yaml (the SNMP community for the
                         hypervisors' kernel versions; kept like clouds.yaml)
  --settings FILE        install FILE as $ETC/osviz.yaml (the suite's settings, e.g. the
                         network tool's DNS servers; kept like clouds.yaml)
  --okta-config FILE     sign in with Okta: install FILE (see deploy/okta.yaml.example)
                         as $ETC/okta.yaml (kept on later runs, like clouds.yaml), and
                         run oauth2-proxy and nginx's auth_request with it (OKTA.md)
  --oauth2-proxy PATH    the oauth2-proxy binary (default: on PATH, else
                         /usr/local/bin/oauth2-proxy)
  --no-okta              turn the Okta sign-in off again (okta.yaml is kept as
                         okta.yaml.disabled)
  --tls-cert FILE        certificate (full chain) for HTTPS, linked as $TLS_DIR/fullchain.pem
  --tls-key FILE         its private key, linked as $TLS_DIR/privkey.pem. Without these,
                         /etc/letsencrypt/live/<server name>/ is used if it exists, else
                         the current certificate is kept, else a temporary self-signed
                         one is made (get a real one with certbot --webroot, see README)
  --horizon-url URL      link resources to Horizon (OSVIZ_HORIZON_URL)
  --tools LIST           only enable these tools, e.g. octavia,usage (OSVIZ_TOOLS)
  --prefix DIR           install directory (default: $PREFIX)
  --nginx-group GROUP    group nginx runs as, for the socket (default: www-data or nginx)
  --python PYTHON        Python used to create the virtualenv (default: python3, >= 3.10)
  --force-nginx          replace an edited nginx site file (a backup is kept); by
                         default only an unedited site from an earlier install is
                         updated, and local edits are left alone
  --skip-nginx           don't install or reload the nginx site
  --skip-venv            don't create or update the virtualenv
  --no-start             install everything but don't (re)start the service
  --dry-run              print what would be done; change nothing
  --destdir DIR          write files under DIR instead of /, skipping user creation,
                         ownership, systemctl and nginx (for packaging and testing)
  -h, --help             show this help
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --server-name) SERVER_NAME=${2:?}; shift 2 ;;
    --clouds-yaml) CLOUDS_YAML=${2:?}; shift 2 ;;
    --cloud) CLOUD=${2:?}; shift 2 ;;
    --opensearch-config) OPENSEARCH_CONFIG=${2:?}; shift 2 ;;
    --snmp-config) SNMP_CONFIG=${2:?}; shift 2 ;;
    --settings) SETTINGS=${2:?}; shift 2 ;;
    --okta-config) OKTA_CONFIG=${2:?}; shift 2 ;;
    --oauth2-proxy) OAUTH2_PROXY=${2:?}; shift 2 ;;
    --no-okta) NO_OKTA=1; shift ;;
    --tls-cert) TLS_CERT=${2:?}; shift 2 ;;
    --tls-key) TLS_KEY=${2:?}; shift 2 ;;
    --horizon-url) HORIZON_URL=${2:?}; shift 2 ;;
    --tools) TOOLS=${2:?}; shift 2 ;;
    --prefix) PREFIX=${2:?}; shift 2 ;;
    --nginx-group) NGINX_GROUP=${2:?}; shift 2 ;;
    --python) PYTHON=${2:?}; shift 2 ;;
    --force-nginx) FORCE_NGINX=1; shift ;;
    --skip-nginx) SKIP_NGINX=1; shift ;;
    --skip-venv) SKIP_VENV=1; shift ;;
    --no-start) NO_START=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    --destdir) DESTDIR=$(realpath -m "${2:?}"); shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "error: unknown option $1 (see --help)" >&2; exit 2 ;;
  esac
done

if [[ -t 1 ]]; then BOLD=$'\e[1m' YELLOW=$'\e[33m' RED=$'\e[31m' RESET=$'\e[0m'; else BOLD='' YELLOW='' RED='' RESET=''; fi
step() { printf '%s==>%s %s\n' "$BOLD" "$RESET" "$*"; }
info() { printf '    %s\n' "$*"; }
warn() { printf '%swarning:%s %s\n' "$YELLOW" "$RESET" "$*" >&2; WARNINGS+=("$*"); }
die() { printf '%serror:%s %s\n' "$RED" "$RESET" "$*" >&2; exit 1; }
# Report something that was done (silent in --dry-run, where the commands are shown instead).
did() { (( DRY_RUN )) || info "$*"; }
# Run a command, or just show it with --dry-run.
run() { if (( DRY_RUN )); then printf '    + %s\n' "$*"; else "$@"; fi; }
# Privileged steps (users, ownership, systemctl, nginx) only apply to the real system.
live() { [[ -z $DESTDIR ]]; }
sed_escape() { printf '%s' "$1" | sed -e 's/[\/&|]/\\&/g'; }
# systemd expands %-specifiers in unit files, so a literal % must be written %%.
unit_value() { sed_escape "${1//%/%%}"; }

# Install rendered content (a file) at DEST with mode/owner/group, reporting changes.
put_file() {
  local content=$1 dest=$2 mode=$3 owner=$4 group=$5
  local target="$DESTDIR$dest"
  if [[ -f $target ]] && cmp -s "$content" "$target"; then
    info "$dest unchanged"
    return 1
  fi
  if (( DRY_RUN )); then
    info "would write $dest"
    return 0
  fi
  mkdir -p "$(dirname "$target")"
  if live; then
    install -m "$mode" -o "$owner" -g "$group" "$content" "$target"
  else
    install -m "$mode" "$content" "$target"
  fi
  info "wrote $dest"
}

TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

# ---------------------------------------------------------------------------
step "Checking prerequisites"
# ---------------------------------------------------------------------------
if live && (( ! DRY_RUN )) && [[ $EUID -ne 0 ]]; then
  die "run as root (sudo $0 ...), or use --dry-run / --destdir"
fi
[[ -f $SRC/wsgi.py && -f $SRC/osviz/tools.py && -f $SRC/requirements.txt ]] ||
  die "$SRC doesn't look like an osviz checkout (wsgi.py, osviz/ and requirements.txt expected)"
command -v "$PYTHON" >/dev/null || die "$PYTHON not found; install Python 3.10 or newer, or pass --python"
"$PYTHON" -c 'import sys; sys.exit(sys.version_info < (3, 10))' ||
  die "$("$PYTHON" -V 2>&1) is too old; Python 3.10 or newer is needed (pass --python)"

# The tool packages are whatever the registry lists, so a new tool is never missed.
mapfile -t TOOL_PACKAGES < <("$PYTHON" - "$SRC/osviz/tools.py" <<'PY'
import ast, sys
tree = ast.parse(open(sys.argv[1]).read())
for node in ast.walk(tree):
    if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "TOOL_MODULES" for t in node.targets):
        for name in ast.literal_eval(node.value):
            print(name)
PY
)
(( ${#TOOL_PACKAGES[@]} )) || die "couldn't read TOOL_MODULES from osviz/tools.py"
for pkg in "${TOOL_PACKAGES[@]}"; do
  [[ -f $SRC/$pkg/__init__.py ]] || die "tool package $pkg (in TOOL_MODULES) is missing from $SRC"
done
info "tools: ${TOOL_PACKAGES[*]}"

if [[ -n $CLOUDS_YAML && ! -r $CLOUDS_YAML ]]; then
  die "can't read $CLOUDS_YAML"
fi
if [[ -n $OPENSEARCH_CONFIG && ! -r $OPENSEARCH_CONFIG ]]; then
  die "can't read $OPENSEARCH_CONFIG"
fi
if [[ -n $SNMP_CONFIG && ! -r $SNMP_CONFIG ]]; then
  die "can't read $SNMP_CONFIG"
fi
if [[ -n $SETTINGS && ! -r $SETTINGS ]]; then
  die "can't read $SETTINGS"
fi
if [[ -n $OKTA_CONFIG ]]; then
  (( ! NO_OKTA )) || die "--okta-config and --no-okta don't go together"
  [[ -r $OKTA_CONFIG ]] || die "can't read $OKTA_CONFIG"
fi
if [[ -n $TLS_CERT || -n $TLS_KEY ]]; then
  [[ -n $TLS_CERT && -n $TLS_KEY ]] || die "--tls-cert and --tls-key go together"
  [[ -r $TLS_CERT && -r $TLS_KEY ]] || die "can't read $TLS_CERT or $TLS_KEY"
  TLS_CERT=$(realpath "$TLS_CERT") TLS_KEY=$(realpath "$TLS_KEY")
fi

if live; then
  command -v systemctl >/dev/null || die "systemd (systemctl) is required"
  if (( ! SKIP_NGINX )); then
    command -v nginx >/dev/null || die "nginx is not installed (install it, or pass --skip-nginx)"
  fi
fi
if [[ -z $NGINX_GROUP ]]; then
  if getent group www-data >/dev/null; then NGINX_GROUP=www-data
  elif getent group nginx >/dev/null; then NGINX_GROUP=nginx
  elif live; then die "can't find nginx's group (www-data or nginx); pass --nginx-group"
  else NGINX_GROUP=www-data
  fi
fi
info "nginx group: $NGINX_GROUP"
SERVER_NAME=${SERVER_NAME:-$(hostname -f 2>/dev/null || hostname)}
info "server name: $SERVER_NAME"
if live && command -v getenforce >/dev/null && [[ $(getenforce) == Enforcing ]]; then
  warn "SELinux is enforcing: nginx may be denied access to /run/$SERVICE/gunicorn.sock;" \
       "check 'ausearch -m avc -c nginx' if the site returns 502"
fi

# ---------------------------------------------------------------------------
step "Service user"
# ---------------------------------------------------------------------------
if ! live; then
  info "skipped (--destdir)"
elif getent passwd "$SERVICE" >/dev/null; then
  info "user $SERVICE exists"
else
  run useradd --system --home-dir "$PREFIX" --no-create-home --shell /usr/sbin/nologin "$SERVICE"
  did "created system user $SERVICE"
fi

# ---------------------------------------------------------------------------
step "Code in $PREFIX"
# ---------------------------------------------------------------------------
run mkdir -p "$DESTDIR$PREFIX"
for item in wsgi.py requirements.txt osviz "${TOOL_PACKAGES[@]}"; do
  run rm -rf "$DESTDIR$PREFIX/$item"
  run cp -r "$SRC/$item" "$DESTDIR$PREFIX/$item"
done
run find "$DESTDIR$PREFIX" -path "$DESTDIR$PREFIX/venv" -prune -o -name __pycache__ -type d -prune -exec rm -rf {} +
if live; then
  # Code is root-owned and read-only to the service.
  run chown -R root:root "$PREFIX/wsgi.py" "$PREFIX/requirements.txt" "$PREFIX/osviz" \
    "${TOOL_PACKAGES[@]/#/$PREFIX/}"
  run chmod -R u=rwX,go=rX "$PREFIX/wsgi.py" "$PREFIX/requirements.txt" "$PREFIX/osviz" \
    "${TOOL_PACKAGES[@]/#/$PREFIX/}"
fi
did "copied wsgi.py, requirements.txt, osviz, ${TOOL_PACKAGES[*]}"

# ---------------------------------------------------------------------------
step "Virtualenv $PREFIX/venv"
# ---------------------------------------------------------------------------
VENV=$DESTDIR$PREFIX/venv
if (( SKIP_VENV )); then
  info "skipped (--skip-venv)"
else
  if [[ ! -x $VENV/bin/python ]]; then
    if (( DRY_RUN )); then
      run "$PYTHON" -m venv "$VENV"
    elif ! "$PYTHON" -m venv "$VENV" >"$TMP/venv.log" 2>&1; then
      cat "$TMP/venv.log" >&2
      rm -rf "$VENV"
      die "creating the virtualenv failed; on Debian/Ubuntu install python3-venv"
    fi
  fi
  run "$VENV/bin/pip" install --quiet --upgrade pip
  run "$VENV/bin/pip" install --quiet --upgrade -r "$DESTDIR$PREFIX/requirements.txt"
  did "dependencies installed"
fi

# ---------------------------------------------------------------------------
step "Credentials $ETC/clouds.yaml"
# ---------------------------------------------------------------------------
if live; then
  run install -d -m 0750 -o root -g "$SERVICE" "$ETC"
else
  run mkdir -p "$DESTDIR$ETC"
fi
if [[ -n $CLOUDS_YAML ]]; then
  put_file "$CLOUDS_YAML" "$ETC/clouds.yaml" 0640 root "$SERVICE" || true
elif [[ -f $DESTDIR$ETC/clouds.yaml ]]; then
  info "keeping existing $ETC/clouds.yaml"
  if live; then run chown root:"$SERVICE" "$ETC/clouds.yaml"; run chmod 0640 "$ETC/clouds.yaml"; fi
else
  put_file "$SRC/deploy/clouds.yaml.example" "$ETC/clouds.yaml" 0640 root "$SERVICE" || true
  warn "$( (( DRY_RUN )) && echo "would install" || echo "installed") the example $ETC/clouds.yaml:" \
       "fill in the application credential, then" \
       "'systemctl restart $SERVICE' (or re-run with --clouds-yaml FILE)"
fi
if [[ -f $DESTDIR$ETC/clouds.yaml ]] && grep -q REPLACE_ME "$DESTDIR$ETC/clouds.yaml"; then
  warn "$ETC/clouds.yaml still contains REPLACE_ME placeholders"
fi

# ---------------------------------------------------------------------------
step "Log search settings $ETC/opensearch.yaml"
# ---------------------------------------------------------------------------
# Only worth a warning when the log search tool is enabled.
LOGS_ENABLED=0
[[ -z $TOOLS || ,$TOOLS, == *,logs,* ]] && LOGS_ENABLED=1
if [[ -n $OPENSEARCH_CONFIG ]]; then
  put_file "$OPENSEARCH_CONFIG" "$ETC/opensearch.yaml" 0640 root "$SERVICE" || true
elif [[ -f $DESTDIR$ETC/opensearch.yaml ]]; then
  info "keeping existing $ETC/opensearch.yaml"
  if live; then run chown root:"$SERVICE" "$ETC/opensearch.yaml"; run chmod 0640 "$ETC/opensearch.yaml"; fi
else
  put_file "$SRC/deploy/opensearch.yaml.example" "$ETC/opensearch.yaml" 0640 root "$SERVICE" || true
  if (( LOGS_ENABLED )); then
    warn "$( (( DRY_RUN )) && echo "would install" || echo "installed") the example $ETC/opensearch.yaml:" \
         "fill in the OpenSearch URL (and credentials, if it needs any), or re-run with --opensearch-config FILE"
  fi
fi
if (( LOGS_ENABLED )) && [[ -f $DESTDIR$ETC/opensearch.yaml ]] &&
   grep -Eq '^[^#]*(REPLACE_ME|opensearch\.example\.com)' "$DESTDIR$ETC/opensearch.yaml"; then
  warn "$ETC/opensearch.yaml still contains the example URL or REPLACE_ME placeholders (the log search tool won't work)"
fi

# ---------------------------------------------------------------------------
step "SNMP settings $ETC/snmp.yaml"
# ---------------------------------------------------------------------------
# Optional: the example (community REPLACE_ME) leaves SNMP off, so no warning.
if [[ -n $SNMP_CONFIG ]]; then
  put_file "$SNMP_CONFIG" "$ETC/snmp.yaml" 0640 root "$SERVICE" || true
elif [[ -f $DESTDIR$ETC/snmp.yaml ]]; then
  info "keeping existing $ETC/snmp.yaml"
  if live; then run chown root:"$SERVICE" "$ETC/snmp.yaml"; run chmod 0640 "$ETC/snmp.yaml"; fi
else
  put_file "$SRC/deploy/snmp.yaml.example" "$ETC/snmp.yaml" 0640 root "$SERVICE" || true
  info "SNMP kernel versions are off until a community is set in $ETC/snmp.yaml"
fi

# ---------------------------------------------------------------------------
step "Settings $ETC/osviz.yaml"
# ---------------------------------------------------------------------------
# Optional: the example only holds the built-in defaults.
if [[ -n $SETTINGS ]]; then
  put_file "$SETTINGS" "$ETC/osviz.yaml" 0640 root "$SERVICE" || true
elif [[ -f $DESTDIR$ETC/osviz.yaml ]]; then
  info "keeping existing $ETC/osviz.yaml"
  if live; then run chown root:"$SERVICE" "$ETC/osviz.yaml"; run chmod 0640 "$ETC/osviz.yaml"; fi
else
  put_file "$SRC/deploy/osviz.yaml.example" "$ETC/osviz.yaml" 0640 root "$SERVICE" || true
  info "set the network tool's DNS servers (networks.dns_servers) in $ETC/osviz.yaml"
fi

# ---------------------------------------------------------------------------
step "systemd service $SERVICE"
# ---------------------------------------------------------------------------
UNIT=$TMP/osviz.service
sed -e "s|/opt/osviz|$(sed_escape "$PREFIX")|g" \
    -e "s|^Group=www-data|Group=$(sed_escape "$NGINX_GROUP")|" \
    -e "s|^Environment=OS_CLOUD=osviz|Environment=OS_CLOUD=$(unit_value "$CLOUD")|" \
    "$SRC/deploy/osviz.service" >"$UNIT"
if [[ -n $HORIZON_URL ]]; then
  sed -i "s|^#Environment=OSVIZ_HORIZON_URL=.*|Environment=OSVIZ_HORIZON_URL=$(unit_value "$HORIZON_URL")|" "$UNIT"
fi
if [[ -n $TOOLS ]]; then
  sed -i "s|^#Environment=OSVIZ_TOOLS=.*|Environment=OSVIZ_TOOLS=$(unit_value "$TOOLS")|" "$UNIT"
fi
put_file "$UNIT" "/etc/systemd/system/$SERVICE.service" 0644 root root || true
if [[ -d /etc/systemd/system/$SERVICE.service.d ]]; then
  info "note: drop-ins in /etc/systemd/system/$SERVICE.service.d still apply"
fi

# Check the credentials the way the service will read them: as user osviz,
# primary group nginx's, supplementary group osviz (see the unit's comments).
if live && (( ! DRY_RUN )) && (( ! SKIP_VENV )) && command -v setpriv >/dev/null; then
  if problem=$(setpriv --reuid="$SERVICE" --regid="$NGINX_GROUP" --groups="$SERVICE" \
      env -i HOME="$PREFIX" PATH=/usr/bin:/bin OS_CLIENT_CONFIG_FILE="$ETC/clouds.yaml" OS_CLOUD="$CLOUD" \
      "$PREFIX/venv/bin/python" -c '
import sys; sys.path.insert(0, sys.argv[1])
from osviz.client import config_problem
p = config_problem()
print(p or "ok")
sys.exit(1 if p else 0)' "$PREFIX" 2>&1); then
    info "the service user can read cloud '$CLOUD' from $ETC/clouds.yaml"
  else
    warn "$problem"
  fi
fi

if ! live; then
  info "skipped enable/restart (--destdir)"
else
  run systemctl daemon-reload
  run systemctl enable --quiet "$SERVICE"
  if (( NO_START )); then
    info "not started (--no-start)"
  else
    run systemctl restart "$SERVICE"
    did "restarted $SERVICE"
  fi
fi

# ---------------------------------------------------------------------------
step "TLS certificate $TLS_DIR"
# ---------------------------------------------------------------------------
# nginx won't start without the certificate files, so there always is a pair:
# links to the real one, or a self-signed stand-in that lets nginx serve the
# ACME challenge on port 80 while the real one is issued.
link_tls() {
  local cert=$1 key=$2
  if [[ $(readlink "$DESTDIR$TLS_DIR/fullchain.pem" 2>/dev/null) == "$cert" &&
        $(readlink "$DESTDIR$TLS_DIR/privkey.pem" 2>/dev/null) == "$key" ]]; then
    info "using $cert (unchanged)"
    return
  fi
  run mkdir -p "$DESTDIR$TLS_DIR"
  run ln -sfn "$cert" "$DESTDIR$TLS_DIR/fullchain.pem"
  run ln -sfn "$key" "$DESTDIR$TLS_DIR/privkey.pem"
  did "linked $TLS_DIR to $cert and $key"
}
LE_LIVE=/etc/letsencrypt/live/$SERVER_NAME
if (( SKIP_NGINX )); then
  info "skipped (--skip-nginx)"
else
  run mkdir -p "$DESTDIR$ACME_ROOT/.well-known/acme-challenge"
  if [[ -n $TLS_CERT ]]; then
    link_tls "$TLS_CERT" "$TLS_KEY"
  elif [[ -f $DESTDIR$LE_LIVE/fullchain.pem && -f $DESTDIR$LE_LIVE/privkey.pem ]]; then
    link_tls "$LE_LIVE/fullchain.pem" "$LE_LIVE/privkey.pem"
  elif [[ -e $DESTDIR$TLS_DIR/fullchain.pem && -e $DESTDIR$TLS_DIR/privkey.pem ]]; then
    info "keeping the current certificate ($(readlink "$DESTDIR$TLS_DIR/fullchain.pem" || echo "$TLS_DIR/fullchain.pem"))"
  elif ! command -v openssl >/dev/null; then
    die "no certificate for $SERVER_NAME and openssl isn't installed to make a temporary one; pass --tls-cert/--tls-key"
  else
    run mkdir -p "$DESTDIR$TLS_DIR"
    run rm -f "$DESTDIR$TLS_DIR/fullchain.pem" "$DESTDIR$TLS_DIR/privkey.pem"
    run openssl req -x509 -newkey rsa:2048 -nodes -days 30 -subj "/CN=$SERVER_NAME" \
      -addext "subjectAltName=DNS:$SERVER_NAME" \
      -keyout "$DESTDIR$TLS_DIR/privkey.pem" -out "$DESTDIR$TLS_DIR/fullchain.pem" 2>/dev/null
    run chmod 0600 "$DESTDIR$TLS_DIR/privkey.pem"
    did "made a temporary self-signed certificate for $SERVER_NAME (30 days)"
  fi
  if [[ ! -L $DESTDIR$TLS_DIR/fullchain.pem ]] && [[ -e $DESTDIR$TLS_DIR/fullchain.pem || $DRY_RUN == 1 ]]; then
    warn "HTTPS uses a self-signed certificate; browsers will warn. Once nginx is up, get a real one with:" \
         "certbot certonly --webroot -w $ACME_ROOT -d $SERVER_NAME --deploy-hook 'systemctl reload nginx'" \
         "and re-run this script (or pass --tls-cert/--tls-key)"
  fi
fi

# ---------------------------------------------------------------------------
step "Okta sign-in (oauth2-proxy)"
# ---------------------------------------------------------------------------
# Enabled by --okta-config, and on later runs by the kept $ETC/okta.yaml. The
# file is checked and rendered before anything changes, so a bad one leaves
# the current setup (Okta or not) as it is.
OKTA=0
PROXY_UNIT=$SERVICE-oauth2-proxy
NGINX_OKTA=/etc/nginx/$SERVICE-okta.conf
NGINX_OKTA_AUTH=/etc/nginx/$SERVICE-okta-auth.conf
OKTA_LISTEN=127.0.0.1:4180
if (( NO_OKTA )); then
  if live && [[ -f /etc/systemd/system/$PROXY_UNIT.service ]]; then
    run systemctl disable --now --quiet "$PROXY_UNIT"
    did "stopped and disabled $PROXY_UNIT"
  fi
  for f in "/etc/systemd/system/$PROXY_UNIT.service" "$ETC/oauth2-proxy.cfg"; do
    if [[ -f $DESTDIR$f ]]; then run rm -f "$DESTDIR$f"; did "removed $f"; fi
  done
  if live; then run systemctl daemon-reload; fi
  if [[ -f $DESTDIR$ETC/okta.yaml ]]; then
    run mv "$DESTDIR$ETC/okta.yaml" "$DESTDIR$ETC/okta.yaml.disabled"
    did "kept the settings as $ETC/okta.yaml.disabled (re-enable: --okta-config $ETC/okta.yaml.disabled)"
  fi
elif [[ -n $OKTA_CONFIG || -f $DESTDIR$ETC/okta.yaml ]]; then
  OKTA=1
  okta_src=${OKTA_CONFIG:-$DESTDIR$ETC/okta.yaml}
  # PyYAML: the virtualenv has it; the system Python may not.
  okta_py=$PYTHON
  [[ -x $VENV/bin/python ]] && "$VENV/bin/python" -c 'import yaml' 2>/dev/null && okta_py=$VENV/bin/python
  "$okta_py" -c 'import yaml' 2>/dev/null ||
    die "reading $okta_src needs PyYAML (python3-yaml), or run without --skip-venv"
  OKTA_LISTEN=$("$okta_py" "$SRC/deploy/okta_config.py" "$okta_src" --server-name "$SERVER_NAME" \
                --source "$ETC/okta.yaml" --output "$TMP/oauth2-proxy.cfg" --check) ||
    die "$okta_src isn't usable (see above); fix it and re-run (nothing for Okta was changed)"
  OKTA_ISSUER=$(sed -n 's/^oidc_issuer_url = "\(.*\)"$/\1/p' "$TMP/oauth2-proxy.cfg")
  info "Okta sign-in at $OKTA_ISSUER"
  info "oauth2-proxy on $OKTA_LISTEN, Okta redirect URI https://$SERVER_NAME/oauth2/callback (unless okta.yaml sets redirect_url)"

  OAUTH2_PROXY=${OAUTH2_PROXY:-$(command -v oauth2-proxy || echo /usr/local/bin/oauth2-proxy)}
  if [[ -x $OAUTH2_PROXY ]]; then   # installed separately, so never under --destdir
    info "$("$OAUTH2_PROXY" --version 2>&1 | head -1)"
  elif live && (( ! DRY_RUN )); then
    die "oauth2-proxy isn't installed at $OAUTH2_PROXY: install it (OKTA.md, '2. Install oauth2-proxy') or pass --oauth2-proxy PATH"
  else
    warn "oauth2-proxy isn't installed at $OAUTH2_PROXY (OKTA.md, '2. Install oauth2-proxy')"
  fi

  if [[ -n $OKTA_CONFIG ]]; then
    put_file "$OKTA_CONFIG" "$ETC/okta.yaml" 0600 root root || true
  else
    info "keeping existing $ETC/okta.yaml"
  fi
  PROXY_CHANGED=0
  put_file "$TMP/oauth2-proxy.cfg" "$ETC/oauth2-proxy.cfg" 0600 root root && PROXY_CHANGED=1
  sed -e "s|/usr/local/bin/oauth2-proxy|$(unit_value "$OAUTH2_PROXY")|" \
      -e "s|/etc/osviz/|$(unit_value "$ETC")/|g" \
      "$SRC/deploy/osviz-oauth2-proxy.service" >"$TMP/oauth2-proxy.service"
  put_file "$TMP/oauth2-proxy.service" "/etc/systemd/system/$PROXY_UNIT.service" 0644 root root && PROXY_CHANGED=1
  if (( ! SKIP_NGINX )); then
    for part in okta okta-auth; do
      sed -e "s|127.0.0.1:4180|$(sed_escape "$OKTA_LISTEN")|g" \
          -e "s|/etc/nginx/osviz-|/etc/nginx/$SERVICE-|g" \
          "$SRC/deploy/nginx-osviz-$part.conf" >"$TMP/nginx-$part.conf"
      put_file "$TMP/nginx-$part.conf" "/etc/nginx/$SERVICE-$part.conf" 0644 root root || true
    done
  fi
  if ! live; then
    info "skipped enable/restart (--destdir)"
  else
    run systemctl daemon-reload
    run systemctl enable --quiet "$PROXY_UNIT"
    if (( NO_START )); then
      info "not started (--no-start)"
    else
      # Another oauth2-proxy (OKTA.md's manual setup runs oauth2-proxy.service with its
      # own settings) on the same address would answer nginx instead of this one.
      if [[ $PROXY_UNIT != oauth2-proxy ]] && systemctl is-active --quiet oauth2-proxy 2>/dev/null; then
        warn "oauth2-proxy.service (a manual setup, as in OKTA.md) is running with its own settings" \
             "(/etc/oauth2-proxy/osviz.cfg). If it listens on $OKTA_LISTEN, it answers instead of" \
             "$PROXY_UNIT and okta.yaml isn't used: 'systemctl disable --now oauth2-proxy', then re-run"
      elif ! systemctl is-active --quiet "$PROXY_UNIT" && command -v ss >/dev/null &&
           [[ -n $(ss -Hltn "sport = :${OKTA_LISTEN##*:}" 2>/dev/null) ]]; then
        warn "something already listens on port ${OKTA_LISTEN##*:}, so $PROXY_UNIT can't start there" \
             "(see: ss -ltnp 'sport = :${OKTA_LISTEN##*:}'); stop it, or set listen: in okta.yaml"
      fi
      if (( PROXY_CHANGED )) || ! systemctl is-active --quiet "$PROXY_UNIT"; then
        run systemctl restart "$PROXY_UNIT"
        did "restarted $PROXY_UNIT"
      else
        info "$PROXY_UNIT running (unchanged)"
      fi
    fi
  fi
else
  info "off (--okta-config FILE turns it on; see OKTA.md)"
fi

# ---------------------------------------------------------------------------
step "nginx site"
# ---------------------------------------------------------------------------
if (( SKIP_NGINX )); then
  info "skipped (--skip-nginx)"
else
  SITE=$TMP/nginx-osviz.conf
  sed -e "s|server_name osviz.example.com;|server_name $(sed_escape "$SERVER_NAME");|" \
      -e "s|/run/osviz/|/run/$SERVICE/|g" \
      "$SRC/deploy/nginx-osviz.conf" >"$SITE"
  if (( OKTA )); then
    sed -i -e "s|^\([[:space:]]*\)#include /etc/nginx/osviz-okta.conf;|\1include $NGINX_OKTA;|" \
           -e "s|^\([[:space:]]*\)#include /etc/nginx/osviz-okta-auth.conf;|\1include $NGINX_OKTA_AUTH;|" "$SITE"
  fi
  if [[ -d /etc/nginx/sites-available || ! -d /etc/nginx/conf.d ]]; then
    SITE_DEST=/etc/nginx/sites-available/$SERVICE
    SITE_LINK=/etc/nginx/sites-enabled/$SERVICE
  else
    SITE_DEST=/etc/nginx/conf.d/$SERVICE.conf
    SITE_LINK=""
  fi
  # An installed site that is a shipped version (any in the checkout's git history,
  # or the one recorded at the last install) apart from the substitutions above has
  # no local edits, so it is updated; anything else is kept unless --force-nginx.
  SITE_SUM=$ETC/nginx-site.sha256
  shipped_site() {
    local sum commit
    sum=$(sed -E -e 's|^([[:space:]]*)server_name [^;]*;|\1server_name osviz.example.com;|' \
                 -e "s|/run/$SERVICE/|/run/osviz/|g" \
                 -e "s|^([[:space:]]*)include $NGINX_OKTA;|\1#include /etc/nginx/osviz-okta.conf;|" \
                 -e "s|^([[:space:]]*)include $NGINX_OKTA_AUTH;|\1#include /etc/nginx/osviz-okta-auth.conf;|" \
                 "$1" | sha256sum | cut -d' ' -f1)
    [[ -f $DESTDIR$SITE_SUM && $(<"$DESTDIR$SITE_SUM") == "$sum" ]] && return 0
    command -v git >/dev/null || return 1
    # safe.directory: root reading a checkout owned by someone else.
    while read -r commit; do
      [[ $(git -c safe.directory="$SRC" -C "$SRC" show "$commit:deploy/nginx-osviz.conf" 2>/dev/null |
           sha256sum | cut -d' ' -f1) == "$sum" ]] && return 0
    done < <(git -c safe.directory="$SRC" -C "$SRC" log --format=%H -- deploy/nginx-osviz.conf 2>/dev/null)
    return 1
  }
  if [[ -f $DESTDIR$SITE_DEST ]] && ! cmp -s "$SITE" "$DESTDIR$SITE_DEST" &&
     (( ! FORCE_NGINX )) && ! shipped_site "$DESTDIR$SITE_DEST"; then
    info "$SITE_DEST differs from the shipped config; keeping it (local edits?)."
    info "compare: diff -u $SITE_DEST $SRC/deploy/nginx-osviz.conf   (or re-run with --force-nginx)"
    grep -q "proxy_read_timeout 300s" "$DESTDIR$SITE_DEST" ||
      warn "$SITE_DEST has no 'proxy_read_timeout 300s'; slow pages may be cut off (gunicorn allows 300s)"
    grep -q "listen 443 ssl" "$DESTDIR$SITE_DEST" ||
      warn "$SITE_DEST doesn't serve HTTPS; re-run with --force-nginx for the HTTPS site (port 80 redirects)"
    if (( OKTA )) && ! grep -Eq "^[[:space:]]*include $NGINX_OKTA_AUTH;" "$DESTDIR$SITE_DEST"; then
      warn "the kept $SITE_DEST doesn't include $NGINX_OKTA and $NGINX_OKTA_AUTH, so the Okta sign-in" \
           "is NOT enforced: add them as in deploy/nginx-osviz.conf, or re-run with --force-nginx"
    fi
  else
    if [[ -f $DESTDIR$SITE_DEST ]] && ! cmp -s "$SITE" "$DESTDIR$SITE_DEST"; then
      BACKUP="$SITE_DEST.bak.$(date +%Y%m%d%H%M%S)"
      run cp -p "$DESTDIR$SITE_DEST" "$DESTDIR$BACKUP"
      did "backed up the old site to $BACKUP"
    fi
    put_file "$SITE" "$SITE_DEST" 0644 root root || true
    sha256sum <"$SRC/deploy/nginx-osviz.conf" | cut -d' ' -f1 >"$TMP/nginx-site.sha256"
    put_file "$TMP/nginx-site.sha256" "$SITE_SUM" 0644 root root >/dev/null || true
  fi
  # sites-enabled must link to the site: a copy there would keep serving the old one.
  if [[ -n $SITE_LINK ]]; then
    if [[ -L $DESTDIR$SITE_LINK ]]; then
      if [[ $(readlink "$DESTDIR$SITE_LINK") != "$SITE_DEST" ]]; then
        warn "$SITE_LINK links to $(readlink "$DESTDIR$SITE_LINK"), not $SITE_DEST; nginx doesn't serve the installed site"
      fi
    elif [[ -e $DESTDIR$SITE_LINK ]]; then
      if cmp -s "$DESTDIR$SITE_LINK" "$DESTDIR$SITE_DEST" || (( FORCE_NGINX )) ||
         shipped_site "$DESTDIR$SITE_LINK"; then
        BACKUP="$SITE_DEST.enabled.bak.$(date +%Y%m%d%H%M%S)"   # not in sites-enabled, so not loaded
        run mv "$DESTDIR$SITE_LINK" "$DESTDIR$BACKUP"
        run ln -s "$SITE_DEST" "$DESTDIR$SITE_LINK"
        did "replaced the copy $SITE_LINK with a link to $SITE_DEST (old copy: $BACKUP)"
      else
        warn "$SITE_LINK is an edited copy, not a link to $SITE_DEST, so nginx keeps serving it;" \
             "move your edits to $SITE_DEST and re-run (or re-run with --force-nginx)"
      fi
    else
      run mkdir -p "$(dirname "$DESTDIR$SITE_LINK")"
      run ln -s "$SITE_DEST" "$DESTDIR$SITE_LINK"
      did "enabled $SITE_LINK"
    fi
  fi
  if (( ! OKTA )); then
    for f in "$NGINX_OKTA" "$NGINX_OKTA_AUTH"; do
      [[ -f $DESTDIR$f ]] || continue
      if grep -Eq "^[[:space:]]*include $f;" "$DESTDIR$SITE_DEST"; then
        warn "$SITE_DEST still includes $f, but the Okta sign-in is off (oauth2-proxy isn't running," \
             "so every page fails): remove the include lines, or re-run with --okta-config"
      else
        run rm -f "$DESTDIR$f"
        did "removed $f"
      fi
    done
  fi
  if live; then
    if [[ -e /etc/nginx/sites-enabled/default ]]; then
      info "note: the 'default' site is enabled; it answers requests for names other than $SERVER_NAME"
    fi
    run nginx -t -q || die "nginx -t failed; fix the config above (nothing was reloaded)"
    run systemctl reload nginx
    did "nginx reloaded"
  else
    info "skipped nginx -t / reload (--destdir)"
  fi
fi

# ---------------------------------------------------------------------------
step "Health check"
# ---------------------------------------------------------------------------
if ! live || (( DRY_RUN )) || (( NO_START )) || (( SKIP_VENV )); then
  info "skipped"
else
  # Straight to gunicorn's socket, then through nginx with the site's server name.
  OKTA_CHECK="" OKTA_HOST=""
  if (( OKTA )); then OKTA_CHECK=$OKTA_LISTEN OKTA_HOST=$OKTA_ISSUER; fi
  HEALTH=$("$PREFIX/venv/bin/python" - "/run/$SERVICE/gunicorn.sock" "$SERVER_NAME" "$SKIP_NGINX" "$OKTA_CHECK" \
           "$OKTA_HOST" <<'PY' 2>&1
import http.client, socket, ssl, sys, time
from urllib.parse import urlsplit

sock_path, server_name, skip_nginx, okta, issuer = sys.argv[1], sys.argv[2], sys.argv[3] == "1", sys.argv[4], sys.argv[5]

class UnixConnection(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__("localhost", timeout=10)
        self.unix_path = path
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(10)
        self.sock.connect(self.unix_path)

def get(conn, host=None):
    conn.request("GET", "/healthz", headers={"Host": host} if host else {})
    r = conn.getresponse()
    return r.status, r.read().decode(errors="replace").strip()

for _ in range(30):  # gunicorn takes a moment to start its workers
    try:
        status, body = get(UnixConnection(sock_path))
        break
    except OSError:
        time.sleep(1)
else:
    print(f"gunicorn didn't answer on {sock_path}: see 'journalctl -u osviz'")
    sys.exit(1)
print(f"gunicorn: {status} {body}")
if status != 200:
    sys.exit(1)
if okta:  # oauth2-proxy: its /ping, retried while it starts
    host, port = okta.rsplit(":", 1)
    for _ in range(10):
        try:
            conn = http.client.HTTPConnection(host.strip("[]"), int(port), timeout=10)
            conn.request("GET", "/ping")
            r = conn.getresponse()
            print(f"oauth2-proxy: {r.status} {r.read().decode(errors='replace').strip()}")
            break
        except OSError:
            time.sleep(1)
    else:
        print(f"oauth2-proxy: no answer on {okta}")
        sys.exit(3)
if not skip_nginx:
    class SNIConnection(http.client.HTTPSConnection):
        # Connect to 127.0.0.1 but send the site's name for SNI. The certificate
        # isn't checked: it may still be the temporary self-signed one.
        def connect(self):
            http.client.HTTPConnection.connect(self)
            ctx = ssl.create_default_context()
            ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
            self.sock = ctx.wrap_socket(self.sock, server_hostname=server_name)
    try:
        conn = http.client.HTTPConnection("127.0.0.1", 80, timeout=10)
        conn.request("GET", "/healthz", headers={"Host": server_name})
        r = conn.getresponse()
        print(f"port 80:  {r.status} -> {r.getheader('Location')}")
        redirect_ok = r.status == 301 and (r.getheader("Location") or "").startswith("https://")
        status, body = get(SNIConnection("127.0.0.1", 443, timeout=10), server_name)
        print(f"nginx:    {status} {body} (HTTPS)")
        if status != 200 or not redirect_ok:
            sys.exit(2)
        if okta:  # a page without a session goes to Okta
            conn = SNIConnection("127.0.0.1", 443, timeout=10)
            conn.request("GET", "/", headers={"Host": server_name})
            r = conn.getresponse()
            location = r.getheader("Location") or ""
            print(f"sign-in:  {r.status} -> {location[:80]}")
            if r.status != 302 or "/authorize" not in location:
                sys.exit(4)
            # The Okta in okta.yaml, not another oauth2-proxy's (an old manual setup).
            if urlsplit(location).netloc.lower() != urlsplit(issuer).netloc.lower():
                print(f"sign-in goes to {urlsplit(location).netloc}, not okta.yaml's {urlsplit(issuer).netloc}")
                sys.exit(5)
    except OSError as e:
        print(f"nginx:    no answer on 127.0.0.1 ({e})")
        sys.exit(2)
PY
  ) && rc=0 || rc=$?
  while IFS= read -r line; do info "$line"; done <<<"$HEALTH"
  case $rc in
    0) ;;
    3) warn "oauth2-proxy isn't answering on $OKTA_LISTEN; see: journalctl -u $PROXY_UNIT -n 50" ;;
    5) warn "the sign-in doesn't go to okta.yaml's issuer_url ($OKTA_ISSUER): another oauth2-proxy is answering" \
            "on $OKTA_LISTEN, e.g. OKTA.md's manual oauth2-proxy.service ('systemctl disable --now oauth2-proxy'," \
            "then 'systemctl restart $PROXY_UNIT'; see: ss -ltnp 'sport = :${OKTA_LISTEN##*:}'), or the nginx" \
            "site has its own oauth2 locations pointing elsewhere" ;;
    4) warn "https://$SERVER_NAME/ doesn't redirect to Okta to sign in; check the site's Okta includes and journalctl -u $PROXY_UNIT" ;;
    2) warn "gunicorn is up but nginx didn't answer https://$SERVER_NAME/healthz (or port 80 didn't redirect to it); check the site and access rules" ;;
    *) warn "the $SERVICE service isn't answering; see: journalctl -u $SERVICE -n 50" ;;
  esac
fi

# ---------------------------------------------------------------------------
echo
if (( DRY_RUN )); then
  step "Dry run finished: nothing was changed"
elif ! live; then
  step "Files staged under $DESTDIR"
else
  step "Done: https://$SERVER_NAME/"
fi
if (( ${#WARNINGS[@]} )); then
  printf '%s%d warning(s):%s\n' "$YELLOW" "${#WARNINGS[@]}" "$RESET"
  printf '  - %s\n' "${WARNINGS[@]}"
fi
