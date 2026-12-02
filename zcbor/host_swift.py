# SPDX-FileCopyrightText: FoBE Studio
# SPDX-License-Identifier: Apache-2.0

"""Render typed Swift codecs for the bounded host CDDL model."""

import re
from pathlib import Path
from textwrap import indent

if __package__:
    from .host_types import camel_identifier, require_unique, validate_client_references
else:
    from host_types import camel_identifier, require_unique, validate_client_references


_KEYWORDS = set("""
    Any Self Type Protocol associatedtype as async await break case catch class continue
    default defer deinit do else enum extension false fallthrough fileprivate for func
    guard if import in init inout internal is let nil nonisolated open operator private
    protocol public repeat rethrows return self some static struct subscript super switch
    throw throws true try typealias var where while
""".split())
_RUNTIME_TYPES = {
    "Array", "ArraySlice", "Bool", "CBOR", "CBORReader", "CBORWriter", "CDDLCodecError", "ClosedRange",
    "Comparable", "Data", "Double", "Equatable", "Error", "FixedWidthInteger", "Float", "Int",
    "Sendable", "Set", "String", "Swift", "SwiftCBOR", "UInt", "Void",
} | {
    f"{sign}Int{width}" for sign in ("", "U") for width in (8, 16, 32, 64)
}


def _name(label, upper=False):
    return camel_identifier(label, "Swift", upper=upper)


def _identifier(name):
    return f"`{name}`" if name in _KEYWORDS else name


def _integer_type(low, high):
    for width in (8, 16, 32, 64):
        if 0 <= low <= high < 1 << width:
            return f"UInt{width}"
        if -(1 << (width - 1)) <= low < 0 and low <= high < 1 << (width - 1):
            return f"Int{width}"
    raise ValueError(f"unsupported integer bounds {low}...{high}")


def _integer_bounds(node):
    if "min" not in node or "max" not in node:
        raise ValueError("integer storage requires explicit lower and upper bounds")
    low, high = node["min"], node["max"]
    if any(type(value) is not int and not (isinstance(value, str) and re.fullmatch(r"-?\d+", value))
           for value in (low, high)):
        raise ValueError(f"invalid integer bounds {low}...{high}")
    return int(low), int(high)


def _length(low, high):
    if not (type(low) is int and type(high) is int and 0 <= low <= high <= 0x7fffffff):
        raise ValueError(f"unsupported length bounds {low}...{high}")
    return f"{low}...{high}"


def _repeated(node):
    items = node["items"]
    if len(items) == 1 and items[0]["type"]["kind"] != "literal":
        item = items[0]
        return item["type"], _length(item["minCount"], item["maxCount"])
    raise ValueError("inline arrays must contain one bounded element rule")


def _literal(node):
    if node["kind"] != "literal" or type(node["value"]) is not int:
        raise ValueError("expected an integer literal")
    return node["value"]


def _fixed(items):
    if any((item["minCount"], item["maxCount"]) != (1, 1) for item in items):
        raise ValueError("fixed array items must occur exactly once")


def _block(lines, width=4):
    return indent("\n".join(lines), " " * width)


def _construct(fields):
    if not fields:
        return ["return Self()"]
    args = ",\n".join(f"    {_identifier(field)}: field{index}" for index, field in enumerate(fields))
    return ["return Self(", args, ")"]


def _frame_methods(value_type, alias=False):
    encode_method = (
        f"public static func encodeCBOR(_ value: {value_type}) throws -> Data {{"
        if alias else "public func encodeCBOR() throws -> Data {"
    )
    write = "try encodeFrame { try writeCBOR(value, &$0) }" if alias else "try encodeFrame(writeCBOR)"
    return [
        f"public static func decodeCBOR(_ data: Data) throws -> {value_type} {{",
        "    try decodeFrame(data, readCBOR)",
        "}",
        "",
        encode_method,
        f"    {write}",
        "}",
    ]


class _Renderer:
    def __init__(self, types):
        self.types = types
        self.names = {name: _name(name, upper=True) for name in types}
        declarations = list(self.names.values())
        for name, node in types.items():
            if self.is_alias(node):
                declarations.append(self.codec(name))
        require_unique(declarations + list(_RUNTIME_TYPES))
        if set(declarations) & _KEYWORDS:
            raise ValueError("Swift type name conflicts with a keyword")
        validate_client_references(types, "Swift")

    @staticmethod
    def is_alias(node):
        if node["kind"] == "array":
            return any((item["minCount"], item["maxCount"]) != (1, 1) for item in node["items"])
        return node["kind"] not in ("map", "array", "choice")

    def codec(self, name):
        suffix = "CBOR" if self.is_alias(self.types[name]) else ""
        return self.names[name] + suffix

    def swift_type(self, node):
        match node["kind"]:
            case "ref":
                return self.names[node["name"]]
            case "integer":
                return _integer_type(*_integer_bounds(node))
            case "boolean":
                return "Bool"
            case "bytes":
                return "Data"
            case "text":
                return "String"
            case "float" if node["width"] in (32, 64):
                return "Float" if node["width"] == 32 else "Double"
            case "array":
                member, _ = _repeated(node)
                return f"[{self.swift_type(member)}]"
            case kind:
                raise ValueError(f"unsupported Swift value kind {kind!r}")

    def read(self, node):
        if node["kind"] == "ref":
            return f"try {self.codec(node['name'])}.readCBOR(&reader)"
        if node["kind"] == "array":
            member, length = _repeated(node)
            return f"try reader.array({length}) {{ reader in {self.read(member)} }}"
        method, bound = self.scalar(node)
        value = f"reader.{method}({bound or ''})"
        return f"try {self.constrained(node, value)}"

    def write(self, node, value):
        if node["kind"] == "ref":
            name = node["name"]
            if self.is_alias(self.types[name]):
                return f"try {self.codec(name)}.writeCBOR({value}, &writer)"
            return f"try {value}.writeCBOR(&writer)"
        if node["kind"] == "array":
            member, length = _repeated(node)
            return (
                f"try writer.array({value}, {length}) {{ value, writer in "
                f"{self.write(member, 'value')} }}"
            )
        method, bound = self.scalar(node)
        arguments = f"{self.constrained(node, value)}, {bound}" if bound is not None else value
        return f"{'try ' if bound is not None else ''}writer.{method}({arguments})"

    @staticmethod
    def constrained(node, value):
        if "values" in node:
            values = ", ".join(map(str, node["values"]))
            return f"checkedChoice({value}, [{values}])"
        if "sizes" in node:
            sizes = ", ".join(_length(low, high) for low, high in node["sizes"])
            return f"checkedByteString({value}, [{sizes}])"
        return value

    def scalar(self, node):
        swift_type = self.swift_type(node)
        match node["kind"]:
            case "integer":
                low, high = _integer_bounds(node)
                return "integer", f"{swift_type}({low})...{swift_type}({high})"
            case "boolean":
                return "boolean", None
            case "float":
                return f"float{node['width']}", None
            case "bytes" | "text":
                method = "byteString" if node["kind"] == "bytes" else "text"
                return method, _length(node.get("min", 0), node.get("max"))
            case kind:
                raise ValueError(f"unsupported Swift scalar {kind!r}")

    def alias(self, name, node):
        swift_type = self.names[name]
        return "\n".join([
            f"public typealias {swift_type} = {self.swift_type(node)}",
            "",
            f"public enum {self.codec(name)} {{",
            _block(_frame_methods(swift_type, alias=True)),
            "",
            f"    fileprivate static func readCBOR(_ reader: inout CBORReader) throws -> {swift_type} {{",
            f"        {self.read(node)}",
            "    }",
            "",
            f"    fileprivate static func writeCBOR(_ value: {swift_type}, _ writer: inout CBORWriter) throws {{",
            f"        {self.write(node, 'value')}",
            "    }",
            "}",
        ])

    def value(self, name, declaration, members, read, write):
        return "\n".join([
            f"public {declaration.format(name=self.names[name])} {{",
            _block(members),
            "",
            _block(_frame_methods("Self")),
            "",
            "    fileprivate static func readCBOR(_ reader: inout CBORReader) throws -> Self {",
            _block(read, 8),
            "    }",
            "",
            "    fileprivate func writeCBOR(_ writer: inout CBORWriter) throws {",
            _block(write, 8),
            "    }",
            "}",
        ])

    def struct(self, name, fields, read, write):
        require_unique([field for field, _, _ in fields] + ["readCBOR", "writeCBOR", "encodeCBOR", "decodeCBOR"])
        properties = []
        parameters = []
        init_body = []
        for field, kind, optional in fields:
            label = _identifier(field)
            field_type = self.swift_type(kind) + ("?" if optional else "")
            properties.append(f"public let {label}: {field_type}")
            parameters.append(f"{label}: {field_type}" + (" = nil" if optional else ""))
            init_body.append(f"    self.{label} = {label}")
        init = ["public init() {}"]
        if fields:
            init = ["public init(", _block([",\n".join(parameters)]), ") {", *init_body, "}"]
        members = properties + ([""] if properties else []) + init
        return self.value(name, "struct {name}: Equatable, Sendable", members, read, write)

    def map(self, name, node):
        fields = node["fields"]
        keys = [field["key"] for field in fields]
        if any(type(key) is not int or not 0 <= key < 1 << 64 for key in keys):
            raise ValueError("Swift map keys must be unsigned integers")
        require_unique(keys)
        properties = [(_name(field["name"]), field["type"], field["optional"]) for field in fields]
        read = [f"var field{index}: {self.swift_type(kind)}?" for index, (_, kind, _) in enumerate(properties)]
        read.extend([f"try reader.map(maximum: {len(fields)}) {{ key, {'reader' if fields else '_'} in",
                     "    switch key {"])
        for index, ((_, kind, _), key) in enumerate(zip(properties, keys)):
            read.extend([f"    case {key}:", f"        field{index} = {self.read(kind)}"])
        read.extend(["    default:", "        throw CDDLCodecError.unknownKey(key)", "    }", "}"])
        for index, ((_, _, optional), key) in enumerate(zip(properties, keys)):
            if not optional:
                read.append(f"guard let field{index} else {{ throw CDDLCodecError.missingKey({key}) }}")
        read.extend(_construct([field for field, _, _ in properties]))
        count = [str(sum(not optional for _, _, optional in properties))]
        count += [f"(self.{_identifier(field)} == nil ? 0 : 1)" for field, _, optional in properties if optional]
        write = [f"writer.map(count: {' + '.join(count)})"]
        for key, (field, kind, optional) in sorted(zip(keys, properties)):
            value = f"self.{_identifier(field)}"
            if optional:
                write.extend([f"if let value = {value} {{", f"    writer.unsigned({key})",
                              f"    {self.write(kind, 'value')}", "}"])
            else:
                write.extend([f"writer.unsigned({key})", self.write(kind, value)])
        return self.struct(name, properties, read, write)

    def array(self, name, node):
        items = node["items"]
        _fixed(items)
        properties = []
        read = [f"try reader.fixedArray(count: {len(items)}) {{ reader in"]
        write = [f"writer.fixedArray(count: {len(items)})"]
        for item in items:
            kind = item["type"]
            if kind["kind"] == "literal":
                key = _literal(kind)
                if not 0 <= key < 1 << 64:
                    raise ValueError("fixed array literals must be unsigned integers")
                read.append(f"    guard try reader.unsigned() == {key} else {{ throw CDDLCodecError.unknownChoice }}")
                write.append(f"writer.unsigned({key})")
            else:
                field = _name(item["name"])
                read.append(f"    let field{len(properties)} = {self.read(kind)}")
                write.append(self.write(kind, f"self.{_identifier(field)}"))
                properties.append((field, kind, False))
        read.extend([_block(_construct([field for field, _, _ in properties])), "}"])
        return self.struct(name, properties, read, write)

    def integer_choice(self, name, options):
        values = [_literal(option) for option in options]
        storage = _integer_type(min(values), max(values))
        require_unique(values)
        labels = [_name(option.get("name")) for option in options]
        require_unique(labels + ["rawValue", "readCBOR", "writeCBOR", "encodeCBOR", "decodeCBOR"])
        members = [f"case {_identifier(label)} = {value}" for label, value in zip(labels, values)]
        read = [
            f"let raw = try reader.integer({storage}.min...{storage}.max)",
            "guard let value = Self(rawValue: raw) else { throw CDDLCodecError.unknownChoice }",
            "return value",
        ]
        write = [f"try writer.integer(rawValue, {storage}.min...{storage}.max)"]
        return self.value(name, f"enum {{name}}: {storage}, Sendable", members, read, write)

    def tagged_choice(self, name, options):
        variants = []
        for option in options:
            if option["kind"] != "ref" or (array := self.types[option["name"]])["kind"] != "array":
                raise ValueError("choice variants must be named integer literals or references to tagged arrays")
            items = array["items"]
            _fixed(items)
            if len(items) < 2 or items[-1]["type"]["kind"] == "literal":
                raise ValueError("a tagged array requires literal tags followed by one payload")
            tags = tuple(_literal(item["type"]) for item in items[:-1])
            if any(not 0 <= tag < 1 << 64 for tag in tags):
                raise ValueError("array tags must be unsigned integers")
            tag_name = _identifier(_name(option.get("name", option["name"])))
            variants.append((tag_name, tags, items[-1]["type"]))
        require_unique([tags for _, tags, _ in variants])
        require_unique([label for label, _, _ in variants] + ["readCBOR", "writeCBOR", "encodeCBOR", "decodeCBOR"])
        tag_count = len(variants[0][1])
        if any(len(tags) != tag_count for _, tags, _ in variants):
            raise ValueError("a choice requires equal-length tag prefixes")
        count = tag_count + 1
        members = [f"case {label}({self.swift_type(kind)})" for label, _, kind in variants]
        prefix = ", ".join("try reader.unsigned()" for _ in range(tag_count))
        read = [f"try reader.fixedArray(count: {count}) {{ reader in", f"    switch ({prefix}) {{"]
        write = ["switch self {"]
        for label, tags, kind in variants:
            pattern = ", ".join(str(tag) for tag in tags)
            read.extend([f"    case ({pattern}):", f"        return .{label}({self.read(kind)})"])
            write.extend([
                f"case .{label}(let value):",
                f"    writer.fixedArray(count: {count})",
                *[f"    writer.unsigned({tag})" for tag in tags],
                f"    {self.write(kind, 'value')}",
            ])
        read.extend(["    default:", "        throw CDDLCodecError.unknownChoice", "    }", "}"])
        write.append("}")
        return self.value(name, "enum {name}: Equatable, Sendable", members, read, write)

    def render(self, name, node):
        try:
            match node["kind"]:
                case "map":
                    return self.map(name, node)
                case "array":
                    if self.is_alias(node):
                        return self.alias(name, node)
                    return self.array(name, node)
                case "choice":
                    options = node["options"]
                    if not options:
                        raise ValueError("empty choice")
                    if all(option["kind"] == "literal" for option in options):
                        return self.integer_choice(name, options)
                    return self.tagged_choice(name, options)
                case _:
                    return self.alias(name, node)
        except ValueError as error:
            raise ValueError(f"unsupported Swift host rule {name!r}: {error}") from error


def render_swift(types):
    """Return one Swift source for the reachable host rules, using SwiftCBOR."""
    renderer = _Renderer(types)
    runtime = Path(__file__).with_name("host_swift_runtime.swift").read_text(encoding="utf-8")
    return "\n\n".join([
        "// Generated by zcbor from CDDL.",
        runtime.rstrip(),
        *(renderer.render(name, node) for name, node in types.items()),
    ]) + "\n"
