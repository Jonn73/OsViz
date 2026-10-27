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


def build(result):
    rows = []
    for h in result["hits"]:
        host = h["host"]
        if isinstance(host, list):
            host = ", ".join(map(str, host))
        rows.append({
            "time": timestamp(h["timestamp"]),
            "host": "" if host is None else str(host),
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
