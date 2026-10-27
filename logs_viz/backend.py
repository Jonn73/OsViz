"""Search OpenSearch logs, optionally limited to one OpenStack host.

``hosts()`` lists the cloud's hypervisors and control nodes for the host
box's suggestions, from Nova compute services, Neutron agents and Cinder
services (each optional), cached for :data:`HOSTS_TTL` seconds::

    {"hosts": [{"name", "role": "hypervisor" | "control", "services": [...]}],
     "warnings": [...]}

``search()`` runs one query and returns::

    {"hits": [{"id", "index", "timestamp", "host", "message", "highlight", "source"}],
     "total": int, "total_relation": "eq" | "gte", "took": ms, "warnings": [...]}

``highlight`` is the message with matches between :data:`MARK_START` and
:data:`MARK_END` (or None). Failures raise :class:`SearchError`, whose
``status`` is 400 when OpenSearch rejected the query (usually a bad regular
expression) and 502 otherwise.

Each search logs one line (logger ``logs_viz.backend``). With ``OSVIZ_DEBUG``
set, every request to OpenSearch is also logged on ``osviz.opensearch`` as a
``curl`` command, with ``<password>`` or ``<api_key>`` in place of the
credentials; ``OSVIZ_DEBUG=http`` adds the response body (truncated to
:data:`DEBUG_BODY_LIMIT` characters).
"""

import json
import logging
import shlex
import threading
import time
from urllib.parse import quote

from osviz import apilog
from osviz.client import Backend, to_plain

from .config import ConfigError, ConfigFile

log = logging.getLogger(__name__)
debug_log = logging.getLogger("osviz.opensearch")

HOSTS_TTL = 600          # seconds the host list is reused
HOSTS_RETRY = 60         # ... or, when every source failed, until it is retried
MARK_START, MARK_END = "", ""  # highlight tags (Unicode private use, never in logs)
# Time windows offered on the page: OpenSearch date-math unit -> label.
WINDOWS = {"15m": "15 minutes", "1h": "1 hour", "6h": "6 hours", "24h": "24 hours",
           "7d": "7 days", "30d": "30 days"}
DEFAULT_WINDOW = "1h"
COMPUTE_BINARY = "nova-compute"
DEBUG_BODY_LIMIT = 20000  # characters of each response body logged with OSVIZ_DEBUG=http


class SearchError(Exception):
    def __init__(self, message, status=502):
        super().__init__(message)
        self.status = status


def get_path(doc, path):
    """``doc["a"]["b"]`` for ``"a.b"``, also accepting a literal ``"a.b"`` key."""
    if not isinstance(doc, dict):
        return None
    if path in doc:
        return doc[path]
    head, _, rest = path.partition(".")
    return get_path(doc.get(head), rest) if rest else None


def host_filter(field, host):
    """Match ``host`` whether the logs use its short name or its FQDN.

    ``compute-01.example.com`` also matches ``compute-01``, and ``compute-01``
    also matches ``compute-01.<anything>`` (but not ``compute-010``).
    """
    short = host.split(".", 1)[0]
    should = [{"term": {field: {"value": host, "case_insensitive": True}}}]
    if short != host:
        should.append({"term": {field: {"value": short, "case_insensitive": True}}})
    should.append({"prefix": {field: {"value": short + ".", "case_insensitive": True}}})
    return {"bool": {"should": should, "minimum_should_match": 1}}


def build_query(config, host=None, pattern=None, window=DEFAULT_WINDOW, case_insensitive=True):
    """The ``_search`` request body.

    ``pattern`` is a Lucene regular expression, matched anywhere in the
    message field (it is wrapped in ``.*( ).*``); the optional operators
    (``@ & ~ < > #``) are off, so those characters are literal.
    """
    filters = [{"range": {config.timestamp_field: {"gte": f"now-{window}", "lte": "now"}}}]
    if host:
        filters.append(host_filter(config.host_field, host))
    query = {"bool": {"filter": filters}}
    body = {
        "size": config.max_results,
        "sort": [{config.timestamp_field: {"order": "desc", "unmapped_type": "date"}}],
        "track_total_hits": 10000,
        "timeout": f"{int(config.timeout)}s",
        "query": query,
    }
    if pattern:
        query["bool"]["must"] = [{"regexp": {config.message_field: {
            "value": f".*({pattern}).*", "flags": "NONE", "case_insensitive": bool(case_insensitive)}}}]
        body["highlight"] = {"pre_tags": [MARK_START], "post_tags": [MARK_END],
                             "fields": {config.message_field: {"number_of_fragments": 0}}}
    return body


def parse_hits(config, response):
    """The result dict (see the module docstring) from a ``_search`` response."""
    hits = []
    for h in (response.get("hits") or {}).get("hits") or []:
        source = h.get("_source") or {}
        highlight = (h.get("highlight") or {}).get(config.message_field)
        message = get_path(source, config.message_field)
        hits.append({
            "id": h.get("_id"), "index": h.get("_index"),
            "timestamp": get_path(source, config.timestamp_field),
            "host": get_path(source, config.host_field),
            "message": message if isinstance(message, str) else ("" if message is None else str(message)),
            "highlight": "\n".join(highlight) if highlight else None,
            "source": source,
        })
    total = (response.get("hits") or {}).get("total") or {}
    if isinstance(total, int):
        total = {"value": total, "relation": "eq"}
    warnings = []
    shards = response.get("_shards") or {}
    if shards.get("failed"):
        reasons = {_reason(f.get("reason")) for f in shards.get("failures") or []}
        warnings.append(f"{shards['failed']} of {shards.get('total', '?')} shards failed, so results may be "
                        f"incomplete: {'; '.join(sorted(r for r in reasons if r)) or 'no reason given'}")
    if response.get("timed_out"):
        warnings.append(f"The search timed out after {int(config.timeout)} s, so results are incomplete; "
                        f"narrow the time window or the host.")
    return {"hits": hits, "total": total.get("value", len(hits)), "total_relation": total.get("relation", "eq"),
            "took": response.get("took"), "warnings": warnings}


def _reason(error):
    """The most specific reason in an OpenSearch error object."""
    if not isinstance(error, dict):
        return str(error) if error else ""
    for cause in error.get("root_cause") or []:
        if isinstance(cause, dict) and cause.get("reason"):
            return cause["reason"]
    if error.get("caused_by"):
        return _reason(error["caused_by"]) or error.get("reason") or ""
    return error.get("reason") or error.get("type") or ""


def curl_command(config, url, body):
    """The request as a ``curl`` command to log, with placeholders for the credentials."""
    auth = (["-H", "Authorization: ApiKey <api_key>"] if config.api_key
            else ["-u", f"{config.username}:<password>"])
    tls = (["-k"] if config.verify is False
           else ["--cacert", config.verify] if isinstance(config.verify, str) else [])
    return shlex.join(["curl", "-sS", "-X", "POST", *tls, *auth, "-H", "Content-Type: application/json",
                       url, "-d", json.dumps(body)])


def match_hosts(hosts, query, limit=20):
    """Hosts whose name contains ``query``: exact, then prefix, then substring matches."""
    q = query.strip().lower()
    if not q:
        return hosts[:limit]
    ranked = []
    for h in hosts:
        name = h["name"].lower()
        pos = name.find(q)
        if pos >= 0:
            rank = 0 if name == q else 1 if pos == 0 else 2 if name[pos - 1] in ".-_" else 3
            ranked.append((rank, name, h))
    return [h for _, _, h in sorted(ranked, key=lambda r: r[:2])][:limit]


class LogBackend(Backend):
    """OpenSearch over HTTP (its own credentials) plus the shared OpenStack connection for host names."""

    def __init__(self, client, config_file=None, session=None, debug=None):
        super().__init__(client)
        self.debug = debug  # an osviz.apilog mode: OFF, API or HTTP
        self.config_file = config_file or ConfigFile()
        self._session = session
        self._hosts = None
        self._hosts_until = 0.0
        self._hosts_lock = threading.Lock()

    # -- configuration --------------------------------------------------------

    def problem(self):
        return self.config_file.problem()

    def describe(self):
        try:
            return self.config_file.load().describe()
        except ConfigError:
            return None

    @property
    def session(self):
        if self._session is None:
            import requests

            self._session = requests.Session()
        return self._session

    # -- hosts ------------------------------------------------------------------

    def hosts(self):
        with self._hosts_lock:
            if self._hosts is None or time.monotonic() >= self._hosts_until:
                self._hosts = self._collect_hosts()
                ok = self._hosts["hosts"] or not self._hosts["warnings"]
                self._hosts_until = time.monotonic() + (HOSTS_TTL if ok else HOSTS_RETRY)
            return self._hosts

    def suggest(self, query, limit=20):
        hosts = self.hosts()
        return {"hosts": match_hosts(hosts["hosts"], query, limit), "warnings": hosts["warnings"]}

    def _collect_hosts(self):
        found, warnings = {}, []

        def add(host, service):
            if not host:
                return
            host = host.split("@", 1)[0]  # Cinder volume services are host@backend
            found.setdefault(host, set()).add(service or "unknown")

        sources = (
            ("Nova compute services", lambda: self.conn.compute.services(), ("binary",)),
            ("Neutron agents", lambda: self.conn.network.agents(), ("binary", "agent_type")),
            ("Cinder services", lambda: self.conn.block_storage.services(), ("binary",)),
        )
        with self.timed("log search hosts", lambda: f"{len(found)} host(s)"):
            for label, fetch, service_keys in sources:
                try:
                    for item in fetch():
                        item = to_plain(item)
                        add(item.get("host"), next((item[k] for k in service_keys if item.get(k)), None))
                except Exception as exc:  # noqa: BLE001 - often a policy refusal; the others may work
                    log.warning("Listing %s for host suggestions failed: %s", label, exc)
                    warnings.append(f"Host suggestions are missing {label} ({exc}).")
        if not found and warnings:
            self.reset()  # every source failed: re-authenticate next time
        hosts = [{"name": name,
                  "role": "hypervisor" if COMPUTE_BINARY in services else "control",
                  "services": sorted(services)}
                 for name, services in found.items()]
        hosts.sort(key=lambda h: (h["role"] != "control", h["name"]))
        return {"hosts": hosts, "warnings": warnings}

    # -- search -----------------------------------------------------------------

    def search(self, host=None, pattern=None, window=DEFAULT_WINDOW, case_insensitive=True):
        try:
            config = self.config_file.load()
        except ConfigError as exc:
            raise SearchError(str(exc), 503) from None
        body = build_query(config, host, pattern, window, case_insensitive)
        url = f"{config.url}/{quote(config.index, safe='*,-_.')}/_search"
        if self.debug:
            debug_log.info("OpenSearch request as %s: %s", config.auth, curl_command(config, url, body))
        started = time.monotonic()
        try:
            r = self.session.post(url, json=body, timeout=config.timeout + 5, verify=config.verify,
                                  headers=config.headers())
        except Exception as exc:  # noqa: BLE001 - connection, TLS and timeout errors from requests
            log.warning("OpenSearch request to %s failed after %.0f ms: %s: %s", url,
                        (time.monotonic() - started) * 1000, type(exc).__name__, exc)
            raise SearchError(f"Couldn't reach OpenSearch at {config.url}: {exc}") from None
        log.info("OpenSearch %s host=%r pattern=%r window=%s -> %s in %.0f ms", config.index, host, pattern,
                 window, r.status_code, (time.monotonic() - started) * 1000)
        if self.debug == apilog.HTTP:
            text = r.text or ""
            more = f" … ({len(text) - DEBUG_BODY_LIMIT} more characters)" if len(text) > DEBUG_BODY_LIMIT else ""
            debug_log.info("OpenSearch response %s body: %s%s", r.status_code, text[:DEBUG_BODY_LIMIT], more)
        try:
            data = r.json()
        except ValueError:
            data = {}
        if r.status_code == 401:
            why = ("it may have expired or been revoked" if config.api_key
                   else "check username: and password: in the settings file")
            raise SearchError(f"OpenSearch refused the credentials for {config.auth} (401): {why}.")
        if r.status_code == 403:
            raise SearchError(f"{config.auth[0].upper()}{config.auth[1:]} may not search {config.index} (403): "
                              f"{_reason(data.get('error'))}")
        if r.status_code == 400:
            raise SearchError(f"OpenSearch rejected the search: {_reason(data.get('error'))}", 400)
        if r.status_code >= 300 or "hits" not in data:
            reason = _reason(data.get("error")) or (r.text or "")[:300]
            raise SearchError(f"OpenSearch search failed ({r.status_code}): {reason}")
        return parse_hits(config, data)
