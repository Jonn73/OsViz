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

"""Value formatting shared by the visualisers' view models."""

import json
import shlex

FIRST = ("name", "id", "description")
BYTE_KEYS = frozenset({"bytes_in", "bytes_out"})
# Fields besides ``id`` and ``*_id`` whose value gets a copy button in rows().
COPY_FIELDS = frozenset({"uuid", "host", "hypervisor_hostname", "binding:host_id", "compute_host",
                         "OS-EXT-SRV-ATTR:host", "OS-EXT-SRV-ATTR:hypervisor_hostname"})


def identifier(value):
    """``value`` as text if it is one token (an ID or host name) worth copying, else None."""
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, str) and value and not any(c.isspace() for c in value):
        return value
    return None


def copyable(key):
    """Whether a raw API field holds an identifier: ``id``, ``*_id`` or one of COPY_FIELDS."""
    return key == "id" or key.endswith("_id") or key in COPY_FIELDS


def cli(*args):
    """The ``openstack`` command line for ``args`` (shell-quoted), or None if an argument is missing."""
    if any(a in (None, "") for a in args):
        return None
    return "openstack " + " ".join(shlex.quote(str(a)) for a in args)


def csv_cell(value):
    """A CSV cell; lists joined with spaces, and a leading = + - @ neutralised so spreadsheets don't run it."""
    if isinstance(value, (list, tuple)):
        value = " ".join(str(v) for v in value)
    value = "" if value is None else str(value)
    return "'" + value if value[:1] in ("=", "+", "-", "@", "\t", "\r") else value


def human_bytes(n):
    size = float(n)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if size < 1024 or unit == "TiB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024


def fmt(value, key=None):
    """Return ``(text, preformatted)`` for display."""
    if value is None or value == "":
        return "—", False
    if isinstance(value, bool):
        return ("true" if value else "false"), False
    if key in BYTE_KEYS and isinstance(value, int):
        return f"{human_bytes(value)} ({value:,})", False
    if isinstance(value, int):
        return f"{value:,}" if abs(value) >= 10000 else str(value), False
    if isinstance(value, (list, dict)):
        if not value:
            return "[]" if isinstance(value, list) else "{}", False
        if isinstance(value, list) and all(isinstance(v, (str, int, float)) for v in value):
            return ", ".join(str(v) for v in value), False
        return json.dumps(value, indent=2, sort_keys=True), True
    return str(value), False


def rows(data, skip=frozenset(), first=FIRST):
    """Key/value rows ``[{key, value, pre, copy_text}]`` for a resource dict, identity fields first.

    ``copy_text`` is the value of an identifier field (see :func:`copyable`), for a copy button.
    """
    if not data:
        return []
    keys = [k for k in first if k in data]
    keys += sorted(k for k in data if k not in first and k not in skip)
    out = []
    for key in keys:
        text, pre = fmt(data[key], key)
        out.append({"key": key, "value": text, "pre": pre,
                    "copy_text": identifier(data[key]) if copyable(key) else None})
    return out
