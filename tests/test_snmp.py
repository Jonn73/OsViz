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

import os
import socket
import threading
from types import SimpleNamespace as NS

import pytest

from aggregate_viz.mock import MockBackend
from osviz import create_app, snmp
from osviz.snmp import (SYS_DESCR, ConfigError, ConfigFile, KernelProbe, SnmpError, _int, _OCTETS, _oid,
                        _read, _SEQUENCE, _tlv, decode_response, encode_get, get_many, kernel_version, parse)

DESCR = "Linux compute-01 6.8.0-48-generic #48-Ubuntu SMP PREEMPT_DYNAMIC Fri Sep 27 14:04:52 UTC 2024 x86_64"


def _response(request_id, value=None, community="public", status=0, value_tag=_OCTETS):
    body = b"" if value is None else value.encode()
    varbind = _tlv(_SEQUENCE, _oid(SYS_DESCR) + _tlv(value_tag, body))
    pdu = _tlv(0xA2, _int(request_id) + _int(status) + _int(0) + _tlv(_SEQUENCE, varbind))
    return _tlv(_SEQUENCE, _int(1) + _tlv(_OCTETS, community.encode()) + pdu)


def _request_fields(message):
    """``(community, request id, oid bytes)`` of a GetRequest."""
    _, body, _ = _read(message)
    _, _, pos = _read(body)                    # version
    _, community, pos = _read(body, pos)
    tag, pdu, _ = _read(body, pos)
    assert tag == 0xA0
    _, rid, pos = _read(pdu)
    for _ in range(2):
        _, _, pos = _read(pdu, pos)
    _, varbinds, _ = _read(pdu, pos)
    _, varbind, _ = _read(varbinds)
    _, oid, _ = _read(varbind)
    return community.decode(), int.from_bytes(rid, "big", signed=True), oid


class Agent:
    """A one-OID SNMP agent on 127.0.0.1 that answers ``answer`` requests, dropping the first ``drop``."""

    def __init__(self, value=DESCR, community="public", drop=0):
        self.value, self.community, self.drop = value, community, drop
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(5)
        self.port = self.sock.getsockname()[1]
        self.requests = 0
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        while True:
            try:
                data, peer = self.sock.recvfrom(65535)
            except OSError:
                return
            self.requests += 1
            community, rid, oid = _request_fields(data)
            if self.requests <= self.drop or community != self.community:
                continue   # real agents silently ignore a wrong community
            assert oid == _oid(SYS_DESCR)[2:]
            self.sock.sendto(_response(rid, self.value), peer)

    def close(self):
        self.sock.close()


@pytest.fixture
def agent():
    a = Agent()
    yield a
    a.close()


def test_encode_get_matches_net_snmp():
    # Bytes of `snmpget -v2c -c public host 1.3.6.1.2.1.1.1.0` with request id 1234.
    assert encode_get("public", 1234, SYS_DESCR).hex() == (
        "3027" "020101" "04067075626c6963" "a01a" "020204d2" "020100" "020100"
        "300e" "300c" "06082b06010201010100" "0500")


def test_large_values_round_trip():
    long = "x" * 300  # two-byte length
    assert decode_response(_response(2**31 - 1, long)) == (2**31 - 1, long)
    assert _oid("1.3.6.1.4.1.8072.3")[2:].hex() == "2b06010401bf0803"


def test_decode_errors():
    rid, value = decode_response(_response(7, status=2))
    assert rid == 7 and "noSuchName" in str(value)
    _, value = decode_response(_response(7, value_tag=0x81))
    assert isinstance(value, SnmpError) and "no such instance" in str(value)
    with pytest.raises(SnmpError):
        decode_response(b"\x30\x05\x02\x01")


def test_kernel_version():
    assert kernel_version(DESCR) == "6.8.0-48-generic"
    assert kernel_version("Cisco IOS Software, C2960") is None
    assert kernel_version(None) is None


def test_get_many_against_an_agent(agent):
    assert get_many(["127.0.0.1"], SYS_DESCR, "public", port=agent.port, timeout=2) == {"127.0.0.1": DESCR}


def test_get_many_retransmits(agent):
    agent.drop = 1
    assert get_many(["127.0.0.1"], SYS_DESCR, "public", port=agent.port, timeout=0.3, retries=1) == {
        "127.0.0.1": DESCR}
    assert agent.requests == 2


def test_get_many_wrong_community_times_out(agent):
    result = get_many(["127.0.0.1"], SYS_DESCR, "wrong", port=agent.port, timeout=0.2, retries=1)
    assert isinstance(result["127.0.0.1"], SnmpError) and "no answer" in str(result["127.0.0.1"])
    assert agent.requests == 2


def test_get_many_unresolvable():
    result = get_many(["no-such-host.invalid"], SYS_DESCR, "public", timeout=0.1, retries=0)
    assert "cannot resolve" in str(result["no-such-host.invalid"])


def test_parse_config():
    assert parse(None) is None
    assert parse({"community": "REPLACE_ME"}) is None
    c = parse({"community": "s3cret", "port": 1161, "timeout": 0.5, "address": "hypervisor_hostname"})
    assert (c.community, c.port, c.timeout, c.retries, c.address) == ("s3cret", 1161, 0.5, 1, "hypervisor_hostname")
    assert "s3cret" not in repr(c)
    with pytest.raises(ConfigError, match="address"):
        parse({"community": "x", "address": "nope"})
    with pytest.raises(ConfigError, match="port"):
        parse({"community": "x", "port": 0})


def test_config_file_missing_is_off(tmp_path):
    assert ConfigFile(str(tmp_path / "none.yaml")).load() is None


def test_config_file_reload(tmp_path):
    path = tmp_path / "snmp.yaml"
    path.write_text("community: one\n")
    cf = ConfigFile(str(path))
    assert cf.load().community == "one"
    path.write_text("community: two\nport: 99999\n")
    os.utime(path, ns=(1, 1))
    with pytest.raises(ConfigError):
        cf.load()


class FakeConfig:
    def __init__(self, config):
        self.config, self.path = config, "/etc/osviz/snmp.yaml"

    def load(self):
        if isinstance(self.config, Exception):
            raise self.config
        return self.config


def _hvs():
    return [{"id": "a", "host_ip": "10.0.0.1", "hypervisor_hostname": "c1"},
            {"id": "b", "host_ip": None, "hypervisor_hostname": "c2", "service": {"host": "c2"}},
            {"id": "c", "host_ip": "10.0.0.9", "hypervisor_type": "ironic", "hypervisor_hostname": "node"}]


def test_probe_off_and_bad_config():
    assert KernelProbe(FakeConfig(None)).lookup(_hvs()) is None
    out = KernelProbe(FakeConfig(ConfigError("bad"))).lookup(_hvs())
    assert out["results"] is None and "bad" in out["warnings"][0]


def test_probe_results_and_cache():
    calls = []
    now = [0.0]

    def query(hosts, oid, community, **kw):
        calls.append(hosts)
        return {"10.0.0.1": DESCR, "c2": SnmpError("no answer")}

    probe = KernelProbe(FakeConfig(parse({"community": "x", "cache_seconds": 600})), query=query,
                        clock=lambda: now[0])
    out = probe.lookup(_hvs())
    assert calls == [["10.0.0.1", "c2"]]      # the ironic node is skipped; no host_ip falls back
    assert out["results"]["a"]["kernel"] == "6.8.0-48-generic"
    assert out["results"]["b"]["error"] == "no answer" and "c" not in out["results"]
    assert out["warnings"] == []
    probe.lookup(_hvs())
    assert len(calls) == 1                    # both cached
    now[0] = snmp.ERROR_CACHE_SECONDS + 1
    probe.lookup(_hvs())
    assert calls[-1] == ["c2"]                # failures expire sooner


def test_probe_warns_when_nothing_answers():
    probe = KernelProbe(FakeConfig(parse({"community": "x"})),
                        query=lambda hosts, *a, **kw: {h: SnmpError("no answer") for h in hosts})
    assert "No hypervisor answered SNMP" in probe.lookup(_hvs())["warnings"][0]


def test_probe_against_an_agent(agent, tmp_path):
    path = tmp_path / "snmp.yaml"
    path.write_text(f"community: public\nport: {agent.port}\ntimeout: 2\n")
    out = KernelProbe(ConfigFile(str(path))).lookup([{"id": "h", "host_ip": "127.0.0.1"}])
    assert out["results"]["h"]["sys_descr"] == DESCR


def test_backend_adds_kernels():
    pytest.importorskip("openstack")
    from aggregate_viz.backend import AggregateBackend

    from .conftest import FakeClient

    class Res(dict):
        def to_dict(self, **_):
            return dict(self)

    conn = NS(compute=NS(aggregates=lambda: [], services=lambda **q: [],
                         hypervisors=lambda **q: [Res(id="h1", hypervisor_hostname="c1", host_ip="10.0.0.1")]))
    probe = KernelProbe(FakeConfig(parse({"community": "x"})), query=lambda hosts, *a, **kw: {"10.0.0.1": DESCR})
    b = AggregateBackend(FakeClient(conn), probe=probe)
    assert b.inventory()["kernels"]["h1"]["kernel"] == "6.8.0-48-generic"
    b.probe = KernelProbe(FakeConfig(None))
    assert b.inventory()["kernels"] is None


def test_page_shows_kernel_column():
    client = create_app(backends={"aggregates": MockBackend()}, tools=["aggregates"]).test_client()
    html = client.get("/aggregates/").get_data(as_text=True)
    assert "<th title=\"SNMPv2-MIB::sysDescr.0\">Kernel</th>" in html
    assert ">6.8.0-48-generic</span>" in html and ">unavailable</span>" in html
    assert "Linux compute-01 6.8.0-48-generic" in html


def test_page_without_snmp_has_no_kernel_column():
    class NoSnmp(MockBackend):
        def inventory(self, **kw):
            inv = super().inventory(**kw)
            inv["kernels"] = None
            return inv

    client = create_app(backends={"aggregates": NoSnmp()}, tools=["aggregates"]).test_client()
    html = client.get("/aggregates/").get_data(as_text=True)
    assert "Kernel</th>" not in html and 'colspan="12"' in html
