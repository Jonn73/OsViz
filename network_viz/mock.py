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

"""Demo data for the network command builder: projects and a few existing networks."""

import time

from osviz import mock_delay

PROJECTS = {
    "4f1c2a7e9b3d4e5f8a6b7c8d9e0f1a2b": "admin",
    "8a2b3c4d5e6f47a8b9c0d1e2f3a4b5c6": "web-frontend",
    "1b2c3d4e5f6a47b8c9d0e1f2a3b4c5d6": "batch-processing",
    "9c8b7a6f5e4d43c2b1a0f9e8d7c6b5a4": "data-science",
    "5e6f7a8b9c0d41e2f3a4b5c6d7e8f9a0": "ci-runners",
    "2d3e4f5a6b7c48d9e0f1a2b3c4d5e6f7": "monitoring",
}

EXISTING = {
    "networks": [
        {"id": "6c1d8f2e-3a4b-4c5d-9e6f-7a8b9c0d1e2f", "name": "vlan100",
         "provider:network_type": "vlan", "provider:physical_network": "physnet1", "provider:segmentation_id": 100,
         "port_security_enabled": True, "shared": False},
        {"id": "a3b4c5d6-e7f8-4a9b-8c0d-1e2f3a4b5c6d", "name": "vlan101",
         "provider:network_type": "vlan", "provider:physical_network": "physnet1", "provider:segmentation_id": 101,
         "port_security_enabled": False, "shared": False},
        {"id": "f0e1d2c3-b4a5-4968-8776-655443322110", "name": "private",
         "provider:network_type": "geneve", "provider:physical_network": None, "provider:segmentation_id": 3021},
    ],
    "subnets": [
        {"id": "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d", "name": "vlan100-subnet", "cidr": "10.100.0.0/24",
         "network_id": "6c1d8f2e-3a4b-4c5d-9e6f-7a8b9c0d1e2f", "gateway_ip": "10.100.0.1", "enable_dhcp": True,
         "dns_nameservers": ["10.0.0.53"], "allocation_pools": [{"start": "10.100.0.2", "end": "10.100.0.254"}],
         "ip_version": 4, "ipv6_address_mode": None},
        {"id": "1b2c3d4e-5f6a-4b7c-9d8e-0f1a2b3c4d5e", "name": "vlan101-subnet", "cidr": "10.101.0.0/23",
         "network_id": "a3b4c5d6-e7f8-4a9b-8c0d-1e2f3a4b5c6d", "gateway_ip": "10.101.1.254", "enable_dhcp": False,
         "dns_nameservers": [], "allocation_pools": [{"start": "10.101.0.10", "end": "10.101.1.200"}],
         "ip_version": 4, "ipv6_address_mode": None},
        {"id": "2c3d4e5f-6a7b-4c8d-8e9f-1a2b3c4d5e6f", "name": "private-subnet", "cidr": "192.168.0.0/24",
         "network_id": "f0e1d2c3-b4a5-4968-8776-655443322110"},
    ],
    # vlan100 is shared with web-frontend and batch-processing.
    "rbac": [
        {"id": "7d8e9f0a-1b2c-4d3e-8f4a-5b6c7d8e9f0a", "object_id": "6c1d8f2e-3a4b-4c5d-9e6f-7a8b9c0d1e2f",
         "target_tenant": "8a2b3c4d5e6f47a8b9c0d1e2f3a4b5c6"},
        {"id": "8e9f0a1b-2c3d-4e4f-9a5b-6c7d8e9f0a1b", "object_id": "6c1d8f2e-3a4b-4c5d-9e6f-7a8b9c0d1e2f",
         "target_tenant": "1b2c3d4e5f6a47b8c9d0e1f2a3b4c5d6"},
    ],
}


class MockBackend:
    def __init__(self):
        self.started = time.time()

    def projects(self, refresh=False):
        time.sleep(mock_delay())
        return {"projects": dict(PROJECTS), "fetched_at": time.time() if refresh else self.started, "warnings": []}

    def existing(self, refresh=False):
        return EXISTING

    def reset(self):
        pass
