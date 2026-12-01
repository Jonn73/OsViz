import re
import shlex

import pytest
from werkzeug.datastructures import MultiDict

from osviz import create_app
from osviz.settings import SettingsError, SettingsFile
from network_viz import commands
from network_viz.backend import NetworkBackend
from network_viz.mock import EXISTING, PROJECTS, MockBackend

from .conftest import FakeClient

WEB = "8a2b3c4d5e6f47a8b9c0d1e2f3a4b5c6"
BATCH = "1b2c3d4e5f6a47b8c9d0e1f2a3b4c5d6"
D = commands.Defaults(dns_servers=("10.0.0.53", "2001:db8::53"))


def form(**kw):
    args = MultiDict({"vlan": "", "prefix": "", "physnet": "physnet1", "dns": "", "dhcp": "1"})
    for key, value in kw.items():
        if isinstance(value, list):
            args.setlist(key, value)
        else:
            args[key] = value
    return commands.form_from(args, D)


def build(existing=None, projects=None, **kw):
    return commands.build(form(**kw), D, existing, projects)


# -- settings -------------------------------------------------------------------

def test_settings_file(tmp_path):
    path = tmp_path / "osviz.yaml"
    f = SettingsFile(str(path))
    assert f.load() == {} and f.section("networks") == {}  # missing: built-in defaults
    path.write_text("networks:\n  dns_servers: [10.0.0.53]\n")
    assert f.section("networks") == {"dns_servers": ["10.0.0.53"]}
    path.write_text("networks: [1, 2]\n")
    with pytest.raises(SettingsError, match="must be a mapping"):
        f.section("networks")
    path.write_text("- just a list\n")
    with pytest.raises(SettingsError, match="YAML mapping"):
        f.load()


def test_defaults_from_settings():
    d = commands.defaults({"dns_servers": ["10.0.0.53", "10.0.1.53"], "physical_networks": ["datacentre", "storage"],
                           "dhcp": False, "network_name": "provider-{vlan}"})
    assert d.dns_servers == ("10.0.0.53", "10.0.1.53")
    assert d.physical_network == "datacentre" and d.physical_networks == ("datacentre", "storage")
    assert d.dhcp is False and d.network_name == "provider-{vlan}"
    assert commands.defaults({}) == commands.Defaults(physical_networks=("physnet1",))
    assert commands.defaults({"dns_servers": "10.0.0.53, 10.0.1.53"}).dns_servers == ("10.0.0.53", "10.0.1.53")
    with pytest.raises(commands.DefaultsError, match="not an IP address"):
        commands.defaults({"dns_servers": ["dns.example.com"]})
    with pytest.raises(commands.DefaultsError, match="network_name"):
        commands.defaults({"network_name": "vlan{tag}"})
    with pytest.raises(commands.DefaultsError, match="true or false"):
        commands.defaults({"dhcp": "yes"})


def test_first_visit_gets_the_defaults():
    f = commands.form_from(MultiDict(), D)
    assert f["dns"] == "10.0.0.53, 2001:db8::53" and f["dhcp"] is True and f["physnet"] == "physnet1"
    # Once the form is submitted, an emptied DNS field stays empty.
    f = commands.form_from(MultiDict([("vlan", "5"), ("dns", ""), ("dhcp", "0")]), D)
    assert f["dns"] == "" and f["dhcp"] is False
    # The checkbox comes after its hidden "0", and the last value wins.
    assert commands.form_from(MultiDict([("vlan", "5"), ("dhcp", "0"), ("dhcp", "1")]), D)["dhcp"] is True


# -- commands -------------------------------------------------------------------

def test_commands_for_an_ipv4_network():
    r = build(vlan="200", prefix="10.200.0.0/24", dns="10.0.0.53, 2001:db8::53, 10.0.0.53",
              project=[WEB, BATCH], projects=PROJECTS)
    assert not r["missing"] and not r["errors"]
    texts = [c["text"] for c in r["commands"]]
    assert shlex.split(texts[0]) == [
        "openstack", "network", "create", "--provider-network-type", "vlan", "--provider-physical-network",
        "physnet1", "--provider-segment", "200", "--description", "VLAN 200 provider network (10.200.0.0/24)",
        "vlan200"]
    assert shlex.split(texts[1]) == [
        "openstack", "subnet", "create", "--network", "vlan200", "--subnet-range", "10.200.0.0/24",
        "--gateway", "10.200.0.1", "--allocation-pool", "start=10.200.0.2,end=10.200.0.254", "--dhcp",
        "--dns-nameserver", "10.0.0.53", "vlan200-subnet"]
    assert shlex.split(texts[2]) == [
        "openstack", "network", "rbac", "create", "--type", "network", "--action", "access_as_shared",
        "--target-project", WEB, "vlan200"]
    assert WEB in texts[2] and BATCH in texts[3] and len(texts) == 4
    assert "--share" not in " ".join(texts)  # shared with the chosen projects only
    assert any("2001:db8::53 is left out" in n for n in r["notes"])
    # The block to paste: every command, with the projects named in comments.
    assert r["script"].splitlines() == [texts[0], texts[1], "# Share with project web-frontend", texts[2],
                                        "# Share with project batch-processing", texts[3]]


def test_options():
    r = build(vlan="7", prefix="192.0.2.0/27", gateway="192.0.2.30", dhcp="0", name="my net", subnet_name="sub")
    net, subnet = (shlex.split(c["text"]) for c in r["commands"])
    assert net[-1] == "my net"
    assert subnet[subnet.index("--gateway") + 1] == "192.0.2.30" and "--no-dhcp" in subnet
    assert "--dns-nameserver" not in subnet and subnet[-1] == "sub" and subnet[4] == "my net"
    assert "only the admin project" in " ".join(r["notes"])
    r = build(vlan="7", prefix="192.0.2.0/27", gateway="none")
    assert "--gateway none" in r["commands"][1]["text"]
    assert "--disable-port-security" not in r["commands"][0]["text"]


def test_port_security():
    r = build(vlan="7", prefix="192.0.2.0/27", no_port_security=["0", "1"])
    net = shlex.split(r["commands"][0]["text"])
    assert "--disable-port-security" in net and net[-1] == "vlan7"
    assert "port security disabled" in r["commands"][0]["note"]
    assert any("no security groups" in n for n in r["notes"])
    assert "--disable-port-security" not in build(vlan="7", prefix="192.0.2.0/27",
                                                  no_port_security="0")["commands"][0]["text"]
    # The box's default comes from the settings, on a first visit only.
    d = commands.defaults({"disable_port_security": True})
    assert commands.form_from(MultiDict(), d)["no_port_security"] is True
    assert commands.form_from(MultiDict([("vlan", "7"), ("no_port_security", "0")]), d)["no_port_security"] is False
    with pytest.raises(commands.DefaultsError, match="disable_port_security"):
        commands.defaults({"disable_port_security": "yes"})


@pytest.mark.parametrize("fields,pool", [
    ({}, "start=10.0.0.2,end=10.0.0.254"),                                  # after the first-address gateway
    ({"gateway": "10.0.0.254"}, "start=10.0.0.1,end=10.0.0.253"),           # before a last-address gateway
    ({"gateway": "10.0.0.200"}, "start=10.0.0.1,end=10.0.0.199"),           # the larger side of one in the middle
    ({"gateway": "none"}, "start=10.0.0.1,end=10.0.0.254"),
    ({"pool_start": "10.0.0.100"}, "start=10.0.0.100,end=10.0.0.254"),      # only one end given
    ({"pool_start": "10.0.0.100", "pool_end": "10.0.0.150"}, "start=10.0.0.100,end=10.0.0.150"),
    ({"prefix": "2001:db8:5::/64"}, "start=2001:db8:5::2,end=2001:db8:5:0:ffff:ffff:ffff:ffff"),
])
def test_allocation_pool(fields, pool):
    r = build(**{"vlan": "10", "prefix": "10.0.0.0/24", **fields})
    subnet = shlex.split(r["commands"][1]["text"])
    assert subnet[subnet.index("--allocation-pool") + 1] == pool
    start, end = pool[6:].split(",end=")
    assert f"addresses {start} to {end}" in r["commands"][1]["note"]


@pytest.mark.parametrize("fields,message", [
    ({"pool_start": "10.0.1.5"}, "isn't in 10.0.0.0/24"),
    ({"pool_end": "10.0.0.255"}, "broadcast"),
    ({"pool_start": "10.0.0.0"}, "network"),
    ({"pool_start": "start"}, "IP address"),
    ({"pool_start": "10.0.0.50", "pool_end": "10.0.0.40"}, "starts (10.0.0.50) after it ends (10.0.0.40)"),
    ({"pool_start": "10.0.0.1"}, "gateway 10.0.0.1 is inside"),
])
def test_bad_allocation_pool(fields, message):
    r = build(**{"vlan": "10", "prefix": "10.0.0.0/24", **fields})
    assert message in r["errors"]["pool"] and not r["commands"]


def test_ipv6():
    r = build(vlan="300", prefix="2001:db8:300::/64", dhcp="0", dns="2001:db8::53")
    subnet = shlex.split(r["commands"][1]["text"])
    assert subnet[subnet.index("--ip-version") + 1] == "6"
    assert subnet[subnet.index("--ipv6-address-mode") + 1] == "slaac"
    assert subnet[subnet.index("--gateway") + 1] == "2001:db8:300::1"
    assert "router advertisements" in " ".join(r["notes"])
    r = build(vlan="300", prefix="2001:db8:300::/64")
    assert "--ipv6-address-mode dhcpv6-stateful" in r["commands"][1]["text"]
    assert "SLAAC" in build(vlan="300", prefix="2001:db8:300::/80", dhcp="0")["errors"]["prefix"]


@pytest.mark.parametrize("fields,key,message", [
    ({"vlan": "0"}, "vlan", "1 to 4094"),
    ({"vlan": "4095"}, "vlan", "1 to 4094"),
    ({"vlan": "ten"}, "vlan", "1 to 4094"),
    ({"prefix": "10.0.0.5/24"}, "prefix", "host bits set: the prefix is 10.0.0.0/24"),
    ({"prefix": "10.0.0.0"}, "prefix", "prefix length"),
    ({"prefix": "10.0.0.0/30"}, "prefix", "/29 or larger"),
    ({"prefix": "nonsense"}, "prefix", "address and length"),
    ({"gateway": "10.9.9.9"}, "gateway", "isn't in 10.0.0.0/24"),
    ({"gateway": "10.0.0.255"}, "gateway", "broadcast"),
    ({"gateway": "router"}, "gateway", "IP address"),
    ({"dns": "10.0.0.53 ns.example.com"}, "dns", "'ns.example.com'"),
    ({"physnet": "phys net"}, "physnet", "no spaces"),
])
def test_invalid_inputs(fields, key, message):
    values = {"vlan": "10", "prefix": "10.0.0.0/24", **fields}
    r = build(**values)
    assert message in r["errors"][key]
    assert r["commands"] == [] and r["script"] == ""


def test_nothing_until_the_required_fields_are_filled():
    r = build(physnet="")
    assert r["missing"] == ["VLAN tag", "IP prefix", "Physical network"] and not r["commands"]
    assert build(vlan="10")["missing"] == ["IP prefix"]


def test_unknown_projects():
    r = build(vlan="10", prefix="10.0.0.0/24", project=["nope"], projects=PROJECTS)
    assert "nope" in r["errors"]["projects"]
    # Without a project list (Keystone unreadable), IDs are taken as given.
    assert build(vlan="10", prefix="10.0.0.0/24", project=["abc"])["commands"][2]["text"].endswith("abc vlan10")


def test_clashes_with_existing_networks():
    r = build(EXISTING, vlan="101", prefix="10.101.1.0/24")
    text = " ".join(r["warnings"])
    assert "network called vlan101 already exists" in text
    assert "VLAN 101 on physnet1 is already network vlan101" in text
    assert "overlaps subnet vlan101-subnet (10.101.0.0/23)" in text
    assert r["commands"]  # warnings don't stop the commands
    assert build(EXISTING, vlan="101", prefix="10.250.0.0/24", physnet="physnet2", name="other")["warnings"] == []
    # Multi-segment networks are checked segment by segment.
    multi = {"networks": [{"id": "x", "name": "multi", "segments": [
        {"provider:network_type": "vlan", "provider:physical_network": "physnet1", "provider:segmentation_id": 55}]}],
        "subnets": []}
    assert "VLAN 55" in build(multi, vlan="55", prefix="10.0.0.0/24")["warnings"][0]


# -- pages ----------------------------------------------------------------------

@pytest.fixture
def client():
    return create_app(backends={"networks": MockBackend()}, tools=["networks"]).test_client()


def test_page(client, tmp_path, monkeypatch):
    path = tmp_path / "osviz.yaml"
    path.write_text("networks:\n  dns_servers: [10.0.0.53, 10.0.1.53]\n  physical_networks: [datacentre]\n")
    monkeypatch.setenv("OSVIZ_CONFIG", str(path))
    html = client.get("/networks/").get_data(as_text=True)
    assert "VLAN provider networks only" in html and "must already exist on the physical network" in html
    assert re.search(r'id="dns" name="dns"[^>]*value="10.0.0.53, 10.0.1.53"', html)  # pre-filled from the settings
    assert re.search(r'id="physnet" name="physnet"[^>]*value="datacentre"', html)
    assert 'name="dhcp" value="1" checked' in html
    assert 'name="no_port_security" value="1">' in html  # not ticked by default
    assert 'name="pool_start"' in html and 'name="pool_end"' in html
    assert html.count('name="project"') == len(PROJECTS)
    assert "Fill in VLAN tag, IP prefix to see the commands" in html
    assert "OpenStack data from" in html  # the project list's age


def test_page_with_values(client):
    html = client.get(f"/networks/?vlan=250&prefix=10.250.0.0/24&physnet=physnet1&dhcp=0&dhcp=1&dns=&project={WEB}"
                      ).get_data(as_text=True)
    assert "openstack network create --provider-network-type vlan" in html
    assert f'value="{WEB}" checked' in html
    assert 'class="copy" data-copy="openstack network create' in html  # copy buttons
    assert "Copy all" in html


def test_fragment_and_api(client):
    r = client.get("/networks/commands?vlan=100&prefix=10.100.0.0/24&physnet=physnet1&dhcp=1&dns=")
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and "<html" not in html
    assert "already exists" in html and "openstack subnet create" in html
    r = client.get("/networks/api/commands?vlan=250&prefix=10.250.0.0/24&physnet=physnet1&dhcp=0&dns=")
    data = r.get_json()
    assert r.status_code == 200 and len(data["commands"]) == 2 and "--no-dhcp" in data["commands"][1]
    r = client.get("/networks/api/commands?vlan=9999&prefix=10.250.0.0/24&physnet=physnet1")
    assert r.status_code == 400 and "vlan" in r.get_json()["errors"]


def test_bad_settings_fall_back(client, tmp_path, monkeypatch):
    path = tmp_path / "osviz.yaml"
    path.write_text("networks:\n  dns_servers: [not-an-ip]\n")
    monkeypatch.setenv("OSVIZ_CONFIG", str(path))
    html = client.get("/networks/").get_data(as_text=True)
    assert "built-in ones are used" in html and "not-an-ip" in html


def test_refresh_redirects(client):
    r = client.get("/networks/?vlan=5&refresh=1")
    assert r.status_code == 302 and r.headers["Location"] == "/networks/?vlan=5"


class _Failing:
    def projects(self, refresh=False):
        raise RuntimeError("keystone down")

    def existing(self, refresh=False):
        raise RuntimeError("neutron down")

    def reset(self):
        self.was_reset = True


def test_failures_become_warnings():
    backend = _Failing()
    c = create_app(backends={"networks": backend}, tools=["networks"]).test_client()
    r = c.get("/networks/?vlan=5&prefix=10.5.0.0/24&physnet=physnet1&dhcp=1&dns=&project=abc")
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and backend.was_reset
    assert "Projects couldn&#39;t be listed" in html and "keystone down" in html
    assert "aren&#39;t checked" in html and "neutron down" in html
    assert "--target-project abc" in html


# -- backend --------------------------------------------------------------------

class _Resource(dict):
    def to_dict(self, **kw):
        return dict(self)


class _Network:
    def __init__(self):
        self.calls = 0

    def networks(self):
        self.calls += 1
        return [_Resource(EXISTING["networks"][0], status="ACTIVE")]

    def subnets(self):
        return [_Resource(EXISTING["subnets"][0], ip_version=4)]


class _Conn:
    def __init__(self):
        self.network = _Network()


def test_backend_existing_is_cached():
    conn = _Conn()
    now = [0.0]
    b = NetworkBackend(FakeClient(conn), clock=lambda: now[0])
    first = b.existing()
    assert first["networks"][0]["provider:segmentation_id"] == 100 and "status" not in first["networks"][0]
    assert first["subnets"][0]["cidr"] == "10.100.0.0/24" and "ip_version" not in first["subnets"][0]
    b.existing()
    assert conn.network.calls == 1
    now[0] = 61
    b.existing()
    assert conn.network.calls == 2
    b.existing(refresh=True)
    assert conn.network.calls == 3
