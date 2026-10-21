import re
from collections import Counter
from types import SimpleNamespace as NS

import pytest

from aggregate_viz import viewmodel
from aggregate_viz.mock import MockBackend
from osviz import create_app

from .conftest import FakeClient


@pytest.fixture
def view():
    return viewmodel.build(MockBackend().inventory())


@pytest.fixture
def client():
    return create_app(backends={"aggregates": MockBackend()}, tools=["aggregates"]).test_client()


def _group(view, name):
    return next(g for g in view["groups"] if g["name"] == name)


def test_groups_sorted_with_unassigned_last(view):
    assert [g["name"] for g in view["groups"]] == [
        "gpu-a100", "maintenance", "new-rack-b", "ssd-hosts", "unassigned"]
    assert view["groups"][-1]["synthetic"] is True


def test_unassigned_holds_hypervisors_in_no_aggregate(view):
    names = [r["host"] for r in _group(view, "unassigned")["hypervisors"]]
    assert names == ["compute-07", "compute-08"]
    assert view["totals"] == {"aggregates": 4, "hypervisors": 7, "unassigned": 2, "down": 1, "disabled": 1}


def test_host_in_two_aggregates(view):
    ssd = {r["host"]: r for r in _group(view, "ssd-hosts")["hypervisors"]}
    maint = {r["host"]: r for r in _group(view, "maintenance")["hypervisors"]}
    assert ssd["compute-03"]["other_aggregates"] == ["maintenance"]
    assert maint["compute-03"]["other_aggregates"] == ["ssd-hosts"]
    assert ssd["compute-03"]["dom_id"] != maint["compute-03"]["dom_id"]
    assert ssd["compute-03"]["status_class"] == "warn"
    assert ssd["compute-03"]["disabled_reason"].startswith("Memory DIMM")


def test_missing_host_and_empty_aggregate(view):
    gpu = _group(view, "gpu-a100")
    assert [m["host"] for m in gpu["missing_hosts"]] == ["gpu-99"]
    assert gpu["status_class"] == "bad"  # gpu-02 is down
    assert gpu["up"] == 1 and gpu["hypervisor_count"] == 2
    empty = _group(view, "new-rack-b")
    assert empty["hypervisors"] == [] and empty["host_count"] == 0 and empty["status_class"] == "info"


def test_usage_bars(view):
    ssd = _group(view, "ssd-hosts")
    assert ssd["vcpu"] == {"text": "78 / 192 (41%)", "pct": 41, "level": "ok"}
    c08 = _group(view, "unassigned")["hypervisors"][1]
    assert c08["host"] == "compute-08" and c08["ram"]["level"] == "bad" and c08["disk"]["level"] == "bad"
    c01 = ssd["hypervisors"][0]
    assert c01["host"] == "compute-01" and c01["ram"] == {"text": "470 / 512 GiB (92%)", "pct": 92,
                                                          "level": "warn"}
    assert viewmodel.usage(5, 0) == {"text": "n/a", "pct": 0, "level": "info"}
    assert viewmodel.usage(None, 10) is None
    assert viewmodel.usage(3584, 16384, " GiB", 1024)["text"] == "3.5 / 16.0 GiB (22%)"


def test_newer_nova_without_usage_figures():
    inv = MockBackend().inventory()
    for hv in inv["hypervisors"]:
        for key in ("vcpus", "vcpus_used", "memory_mb", "memory_mb_used", "local_gb", "local_gb_used",
                    "running_vms"):
            hv[key] = None
    view = viewmodel.build(inv)
    assert view["usage_known"] is False
    ssd = _group(view, "ssd-hosts")
    assert ssd["vcpu"] is None
    assert ssd["hypervisors"][0]["vms"] == 12  # counted from the server list instead


def test_page_renders(client):
    r = client.get("/aggregates/")
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert html.count('class="agg-card') == 5
    # 8 placements (3 ssd + 1 maintenance + 2 gpu + 2 unassigned; compute-03 twice) + 1 missing host
    assert html.count('class="hv-row st-') == 8 + 1
    ids = re.findall(r'\bid="([^"]+)"', html)
    assert [i for i, n in Counter(ids).items() if n > 1] == []
    assert "no hypervisor record" in html and "gpu-99" in html
    assert "Memory DIMM replacement" in html


def test_api_and_error(client):
    assert client.get("/aggregates/api/inventory").get_json()["microversion"] == "2.87"

    class Broken(MockBackend):
        def inventory(self):
            raise PermissionError("Policy doesn't allow os_compute_api:os-aggregates:index")

    r = create_app(backends={"aggregates": Broken()}, tools=["aggregates"]).test_client().get("/aggregates/")
    assert r.status_code == 502
    assert "os-aggregates:index" in r.get_data(as_text=True)


class _Res:
    def __init__(self, **kw):
        self.kw = kw

    def to_dict(self, **_):
        return self.kw


def _backend(microversion, services_exc=None):
    pytest.importorskip("openstack")
    from aggregate_viz.backend import AggregateBackend

    calls = {}

    def hypervisors(**query):
        calls["hypervisors"] = query
        return [_Res(id="h1", hypervisor_hostname="c1", service={"host": "c1"})]

    def services(**query):
        calls["services"] = query
        if services_exc:
            raise services_exc
        return [_Res(host="c1", zone="nova")]

    b = AggregateBackend(FakeClient(NS(compute=NS(aggregates=lambda: [_Res(id=1, name="a", hosts=["c1"])],
                                                  hypervisors=hypervisors, services=services))))
    b.hypervisor_microversion = lambda: microversion
    return b, calls


def test_backend_requests_usage_microversion():
    b, calls = _backend("2.87")
    inv = b.inventory()
    assert calls["hypervisors"] == {"details": True, "microversion": "2.87", "with_servers": True}
    assert calls["services"] == {"binary": "nova-compute"}
    assert inv["aggregates"][0]["name"] == "a" and inv["warnings"] == []


def test_backend_old_nova_skips_with_servers():
    b, calls = _backend("2.40")
    b.inventory()
    assert calls["hypervisors"] == {"details": True, "microversion": "2.40"}


def test_backend_services_failure_is_a_warning():
    b, _ = _backend("2.87", services_exc=PermissionError("403"))
    inv = b.inventory()
    assert inv["services"] == [] and "Compute services unavailable" in inv["warnings"][0]
