"""Value formatting shared by the visualisers' view models."""

import json

FIRST = ("name", "id", "description")
BYTE_KEYS = frozenset({"bytes_in", "bytes_out"})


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
    """Key/value rows ``[{key, value, pre}]`` for a resource dict, identity fields first."""
    if not data:
        return []
    keys = [k for k in first if k in data]
    keys += sorted(k for k in data if k not in first and k not in skip)
    out = []
    for key in keys:
        text, pre = fmt(data[key], key)
        out.append({"key": key, "value": text, "pre": pre})
    return out
