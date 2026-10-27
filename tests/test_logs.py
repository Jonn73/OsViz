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

CONFIG = Config(url="https://os.example.com:9200", username="osviz", password="s3cret: x", index="logs-*,syslog-*")
KEY_CONFIG = Config(url="https://os.example.com:9200", api_key="os_secret", index="logs-*")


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
    assert c.url == "https://os.example.com:9200" and c.index == "logs-*" and c.verify is False
    assert (c.timestamp_field, c.host_field, c.message_field) == ("@timestamp", "hostname", "message.keyword")
    assert "api_key" not in c.describe() and c.describe()["auth"] == "API key"


def test_parse_username_password():
    c = parse({"url": "https://x", "username": "osviz", "password": " pass word "})
    assert (c.username, c.password, c.api_key) == ("osviz", " pass word ", None)  # passwords aren't stripped
    assert c.describe()["auth"] == "user osviz" and "password" not in c.describe()
    assert "pass word" not in repr(c)
    assert c.headers() == {"Authorization": "Basic b3N2aXo6IHBhc3Mgd29yZCA="}  # base64("osviz: pass word ")


@pytest.mark.parametrize("data,expected", [
    ({"api_key": "k"}, "url:"),
    ({"url": "https://x", "api_key": "REPLACE_ME"}, r"username: and password: \(or api_key:\) are not set"),
    ({"url": "https://x", "username": "osviz", "password": "REPLACE_ME"}, "are not set"),
    ({"url": "https://x", "username": "osviz"}, "are not set"),
    ({"url": "https://x", "username": "osviz", "password": "p", "api_key": "k"}, "not both"),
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

def test_build_query_host_regex_and_window():
    body = be.build_query(CONFIG, host="compute-01.example.com", pattern="No valid host|time[sd] out",
                          window="6h", case_insensitive=False)
    filters = body["query"]["bool"]["filter"]
    assert filters[0] == {"range": {"@timestamp": {"gte": "now-6h", "lte": "now"}}}
    should = filters[1]["bool"]["should"]
    assert [list(s)[0] for s in should] == ["term", "term", "prefix"]
    assert [s[list(s)[0]]["host.name"]["value"] for s in should] == [
        "compute-01.example.com", "compute-01", "compute-01."]
    regexp = body["query"]["bool"]["must"][0]["regexp"]["message"]
    assert regexp == {"value": ".*(No valid host|time[sd] out).*", "flags": "NONE", "case_insensitive": False}
    assert body["sort"][0]["@timestamp"]["order"] == "desc" and body["size"] == CONFIG.max_results
    assert "message" in body["highlight"]["fields"]


def test_build_query_host_only_has_no_regex():
    body = be.build_query(CONFIG, host="ctl-01")
    assert "must" not in body["query"]["bool"] and "highlight" not in body
    assert len(body["query"]["bool"]["filter"][1]["bool"]["should"]) == 2  # short name: term + prefix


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

class FakeResponse:
    def __init__(self, status, data):
        self.status_code, self._data = status, data
        self.text = json.dumps(data)

    def json(self):
        return self._data


class FakeSession:
    def __init__(self, response):
        self.response, self.calls = response, []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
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
        {"_index": "logs-2026.10.27", "_id": "a1",
         "_source": {"@timestamp": "2026-10-27T09:30:01.123Z", "host": {"name": "ctl-01"},
                     "message": "ERROR <b>No valid host</b> found"},
         "highlight": {"message": [f"ERROR <b>{be.MARK_START}No valid host{be.MARK_END}</b> found"]}},
    ]},
}


def _backend(response, config=None, conn=None):
    return be.LogBackend(FakeClient(conn), config_file=config or StaticConfig(), session=FakeSession(response))


def test_search_sends_basic_auth_and_parses_hits():
    b = _backend(FakeResponse(200, SEARCH_RESPONSE))
    result = b.search("ctl-01", "No valid host", "1h", True)
    url, kwargs = b.session.calls[0]
    assert url == "https://os.example.com:9200/logs-*,syslog-*/_search"
    assert kwargs["headers"] == {"Authorization": "Basic b3N2aXo6czNjcmV0OiB4"}  # base64("osviz:s3cret: x")
    assert kwargs["verify"] is True
    assert kwargs["json"]["query"]["bool"]["must"][0]["regexp"]["message"]["case_insensitive"] is True
    hit = result["hits"][0]
    assert (hit["host"], hit["timestamp"], hit["index"]) == ("ctl-01", "2026-10-27T09:30:01.123Z", "logs-2026.10.27")
    assert result["total"] == 10000 and result["total_relation"] == "gte" and result["took"] == 12
    assert "1 of 4 shards failed" in result["warnings"][0] and "too_many_clauses" in result["warnings"][0]


@pytest.mark.parametrize("status,data,code,text", [
    (400, {"error": {"root_cause": [{"reason": "Invalid regex"}], "reason": "all shards failed"}}, 400,
     "rejected the search: Invalid regex"),
    (401, {"error": "unauthorized"}, 502, "refused the credentials for user osviz (401): check username:"),
    (403, {"error": {"reason": "no permissions for [indices:data/read/search]"}}, 502,
     "User osviz may not search logs-*,syslog-* (403): no permissions"),
    (500, {"error": {"reason": "boom"}}, 502, "(500): boom"),
])
def test_search_errors(status, data, code, text):
    with pytest.raises(be.SearchError, match=re.escape(text)) as exc:
        _backend(FakeResponse(status, data)).search("ctl-01")
    assert exc.value.status == code


def test_search_with_api_key():
    b = _backend(FakeResponse(401, {"error": "unauthorized"}), StaticConfig(KEY_CONFIG))
    with pytest.raises(be.SearchError, match="credentials for API key .401.: it may have expired"):
        b.search(pattern="x")
    assert b.session.calls[0][1]["headers"] == {"Authorization": "ApiKey os_secret"}


def test_debug_logs_requests_without_secrets(caplog):
    caplog.set_level(logging.INFO, logger="osviz.opensearch")
    b = _backend(FakeResponse(200, SEARCH_RESPONSE))
    b.debug = apilog.API
    b.search("ctl-01", 'say "hi"', "1h", True)
    lines = [r.getMessage() for r in caplog.records if r.name == "osviz.opensearch"]
    assert len(lines) == 1
    assert lines[0].startswith("OpenSearch request as user osviz: curl -sS -X POST -u 'osviz:<password>'")
    assert "'https://os.example.com:9200/logs-*,syslog-*/_search'" in lines[0]
    assert "s3cret" not in lines[0] and "Basic" not in lines[0]
    # The logged command carries the exact request body, so it can be replayed.
    sent = shlex.split(lines[0].split(": ", 1)[1])
    assert json.loads(sent[sent.index("-d") + 1]) == b.session.calls[0][1]["json"]


def test_debug_http_logs_response_body_and_api_key_placeholder(caplog, monkeypatch):
    caplog.set_level(logging.INFO, logger="osviz.opensearch")
    monkeypatch.setattr(be, "DEBUG_BODY_LIMIT", 50)
    config = Config(url="https://os.example.com:9200", api_key="os_secret", verify=False)
    b = _backend(FakeResponse(200, SEARCH_RESPONSE), StaticConfig(config))
    b.debug = apilog.HTTP
    b.search(pattern="x")
    request, response = [r.getMessage() for r in caplog.records if r.name == "osviz.opensearch"]
    assert "-k -H 'Authorization: ApiKey <api_key>'" in request and "os_secret" not in request
    assert response.startswith("OpenSearch response 200 body: {") and "more characters)" in response


def test_no_debug_logging_by_default(caplog):
    caplog.set_level(logging.DEBUG, logger="osviz.opensearch")
    _backend(FakeResponse(200, SEARCH_RESPONSE)).search(pattern="x")
    assert not [r for r in caplog.records if r.name == "osviz.opensearch"]


def test_make_backend_reads_osviz_debug(monkeypatch):
    import logs_viz

    monkeypatch.setenv("OSVIZ_DEBUG", "http")
    assert logs_viz._make_backend(FakeClient(None)).debug == apilog.HTTP
    monkeypatch.delenv("OSVIZ_DEBUG")
    assert logs_viz._make_backend(FakeClient(None)).debug is apilog.OFF


def test_search_connection_and_config_errors():
    with pytest.raises(be.SearchError, match="Couldn't reach OpenSearch") as exc:
        _backend(OSError("connection refused")).search(pattern="x")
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
    assert row["time"] == "2026-10-27 09:30:01.123Z" and row["host"] == "ctl-01"
    assert [s["text"] for s in row["segments"] if s["mark"]] == ["No valid host"]
    assert view["total_text"] == "10,000+" and view["truncated"]


# -- pages --------------------------------------------------------------------------

def test_index_without_query_shows_form(client):
    r = client.get("/logs/")
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and 'role="combobox"' in html and 'data-suggest="/logs/api/hosts"' in html
    assert 'src="/logs/static/logs.js"' in html and "Lucene syntax" in html
    assert "as user osviz" in html and "demo" not in html.split('class="settings')[1].split("</p>")[0]


def test_search_page_marks_matches_and_escapes(client, mock):
    r = client.get("/logs/?host=ctl-01&q=No+valid+host&window=7d&ci=0&ci=1")
    html = r.get_data(as_text=True)
    assert r.status_code == 200
    assert mock.searches[-1] == ("ctl-01", "No valid host", "7d", True)
    assert "<mark>No valid host</mark>" in html and "ctl-01.example.com" in html
    assert 'href="/logs/?host=ctl-01.example.com&amp;q=No+valid+host&amp;window=7d&amp;ci=1"' in html


def test_unticked_ignore_case(client, mock):
    client.get("/logs/?host=&q=error&ci=0")
    assert mock.searches[-1] == (None, "error", "1h", False)


@pytest.mark.parametrize("query,text", [
    ("host=&q=", "Enter a host"),
    ("host=bad%20host", "not a valid host"),
    ("q=a%0Ab", "one line"),
    ("q=x&window=2y", "Unknown time window"),
    ("q=(unclosed", "rejected the search"),
])
def test_bad_searches_are_400(client, query, text):
    r = client.get(f"/logs/?{query}")
    assert r.status_code == 400 and text in r.get_data(as_text=True)


def test_api_search_and_hosts(client):
    r = client.get("/logs/api/search?host=compute-01&q=spawn")
    data = r.get_json()
    assert r.status_code == 200 and data["error"] is None
    assert data["result"]["hits"] and all(h["host"].startswith("compute-01.") for h in data["result"]["hits"])
    hosts = client.get("/logs/api/hosts?q=ctl").get_json()
    assert [h["name"] for h in hosts["hosts"]] == ["ctl-01", "ctl-02", "ctl-03"]
    assert hosts["hosts"][0]["role"] == "control"
    assert client.get("/logs/api/hosts?q=gpu").get_json()["hosts"][0]["role"] == "hypervisor"


def test_config_problem_shown_on_page():
    b = be.LogBackend(FakeClient(None), config_file=StaticConfig(error="/etc/osviz/opensearch.yaml does not exist"))
    c = create_app(backends={"logs": b}, tools=["logs"]).test_client()
    r = c.get("/logs/")
    assert r.status_code == 200 and "opensearch.yaml does not exist" in r.get_data(as_text=True)
    r = c.get("/logs/?q=x")
    assert r.status_code == 503
