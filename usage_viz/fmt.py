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

"""Display formatting for the usage pages (ported from hypervisor_usage.py)."""

import datetime

DASH = "–"


def num(value) -> str:
    return DASH if value is None else f"{value:,}"


def ram(mb) -> str:
    if mb is None:
        return DASH
    if mb >= 1024 and mb % 1024 == 0:
        return f"{mb // 1024:,} GiB"
    return f"{mb:,} MiB"


def disk(gb) -> str:
    return DASH if gb is None else f"{gb:,} GB"


def limit(value: float) -> str:
    return f"{value:,.0f}" if value == int(value) else f"{value:,.1f}"


def launched(value) -> str:
    """Nova's launched_at ("2024-05-01T12:34:56.000000", UTC) as "2024-05-01 12:34 UTC"."""
    if not value:
        return DASH
    try:
        when = datetime.datetime.fromisoformat(value)
    except ValueError:
        return value
    return when.strftime("%Y-%m-%d %H:%M") + " UTC"


def specs(f) -> str:
    vcpus = f"{DASH} vCPUs" if f.vcpus is None else f"{f.vcpus:,} vCPU{'s' if f.vcpus != 1 else ''}"
    return f"{vcpus} · {ram(f.ram_mb)} RAM · {disk(f.disk_gb)} disk"


def age(seconds: float) -> str:
    minutes = max(seconds, 0) / 60
    if minutes < 1:
        return "just now"
    if minutes < 120:
        return f"{minutes:.0f} min ago"
    if minutes < 48 * 60:
        return f"{minutes / 60:.0f} hours ago"
    return f"{minutes / 1440:.0f} days ago"


def collected(ts: float) -> str:
    return datetime.datetime.fromtimestamp(ts).astimezone().strftime("%Y-%m-%d %H:%M %Z")
