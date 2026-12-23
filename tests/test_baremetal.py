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

"""The bare metal tool (baremetal_viz) and the links to it from the other tools."""

from types import SimpleNamespace as NS

import pytest

from baremetal_viz import viewmodel
from baremetal_viz.backend import BaremetalBackend, InvalidQuery, classify, normalise_mac, sanitise
from baremetal_viz.mock import BM_INSTANCE, NODE_1, NODE_3, NODES, MockBackend
from osviz import create_app
from osviz.ironic import node_from_hostname, node_of

from .conftest import FakeClient

NODE = "11111111-2222-4333-8444-555555555555"


@pytest.fixture
def client():
    return create_app(mock=True).test_client()


# -- recognising bare metal instances -----------------------------------------------

def test_node_of():
    assert node_of({"OS-EXT-SRV-ATTR:hypervisor_hostname": NODE}) == NODE
    assert node_of({"OS-EXT-SRV-ATTR:hypervisor_hostname": "compute-01.example.com"}) is None
    assert node_of({}) is None and node_of(None) is None
    # A known hypervisor type settles it either way.
    assert node_of({"OS-EXT-SRV-ATTR:hypervisor_hostname": NODE}, "QEMU") is None
    assert node_from_hostname("ironic-node-1", "ironic") == "ironic-node-1"


# -- parsing and secrets ------------------------------------------------------------

@pytest.mark.parametrize("query,expected", [
    (NODE.upper(), ("uuid", NODE)),
    ("3C-FD-FE-A0-00-11", ("mac", "3c:fd:fe:a0:00:11")),
    ("3cfd.fea0.0011", ("name", "3cfd.fea0.0011")),
    ("10.99.0.11", ("address", "10.99.0.11")),
    ("[fd00::1]", ("address", "fd00::1")),
    ("bm-node-01", ("name", "bm-node-01")),
])
def test_classify(query, expected):
    assert classify(query) == expected


@pytest.mark.parametrize("query", ["", "a b", "x" * 256, "a\tb"])
def test_classify_rejects(query):
    with pytest.raises(InvalidQuery):
        classify(query)


def test_normalise_mac():
    assert normalise_mac("3cfdfea00011") == "3c:fd:fe:a0:00:11"
    assert normalise_mac("3c:fd-fe:a0:00:11") is None  # mixed separators


def test_sanitise_hides_secrets_at_any_depth():
    data = sanitise({
        "driver_info": {"ipmi_address": "10.0.0.1", "ipmi_password": "******", "redfish_password": "plain",
                        "snmp_community": "public", "api_key": "k", "ipmi_kg_key": "x", "nested": [{"token": "t"}]},
        "instance_info": {"configdrive": "H4sI...", "image_source": "img"},
        "links": [{"href": "x"}],
    })
    info = data["driver_info"]
    assert info["ipmi_address"] == "10.0.0.1" and info["ipmi_password"] == "******"
    assert info["redfish_password"] == info["snmp_community"] == info["api_key"] == info["ipmi_kg_key"] == "(hidden)"
    assert info["nested"] == [{"token": "(hidden)"}]
    assert data["instance_info"] == {"configdrive": "(hidden)", "image_source": "img"}
    assert "links" not in data


# -- the BMC --------------------------------------------------------------------------

def test_bmc_ipmi_with_port_and_commands():
    b = viewmodel.bmc({"driver_info": {"ipmi_address": "10.0.0.9", "ipmi_username": "admin", "ipmi_port": "6230"},
                       "management_interface": "ipmitool"})
    assert (b["protocol"], b["host"], b["port"], b["username"]) == ("IPMI", "10.0.0.9", 6230, "admin")
    assert b["web_url"] == "https://10.0.0.9/"
    assert b["commands"][0] == "ipmitool -I lanplus -H 10.0.0.9 -p 6230 -U admin -P '<password>' chassis power status"
    assert any(c.endswith("fru print") for c in b["commands"])
    assert b["interfaces"]["management"] == "ipmitool"


def test_bmc_redfish_url_ipv6_and_drac():
    r = viewmodel.bmc({"driver_info": {"redfish_address": "https://bmc.example.com:8443",
                                       "redfish_system_id": "/redfish/v1/Systems/1", "redfish_username": "u"}})
    assert (r["protocol"], r["host"], r["port"]) == ("Redfish", "bmc.example.com", 8443)
    assert r["web_url"] == "https://bmc.example.com:8443/"
    assert r["commands"][0] == "curl -sk -u 'u:<password>' https://bmc.example.com:8443/redfish/v1/Systems/1"
    v6 = viewmodel.bmc({"driver_info": {"ipmi_address": "fd00::9"}})
    assert v6["host"] == "fd00::9" and v6["web_url"] == "https://[fd00::9]/"
    assert "-U '<username>'" in v6["commands"][0]
    d = viewmodel.bmc({"driver_info": {"drac_address": "10.1.1.1", "drac_protocol": "http"}})
    assert d["protocol"] == "iDRAC" and d["web_url"] == "http://10.1.1.1/"


def test_bmc_from_inspection_and_mismatch():
    assert viewmodel.bmc({"driver_info": {}}) is None
    assert viewmodel.bmc({"driver_info": {}}, {"bmc_address": "0.0.0.0"}) is None
    only = viewmodel.bmc({"driver_info": {}}, {"bmc_address": "10.0.0.5", "bmc_mac": "aa:bb:cc:dd:ee:ff"})
    assert only["host"] == "10.0.0.5" and only["protocol"] == "Reported by inspection" and only["commands"] == []
    clash = viewmodel.bmc({"driver_info": {"ipmi_address": "10.0.0.6"}}, {"bmc_address": "10.0.0.5"})
    assert "10.0.0.5" in clash["mismatch"] and "10.0.0.6" in clash["mismatch"]


# -- hardware ---------------------------------------------------------------------------

def test_hardware_from_inventory_and_properties():
    from baremetal_viz.mock import INVENTORY_1, PLUGIN_DATA_1, PORTS

    hw = viewmodel.hardware(NODES[NODE_1], INVENTORY_1, PLUGIN_DATA_1, PORTS[NODE_1])
    assert hw["title"] == "Dell Inc. PowerEdge R650" and hw["source"] == "inspection"
    rows = {r["key"]: r["value"] for r in hw["rows"]}
    assert rows["serial number"] == "7XK2PB3" and rows["memory"] == "512 GiB"
    assert rows["CPU"].startswith("Intel(R) Xeon(R) Gold 6338") and "128 logical CPUs" in rows["CPU"]
    nic = next(n for n in hw["nics"] if n["name"] == "eno12399")
    assert (nic["switch"], nic["switch_port"], nic["pxe"]) == ("leaf-r12-a.example.com", "Ethernet1/21", True)
    assert hw["disks"][0]["type"] == "SSD" and hw["disks"][0]["size"] == "894.3 GiB"
    bare = viewmodel.hardware(NODES[NODE_3])
    assert bare["title"] == "supermicro" and bare["source"] == "node properties" and bare["nics"] == []


def test_badges():
    badges, status = viewmodel.badges(NODES[NODE_3])
    assert status == "bad" and {"text": "maintenance", "status": "warn"} in badges
    assert viewmodel.badges(NODES[NODE_1])[1] == "ok"


# -- backend against a fake SDK connection -----------------------------------------

class NotFoundException(Exception):
    pass


class Res(dict):
    def to_dict(self, computed=False, original_names=True):
        return dict(self)

    def __getattr__(self, name):
        return self[{"id": "uuid"}.get(name, name)]


class FakeBaremetal:
    def __init__(self, nodes, ports=(), inventory=None, inspector=False):
        self.node_map = {n["uuid"]: Res(n) for n in nodes}
        self.port_list = [Res(p) for p in ports]
        self.inventory = inventory
        self.calls = []

    def get_node(self, node_id):
        for n in self.node_map.values():
            if node_id in (n["uuid"], n.get("name")):
                return n
        raise NotFoundException(node_id)

    def nodes(self, details=False, **query):
        self.calls.append(("nodes", query))
        found = list(self.node_map.values())
        if "instance_id" in query:
            found = [n for n in found if n.get("instance_uuid") == query["instance_id"]]
        return found

    def ports(self, details=False, **query):
        return [p for p in self.port_list if all(p.get({"node": "node_uuid"}.get(k, k)) == v
                                                 for k, v in query.items())]

    def port_groups(self, details=False, **query):
        return []

    def get_conductor(self, name):
        raise RuntimeError("conductors need 1.49")

    def get_node_inventory(self, node_id):
        if self.inventory is None:
            raise NotFoundException("no inventory")
        return {"inventory": self.inventory, "plugin_data": {}}

    def list_node_firmware(self, node_id):
        return {"firmware": []}

    def get(self, url, microversion=None):
        return NS(status_code=200, json=lambda: {"bios": [{"name": "BootMode", "value": "Uefi"}]},
                  headers={}, reason="OK", text="")

    def volume_connectors(self, details=False, **query):
        return []

    def volume_targets(self, details=False, **query):
        return []


def _conn(baremetal, inspector_data=None):
    def introspection(node_id):
        if inspector_data is None:
            raise NotFoundException("no inspector")
        return inspector_data

    def get_server(sid):
        return Res({"id": sid, "name": "bm-db", "status": "ACTIVE", "tenant_id": "p1",
                    "addresses": {"net": [{"addr": "10.0.0.7"}]}})

    def get_port(pid):
        return Res({"id": pid, "network_id": "n1", "fixed_ips": [{"ip_address": "10.0.0.7"}], "status": "ACTIVE"})

    return NS(baremetal=baremetal,
              baremetal_introspection=NS(get_introspection_data=introspection),
              compute=NS(get_server=get_server),
              identity=NS(get_project=lambda pid: NS(name="team")),
              network=NS(get_port=get_port, get_network=lambda nid: NS(name="provider")))


def _node(**fields):
    return {"uuid": NODE, "name": "n1", "conductor": "c1", "driver_info": {"ipmi_address": "10.0.0.9",
            "ipmi_password": "******"}, "instance_uuid": BM_INSTANCE, "links": [], **fields}


PORT = {"uuid": "p-1", "address": "aa:bb:cc:dd:ee:01", "node_uuid": NODE,
        "internal_info": {"tenant_vif_port_id": "vif-1"}, "local_link_connection": {"port_id": "Eth1/1"}}


def test_node_gathers_everything_with_optional_failures():
    b = BaremetalBackend(FakeClient(_conn(FakeBaremetal([_node()], [PORT], inventory={"bmc_address": "10.0.0.9"}))))
    data = b.node("n1")
    assert data["node"]["uuid"] == NODE and "links" not in data["node"]
    assert data["ports"][0]["vif"]["fixed_ips"] == [{"ip_address": "10.0.0.7"}]
    assert data["networks"] == {"n1": "provider"}
    assert data["instance"]["name"] == "bm-db" and data["instance"]["project_name"] == "team"
    assert data["inventory_source"] == "ironic" and data["bios"] == [{"name": "BootMode", "value": "Uefi"}]
    assert data["conductor"] is None and data["warnings"] == ["Conductor unavailable: conductors need 1.49"]
    assert b.node("nope") is None


def test_inventory_falls_back_to_inspector_then_a_note():
    inspector = {"inventory": {"system_vendor": {"manufacturer": "HPE"}}, "all_interfaces": {}}
    data = BaremetalBackend(FakeClient(_conn(FakeBaremetal([_node()]), inspector))).node(NODE)
    assert data["inventory_source"] == "inspector" and data["inventory"]["system_vendor"]["manufacturer"] == "HPE"
    data = BaremetalBackend(FakeClient(_conn(FakeBaremetal([_node()])))).node(NODE)
    assert data["inventory"] is None and data["inventory_source"] is None
    assert data["notes"][0].startswith("No hardware inventory")


def test_find_by_each_kind():
    bm = FakeBaremetal([_node(), _node(uuid="99999999-2222-4333-8444-555555555555", name="n2", instance_uuid=None,
                                       driver_info={"redfish_address": "https://10.0.0.10"})], [PORT])
    b = BaremetalBackend(FakeClient(_conn(bm)))
    assert b.find(NODE)["matched_by"] == {NODE: "node UUID"}
    assert b.find(BM_INSTANCE)["matched_by"] == {NODE: "instance UUID"}
    assert b.find("AA-BB-CC-DD-EE-01")["matched_by"] == {NODE: "port MAC aa:bb:cc:dd:ee:01"}
    assert list(b.find("10.0.0.10")["matched_by"].values()) == ["BMC address 10.0.0.10"]
    assert b.find("n2")["nodes"][0]["name"] == "n2"
    assert b.find("missing")["nodes"] == []
    assert b.by_instance(BM_INSTANCE) == NODE and b.by_instance("other") is None


# -- pages (demo data) ----------------------------------------------------------------

def test_node_list(client):
    html = client.get("/baremetal/").get_data(as_text=True)
    assert html.count('class="node-name"') == len(NODES)
    assert "https://10.99.0.12/" in html and "in maintenance" in html


def test_node_card(client):
    r = client.get("/baremetal/node/bm-node-01")
    html = r.get_data(as_text=True)
    assert r.status_code == 200
    for text in ("Dell Inc. PowerEdge R650", "7XK2PB3", "Open the BMC web interface", 'href="https://10.99.0.11/"',
                 "ipmitool -I lanplus -H 10.99.0.11 -U admin -P", "leaf-r12-a", "Ethernet1/21", "bm-db-01",
                 "openstack baremetal node show " + NODE_1, "bm-node-01-bond0", "db-net"):
        assert text in html, text
    assert "H4sI" not in html  # the config drive


def test_node_card_without_inventory_shows_maintenance_and_notes(client):
    html = client.get("/baremetal/node/bm-node-03").get_data(as_text=True)
    assert "Cleaning failed" in html and "No hardware inventory" in html and "Failed to erase /dev/sdb" in html
    assert "bmc-node-03.oob.example.com" in html and "-p 6230" in html


def test_search_redirects_and_errors(client):
    for q in ("bm-node-01", NODE_1, BM_INSTANCE, "3c:fd:fe:a0:00:11", "10.99.0.11"):
        r = client.get("/baremetal/", query_string={"q": q})
        assert r.status_code == 302 and r.headers["Location"].endswith(f"/baremetal/node/{NODE_1}"), q
    assert client.get("/baremetal/?q=zzz").status_code == 404
    assert client.get("/baremetal/?q=a+b").status_code == 400
    assert client.get("/baremetal/node/nope").status_code == 404
    assert client.get("/baremetal/node/a%2Fb").status_code == 404
    r = client.get(f"/baremetal/instance/{BM_INSTANCE}")
    assert r.status_code == 302 and r.headers["Location"].endswith(NODE_1)
    assert client.get("/baremetal/instance/00000000-0000-4000-8000-000000000000").status_code == 404


def test_api(client):
    data = client.get("/baremetal/api/node/bm-node-01").get_json()
    assert data["bmc"]["host"] == "10.99.0.11" and data["node"]["driver_info"]["ipmi_password"] == "******"
    assert client.get("/baremetal/api/nodes?q=bm-node-02").get_json()["nodes"][0]["name"] == "bm-node-02"
    assert len(client.get("/baremetal/api/nodes").get_json()) == len(NODES)


def test_failure_resets_connection():
    class Broken(MockBackend):
        resets = 0

        def node(self, node_id):
            raise RuntimeError("boom")

        def reset(self):
            Broken.resets += 1

    c = create_app(backends={"baremetal": Broken()}, tools=["baremetal"]).test_client()
    r = c.get("/baremetal/node/x")
    assert r.status_code == 502 and "boom" in r.get_data(as_text=True) and Broken.resets == 1


def test_mock_matches_backend_keys():
    real = BaremetalBackend(FakeClient(_conn(FakeBaremetal([_node()], [PORT])))).node(NODE)
    mock = MockBackend().node(NODE_1)
    assert set(real) == set(mock)


# -- links from the other tools --------------------------------------------------------

LINK = f'href="/baremetal/node/{NODE_1}"'


def test_links_from_instance_search_and_instance_tool(client):
    html = client.get("/address/?q=172.16.20.40").get_data(as_text=True)
    assert LINK in html and 'class="baremetal-link"' in html
    assert client.get("/address/api/lookup?q=bm-db-01").get_json()["instances"][0]["baremetal_node"] == NODE_1
    assert "/baremetal/node/" not in client.get("/address/?q=10.20.0.8").get_data(as_text=True)
    html = client.get("/instance/?q=bm-db-01").get_data(as_text=True)
    assert LINK in html and "Bare metal node" in html and "PowerEdge R650" in html and "S/N 7XK2PB3" in html
    assert "/baremetal/node/" not in client.get("/instance/?q=web-01").get_data(as_text=True)


def test_deleted_instance_links_to_the_node_it_ran_on(client):
    html = client.get("/address/?q=legacy-db&deleted=1").get_data(as_text=True)
    assert f'href="/baremetal/node/{NODE_3}"' in html


def test_octavia_and_resource_rows_carry_the_node():
    from octavia_viz.viewmodel import instance_summary
    from resource_viz.viewmodel import instances

    rows = instance_summary({"id": BM_INSTANCE, "OS-EXT-SRV-ATTR:hypervisor_hostname": NODE_1})
    assert {r["key"]: r["baremetal_id"] for r in rows if r["baremetal_id"]} == {"id": NODE_1, "hypervisor": NODE_1}
    listing = instances({"host": "h", "servers": [{"id": BM_INSTANCE, "OS-EXT-SRV-ATTR:hypervisor_hostname": NODE_1}]})
    assert listing["rows"][0]["baremetal_node"] == NODE_1


def test_no_links_without_the_tool():
    c = create_app(mock=True, tools=["address", "instance"]).test_client()
    assert "/baremetal/" not in c.get("/address/?q=172.16.20.40").get_data(as_text=True)
    assert "/baremetal/" not in c.get("/instance/?q=bm-db-01").get_data(as_text=True)
