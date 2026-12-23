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

"""Which hypervisors a flavour can land on, by Nova's AggregateInstanceExtraSpecsFilter.

A port of ``nova/scheduler/filters/aggregate_instance_extra_specs.py`` and
``nova/scheduler/filters/extra_specs_ops.py``:

* the flavour's extra specs scoped ``aggregate_instance_extra_specs:<key>``,
  and unscoped ones (no ``:``), are requirements; other scopes (``hw:``,
  ``resources:``, ``trait:``...) are ignored
* a host's metadata is every value of each key over all the aggregates it is
  in; a requirement passes if any value matches, and fails if the key is
  missing (so a host in no aggregate fails every requirement)
* a requirement can start with an operator: ``=`` (numeric at least),
  ``==``, ``!=``, ``>=``, ``<=`` (numeric), ``s==``, ``s!=``, ``s<``,
  ``s<=``, ``s>``, ``s>=`` (string), ``<in>`` (substring), ``<all-in>``,
  ``<or>``; otherwise the value must be equal

This only says what that filter allows: the scheduler also needs the filter
enabled, and applies others (capacity, availability zone, tenant isolation,
traits) that this doesn't model.
"""

import operator

SCOPE = "aggregate_instance_extra_specs"


def _num(op):
    return lambda x, y: op(float(x), float(y))


_OPS = {
    "=": _num(operator.ge),
    "<in>": lambda x, y: y in x,
    "<all-in>": lambda x, y: all(v in x for v in y),
    "==": _num(operator.eq),
    "!=": _num(operator.ne),
    ">=": _num(operator.ge),
    "<=": _num(operator.le),
    "s==": operator.eq,
    "s!=": operator.ne,
    "s<": operator.lt,
    "s<=": operator.le,
    "s>": operator.gt,
    "s>=": operator.ge,
}


def match(value, req):
    """Whether aggregate metadata ``value`` satisfies requirement ``req`` (Nova's extra_specs_ops.match)."""
    if req is None:
        return value is None
    words = req.split()
    op = method = None
    if words:
        op = words.pop(0)
        method = _OPS.get(op)
    if op != "<or>" and not method:
        return value == req
    if value is None:
        return False
    try:
        if op == "<or>":  # <or> v1 <or> v2 <or> v3
            while words:
                if words.pop(0) == value:
                    return True
                if not words:
                    break
                words.pop(0)  # the next <or>
            return False
        if words:
            return method(value, words) if op == "<all-in>" else method(value, words[0])
    except ValueError:  # a numeric operator on a non-number: Nova's scheduler would error; treat as no match
        return False
    return False


def requirements(extra_specs):
    """``{key: requirement}``: the extra specs the filter checks, keys without the scope."""
    out = {}
    for key, req in (extra_specs or {}).items():
        scope, sep, rest = key.partition(":")
        if not sep:
            out[key] = req
        elif scope == SCOPE and rest:
            out[rest] = req
    return out


def host_metadata(aggregates):
    """``{host: {key: {value: [aggregate names]}}}`` over every aggregate each host is in."""
    hosts = {}
    for agg in aggregates or []:
        for host in agg.get("hosts") or []:
            meta = hosts.setdefault(host, {})
            for key, value in (agg.get("metadata") or {}).items():
                meta.setdefault(key, {}).setdefault(value, []).append(agg.get("name") or str(agg.get("id")))
    return hosts


def check(reqs, metadata):
    """``(eligible, checks)`` for one host: each check is ``{key, requirement, ok, matched, aggregates}``."""
    checks = []
    for key, req in sorted(reqs.items()):
        values = metadata.get(key) or {}
        hit = next((v for v in values if match(v, req)), None)
        checks.append({"key": key, "requirement": req, "ok": hit is not None, "matched": hit,
                       "values": sorted(values), "aggregates": values.get(hit, []) if hit is not None else []})
    return all(c["ok"] for c in checks), checks
