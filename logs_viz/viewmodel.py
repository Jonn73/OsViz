"""Turn a search result into rows for the template."""

import json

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


def timestamp(value):
    """An ISO timestamp with a space for the ``T``, easier to read in the table."""
    if not isinstance(value, str):
        return "" if value is None else str(value)
    return value.replace("T", " ", 1)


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
            "doc": json.dumps(h["source"], indent=2, sort_keys=True, default=str),
            "where": f"{h['index']} / {h['id']}",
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
