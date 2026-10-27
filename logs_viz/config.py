"""The log search tool's OpenSearch settings, read from a YAML file.

The file (``OSVIZ_OPENSEARCH_CONFIG``, default ``/etc/osviz/opensearch.yaml``)
holds the OpenSearch URL and credentials: a username and password (HTTP basic
auth, e.g. an internal user) or an API key (OpenSearch 3.7+). Like
``clouds.yaml`` it is root:osviz 0640. It is re-read whenever it changes, so
new credentials need no restart. See ``deploy/opensearch.yaml.example`` for
every setting.
"""

import base64
import dataclasses
import os
import threading

DEFAULT_PATH = "/etc/osviz/opensearch.yaml"


class ConfigError(RuntimeError):
    """The OpenSearch configuration file is missing, unreadable or invalid."""


@dataclasses.dataclass(frozen=True)
class Config:
    url: str                      # e.g. https://opensearch.example.com:9200 (no trailing slash)
    # Credentials: username and password (basic auth), or an API key ("Authorization: ApiKey <key>").
    username: str = None
    password: str = dataclasses.field(default=None, repr=False)
    api_key: str = dataclasses.field(default=None, repr=False)
    index: str = "logs-*"         # index pattern(s) to search, comma-separated
    verify: object = True         # TLS verification: True, False or a CA bundle path
    timeout: float = 30.0         # seconds, for the HTTP request and the search itself
    max_results: int = 200        # newest matching documents shown
    timestamp_field: str = "@timestamp"
    host_field: str = "host.name"     # a keyword field holding the host name
    message_field: str = "message"    # the field the regular expression is matched against

    @property
    def auth(self):
        """How requests authenticate, for display and messages: ``user <name>`` or ``API key``."""
        return "API key" if self.api_key else f"user {self.username}"

    def headers(self):
        """The ``Authorization`` header for every request."""
        if self.api_key:
            return {"Authorization": f"ApiKey {self.api_key}"}
        pair = f"{self.username}:{self.password}".encode()
        return {"Authorization": "Basic " + base64.b64encode(pair).decode()}

    def describe(self):
        """The settings worth showing on the page (never the password or key)."""
        return {"url": self.url, "index": self.index, "auth": self.auth, "timestamp_field": self.timestamp_field,
                "host_field": self.host_field, "message_field": self.message_field,
                "max_results": self.max_results}


def config_path():
    return os.environ.get("OSVIZ_OPENSEARCH_CONFIG") or DEFAULT_PATH


def parse(data, path="the configuration"):
    """Build a :class:`Config` from the parsed YAML ``data``, or raise :class:`ConfigError`."""
    if not isinstance(data, dict):
        raise ConfigError(f"{path} must be a YAML mapping (url:, username:, password:, ...)")
    problems = []
    url = str(data.get("url") or "").strip().rstrip("/")
    if not url.startswith(("http://", "https://")):
        problems.append("url: must be the OpenSearch API URL, e.g. https://opensearch.example.com:9200")
    username, password, api_key = (_secret(data, k) for k in ("username", "password", "api_key"))
    if api_key and (username or password):
        problems.append("set either username: and password: or api_key:, not both")
    elif not api_key and not (username and password):
        problems.append("username: and password: (or api_key:) are not set")
    fields = data.get("fields") or {}
    if not isinstance(fields, dict):
        problems.append("fields: must be a mapping (timestamp:, host:, message:)")
        fields = {}
    verify = data.get("verify", True)
    if not isinstance(verify, (bool, str)):
        problems.append("verify: must be true, false or a CA bundle path")
    elif isinstance(verify, str) and not os.path.isfile(verify):
        problems.append(f"verify: CA bundle {verify} does not exist")
    try:
        timeout = float(data.get("timeout", Config.timeout))
        max_results = int(data.get("max_results", Config.max_results))
        if timeout <= 0 or not 1 <= max_results <= 10000:
            raise ValueError
    except (TypeError, ValueError):
        problems.append("timeout: must be a positive number and max_results: 1 to 10000")
        timeout, max_results = Config.timeout, Config.max_results
    if problems:
        raise ConfigError(f"{path}: " + "; ".join(problems))
    return Config(
        url=url, username=username, password=password, api_key=api_key,
        index=str(data.get("index") or Config.index).strip(),
        verify=verify, timeout=timeout, max_results=max_results,
        timestamp_field=str(fields.get("timestamp") or Config.timestamp_field),
        host_field=str(fields.get("host") or Config.host_field),
        message_field=str(fields.get("message") or Config.message_field),
    )


def _secret(data, key):
    """A credential setting as a string, or None when unset or still the REPLACE_ME placeholder."""
    value = data.get(key)
    value = "" if value is None else str(value)
    return None if value.strip() in ("", "REPLACE_ME") else value


class ConfigFile:
    """The configuration file, re-parsed when its modification time changes."""

    def __init__(self, path=None):
        self.path = path or config_path()
        self._lock = threading.Lock()
        self._stamp = None
        self._config = None
        self._error = None

    def load(self):
        """The current :class:`Config`, or raise :class:`ConfigError`."""
        try:
            stamp = os.stat(self.path).st_mtime_ns
        except FileNotFoundError:
            raise ConfigError(f"{self.path} does not exist: create it from deploy/opensearch.yaml.example "
                              f"(or set OSVIZ_OPENSEARCH_CONFIG)") from None
        except OSError as exc:
            raise ConfigError(f"{self.path}: {exc.strerror}") from None
        with self._lock:
            if stamp != self._stamp:
                self._config, self._error = None, None
                try:
                    self._config = parse(self._read(), self.path)
                except ConfigError as exc:
                    self._error = exc
                self._stamp = stamp
            if self._error:
                raise self._error
            return self._config

    def _read(self):
        import yaml

        try:
            with open(self.path, encoding="utf-8") as f:
                return yaml.safe_load(f)
        except PermissionError:
            import grp
            import pwd

            user = pwd.getpwuid(os.geteuid()).pw_name
            groups = ", ".join(sorted({_group_name(grp, g) for g in [os.getegid(), *os.getgroups()]}))
            raise ConfigError(f"{self.path} is not readable by user {user!r} (groups: {groups})") from None
        except OSError as exc:
            raise ConfigError(f"{self.path}: {exc.strerror}") from None
        except yaml.YAMLError as exc:
            raise ConfigError(f"{self.path} is not valid YAML: {exc}") from None

    def problem(self):
        """The configuration problem as text, or None."""
        try:
            self.load()
            return None
        except ConfigError as exc:
            return str(exc)


def _group_name(grp, gid):
    try:
        return grp.getgrgid(gid).gr_name
    except KeyError:
        return str(gid)
