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

"""The log search tool: configuration, query building, backend (fake OpenSearch and SDK), view model and pages."""

import json
import logging
import re
import shlex
from types import SimpleNamespace as NS

import pytest

from logs_viz import backend as be, viewmodel
from logs_viz.config import Config, ConfigError, ConfigFile, parse
from logs_viz.mock import MockBackend
from osviz import apilog, create_app

from .conftest import FakeClient

CONFIG = Config(url="https://os.example.com:9200", username="osviz", password="s3cret: x", index="flog-*,syslog-*")
KEY_CONFIG = Config(url="https://os.example.com:9200", api_key="os_secret", index="flog-*")
OPEN_CONFIG = Config(url="http://opensearch.example.com:9200")


@pytest.fixture
def mock():
    return MockBackend()


@pytest.fixture
def client(mock):
    return create_app(backends={"logs": mock}, tools=["logs"]).test_client()


# -- configuration ------------------------------------------------------------

def test_parse_defaults_and_fields():
    c = parse({"url": "https://os.example.com:9200/", "api_key": "k",
               "fields": {"host": "hostname", "message": "message.keyword"}, "verify": False})
    assert c.url == "https://os.example.com:9200" and c.index == "flog-*" and c.verify is False
    assert (c.timestamp_field, c.host_field, c.program_field, c.message_field) == (
        "@timestamp", "hostname", "programname", "message.keyword")
    assert "api_key" not in c.describe() and c.describe()["auth"] == "API key"
    assert c.programs[0] == "aodh*" and c.programs.count("cinder*") == 1


def test_parse_without_credentials_and_own_programs():
    c = parse({"url": "http://opensearch.example.com:9200", "programs": ["nova*", "nova-api", "nova*"]})
    assert (c.username, c.password, c.api_key, c.auth, c.headers()) == (None, None, None, "anonymous", {})
    assert (c.index, c.host_field, c.message_field) == ("flog-*", "Hostname", "Payload")
    assert c.programs == ("nova*", "nova-api")


def test_parse_username_password():
    c = parse({"url": "https://x", "username": "osviz", "password": " pass word "})
    assert (c.username, c.password, c.api_key) == ("osviz", " pass word ", None)  # passwords aren't stripped
    assert c.describe()["auth"] == "user osviz" and "password" not in c.describe()
    assert "pass word" not in repr(c)
    assert c.headers() == {"Authorization": "Basic b3N2aXo6IHBhc3Mgd29yZCA="}  # base64("osviz: pass word ")


@pytest.mark.parametrize("data,expected", [
    ({"api_key": "k"}, "url:"),
    ({"url": "https://x", "username": "osviz", "password": "REPLACE_ME"}, "set both username: and password:"),
    ({"url": "https://x", "password": "p"}, "set both"),
    ({"url": "https://x", "username": "osviz", "password": "p", "api_key": "k"}, "not both"),
    ({"url": "https://x", "programs": "nova*"}, "programs: must be a list"),
    ({"url": "https://x", "api_key": "k", "verify": "/nonexistent/ca.pem"}, "CA bundle"),
    ({"url": "https://x", "api_key": "k", "max_results": 0}, "max_results"),
    (["not", "a", "mapping"], "mapping"),
])
def test_parse_rejects(data, expected):
    with pytest.raises(ConfigError, match=expected):
        parse(data)


def test_config_file_reloads_and_reports(tmp_path):
    pytest.importorskip("yaml")
    path = tmp_path / "opensearch.yaml"
    cf = ConfigFile(str(path))
    assert "does not exist" in cf.problem()
    path.write_text("url: https://a.example.com\nusername: osviz\npassword: one\n")
    assert cf.load().password == "one" and cf.problem() is None
    path.write_text("url: https://a.example.com\napi_key: two-longer\n")  # new mtime (and size)
    assert cf.load().api_key == "two-longer" and cf.load().username is None
    path.write_text("url: [unclosed\n")
    assert "not valid YAML" in cf.problem()


# -- query building -----------------------------------------------------------

def test_build_query_like_search_py():
    body = be.build_query(OPEN_CONFIG, host="node-1-5-1", program="nova-compute", pattern="No valid host|time[sd] out",
                          start="now-6h", end="now", case_insensitive=False)
    assert body["query"]["bool"]["filter"] == [
        {"range": {"@timestamp": {"gte": "now-6h", "lte": "now"}}},
        {"match_phrase": {"Hostname": "node-1-5-1"}},
        {"match_phrase": {"programname": "nova-compute"}},
    ]
    regexp = body["query"]["bool"]["must"][0]["regexp"]["Payload"]
    assert regexp == {"value": ".*(No valid host|time[sd] out).*", "flags": "NONE", "case_insensitive": False}
    assert body["sort"][0]["@timestamp"]["order"] == "desc" and body["size"] == OPEN_CONFIG.max_results
    assert "Payload" in body["highlight"]["fields"]


def test_fqdn_host_also_matches_short_name():
    assert be.host_filter("Hostname", "node-1-5-1.example.com") == {"bool": {"should": [
        {"match_phrase": {"Hostname": "node-1-5-1.example.com"}}, {"match_phrase": {"Hostname": "node-1-5-1"}}],
        "minimum_should_match": 1}}


def test_text_mode_is_a_phrase():
    body = be.build_query(OPEN_CONFIG, pattern="638db9b2-d7e3-4582-9b1f-1c39a7ad1fcf", mode="text")
    assert body["query"]["bool"]["must"] == [{"match_phrase": {"Payload": "638db9b2-d7e3-4582-9b1f-1c39a7ad1fcf"}}]
    assert "Payload" in body["highlight"]["fields"]


@pytest.mark.parametrize("program,expected", [
    ("*", None), (None, None),
    ("nova*", {"prefix": {"programname": {"value": "nova", "case_insensitive": True}}}),
    ("haproxy", {"match_phrase": {"programname": "haproxy"}}),
])
def test_program_filter(program, expected):
    assert be.program_filter("programname", program) == expected


def test_build_query_custom_range_without_host_program_or_regex():
    body = be.build_query(OPEN_CONFIG, start="2026-10-27T09:00:00Z", end="2026-10-27T10:00:00Z")
    assert body["query"] == {"bool": {"filter": [
        {"range": {"@timestamp": {"gte": "2026-10-27T09:00:00Z", "lte": "2026-10-27T10:00:00Z"}}}]}}
    assert "highlight" not in body


def test_match_hosts_ranks_exact_prefix_then_substring():
    hosts = [{"name": n} for n in ["xcompute-1", "compute-10", "rack1-compute-1", "compute-1"]]
    assert [h["name"] for h in be.match_hosts(hosts, "COMPUTE-1")] == [
        "compute-1", "compute-10", "rack1-compute-1", "xcompute-1"]
    assert be.match_hosts(hosts, "", limit=2) == hosts[:2]


def test_get_path_nested_and_dotted():
    assert be.get_path({"host": {"name": "a"}}, "host.name") == "a"
    assert be.get_path({"host.name": "b"}, "host.name") == "b"
    assert be.get_path({"host": "flat"}, "host.name") is None


# -- backend against fake OpenSearch and OpenStack ----------------------------

class TransportError(Exception):
    """Shaped like opensearchpy's: args are (status_code, error, info)."""

    status_code = property(lambda self: self.args[0])
    error = property(lambda self: self.args[1])
    info = property(lambda self: self.args[2])


class FakeOpenSearch:
    def __init__(self, response, fields=("@timestamp", "Hostname", "programname", "Payload")):
        self.response, self.calls, self.fields, self.caps = response, [], fields, []

    def field_caps(self, *, index, fields):
        self.caps.append((index, fields))
        return {"indices": ["flog-2026.10.27"], "fields": {f: {"text": {}} for f in self.fields}}

    def search(self, *, index, body):
        self.calls.append((index, body))
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


class StaticConfig:
    def __init__(self, config=CONFIG, error=None):
        self.config, self.error = config, error

    def load(self):
        if self.error:
            raise ConfigError(self.error)
        return self.config

    def problem(self):
        return self.error


SEARCH_RESPONSE = {
    "took": 12, "timed_out": False,
    "_shards": {"total": 4, "successful": 3, "failed": 1,
                "failures": [{"reason": {"type": "x", "reason": "too_many_clauses"}}]},
    "hits": {"total": {"value": 10000, "relation": "gte"}, "hits": [
        {"_index": "flog-2026.10.27", "_id": "a1",
         "_source": {"@timestamp": "2026-10-27T09:30:01.123Z", "Hostname": "ctl-01", "programname": "nova-api",
                     "Payload": "ERROR <b>No valid host</b> found"},
         "highlight": {"Payload": [f"ERROR <b>{be.MARK_START}No valid host{be.MARK_END}</b> found"]}},
    ]},
}


def _backend(response, config=None, conn=None):
    fake = FakeOpenSearch(response)
    b = be.LogBackend(FakeClient(conn), config_file=config or StaticConfig(), factory=lambda c: fake)
    b.fake = fake
    return b


def test_search_parses_hits():
    b = _backend(SEARCH_RESPONSE)
    result = b.search("ctl-01", "nova*", "No valid host", "now-1h", "now", True)
    index, body = b.fake.calls[0]
    assert index == "flog-*,syslog-*"
    assert body["query"]["bool"]["must"][0]["regexp"]["Payload"]["case_insensitive"] is True
    hit = result["hits"][0]
    assert (hit["host"], hit["program"], hit["timestamp"], hit["index"]) == (
        "ctl-01", "nova-api", "2026-10-27T09:30:01.123Z", "flog-2026.10.27")
    assert result["total"] == 10000 and result["total_relation"] == "gte" and result["took"] == 12
    assert "1 of 4 shards failed" in result["warnings"][0] and "too_many_clauses" in result["warnings"][0]


def test_client_is_rebuilt_when_settings_change():
    built = []
    settings = StaticConfig(OPEN_CONFIG)
    b = be.LogBackend(FakeClient(None), config_file=settings,
                      factory=lambda c: built.append(c) or FakeOpenSearch(SEARCH_RESPONSE))
    b.search(pattern="x")
    b.search(pattern="y")
    settings.config = CONFIG
    b.search(pattern="z")
    assert built == [OPEN_CONFIG, CONFIG]


@pytest.mark.parametrize("config,auth", [
    (OPEN_CONFIG, {}),
    (CONFIG, {"http_auth": ("osviz", "s3cret: x"), "verify_certs": True, "ssl_show_warn": True}),
    (KEY_CONFIG, {"headers": {"Authorization": "ApiKey os_secret"}, "verify_certs": True, "ssl_show_warn": True}),
])
def test_make_opensearch_arguments(monkeypatch, config, auth):
    opensearchpy = pytest.importorskip("opensearchpy")
    seen = {}
    monkeypatch.setattr(opensearchpy, "OpenSearch", lambda **kw: seen.update(kw) or "client")
    assert be.make_opensearch(config) == "client"
    assert seen == {"hosts": [config.url], "timeout": 35.0, **auth}


def test_make_opensearch_builds_a_real_client():
    pytest.importorskip("opensearchpy")
    client = be.make_opensearch(OPEN_CONFIG)
    assert client.transport.hosts == [{"host": "opensearch.example.com", "port": 9200}]


@pytest.mark.parametrize("status,info,code,text", [
    (400, {"error": {"root_cause": [{"reason": "Invalid regex"}], "reason": "all shards failed"}}, 400,
     "rejected the search: Invalid regex"),
    (401, {"error": "unauthorized"}, 502, "refused the credentials for user osviz (401): check username:"),
    (403, {"error": {"reason": "no permissions for [indices:data/read/search]"}}, 502,
     "User osviz may not search flog-*,syslog-* (403): no permissions"),
    (404, {"error": {"type": "index_not_found_exception", "reason": "no such index [flog-*]"}}, 502,
     "No index matches flog-*,syslog-*"),
    (404, "Not Found", 502, "Is url: (https://os.example.com:9200) the OpenSearch REST API"),
    (500, {"error": {"reason": "boom"}}, 502, "(500): boom"),
])
def test_search_errors(status, info, code, text):
    with pytest.raises(be.SearchError, match=re.escape(text)) as exc:
        _backend(TransportError(status, "error", info)).search("ctl-01")
    assert exc.value.status == code


EMPTY = {"took": 1, "_shards": {"total": 5, "successful": 5, "failed": 0},
         "hits": {"total": {"value": 0, "relation": "eq"}, "hits": []}}


def test_empty_result_explains_missing_index():
    b = _backend({**EMPTY, "_shards": {"total": 0, "successful": 0, "failed": 0}},
                 StaticConfig(Config(url="http://x:9200", index="logs-*")))
    warnings = b.search("node-1-5-1", "nova-api")["warnings"]
    assert warnings == ["No index matches index: logs-*, so nothing was searched. Check index: in the settings "
                        "file (Kolla's fluentd logs are in flog-*)."]
    assert b.fake.caps == []


def test_empty_result_explains_missing_fields():
    config = Config(url="http://x:9200", host_field="host.name", message_field="message")
    b = _backend(EMPTY, StaticConfig(config))
    warnings = b.search("node-1-5-1", "nova-api")["warnings"]
    assert b.fake.caps == [("flog-*", "@timestamp,host.name,programname")]  # only the fields the search used
    assert len(warnings) == 1 and warnings[0].startswith("The host field 'host.name' doesn't exist in flog-*")
    assert _backend(EMPTY, StaticConfig(OPEN_CONFIG)).search("node-1-5-1", "nova-api")["warnings"] == []


def test_timeout_is_not_reported_as_unreachable():
    with pytest.raises(be.SearchError, match="didn't answer within 35 s. Narrow the time range"):
        _backend(TransportError("TIMEOUT", "Read timed out", None)).search(pattern="x")


def test_search_with_api_key_and_anonymous():
    with pytest.raises(be.SearchError, match="credentials for API key .401.: it may have expired"):
        _backend(TransportError(401, "", {}), StaticConfig(KEY_CONFIG)).search(pattern="x")
    with pytest.raises(be.SearchError, match="anonymous .401.: set username: and password:"):
        _backend(TransportError(401, "", {}), StaticConfig(OPEN_CONFIG)).search(pattern="x")


def test_debug_logs_requests_without_secrets(caplog):
    caplog.set_level(logging.INFO, logger="osviz.opensearch")
    b = _backend(SEARCH_RESPONSE)
    b.debug = apilog.API
    b.search("ctl-01", "nova*", 'say "hi"', "now-1h", "now", True)
    lines = [r.getMessage() for r in caplog.records if r.name == "osviz.opensearch"]
    assert len(lines) == 1
    assert lines[0].startswith("OpenSearch request as user osviz: curl -sS -X POST -u 'osviz:<password>'")
    assert "'https://os.example.com:9200/flog-*,syslog-*/_search'" in lines[0]
    assert "s3cret" not in lines[0] and "Basic" not in lines[0]
    # The logged command carries the exact request body, so it can be replayed.
    sent = shlex.split(lines[0].split(": ", 1)[1])
    assert json.loads(sent[sent.index("-d") + 1]) == b.fake.calls[0][1]


def test_debug_http_logs_response_body_and_api_key_placeholder(caplog, monkeypatch):
    caplog.set_level(logging.INFO, logger="osviz.opensearch")
    monkeypatch.setattr(be, "DEBUG_BODY_LIMIT", 50)
    config = Config(url="https://os.example.com:9200", api_key="os_secret", verify=False)
    b = _backend(SEARCH_RESPONSE, StaticConfig(config))
    b.debug = apilog.HTTP
    b.search(pattern="x")
    request, response = [r.getMessage() for r in caplog.records if r.name == "osviz.opensearch"]
    assert "-k -H 'Authorization: ApiKey <api_key>'" in request and "os_secret" not in request
    assert response.startswith("OpenSearch response 200 body: {") and "more characters)" in response


def test_debug_anonymous_curl_has_no_credentials(caplog):
    caplog.set_level(logging.INFO, logger="osviz.opensearch")
    b = _backend(SEARCH_RESPONSE, StaticConfig(OPEN_CONFIG))
    b.debug = apilog.API
    b.search(host="node-1-5-1")
    line = caplog.records[-1].getMessage()
    assert line.startswith("OpenSearch request as anonymous: curl -sS -X POST -H 'Content-Type: application/json' "
                           "'http://opensearch.example.com:9200/flog-*/_search'")


def test_no_debug_logging_by_default(caplog):
    caplog.set_level(logging.DEBUG, logger="osviz.opensearch")
    _backend(SEARCH_RESPONSE).search(pattern="x")
    assert not [r for r in caplog.records if r.name == "osviz.opensearch"]


def test_make_backend_reads_osviz_debug(monkeypatch):
    import logs_viz

    monkeypatch.setenv("OSVIZ_DEBUG", "http")
    assert logs_viz._make_backend(FakeClient(None)).debug == apilog.HTTP
    monkeypatch.delenv("OSVIZ_DEBUG")
    assert logs_viz._make_backend(FakeClient(None)).debug is apilog.OFF


def test_search_connection_and_config_errors():
    refused = TransportError("N/A", "HTTPConnection(host='opensearch.example.com', port=9200): Connection refused",
                             OSError("refused"))
    with pytest.raises(be.SearchError, match="Couldn't reach OpenSearch at .*: HTTPConnection.*refused") as exc:
        _backend(refused).search(pattern="x")
    assert exc.value.status == 502
    with pytest.raises(be.SearchError, match="does not exist") as exc:
        _backend(None, StaticConfig(error="/etc/osviz/opensearch.yaml does not exist")).search(pattern="x")
    assert exc.value.status == 503


class Res:
    def __init__(self, **data):
        self._data = data

    def to_dict(self, **_):
        return dict(self._data)


def _conn(nova=(), agents=(), cinder=(), fail=()):
    def source(name, items):
        def fetch():
            if name in fail:
                raise RuntimeError(f"{name} forbidden")
            return [Res(**i) for i in items]
        return fetch

    return NS(compute=NS(services=source("nova", nova)), network=NS(agents=source("neutron", agents)),
              block_storage=NS(services=source("cinder", cinder)))


def test_hosts_roles_from_services_and_agents():
    conn = _conn(
        nova=[{"host": "ctl-01", "binary": "nova-conductor"}, {"host": "compute-01", "binary": "nova-compute"}],
        agents=[{"host": "net-01", "binary": "neutron-l3-agent"}, {"host": "compute-01", "agent_type": "OVN"}],
        cinder=[{"host": "ctl-01@rbd", "binary": "cinder-volume"}])
    hosts = _backend(None, conn=conn).hosts()
    assert hosts["warnings"] == []
    assert hosts["hosts"] == [
        {"name": "ctl-01", "role": "control", "services": ["cinder-volume", "nova-conductor"]},
        {"name": "net-01", "role": "control", "services": ["neutron-l3-agent"]},
        {"name": "compute-01", "role": "hypervisor", "services": ["OVN", "nova-compute"]},
    ]


def test_hosts_survive_failures_and_are_cached():
    conn = _conn(nova=[{"host": "compute-01", "binary": "nova-compute"}], fail=("neutron", "cinder"))
    b = _backend(None, conn=conn)
    first = b.hosts()
    assert [h["name"] for h in first["hosts"]] == ["compute-01"] and len(first["warnings"]) == 2
    assert b.client.resets == 0  # partial success: no re-authentication
    b.conn.compute.services = lambda: pytest.fail("host list should be cached")
    assert b.suggest("comp")["hosts"][0]["name"] == "compute-01"


def test_hosts_all_failed_resets_and_retries_soon():
    b = _backend(None, conn=_conn(fail=("nova", "neutron", "cinder")))
    assert b.hosts()["hosts"] == [] and b.client.resets == 1
    assert b._hosts_until - be.time.monotonic() <= be.HOSTS_RETRY


# -- view model -------------------------------------------------------------------

def test_segments_mark_matches():
    text = f"a {be.MARK_START}b{be.MARK_END} c {be.MARK_START}d{be.MARK_END}"
    assert viewmodel.segments(text) == [{"text": "a ", "mark": False}, {"text": "b", "mark": True},
                                        {"text": " c ", "mark": False}, {"text": "d", "mark": True}]


def test_build_rows():
    result = be.parse_hits(CONFIG, SEARCH_RESPONSE)
    view = viewmodel.build(result)
    row = view["rows"][0]
    assert row["time"] == "2026-10-27 09:30:01" and (row["host"], row["program"]) == ("ctl-01", "nova-api")
    assert "doc" not in row  # only the Payload text is shown
    assert [s["text"] for s in row["segments"] if s["mark"]] == ["No valid host"]
    assert view["total_text"] == "10,000+" and view["truncated"]


@pytest.mark.parametrize("value,text", [
    ("2026-10-27T23:59:29.004768730+00:00", "2026-10-27 23:59:29"),  # Kolla's, with nanoseconds
    ("2026-10-27T09:30:01.123Z", "2026-10-27 09:30:01"),
    ("2026-10-27T09:30:01", "2026-10-27 09:30:01"),
    ("2026-10-28T01:30:01.5+02:00", "2026-10-27 23:30:01"),  # converted to UTC
    (1761609601000, "2025-10-28 00:00:01"),
    ("yesterday", "yesterday"), (None, ""),
])
def test_timestamp_format(value, text):
    assert viewmodel.timestamp(value) == text


def test_keyword_message_field_shows_source_text():
    config = Config(url="http://x:9200", message_field="Payload.keyword")
    hit = be.parse_hits(config, {"hits": {"hits": [{"_source": {"Payload": "hello"}}]}})["hits"][0]
    assert hit["message"] == "hello"


# -- pages --------------------------------------------------------------------------

def test_index_without_query_shows_form(client):
    r = client.get("/logs/")
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and 'role="combobox"' in html and 'data-suggest="/logs/api/hosts"' in html
    assert re.search(r'src="/logs/static/logs\.js\?v=\d+"', html) and "Lucene syntax" in html
    assert "as anonymous" in html and "program field <code>programname</code>" in html
    assert '<option value="24h" selected>Last 24 hours</option>' in html
    assert '<option value="*">All programs</option>' in html and '<option value="nova-compute">' in html


def test_search_page_marks_matches_and_escapes(client, mock):
    r = client.get("/logs/?host=ctl-01&program=nova*&q=No+valid+host&range=7d&ci=0&ci=1")
    html = r.get_data(as_text=True)
    assert r.status_code == 200
    assert mock.searches[-1] == ("ctl-01", "nova*", "No valid host", "now-7d", "now", True, "regex")
    assert "<mark>No valid host</mark>" in html and "in the last 7 days on <strong>ctl-01</strong> from " in html
    assert '<option value="nova*" selected>' in html
    assert '<th class="time">Time (UTC)</th><th>Host</th><th>Program</th><th>Payload</th>' in html
    assert re.search(r'<td class="time">\d{4}-\d\d-\d\d \d\d:\d\d:\d\d</td>', html)
    assert "<details" not in html
    assert 'href="/logs/?host=ctl-01&amp;program=nova-api&amp;q=No+valid+host&amp;mode=regex&amp;range=7d&amp;ci=1"' in html


def test_defaults_to_last_24_hours_and_all_programs(client, mock):
    r = client.get("/logs/?host=compute-01&q=&ci=0")
    assert r.status_code == 200
    assert mock.searches[-1] == ("compute-01", "*", None, "now-24h", "now", False, "regex")


def test_custom_range(client, mock):
    r = client.get("/logs/?q=spawn&range=custom&from=2026-10-27T09:00&to=2026-10-27T10:30:15")
    assert r.status_code == 200
    assert mock.searches[-1][3:5] == ("2026-10-27T09:00:00Z", "2026-10-27T10:30:15Z")
    assert "2026-10-27 09:00:00 to 2026-10-27 10:30:15 (UTC)" in r.get_data(as_text=True)
    client.get("/logs/?q=spawn&range=custom&from=2026-10-27T09:00&to=")
    assert mock.searches[-1][3:5] == ("2026-10-27T09:00:00Z", "now")


def test_text_mode_finds_a_uuid(client, mock):
    r = client.get("/logs/?host=compute-01&q=7B7B7B7B-0000-4000-8000-000000000003&mode=text&ci=0")
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and mock.searches[-1][-1] == "text"
    assert "<mark>7b7b7b7b-0000-4000-8000-000000000003</mark>" in html  # always ignores case
    assert '<option value="text" selected>Text</option>' in html


def test_search_with_no_terms_lists_newest_lines(client, mock):
    r = client.get("/logs/?host=&program=*&q=&range=15m")
    assert r.status_code == 200 and mock.searches[-1] == (None, "*", None, "now-15m", "now", True, "regex")


@pytest.mark.parametrize("query,text", [
    ("host=bad%20host", "not a valid host"),
    ("q=a%0Ab", "one line"),
    ("q=x&range=2y", "Unknown time range"),
    ("q=x&program=sshd", "Unknown program"),
    ("q=x&mode=fuzzy", "Unknown search mode"),
    ("q=x&range=custom", "Enter the start"),
    ("q=x&range=custom&from=yesterday", "Enter the start"),
    ("q=x&range=custom&from=2026-10-27T10:00&to=2026-10-27T09:00", "must be after its start"),
    ("q=(unclosed", "rejected the search"),
])
def test_bad_searches_are_400(client, query, text):
    r = client.get(f"/logs/?{query}")
    assert r.status_code == 400 and text in r.get_data(as_text=True)


def test_api_search_and_hosts(client):
    r = client.get("/logs/api/search?host=compute-01&program=nova-compute&q=spawn")
    data = r.get_json()
    assert r.status_code == 200 and data["error"] is None
    hits = data["result"]["hits"]
    assert hits and all(h["host"] == "compute-01" and h["program"] == "nova-compute" for h in hits)
    hosts = client.get("/logs/api/hosts?q=ctl").get_json()
    assert [h["name"] for h in hosts["hosts"]] == ["ctl-01", "ctl-02", "ctl-03"]
    assert hosts["hosts"][0]["role"] == "control"
    assert client.get("/logs/api/hosts?q=gpu").get_json()["hosts"][0]["role"] == "hypervisor"


def test_config_problem_shown_on_page():
    b = be.LogBackend(FakeClient(None), config_file=StaticConfig(error="/etc/osviz/opensearch.yaml does not exist"))
    c = create_app(backends={"logs": b}, tools=["logs"]).test_client()
    r = c.get("/logs/")
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and "opensearch.yaml does not exist" in html
    assert '<option value="nova-compute">' in html  # the built-in program list still works
    r = c.get("/logs/?q=x")
    assert r.status_code == 503
