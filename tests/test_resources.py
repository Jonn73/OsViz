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

"""The resource inventory tool (Placement inventories per hypervisor)."""

import json
import re
from types import SimpleNamespace as NS

import pytest

from osviz import create_app
from resource_viz import viewmodel
from resource_viz.backend import ResourceBackend
from resource_viz.mock import MockBackend, inventory

from .conftest import FakeClient


@pytest.fixture
def view():
    return viewmodel.build(inventory())


@pytest.fixture
def client():
    return create_app(backends={"resources": MockBackend()}, tools=["resources"]).test_client()


def _cell(view, name):
    return next(c for c in view["cells"] if c["name"] == name)


# -- view model ------------------------------------------------------------------


def test_cells_sorted_by_name_numerically(view):
    names = [c["name"] for c in view["cells"]]
    assert names == sorted(names, key=viewmodel.natural_key)
    assert names.index("compute-2.example.com") < names.index("compute-10.example.com")
    assert viewmodel.natural_key("a10") > viewmodel.natural_key("a9")


def test_capacity_is_total_minus_reserved_times_ratio(view):
    vcpu = _cell(view, "compute-1.example.com")["resources"][0]
    assert vcpu["rc"] == "VCPU" and vcpu["capacity"] == (64 - 2) * 4.0 and vcpu["used"] == 40
    assert vcpu["level"] == "ok" and vcpu["text"] == "40 / 248 (16%)"
    ram = _cell(view, "compute-1.example.com")["resources"][1]
    assert ram["rc"] == "MEMORY_MB" and ram["text"].endswith("GiB (59%)")
    over = _cell(view, "compute-3.example.com")["resources"][0]
    assert over["pct"] > 100 and over["bar"] == 100 and over["level"] == "bad"
    assert _cell(view, "compute-2.example.com")["resources"][0]["level"] == "warn"
    assert viewmodel.resource("X", {}, 3)["pct"] == 100  # used with no inventory


def test_classes_ordered_and_nested_providers_inside_their_root(view):
    gpu = _cell(view, "gpu-01.example.com")
    assert [r["rc"] for r in gpu["resources"]] == ["VCPU", "MEMORY_MB", "DISK_GB"]
    assert [k["name"] for k in gpu["children"]] == ["gpu-01.example.com_pci_0000_3b_00_0",
                                                    "gpu-01.example.com_pci_0000_86_00_0"]
    assert gpu["children"][1]["resources"][0]["text"] == "8 / 8 (100%)"
    assert not any(c["name"].startswith("gpu-01.example.com_pci") for c in view["cells"])


def test_hypervisor_matching_and_odd_providers(view):
    c1 = _cell(view, "compute-1.example.com")
    assert c1["kind"] == "Hypervisor" and c1["status"] == "ok" and c1["hypervisor"]["host"] == "compute-1"
    assert _cell(view, "compute-10.example.com")["status"] == "warn"
    assert _cell(view, "compute-11.example.com")["status"] == "bad"
    ironic = _cell(view, "8f1e2d3c-ironic-node-0001")  # matched by name
    assert ironic["kind"] == "Hypervisor" and ironic["resources"][0]["rc"] == "CUSTOM_BAREMETAL_GOLD"
    shared = _cell(view, "ceph-shared-pool")
    assert shared["kind"] == "Resource provider" and shared["hypervisor"] is None and shared["status"] == "info"
    missing = _cell(view, "compute-50.example.com")
    assert missing["uuid"] is None and "No Placement resource provider" in missing["error"]
    assert _cell(view, "compute-13.example.com")["error"].startswith("HttpException")
    assert view["hypervisors"] == 10 and view["down"] == 1 and view["disabled"] == 1
    assert {r["rc"] for r in view["summary"]} >= {"VCPU", "MEMORY_MB", "DISK_GB", "VGPU"}


def test_filter_matches_name_or_host(view):
    assert view["shown"] == len(view["cells"]) and view["filter"] == ""
    gpu = viewmodel.build(inventory(), "GPU")
    assert [c["name"] for c in gpu["cells"] if c["shown"]] == ["gpu-01.example.com"] and gpu["shown"] == 1
    by_host = viewmodel.build(inventory(), "ironic-conductor")
    assert [c["name"] for c in by_host["cells"] if c["shown"]] == ["8f1e2d3c-ironic-node-0001"]
    assert viewmodel.build(inventory(), "compute-1")["shown"] == 5  # compute-1, -10, -11, -12, -13


def test_cli_commands(view):
    c1 = _cell(view, "compute-1.example.com")
    assert c1["cli"] == [f"openstack resource provider show {c1['uuid']}",
                         f"openstack resource provider inventory list {c1['uuid']}",
                         f"openstack resource provider usage show {c1['uuid']}"]
    assert _cell(view, "compute-50.example.com")["cli"] == []


# -- pages -------------------------------------------------------------------------


def test_page_grid_and_filter(client):
    r = client.get("/resources/")
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and "Resource Inventory" in html
    cells = re.findall(r'<article class="cell st-(\w+)" id="[^"]+" data-search="([^"]*)"( hidden)?>', html)
    assert len(cells) == 11 and not any(hidden for _, _, hidden in cells)
    assert 'id="filter" name="filter" type="search" value=""' in html
    assert "/static/copy.js?v=" in html and "/resources/static/resources.js?v=" in html
    assert "<code>openstack resource provider inventory list " in html and "built-in method" not in html
    details = html.count('<details class="cell-details">')
    assert details and html.count('class="details-close" data-close-details') == details

    filtered = client.get("/resources/?filter=gpu").get_data(as_text=True)
    cells = re.findall(r'<article class="cell[^>]*data-search="([^"]*)"( hidden)?>', filtered)
    assert [s for s, hidden in cells if not hidden] == ["gpu-01.example.com gpu-01"]
    assert 'value="gpu"' in filtered and "Showing <strong data-shown>1</strong> of 11" in filtered
    none = client.get("/resources/?filter=zzz").get_data(as_text=True)
    assert '<p class="empty no-match">' in none and "zzz" in none


def test_api_and_errors():
    class Broken(MockBackend):
        resets = 0

        def inventory(self, **_):
            raise RuntimeError("placement is down")

        def reset(self):
            Broken.resets += 1

    c = create_app(backends={"resources": Broken()}, tools=["resources"]).test_client()
    r = c.get("/resources/")
    assert r.status_code == 502 and "placement is down" in r.get_data(as_text=True) and Broken.resets == 1
    assert c.get("/resources/api/inventory").status_code == 502
    ok = create_app(backends={"resources": MockBackend()}, tools=["resources"]).test_client()
    data = ok.get("/resources/api/inventory").get_json()
    assert len(data["providers"]) == 12 and len(data["hypervisors"]) == 10


# -- backend against a fake SDK connection ------------------------------------------------


class _Response:
    def __init__(self, status, body):
        self.status_code, self._body = status, body
        self.headers, self.reason, self.url = {}, "", ""
        self.text = json.dumps(body)

    def json(self):
        return self._body


def _conn(fail=(), hypervisors_fail=False, calls=None):
    calls = calls if calls is not None else []
    rps = [{"uuid": "u1", "name": "hv1", "parent_provider_uuid": None, "root_provider_uuid": "u1", "generation": 1},
           {"uuid": "u2", "name": "hv1_pgpu", "parent_provider_uuid": "u1", "root_provider_uuid": "u1",
            "generation": 1}]

    def get(path, microversion=None):
        calls.append((path, microversion))
        if path == "/resource_providers":
            return _Response(200, {"resource_providers": rps})
        uuid = path.split("/")[2]
        if uuid in fail:
            return _Response(503, {"errors": [{"detail": "boom"}]})
        if path.endswith("/inventories"):
            return _Response(200, {"inventories": {"VCPU": {"total": 8, "reserved": 0, "allocation_ratio": 2.0}}})
        return _Response(200, {"usages": {"VCPU": 3}})

    def hypervisors(**query):
        if hypervisors_fail:
            raise RuntimeError("forbidden")
        return [{"id": "u1", "hypervisor_hostname": "hv1", "state": "up", "status": "enabled"}]

    return NS(placement=NS(get=get), compute=NS(hypervisors=hypervisors))


def test_backend_reads_every_provider():
    pytest.importorskip("openstack")
    calls = []
    inv = ResourceBackend(FakeClient(_conn(calls=calls))).inventory()
    assert [p["uuid"] for p in inv["providers"]] == ["u1", "u2"]
    assert inv["providers"][0]["inventories"]["VCPU"]["total"] == 8 and inv["providers"][1]["usages"] == {"VCPU": 3}
    assert inv["hypervisors"][0]["hypervisor_hostname"] == "hv1" and inv["warnings"] == []
    assert {mv for _, mv in calls} == {"1.14"} and len(calls) == 1 + 2 * 2
    view = viewmodel.build(inv)
    assert len(view["cells"]) == 1 and view["cells"][0]["children"][0]["name"] == "hv1_pgpu"


def test_backend_failures_become_warnings():
    pytest.importorskip("openstack")
    inv = ResourceBackend(FakeClient(_conn(fail={"u2"}, hypervisors_fail=True))).inventory()
    assert inv["providers"][0]["error"] is None and inv["providers"][1]["error"]
    assert inv["hypervisors"] == []
    assert any("1 resource provider(s): hv1_pgpu" in w for w in inv["warnings"])
    assert any("hypervisors unavailable" in w for w in inv["warnings"])


# -- instances on a host (each hypervisor name links there) ----------------------------------


def test_instance_rows_follow_the_cli_columns():
    from resource_viz.mock import IMAGE_GONE

    view = viewmodel.instances(MockBackend().instances("compute-3"))
    assert [r["name"] for r in view["rows"]] == ["web-01", "worker-09"]
    web, worker = view["rows"]
    assert web["networks"] == "app-net=10.10.0.15, fd00:10::15, 203.0.113.40; db-net=10.30.0.21"
    assert web["image"] == "N/A (booted from volume)" and worker["image"] == IMAGE_GONE  # name unknown: the ID
    assert web["flavor"] == "m1.large" and web["state"] == "ok"
    assert view["cli"] == ["openstack server list --all-projects --host compute-3"]
    rows = viewmodel.instances(MockBackend().instances("compute-1"))["rows"]
    assert [(r["name"], r["state"], r["image"]) for r in rows][-1] == ("worker-02", "bad", "ubuntu-24.04")
    assert rows[-1]["networks"] == ""
    assert viewmodel.instances({"host": "x", "servers": []})["rows"] == []


def test_hypervisor_names_link_to_their_instances(client):
    html = client.get("/resources/?filter=compute").get_data(as_text=True)
    links = re.findall(r'<a class="cell-name" href="([^"]+)"', html)
    assert "/resources/hosts/compute-1/instances?filter=compute" in links
    assert "ceph-shared-pool</div>" in html  # no hypervisor, so no link

    page = create_app(mock=True).test_client().get("/resources/hosts/compute-3/instances")
    text = page.get_data(as_text=True)
    assert page.status_code == 200 and "<code>openstack server list --all-projects --host compute-3</code>" in text
    assert '<a href="/instance/?q=a1b2c3d4-1111-4aaa-8bbb-000000000001"' in text  # the instance tool's view
    assert 'data-copy="a1b2c3d4-1111-4aaa-8bbb-000000000001"' in text and "Could not read the name of 1 image" in text
    alone = client.get("/resources/hosts/compute-3/instances").get_data(as_text=True)
    assert "/instance/?q=" not in alone and ">web-01</td>" in alone  # instance tool disabled: plain names
    assert "No instances on compute-50." in client.get("/resources/hosts/compute-50/instances").get_data(as_text=True)
    assert client.get("/resources/hosts/bad%20host/instances").status_code == 404
    assert client.get("/resources/hosts/-x/instances").status_code == 404
    data = client.get("/resources/api/hosts/gpu-01/instances").get_json()
    assert data["host"] == "gpu-01" and len(data["servers"]) == 4


def test_host_instances_errors():
    class Broken(MockBackend):
        resets = 0

        def instances(self, host, **_):
            raise RuntimeError("nova is down")

        def reset(self):
            Broken.resets += 1

    c = create_app(backends={"resources": Broken()}, tools=["resources"]).test_client()
    r = c.get("/resources/hosts/compute-1/instances")
    assert r.status_code == 502 and "nova is down" in r.get_data(as_text=True) and Broken.resets == 1
    assert c.get("/resources/api/hosts/compute-1/instances").status_code == 502


def test_backend_lists_instances_with_image_names():
    pytest.importorskip("openstack")
    queries = []
    host = "OS-EXT-SRV-ATTR:host"
    servers = [{"id": "s1", "name": "a", "image": {"id": "i1"}, host: "hv1"},
               {"id": "s2", "name": "b", "image": {"id": "i2"}, host: "hv1"},
               {"id": "s3", "name": "c", "image": "", host: "hv1"},
               {"id": "s4", "name": "elsewhere", "image": {"id": "i3"}, host: "hv2"}]

    def list_servers(**query):
        queries.append(query)
        return servers

    def get_image(image_id):
        if image_id == "i2":
            raise RuntimeError("404 image gone")
        return NS(name="ubuntu")

    conn = NS(compute=NS(servers=list_servers), image=NS(get_image=get_image))
    backend = ResourceBackend(FakeClient(conn))
    listing = backend.instances("hv1")
    # Every server, from the shared servers dataset, filtered here by compute host.
    assert queries == [{"details": True, "all_projects": True}]
    assert [s["id"] for s in listing["servers"]] == ["s1", "s2", "s3"]
    assert listing["images"] == {"i1": "ubuntu", "i2": None} and listing["fetched_at"]
    assert listing["warnings"] == ["Could not read the name of 1 image(s), so their IDs are shown: 404 image gone"]
    assert [s["id"] for s in backend.instances("hv2")["servers"]] == ["s4"] and len(queries) == 1  # cached
    backend.instances("hv2", refresh=True)
    assert len(queries) == 2
