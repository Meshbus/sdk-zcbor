# SPDX-FileCopyrightText: FoBE Studio
# SPDX-License-Identifier: Apache-2.0

"""Render typed TypeScript codecs for the bounded host CDDL model."""

import json
import re
from functools import cache
from pathlib import Path

if __package__:
    from .host_types import camel_identifier, require_unique
else:
    from host_types import camel_identifier, require_unique


_SAFE_INTEGER = (1 << 53) - 1
_WIRE_INTEGER = (1 << 64) - 1
_FLOAT_PRECISION = {32: '"single"', 64: '"double"'}
_RESERVED_IDENTIFIERS = set("""
    await break case catch class const continue debugger default delete do else enum
    export extends false finally for function if implements import in instanceof
    interface let new null package private protected public return static super
    switch this throw true try typeof var void while with yield
""".split())


def _identifier(label, upper=False):
    return camel_identifier(label, "TypeScript", upper=upper)


def _tuple_label(label, index):
    if label is None:
        return f"item{index}"
    identifier = _identifier(label)
    return f"_{identifier}" if identifier in _RESERVED_IDENTIFIERS else identifier


def _integer(value):
    if type(value) is int or (isinstance(value, str) and re.fullmatch(r"-?\d+", value)):
        number = int(value)
        if -_WIRE_INTEGER - 1 <= number <= _WIRE_INTEGER:
            return number
    raise ValueError(f"unsupported CBOR integer {value!r}")


def _integer_range(node):
    low, high = _integer(node.get("min")), _integer(node.get("max"))
    if low > high:
        raise ValueError(f"invalid integer range {low}..{high}")
    return low, high


def _literal(value):
    return str(value) if abs(value) <= _SAFE_INTEGER else f"{value}n"


def _uses_bigint(node):
    return max(map(abs, _integer_range(node))) > _SAFE_INTEGER


def _length(low, high):
    if not (type(low) is int and type(high) is int and 0 <= low <= high <= 0x7fffffff):
        raise ValueError(f"unsupported length range {low}..{high}")
    return low, high


def _fixed(items):
    return all((item["minCount"], item["maxCount"]) == (1, 1) for item in items)


def _repeat(items):
    if len(items) != 1:
        raise ValueError("a repeated array must have one bounded item rule")
    item = items[0]
    return item["type"], _length(item["minCount"], item["maxCount"])


def _keys(fields):
    keys = [_integer(field["key"]) for field in fields]
    if any(key < 0 for key in keys):
        raise ValueError("expected unsigned integer map keys")
    require_unique(keys)
    return keys


class _Renderer:
    def __init__(self, types, runtime):
        self.types = types
        self.names = {rule: _identifier(rule, upper=True) for rule in types}
        runtime_names = re.findall(r"^(?:export )?(?:class|const|function) (\w+)", runtime, re.MULTILINE)
        implicit_names = [
            "Array", "BigInt", "Boolean", "CBOR", "Error", "Map", "Math", "Number", "Object",
            "ReadonlyArray", "ReadonlyMap", "String", "Symbol", "TextDecoder", "TextEncoder", "Uint8Array",
            "FloatPrecision",
            "CborArray", "CborByteString", "CborFloat", "CborItem", "CborMap", "CborNint",
            "CborSimple", "CborTextString", "CborUint",
        ]
        generated_names = [
            symbol for name in self.names.values()
            for symbol in (name, f"read{name}", f"write{name}", f"{name}CBOR")
        ]
        require_unique(runtime_names + implicit_names + generated_names)
        self.active = set()
        self.measure_rule = cache(self.measure_rule)

    def measure_rule(self, rule):
        if rule in self.active:
            raise ValueError(f"recursive TypeScript host rule {rule!r}")
        if rule not in self.types:
            raise ValueError(f"unknown TypeScript host rule {rule!r}")
        self.active.add(rule)
        try:
            return self.measure(self.types[rule])
        finally:
            self.active.remove(rule)

    def measure(self, node):
        # Include a full eight-byte CBOR argument for each head. Indefinite
        # containers use one byte for the head and one for the terminating break.
        match node["kind"]:
            case "ref":
                return self.measure_rule(node["name"])
            case "integer" | "literal" | "boolean" | "float":
                return 9, 0
            case "bytes" | "text":
                return 9 + _length(node.get("min", 0), node.get("max"))[1], 0
            case "map":
                children = [self.measure(field["type"]) for field in node["fields"]]
                return 9 + sum(9 + size for size, _ in children), 1 + max((d for _, d in children), default=0)
            case "array":
                items = node["items"]
                if _fixed(items):
                    children = [self.measure(item["type"]) for item in items]
                    return 9 + sum(size for size, _ in children), 1 + max((d for _, d in children), default=0)
                member, (_, count) = _repeat(items)
                size, depth = self.measure(member)
                return 9 + count * size, 1 + depth
            case "choice" if node["options"]:
                children = [self.measure(option) for option in node["options"]]
                return max(size for size, _ in children), max(depth for _, depth in children)
            case kind:
                raise ValueError(f"unsupported TypeScript value kind {kind!r}")

    def value_type(self, node):
        match node["kind"]:
            case "ref":
                return self.names[node["name"]]
            case "integer":
                if "values" in node:
                    return " | ".join(self.integer_choices(node))
                return "bigint" if _uses_bigint(node) else "number"
            case "literal":
                return _literal(_integer(node["value"]))
            case "boolean":
                return "boolean"
            case "bytes":
                return "Uint8Array"
            case "text":
                return "string"
            case "float" if node["width"] in _FLOAT_PRECISION:
                return "number"
            case "array":
                items = node["items"]
                if _fixed(items):
                    names = [_tuple_label(item["name"], index) for index, item in enumerate(items)]
                    require_unique(names)
                    return "readonly [" + ", ".join(
                        f"{name}: {self.value_type(item['type'])}" for name, item in zip(names, items)
                    ) + "]"
                member, _ = _repeat(items)
                return f"ReadonlyArray<{self.value_type(member)}>"
            case kind:
                raise ValueError(f"unsupported TypeScript value kind {kind!r}")

    def read(self, node, item):
        match node["kind"]:
            case "ref":
                return f"read{self.names[node['name']]}({item})"
            case "integer":
                low, high = _integer_range(node)
                value = f"checkedInteger(readInteger({item}), {low}n, {high}n)"
                if not _uses_bigint(node):
                    value = f"Number({value})"
                return self.constrained_integer(node, value)
            case "literal":
                return f"readLiteral({item}, {self.value_type(node)})"
            case "boolean":
                return f"readBoolean({item})"
            case "bytes" | "text":
                low, high = _length(node.get("min", 0), node.get("max"))
                sizes = f", {json.dumps(node['sizes'])}" if "sizes" in node else ""
                return f"read{node['kind'].title()}({item}, {low}, {high}{sizes})"
            case "float":
                return f"readFloat({item}, {_FLOAT_PRECISION[node['width']]})"
            case "array":
                if _fixed(node["items"]):
                    raise ValueError("inline fixed arrays require a named rule")
                member, (low, high) = _repeat(node["items"])
                return f"readArray({item}, {low}, {high}).map(element => {self.read(member, 'element')})"
            case kind:
                raise ValueError(f"unsupported TypeScript field kind {kind!r}")

    def write(self, node, value):
        match node["kind"]:
            case "ref":
                return f"write{self.names[node['name']]}({value})"
            case "integer":
                low, high = _integer_range(node)
                method = "writeBigInt" if _uses_bigint(node) else "writeNumber"
                return f"{method}({self.constrained_integer(node, value)}, {low}n, {high}n)"
            case "literal":
                return f"writeLiteral({value}, {self.value_type(node)})"
            case "boolean":
                return f"writeBoolean({value})"
            case "bytes" | "text":
                low, high = _length(node.get("min", 0), node.get("max"))
                sizes = f", {json.dumps(node['sizes'])}" if "sizes" in node else ""
                return f"write{node['kind'].title()}({value}, {low}, {high}{sizes})"
            case "float":
                return f"writeFloat({value}, {_FLOAT_PRECISION[node['width']]})"
            case "array":
                if _fixed(node["items"]):
                    raise ValueError("inline fixed arrays require a named rule")
                member, (low, high) = _repeat(node["items"])
                return f"writeArray({value}, {low}, {high}, element => {self.write(member, 'element')})"
            case kind:
                raise ValueError(f"unsupported TypeScript field kind {kind!r}")

    @staticmethod
    def integer_choices(node):
        suffix = "n" if _uses_bigint(node) else ""
        return [f"{value}{suffix}" for value in node["values"]]

    def constrained_integer(self, node, value):
        if "values" in node:
            choices = ", ".join(self.integer_choices(node))
            return f"checkedChoice({value}, [{choices}])"
        return value

    def map(self, name, fields):
        keys = _keys(fields)
        properties = [_identifier(field["name"]) for field in fields]
        require_unique(properties)
        declaration = [f"export interface {name} {{"]
        for prop, field in zip(properties, fields):
            optional = "?" if field["optional"] else ""
            declaration.append(f"    readonly {prop}{optional}: {self.value_type(field['type'])};")
        declaration.append("}")

        key_list = ", ".join(f"{key}n" for key in keys)
        map_read = f"readMap(item, [{key_list}])"
        read = [f"const fields = {map_read};"] if fields else [f"{map_read};"]
        optional_fields = [
            (index, key) for index, (key, field) in enumerate(zip(keys, fields)) if field["optional"]
        ]
        read.extend(f"const field{index} = fields.get({key}n);" for index, key in optional_fields)
        read.append("return {")
        for index, (key, prop, field) in enumerate(zip(keys, properties, fields)):
            kind = field["type"]
            if field["optional"]:
                value = self.read(kind, f"field{index}")
                read.append(f"    ...(field{index} === undefined ? {{}} : {{ {prop}: {value} }}),")
            else:
                read.append(f"    {prop}: {self.read(kind, f'readRequired(fields, {key}n)')},")
        read.append("};")

        known = json.dumps(properties)
        required = json.dumps([prop for prop, field in zip(properties, fields) if not field["optional"]])
        write = [
            f"checkObject(value, {known}, {required});",
            "const fields: [CborItem, CborItem][] = [];",
        ]
        for key, prop, field in sorted(zip(keys, properties, fields)):
            kind = field["type"]
            if field["optional"]:
                write.extend([
                    f"if (hasModelProperty(value, {json.dumps(prop)})) {{",
                    f"    const member = value.{prop};",
                    "    if (member !== undefined) {",
                    f"        fields.push([new CborUint({key}n), {self.write(kind, 'member')}]);",
                    "    }",
                    "}",
                ])
            else:
                write.append(f"fields.push([new CborUint({key}n), {self.write(kind, f'value.{prop}')}]);")
        write.append("return new CborMap(fields);")
        return declaration, read, write

    def tuple(self, name, node):
        items = node["items"]
        count = len(items)
        declaration = [f"export type {name} = {self.value_type(node)};"]
        array_read = f"readArray(item, {count}, {count})"
        read = [f"const items = {array_read};"] if items else [f"{array_read};"]
        read.append("return [")
        write = [f"checkArray(value, {count}, {count});", "return new CborArray(["]
        for index, item in enumerate(items):
            kind = item["type"]
            read.append(f"    {self.read(kind, f'readItem(items, {index})')},")
            write.append(f"    {self.write(kind, f'value[{index}]')},")
        return declaration, read + ["];"], write + ["]);"]

    def enumeration(self, name, options):
        members = [_identifier(option.get("name"), upper=True) for option in options]
        values = [_integer(option["value"]) for option in options]
        if any(abs(value) > _SAFE_INTEGER for value in values):
            raise ValueError("numeric enum values must be exactly representable as numbers")
        require_unique(members)
        require_unique(values)
        declaration = [f"export enum {name} {{"]
        read = ["switch (readInteger(item)) {"]
        write = ["switch (value) {"]
        for member, value in zip(members, values):
            declaration.append(f"    {member} = {value},")
            read.append(f"    case {value}n: return {name}.{member};")
            write.append(f"    case {name}.{member}: return encodeInteger({value}n);")
        invalid = ['    default: throw new CDDLCodecError("Unknown enum value");', "}"]
        return declaration + ["}"], read + invalid, write + invalid

    def tagged_choice(self, name, options):
        variants = []
        for option in options:
            if option["kind"] != "ref" or (node := self.types[option["name"]])["kind"] != "array":
                raise ValueError("choice requires named integer literals or references to tagged arrays")
            items = node["items"]
            if len(items) < 2 or not _fixed(items) or items[-1]["type"]["kind"] == "literal":
                raise ValueError("tagged arrays require integer tags followed by one payload")
            tags = []
            for item in items[:-1]:
                if item["type"]["kind"] != "literal":
                    raise ValueError("tagged arrays require integer tags followed by one payload")
                tags.append(_integer(item["type"]["value"]))
            variants.append((self.names[option["name"]], tags))

        shortest = min(len(tags) for _, tags in variants)
        longest = max(len(tags) for _, tags in variants)
        index = next((
            index for index in range(shortest)
            if len({tags[index] for _, tags in variants}) == len(variants)
        ), None)
        if index is None:
            raise ValueError("tagged arrays require a common position with distinct integer tags")
        declaration = [f"export type {name} ="]
        declaration.extend(f"    | {variant}" for variant, _ in variants)
        declaration[-1] += ";"
        read = [
            f"const items = readArray(item, {shortest + 1}, {longest + 1});",
            f"switch (readInteger(readItem(items, {index}))) {{",
        ]
        write = [
            f"checkArray(value, {shortest + 1}, {longest + 1});",
            f"switch (value[{index}]) {{",
        ]
        for variant, tags in variants:
            read.append(f"    case {tags[index]}n: return read{variant}(item);")
            write.append(f"    case {_literal(tags[index])}: return write{variant}(value);")
        read.extend(['    default: throw new CDDLCodecError("Unknown tuple tag");', "}"])
        write.extend(["    default: return unknownTuple(value);", "}"])
        return declaration, read, write

    def body(self, name, node):
        match node["kind"]:
            case "map":
                return self.map(name, node["fields"])
            case "array" if _fixed(node["items"]):
                return self.tuple(name, node)
            case "choice":
                options = node["options"]
                if all(option["kind"] == "literal" for option in options):
                    return self.enumeration(name, options)
                return self.tagged_choice(name, options)
            case _:
                return (
                    [f"export type {name} = {self.value_type(node)};"],
                    [f"return {self.read(node, 'item')};"],
                    [f"return {self.write(node, 'value')};"],
                )

    def render(self, rule, node):
        name = self.names[rule]
        try:
            size, depth = self.measure_rule(rule)
            if size > _SAFE_INTEGER:
                raise ValueError("maximum CBOR frame size exceeds the safe integer range")
            declaration, read, write = self.body(name, node)
        except ValueError as error:
            raise ValueError(f"unsupported TypeScript host rule {rule!r}: {error}") from error
        return "\n".join([
            *declaration,
            "",
            f"export const {name}CBOR = {{",
            f"    decode(bytes: Uint8Array): {name} {{",
            f"        return decodeFrame(bytes, {size}, {depth}, read{name});",
            "    },",
            f"    encode(value: {name}): Uint8Array {{",
            f"        return write{name}(value).toCBOR();",
            "    },",
            "};",
            "",
            f"function read{name}(item: CborItem): {name} {{",
            *(f"    {line}" for line in read),
            "}",
            "",
            f"function write{name}(value: {name}): CborItem {{",
            *(f"    {line}" for line in write),
            "}",
        ])


def render_typescript(types):
    """Return a single TypeScript module for the reachable CDDL rules."""
    runtime = Path(__file__).with_name("host_typescript_runtime.ts").read_text(encoding="utf-8")
    renderer = _Renderer(types, runtime)
    return "\n\n".join([
        "// Generated by zcbor from CDDL.",
        runtime.rstrip(),
        *(renderer.render(rule, node) for rule, node in types.items()),
    ]) + "\n"
