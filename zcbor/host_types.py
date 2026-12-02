# SPDX-FileCopyrightText: FoBE Studio
# SPDX-License-Identifier: Apache-2.0

"""Export the bounded CDDL messages and command routes used by host clients."""


def _number(value):
    # JSON exchange preserves bounds outside the exact JavaScript integer range.
    return str(value) if type(value) is int and abs(value) > (1 << 53) - 1 else value


def _bounded(kind, low, high):
    return {
        "kind": kind,
        **({"min": _number(low)} if low is not None else {}),
        **({"max": _number(high)} if high is not None else {}),
    }


def _label(name):
    return name.replace("-", "_") if name is not None else None


def _node(node):
    kind = node.type
    if node.tags or node.cbor or node.bits:
        raise ValueError(f"unsupported host CDDL control: {node.match_str}")
    if kind == "OTHER":
        return {"kind": "ref", "name": node.value}
    if kind in ("MAP", "LIST"):
        children = []
        for item in node.value:
            child = {"name": _label(item.label), "type": _node(item)}
            if kind == "MAP":
                if (
                    item.key is None
                    or item.key.type != "UINT"
                    or item.key.value is None
                    or child["name"] is None
                    or item.min_qty not in (0, 1)
                    or item.max_qty != 1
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
        return {
            "kind": "choice",
            "options": [
                {**_node(item), **({"name": _label(item.label)} if item.label else {})}
                for item in node.value
            ],
        }
    if kind == "NIL":
        return {"kind": "literal", "value": None}
    if kind == "ANY":
        return {"kind": "any"}
    if node.value is not None:
        return {"kind": "literal", "value": _number(node.value)}
    if kind in ("INT", "UINT", "NINT"):
        if not node.min_value_inclusive or not node.max_value_inclusive:
            raise ValueError(f"unsupported exclusive host range: {node.match_str}")
        return _bounded("integer", node.min_value, node.max_value)
    if kind in ("BSTR", "TSTR"):
        return _bounded("bytes" if kind == "BSTR" else "text", node.min_size, node.max_size)
    if kind == "BOOL":
        return {"kind": "boolean"}
    if kind == "FLOAT":
        return {"kind": "float", "width": 32 if node.max_size == 4 else 64}
    raise ValueError(f"unsupported host CDDL node {kind}: {node.match_str}")


def host_types(rules, entries):
    model = {}

    def visit(rule_name):
        if rule_name in model:
            return
        if rule_name not in rules:
            raise ValueError(f"unknown host CDDL rule: {rule_name}")
        model[rule_name] = node = _node(rules[rule_name])
        for name in refs(node):
            visit(name)

    def refs(node):
        if isinstance(node, dict):
            if node.get("kind") == "ref":
                yield node["name"]
            else:
                for child in node.values():
                    yield from refs(child)
        elif isinstance(node, list):
            for child in node:
                yield from refs(child)

    for rule_name in entries:
        visit(rule_name)
    return model
