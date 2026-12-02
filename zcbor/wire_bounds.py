# SPDX-FileCopyrightText: FoBE Studio
# SPDX-License-Identifier: Apache-2.0

"""Compute encoded and accepted-input size budgets for bounded CBOR payloads."""


class UnboundedPayload(ValueError):
    """The schema does not specify a finite maximum length."""


def _head_size(argument):
    """Preferred CBOR head size for an unsigned argument (also used for lengths)."""
    if argument < 24:
        return 1
    for width in (1, 2, 4, 8):
        if argument < 1 << (8 * width):
            return 1 + width
    raise ValueError(f"CBOR argument exceeds uint64: {argument}")


def payload_bound(node, rules, *, input_budget):
    # Generated C codecs pass tag numbers to zcbor_tag_put/expect as uint32_t.
    if any(tag > 0xFFFFFFFF for tag in node.tags):
        raise ValueError(f"CBOR tag exceeds uint32: {node}")
    tag_size = 9 * len(node.tags) if input_budget else sum(_head_size(tag) for tag in node.tags)
    return tag_size + _value_bound(node, rules, input_budget=input_budget)


def _value_bound(node, rules, *, input_budget):
    # Non-preferred integer and length arguments can occupy a full uint64.
    def head(argument):
        return 9 if input_budget else _head_size(argument)

    def bound(child):
        return payload_bound(child, rules, input_budget=input_budget)

    if node.cbor or node.bits:
        raise ValueError(f"unsupported CBOR size control: {node}")
    kind = node.type
    if kind == "OTHER":
        return bound(rules[node.value])
    if kind == "UNION":
        if any(child.max_qty != 1 for child in node.value):
            raise ValueError(f"unsupported repeated CBOR choice: {node}")
        return max(bound(child) for child in node.value)
    if kind in ("MAP", "LIST"):
        count = 0
        body = 0
        for child in node.value:
            if not isinstance(child.max_qty, int):
                raise UnboundedPayload(f"CBOR size needs a bounded repetition: {child}")
            item_size = bound(child)
            if kind == "MAP":
                if child.key is None:
                    raise ValueError(f"CBOR size needs a keyed map member: {child}")
                item_size += bound(child.key)
            count += child.max_qty
            body += child.max_qty * item_size
        # Cover both the definite-length head and indefinite start/break pair.
        return max(2, head(count)) + body
    if kind in ("BOOL", "NIL"):
        return 1
    if kind == "FLOAT":
        return 1 + (node.max_size or 8)
    if kind in ("BSTR", "TSTR"):
        length = node.max_size
        if node.value is not None:
            value = node.value
            length = len(value.encode("utf-8") if isinstance(value, str) else value)
        if not isinstance(length, int):
            raise UnboundedPayload(f"CBOR size needs a bounded string: {node}")
        return head(length) + length
    if kind in ("INT", "UINT", "NINT"):
        if node.value is not None:
            low = high = node.value
        else:
            low = 0 if kind == "UINT" else -(1 << 64)
            high = -1 if kind == "NINT" else (1 << 64) - 1
            if node.min_value is not None:
                low = node.min_value + (0 if node.min_value_inclusive else 1)
            if node.max_value is not None:
                high = node.max_value - (0 if node.max_value_inclusive else 1)
        # CBOR stores a negative integer n as the unsigned argument -1 - n.
        return head(max(-1 - low, high))
    raise ValueError(f"unsupported CBOR size for {kind}: {node}")
