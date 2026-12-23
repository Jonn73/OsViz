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

"""Search OpenSearch logs by host, program and regular expression.

``hosts()`` lists the cloud's hypervisors and control nodes for the host
box's suggestions, from Nova compute services, Neutron agents and Cinder
services (each optional), cached for :data:`HOSTS_TTL` seconds::

    {"hosts": [{"name", "role": "hypervisor" | "control", "services": [...]}],
     "warnings": [...]}

``search()`` runs one query with ``opensearchpy`` and returns::

    {"hits": [{"id", "index", "timestamp", "host", "program", "message", "highlight", "source"}],
     "total": int, "total_relation": "eq" | "gte", "took": ms, "warnings": [...]}

``highlight`` is the message with matches between :data:`MARK_START` and
:data:`MARK_END` (or None). Failures raise :class:`SearchError`, whose
``status`` is 400 when OpenSearch rejected the query (usually a bad regular
expression), 503 for a configuration problem and 502 otherwise.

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
MARK_START, MARK_END = "\ue000", "\ue001"  # highlight tags (Unicode private use, never in logs)
# How the search box is matched against the message field.
MODES = {"regex": "Regex", "text": "Text"}
DEFAULT_MODE = "regex"
# Time ranges offered on the page, besides a custom one: OpenSearch date-math unit -> label.
RANGES = {"15m": "15 minutes", "1h": "1 hour", "6h": "6 hours", "24h": "24 hours",
          "7d": "7 days", "30d": "30 days"}
DEFAULT_RANGE = "24h"
ALL_PROGRAMS = "*"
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
    """The host as a phrase; an FQDN also matches its short name (Kolla logs the short ``Hostname``)."""
    short = host.split(".", 1)[0]
    if short == host:
        return {"match_phrase": {field: host}}
    return {"bool": {"should": [{"match_phrase": {field: host}}, {"match_phrase": {field: short}}],
                     "minimum_should_match": 1}}


def program_filter(field, program):
    """``nova-api`` matches that program; ``nova*`` every program starting with ``nova``; ``*`` any."""
    if not program or program == ALL_PROGRAMS:
        return None
    if program.endswith("*"):
        return {"prefix": {field: {"value": program.rstrip("*"), "case_insensitive": True}}}
    return {"match_phrase": {field: program}}


def build_query(config, host=None, program=None, pattern=None, start=f"now-{DEFAULT_RANGE}", end="now",
                case_insensitive=True, mode=DEFAULT_MODE):
    """The ``_search`` request body.

    ``start`` and ``end`` are OpenSearch dates (``now-24h``, ``now`` or ISO
    8601). In ``regex`` mode, ``pattern`` is a Lucene regular expression,
    matched anywhere in the message field (it is wrapped in ``.*( ).*``); the
    optional operators (``@ & ~ < > #``) are off, so those characters are
    literal. On an analysed field it is matched against single words. In
    ``text`` mode, ``pattern`` is matched as a phrase: its words, in order, so
    a UUID (split at its hyphens) or several words are found, always ignoring
    case.
    """
    filters = [{"range": {config.timestamp_field: {"gte": start, "lte": end}}}]
    if host:
        filters.append(host_filter(config.host_field, host))
    by_program = program_filter(config.program_field, program)
    if by_program:
        filters.append(by_program)
    query = {"bool": {"filter": filters}}
    body = {
        "size": config.max_results,
        "sort": [{config.timestamp_field: {"order": "desc", "unmapped_type": "date"}}],
        "track_total_hits": 10000,
        "timeout": f"{int(config.timeout)}s",
        "query": query,
    }
    if pattern and mode == "text":
        query["bool"]["must"] = [{"match_phrase": {config.message_field: pattern}}]
    elif pattern:
        query["bool"]["must"] = [{"regexp": {config.message_field: {
            "value": f".*({pattern}).*", "flags": "NONE", "case_insensitive": bool(case_insensitive)}}}]
    if pattern:
        body["highlight"] = {"pre_tags": [MARK_START], "post_tags": [MARK_END],
                             "fields": {config.message_field: {"number_of_fragments": 0}}}
    return body


def parse_hits(config, response):
    """The result dict (see the module docstring) from a ``_search`` response."""
    hits = []
    for h in (response.get("hits") or {}).get("hits") or []:
        source = h.get("_source") or {}
        highlight = (h.get("highlight") or {}).get(config.message_field)
        message = get_path(source, config.message_field.removesuffix(".keyword"))
        hits.append({
            "id": h.get("_id"), "index": h.get("_index"),
            "timestamp": get_path(source, config.timestamp_field),
            "host": get_path(source, config.host_field),
            "program": get_path(source, config.program_field),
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
                        f"narrow the time range, the host or the program.")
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
            else ["-u", f"{config.username}:<password>"] if config.username else [])
    tls = (["-k"] if config.verify is False
           else ["--cacert", config.verify] if isinstance(config.verify, str) else [])
    return shlex.join(["curl", "-sS", "-X", "POST", *tls, *auth, "-H", "Content-Type: application/json",
                       url, "-d", json.dumps(body)])


def make_opensearch(config):
    """An ``opensearchpy`` client for ``config``."""
    from opensearchpy import OpenSearch

    kwargs = {"hosts": [config.url], "timeout": config.timeout + 5}
    if config.api_key:
        kwargs["headers"] = config.headers()
    elif config.username:
        kwargs["http_auth"] = (config.username, config.password)
    if config.url.startswith("https://"):
        kwargs["verify_certs"] = config.verify is not False
        kwargs["ssl_show_warn"] = config.verify is not False
        if isinstance(config.verify, str):
            kwargs["ca_certs"] = config.verify
    return OpenSearch(**kwargs)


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
    """OpenSearch through ``opensearchpy`` (its own settings) plus the shared OpenStack connection for host names."""

    def __init__(self, client, config_file=None, factory=None, debug=None):
        super().__init__(client)
        self.debug = debug  # an osviz.apilog mode: OFF, API or HTTP
        self.config_file = config_file or ConfigFile()
        self.factory = factory or make_opensearch
        self._opensearch = None
        self._opensearch_for = None
        self._opensearch_lock = threading.Lock()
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

    def programs(self):
        """The programs offered on the page, from the settings (or the defaults while they are broken)."""
        try:
            return self.config_file.load().programs
        except ConfigError:
            from .config import PROGRAMS

            return PROGRAMS

    def opensearch(self, config):
        """The client for ``config``, rebuilt when the settings file changes."""
        with self._opensearch_lock:
            if self._opensearch is None or self._opensearch_for != config:
                self._opensearch, self._opensearch_for = self.factory(config), config
            return self._opensearch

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

    def search(self, host=None, program=None, pattern=None, start=f"now-{DEFAULT_RANGE}", end="now",
               case_insensitive=True, mode=DEFAULT_MODE):
        try:
            config = self.config_file.load()
        except ConfigError as exc:
            raise SearchError(str(exc), 503) from None
        body = build_query(config, host, program, pattern, start, end, case_insensitive, mode)
        if self.debug:
            url = f"{config.url}/{quote(config.index, safe='*,-_.')}/_search"
            debug_log.info("OpenSearch request as %s: %s", config.auth, curl_command(config, url, body))
        started = time.monotonic()
        what = f"{config.index} host={host!r} program={program!r} {mode}={pattern!r} {start}..{end}"
        try:
            data = self.opensearch(config).search(index=config.index, body=body)
        except Exception as exc:  # noqa: BLE001 - opensearchpy's TransportError and its connection errors
            ms = (time.monotonic() - started) * 1000
            status = getattr(exc, "status_code", None)
            info = getattr(exc, "info", None)
            if status == "TIMEOUT":
                log.warning("OpenSearch %s timed out after %.0f ms", what, ms)
                raise SearchError(f"OpenSearch didn't answer within {int(config.timeout + 5)} s. Narrow the time "
                                  f"range, choose a host or program, or simplify the regular expression "
                                  f"(one starting with .* or a character class is slow).") from None
            if not isinstance(status, int):
                log.warning("OpenSearch %s failed after %.0f ms: %s: %s", what, ms, type(exc).__name__, exc)
                raise SearchError(f"Couldn't reach OpenSearch at {config.url}: "
                                  f"{getattr(exc, 'error', None) or exc}") from None
            log.info("OpenSearch %s -> %s in %.0f ms", what, status, ms)
            self._debug_body(status, info)
            raise _search_error(config, status, info if isinstance(info, dict) else {},
                                getattr(exc, "error", None)) from None
        log.info("OpenSearch %s -> 200 in %.0f ms", what, (time.monotonic() - started) * 1000)
        self._debug_body(200, data)
        if not isinstance(data, dict) or "hits" not in data:
            raise SearchError(f"OpenSearch returned something other than search results: {str(data)[:300]}")
        result = parse_hits(config, data)
        if not result["hits"]:
            result["warnings"] += self.explain_empty(config, data, host, program, pattern)
        return result

    def explain_empty(self, config, data, host, program, pattern):
        """Why a search may have found nothing: no such index, or fields the index doesn't have."""
        if (data.get("_shards") or {}).get("total") == 0:
            return [f"No index matches index: {config.index}, so nothing was searched. Check index: in the "
                    f"settings file (Kolla's fluentd logs are in flog-*)."]
        used = [("timestamp", config.timestamp_field, True), ("host", config.host_field, host),
                ("program", config.program_field, program and program != ALL_PROGRAMS),
                ("message", config.message_field, pattern)]
        names = [field for _, field, wanted in used if wanted]
        try:
            caps = self.opensearch(config).field_caps(index=config.index, fields=",".join(names))
        except Exception as exc:  # noqa: BLE001 - only an explanation; the search itself worked
            log.info("Checking the fields of %s failed: %s", config.index, exc)
            return []
        present = caps.get("fields") or {}
        return [f"The {label} field {field!r} doesn't exist in {config.index}, so nothing can match. Set "
                f"fields: {label}: in the settings file to the right field name (Kolla's are @timestamp, "
                f"Hostname, programname and Payload)."
                for label, field, wanted in used if wanted and field not in present]

    def _debug_body(self, status, body):
        if self.debug != apilog.HTTP:
            return
        text = body if isinstance(body, str) else json.dumps(body, default=str)
        more = f" … ({len(text) - DEBUG_BODY_LIMIT} more characters)" if len(text) > DEBUG_BODY_LIMIT else ""
        debug_log.info("OpenSearch response %s body: %s%s", status, text[:DEBUG_BODY_LIMIT], more)


def _search_error(config, status, data, error=None):
    """The :class:`SearchError` for an OpenSearch error response."""
    reason = _reason(data.get("error")) or error or "no reason given"
    if status == 401:
        why = ("it may have expired or been revoked" if config.api_key
               else "check username: and password: in the settings file" if config.username
               else "set username: and password: in the settings file")
        return SearchError(f"OpenSearch refused the credentials for {config.auth} (401): {why}.")
    if status == 403:
        return SearchError(f"{config.auth[0].upper()}{config.auth[1:]} may not search {config.index} (403): "
                           f"{reason}")
    if status == 400:
        return SearchError(f"OpenSearch rejected the search: {reason}", 400)
    if status == 404:
        if "index_not_found" in json.dumps(data.get("error")):
            return SearchError(f"No index matches {config.index} on {config.url} (404): check index: in the "
                               f"settings file.")
        return SearchError(f"OpenSearch search failed (404): {reason}. Is url: ({config.url}) the OpenSearch "
                           f"REST API, usually on port 9200, rather than OpenSearch Dashboards?")
    return SearchError(f"OpenSearch search failed ({status}): {reason}")
