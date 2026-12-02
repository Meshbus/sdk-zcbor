# SPDX-FileCopyrightText: FoBE Studio
# SPDX-License-Identifier: Apache-2.0

"""Export the bounded CDDL messages and command routes used by host clients."""

import re


def camel_identifier(label, language, *, upper=False):
    pattern = r"[A-Za-z][A-Za-z0-9]*(?:[-_][A-Za-z0-9]+)*"
    if not isinstance(label, str) or not re.fullmatch(pattern, label):
        raise ValueError(f"invalid {language} identifier source {label!r}")
    first, *rest = re.split("[-_]", label)
    initial = first[0].upper() if upper else first[0].lower()
    return initial + first[1:] + "".join(word[0].upper() + word[1:] for word in rest)


def require_unique(values):
    seen = set()
    for value in values:
        if value in seen:
            raise ValueError(f"identifiers or wire values collide: {value!r}")
        seen.add(value)


def rule_references(node):
    """Yield the rule names referenced by a projected node."""
    if isinstance(node, dict):
        if node.get("kind") == "ref":
            yield node["name"]
        else:
            for child in node.values():
                yield from rule_references(child)
    elif isinstance(node, list):
        for child in node:
            yield from rule_references(child)


def validate_client_references(types, language):
    """Reject missing references and cycles in a bounded client model."""
    active = set()
    visited = set()

    def visit(name):
        if name in active:
            raise ValueError(f"recursive {language} host rule {name!r}")
        if name not in types:
            raise ValueError(f"unknown {language} host reference {name!r}")
        if name in visited:
            return
        active.add(name)
        for reference in rule_references(types[name]):
            visit(reference)
        active.remove(name)
        visited.add(name)

    for name in types:
        visit(name)


def _number(value):
    # JSON exchange preserves bounds outside the exact JavaScript integer range.
    return str(value) if type(value) is int and abs(value) > (1 << 53) - 1 else value


def _bounded(kind, low, high, *, for_client):
    if not for_client:
        low, high = _number(low), _number(high)
    return {
        "kind": kind,
        **({"min": low} if low is not None else {}),
        **({"max": high} if high is not None else {}),
    }


def _label(name):
    return name.replace("-", "_") if name is not None else None


def _single_item(node):
    if node.key is not None or (node.min_qty, node.max_qty) != (1, 1):
        raise ValueError(f"client host rules and choices require one unkeyed item: {node.match_str}")


def _node(node, *, for_client):
    kind = node.type
    if node.tags or node.cbor or node.bits:
        raise ValueError(f"unsupported host CDDL control: {node.match_str}")
    if for_client and node.default is not None:
        raise ValueError(f"unsupported client CDDL .default: {node.match_str}")
    if kind == "OTHER":
        if for_client and node.modifiers.keys() - {"value", "key", "quantifier"}:
            raise ValueError(f"unsupported client CDDL reference control: {node.match_str}")
        return {"kind": "ref", "name": node.value}
    if kind in ("MAP", "LIST"):
        children = []
        for item in node.value:
            child = {"name": _label(item.label), "type": _node(item, for_client=for_client)}
            if kind == "MAP":
                if (
                    item.key is None
                    or item.key.type != "UINT"
                    or item.key.value is None
                    or child["name"] is None
                    or item.min_qty not in (0, 1)
                    or item.max_qty != 1
                    or (for_client and item.key.tags)
                ):
                    raise ValueError(f"unsupported host map member: {item.match_str}")
                child.update(key=item.key.value, optional=item.min_qty == 0)
            else:
                child.update(minCount=item.min_qty, maxCount=item.max_qty)
            children.append(child)
        return (
            {"kind": "map", "fields": children}
            if kind == "MAP"
            else {"kind": "array", "items": children}
        )
    if kind == "UNION":
        if for_client:
            if node.is_group_union:
                raise ValueError(f"unsupported client CDDL group choice: {node.match_str}")
            for item in node.value:
                _single_item(item)
        options = [
            {**_node(item, for_client=for_client), **({"name": _label(item.label)} if item.label else {})}
            for item in node.value
        ]
        if for_client and options and all("name" not in option for option in options):
            if all(option["kind"] == "bytes" and "max" in option for option in options):
                sizes = sorted({(option.get("min", 0), option["max"]) for option in options})
                return {
                    "kind": "bytes", "min": sizes[0][0], "max": max(high for _, high in sizes),
                    "sizes": sizes,
                }
            if all(option["kind"] == "literal" for option in options):
                values = sorted({option["value"] for option in options})
                return {"kind": "integer", "min": values[0], "max": values[-1], "values": values}
        return {"kind": "choice", "options": options}
    if kind == "ANY":
        return {"kind": "any"}
    if kind == "NIL" or node.value is not None:
        if for_client and type(node.value) is not int:
            raise ValueError(f"unsupported client CDDL literal of type {kind}: {node.match_str}")
        return {"kind": "literal", "value": node.value if for_client else _number(node.value)}
    if kind in ("INT", "UINT", "NINT"):
        if not node.min_value_inclusive or not node.max_value_inclusive:
            raise ValueError(f"unsupported exclusive host range: {node.match_str}")
        return _bounded("integer", node.min_value, node.max_value, for_client=for_client)
    if kind in ("BSTR", "TSTR"):
        return _bounded(
            "bytes" if kind == "BSTR" else "text", node.min_size, node.max_size, for_client=for_client
        )
    if kind == "BOOL":
        return {"kind": "boolean"}
    if kind == "FLOAT":
        if for_client:
            if node.min_value is not None or node.max_value is not None:
                raise ValueError(f"unsupported client CDDL float bounds: {node.match_str}")
            if (node.min_size, node.max_size) not in ((4, 4), (8, 8)):
                raise ValueError(f"client CDDL floats require exactly float32 or float64: {node.match_str}")
        return {"kind": "float", "width": 32 if node.max_size == 4 else 64}
    raise ValueError(f"unsupported host CDDL node {kind}: {node.match_str}")


def host_types(rules, entries, *, for_client=False):
    """Project reachable rules for JSON exchange or exact host client generation."""
    model = {}

    def visit(rule_name):
        if rule_name in model:
            return
        if rule_name not in rules:
            raise ValueError(f"unknown host CDDL rule: {rule_name}")
        rule = rules[rule_name]
        if for_client:
            _single_item(rule)
        model[rule_name] = node = _node(rule, for_client=for_client)
        for name in rule_references(node):
            visit(name)

    for rule_name in entries:
        visit(rule_name)
    return model
