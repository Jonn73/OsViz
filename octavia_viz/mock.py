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

"""Static demo data with the same shape as :class:`OpenStackBackend` output.

Enabled with ``OSVIZ_MOCK=1`` so the UI can be developed and checked
without access to an OpenStack cloud. Any address returns the same load
balancer, with that address as its VIP.
"""

import copy
import time

from osviz import mock_delay

_PROJECT = "9c1f0e4b6a2d4f0e8b1a3c5d7e9f1a2b"
_TS = "2026-10-01T09:30:00"


def _member(mid, name, address, port, op="ONLINE", weight=1, backup=False):
    return {
        "id": mid, "name": name, "address": address, "protocol_port": port,
        "weight": weight, "backup": backup, "admin_state_up": True,
        "subnet_id": "5b0c9a7e-2d1f-4e3c-9b8a-7f6e5d4c3b2a",
        "monitor_address": None, "monitor_port": None,
        "operating_status": op, "provisioning_status": "ACTIVE",
        "project_id": _PROJECT, "tags": [], "created_at": _TS, "updated_at": _TS,
    }


_SUBNET = "5b0c9a7e-2d1f-4e3c-9b8a-7f6e5d4c3b2a"
_NETWORK = "e1f2a3b4-c5d6-4e7f-8a9b-0c1d2e3f4a5b"


def _port(n, address, owner="compute:nova", device=None):
    return {
        "id": f"0e0e0e0e-0000-4000-8000-{n:012d}", "name": "", "status": "ACTIVE" if device else "DOWN",
        "network_id": _NETWORK, "mac_address": f"fa:16:3e:00:00:{n:02x}",
        "fixed_ips": [{"subnet_id": _SUBNET, "ip_address": address}],
        "device_owner": owner, "device_id": device or "",
        "binding:host_id": f"compute-{n % 3 + 1:02d}" if device else "",
        "security_groups": ["9a8b7c6d-0000-4000-8000-000000000001"],
        "admin_state_up": True, "project_id": _PROJECT,
    }


def _server(n, name, address, status="ACTIVE", power=1, flavor="m1.small", fault=None):
    host = f"compute-{n % 3 + 1:02d}"
    return {
        "id": f"5e5e5e5e-0000-4000-8000-{n:012d}", "name": name, "status": status,
        "OS-EXT-STS:vm_state": "active" if status == "ACTIVE" else "stopped",
        "OS-EXT-STS:power_state": power, "OS-EXT-STS:task_state": None,
        "OS-EXT-SRV-ATTR:host": host, "OS-EXT-SRV-ATTR:hypervisor_hostname": f"{host}.example.com",
        "OS-EXT-SRV-ATTR:instance_name": f"instance-{n:08x}",
        "OS-EXT-AZ:availability_zone": "nova",
        "flavor": {"original_name": flavor, "vcpus": 2, "ram": 4096, "disk": 20, "ephemeral": 0, "swap": 0},
        "image": {"id": "1c1c1c1c-0000-4000-8000-000000000001"},
        "addresses": {"web-net": [{"addr": address, "version": 4, "OS-EXT-IPS:type": "fixed",
                                   "OS-EXT-IPS-MAC:mac_addr": f"fa:16:3e:00:00:{n:02x}"}]},
        "security_groups": [{"name": "default"}, {"name": "web"}],
        "key_name": "ops", "tenant_id": _PROJECT, "user_id": "0a0a0a0a0a0a4a0a8a0a0a0a0a0a0a0a",
        "created": _TS, "updated": _TS, "OS-SRV-USG:launched_at": _TS,
        "metadata": {"role": name.split("-")[0]}, "tags": [], "locked": False,
        "os-extended-volumes:volumes_attached": [], "fault": fault,
    }


def _found(n, name, address, **server_kw):
    srv = _server(n, name, address, **server_kw)
    return {"ports": [_port(n, address, device=srv["id"])], "instances": [srv], "note": None, "error": None}


# Instance lookup results per member address.
_BACKENDS = {
    "10.0.1.11": _found(1, "web-01", "10.0.1.11"),
    "10.0.1.12": _found(2, "web-02", "10.0.1.12"),
    "10.0.1.13": _found(3, "web-03", "10.0.1.13", status="SHUTOFF", power=4),
    "10.0.2.21": _found(4, "api-01", "10.0.2.21", flavor="m1.medium"),
    "10.0.2.22": _found(5, "api-02", "10.0.2.22", flavor="m1.medium"),
    "10.0.2.99": {"ports": [], "instances": [], "error": None,
                  "note": "No Neutron port has 10.0.2.99 on the member's subnet. The member may be "
                          "outside OpenStack or in a project you can't see."},
    "10.0.3.5": {"ports": [_port(7, "10.0.3.5", owner="")], "instances": [], "error": None,
                 "note": "Port 0e0e0e0e-0000-4000-8000-000000000007 is not attached to an instance "
                         "(device_owner: none)."},
}

_TOPOLOGY = {
    "loadbalancer": {
        "id": "4f6a2c1e-8b3d-4e5f-a1b2-c3d4e5f6a7b8", "name": "web-prod-lb",
        "description": "Public entry point for the web tier",
        "vip_address": None, "vip_port_id": "c2d3e4f5-a6b7-4c8d-9e0f-1a2b3c4d5e6f",
        "vip_subnet_id": "5b0c9a7e-2d1f-4e3c-9b8a-7f6e5d4c3b2a",
        "vip_network_id": "e1f2a3b4-c5d6-4e7f-8a9b-0c1d2e3f4a5b",
        "vip_qos_policy_id": None, "additional_vips": [],
        "provider": "amphora", "flavor_id": None, "availability_zone": None,
        "admin_state_up": True, "operating_status": "DEGRADED",
        "provisioning_status": "ACTIVE", "project_id": _PROJECT, "tags": ["prod"],
        "created_at": _TS, "updated_at": _TS,
    },
    "stats": {"active_connections": 112, "bytes_in": 81_234_567,
              "bytes_out": 912_345_678, "request_errors": 14, "total_connections": 48_211},
    "floating_ips": [{
        "id": "a9b8c7d6-e5f4-4a3b-2c1d-0e9f8a7b6c5d", "floating_ip_address": "203.0.113.25",
        "fixed_ip_address": None, "port_id": "c2d3e4f5-a6b7-4c8d-9e0f-1a2b3c4d5e6f",
        "floating_network_id": "0f1e2d3c-4b5a-4968-8776-655443322110", "status": "ACTIVE",
    }],
    "amphorae": [
        {"id": "11111111-2222-4333-8444-555555555555", "role": "MASTER", "status": "ALLOCATED",
         "lb_network_ip": "172.24.0.11", "vrrp_ip": "10.0.0.201", "compute_id": "b1c2d3e4-0000-4000-8000-000000000001",
         "cert_expiration": "2027-09-30T09:30:00"},
        {"id": "66666666-7777-4888-9999-aaaaaaaaaaaa", "role": "BACKUP", "status": "ALLOCATED",
         "lb_network_ip": "172.24.0.12", "vrrp_ip": "10.0.0.202", "compute_id": "b1c2d3e4-0000-4000-8000-000000000002",
         "cert_expiration": "2027-09-30T09:30:00"},
    ],
    "listeners": [
        {
            "id": "aa11bb22-cc33-4d44-8e55-ff6677889900", "name": "http-80",
            "description": "Redirects to HTTPS except for /api",
            "protocol": "HTTP", "protocol_port": 80, "connection_limit": -1,
            "default_pool_id": "p0000001-0000-4000-8000-000000000001",
            "allowed_cidrs": None, "insert_headers": {"X-Forwarded-For": "true"},
            "timeout_client_data": 50000, "timeout_member_connect": 5000,
            "timeout_member_data": 50000, "timeout_tcp_inspect": 0,
            "admin_state_up": True, "operating_status": "ONLINE", "provisioning_status": "ACTIVE",
            "stats": {"active_connections": 7, "bytes_in": 1_234_567, "bytes_out": 9_876_543,
                      "request_errors": 0, "total_connections": 10_002},
            "l7policies": [{
                "id": "l7000001-0000-4000-8000-000000000001", "name": "api-to-api-pool",
                "action": "REDIRECT_TO_POOL", "position": 1,
                "redirect_pool_id": "p0000002-0000-4000-8000-000000000002",
                "redirect_url": None, "redirect_prefix": None,
                "admin_state_up": True, "operating_status": "ONLINE", "provisioning_status": "ACTIVE",
                "rules": [{"id": "r0000001-0000-4000-8000-000000000001", "type": "PATH",
                           "compare_type": "STARTS_WITH", "key": None, "value": "/api",
                           "invert": False, "operating_status": "ONLINE",
                           "provisioning_status": "ACTIVE"}],
            }],
        },
        {
            "id": "dd44ee55-ff66-4a77-8b88-cc99001122aa", "name": "https-443",
            "description": "", "protocol": "TERMINATED_HTTPS", "protocol_port": 443,
            "connection_limit": 10000,
            "default_pool_id": "p0000001-0000-4000-8000-000000000001",
            "default_tls_container_ref": "https://barbican.example.com/v1/containers/9f8e7d6c",
            "sni_container_refs": [], "tls_versions": ["TLSv1.2", "TLSv1.3"],
            "alpn_protocols": ["h2", "http/1.1"], "allowed_cidrs": None,
            "insert_headers": {"X-Forwarded-For": "true", "X-Forwarded-Proto": "true"},
            "admin_state_up": True, "operating_status": "ONLINE", "provisioning_status": "ACTIVE",
            "stats": {"active_connections": 105, "bytes_in": 79_999_999, "bytes_out": 902_469_135,
                      "request_errors": 14, "total_connections": 38_209},
            "l7policies": [],
        },
    ],
    "pools": [
        {
            "id": "p0000001-0000-4000-8000-000000000001", "name": "web-pool",
            "description": "Frontend web servers", "protocol": "HTTP",
            "lb_algorithm": "ROUND_ROBIN",
            "session_persistence": {"type": "HTTP_COOKIE", "cookie_name": None},
            "healthmonitor_id": "h0000001-0000-4000-8000-000000000001",
            "tls_enabled": False, "admin_state_up": True,
            "operating_status": "DEGRADED", "provisioning_status": "ACTIVE",
            "healthmonitor": {
                "id": "h0000001-0000-4000-8000-000000000001", "name": "web-http-check",
                "type": "HTTP", "delay": 5, "timeout": 3, "max_retries": 3, "max_retries_down": 3,
                "http_method": "GET", "url_path": "/healthz", "expected_codes": "200",
                "admin_state_up": True, "operating_status": "ONLINE", "provisioning_status": "ACTIVE",
            },
            "members": [
                _member("m0000001-0000-4000-8000-000000000001", "web-01", "10.0.1.11", 8080),
                _member("m0000002-0000-4000-8000-000000000002", "web-02", "10.0.1.12", 8080),
                _member("m0000003-0000-4000-8000-000000000003", "web-03", "10.0.1.13", 8080, op="ERROR"),
            ],
        },
        {
            "id": "p0000002-0000-4000-8000-000000000002", "name": "api-pool",
            "description": "", "protocol": "HTTP", "lb_algorithm": "LEAST_CONNECTIONS",
            "session_persistence": None,
            "healthmonitor_id": "h0000002-0000-4000-8000-000000000002",
            "tls_enabled": False, "admin_state_up": True,
            "operating_status": "ONLINE", "provisioning_status": "ACTIVE",
            "healthmonitor": {
                "id": "h0000002-0000-4000-8000-000000000002", "name": "",
                "type": "TCP", "delay": 10, "timeout": 5, "max_retries": 2, "max_retries_down": 2,
                "http_method": None, "url_path": None, "expected_codes": None,
                "admin_state_up": True, "operating_status": "ONLINE", "provisioning_status": "ACTIVE",
            },
            "members": [
                _member("m0000004-0000-4000-8000-000000000004", "api-01", "10.0.2.21", 9000, weight=10),
                _member("m0000005-0000-4000-8000-000000000005", "api-02", "10.0.2.22", 9000, weight=10),
                _member("m0000006-0000-4000-8000-000000000006", "api-dr", "10.0.2.99", 9000, backup=True),
            ],
        },
        {
            "id": "p0000003-0000-4000-8000-000000000003", "name": "legacy-pool",
            "description": "Not attached to a listener", "protocol": "TCP",
            "lb_algorithm": "SOURCE_IP", "session_persistence": None, "healthmonitor_id": None,
            "tls_enabled": False, "admin_state_up": True,
            "operating_status": "ONLINE", "provisioning_status": "PENDING_UPDATE",
            "healthmonitor": None,
            "members": [_member("m0000007-0000-4000-8000-000000000007", "", "10.0.3.5", 22,
                                op="NO_MONITOR")],
        },
    ],
    "warnings": [],
}


class MockBackend:
    def reset(self):
        pass

    def lookup(self, addresses):
        time.sleep(mock_delay())
        topo = copy.deepcopy(_TOPOLOGY)
        topo["loadbalancer"]["vip_address"] = addresses[0]
        topo["match"] = {"address": addresses[0], "via": "VIP address (demo data)"}
        for pool in topo["pools"]:
            for member in pool["members"]:
                member["backend"] = copy.deepcopy(_BACKENDS.get(member["address"]))
        return [topo]
