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

"""Recognising bare metal (Ironic) instances, for the links to the bare metal tool.

Nova's Ironic driver reports each Ironic node as a hypervisor whose
``hypervisor_hostname`` is the node's UUID, so an instance on bare metal has
the node's UUID in ``OS-EXT-SRV-ATTR:hypervisor_hostname`` (admin only).
Libvirt hypervisors are named after their hosts, never a UUID.
"""

import re

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)


def is_ironic(hypervisor_type):
    """Whether a Nova hypervisor type is Ironic's."""
    return str(hypervisor_type or "").lower() == "ironic"


def node_of(server, hypervisor_type=None):
    """The Ironic node UUID an instance (a Nova server dict) runs on, or None if it isn't bare metal.

    ``hypervisor_type``, when known, settles it; otherwise a hypervisor host name that is
    a UUID means an Ironic node.
    """
    hostname = (server or {}).get("OS-EXT-SRV-ATTR:hypervisor_hostname")
    return node_from_hostname(hostname, hypervisor_type)


def node_from_hostname(hostname, hypervisor_type=None):
    """The Ironic node UUID for a hypervisor host name, or None."""
    if not hostname:
        return None
    if hypervisor_type is not None and not is_ironic(hypervisor_type):
        return None
    return str(hostname) if is_ironic(hypervisor_type) or UUID_RE.match(str(hostname)) else None
