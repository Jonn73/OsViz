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

"""Turn a search result into rows for the template."""

import datetime
import re

from .backend import MARK_END, MARK_START


def segments(highlighted):
    """``[{"text", "mark"}]`` from a message with matches between the highlight tags.

    The template escapes each piece, so OpenSearch never supplies markup.
    """
    out, mark = [], False
    for part in highlighted.replace(MARK_END, MARK_START).split(MARK_START):
        if part:
            out.append({"text": part, "mark": mark})
        mark = not mark
    return out


ISO = re.compile(r"(\d{4}-\d\d-\d\d)[T ](\d\d:\d\d:\d\d)(?:[.,]\d+)?(Z|[+-]\d\d:?\d\d)?$")


def timestamp(value):
    """``YYYY-MM-DD HH:MM:SS`` in UTC (fractions dropped), from ISO 8601 or epoch milliseconds."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        t = datetime.datetime.fromtimestamp(value / 1000, datetime.timezone.utc)
        return t.strftime("%Y-%m-%d %H:%M:%S")
    m = ISO.match(value.strip()) if isinstance(value, str) else None
    if not m:
        return "" if value is None else str(value)
    date, clock, zone = m.groups()
    if zone in (None, "Z", "+00:00", "+0000", "-00:00"):
        return f"{date} {clock}"
    t = datetime.datetime.fromisoformat(f"{date}T{clock}{zone[:3]}:{zone[-2:]}")
    return t.astimezone(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def text(value):
    """A field's value as text (a list joined with commas)."""
    if isinstance(value, list):
        return ", ".join(map(str, value))
    return "" if value is None else str(value)


def build(result):
    rows = []
    for h in result["hits"]:
        rows.append({
            "time": timestamp(h["timestamp"]),
            "host": text(h["host"]),
            "program": text(h.get("program")),
            "segments": segments(h["highlight"]) if h["highlight"] else [{"text": h["message"], "mark": False}],
        })
    total = result["total"]
    return {
        "rows": rows,
        "total": total,
        "total_text": f"{total:,}{'+' if result['total_relation'] == 'gte' else ''}",
        "truncated": len(rows) < total,
        "took": result.get("took"),
        "warnings": result.get("warnings") or [],
    }
