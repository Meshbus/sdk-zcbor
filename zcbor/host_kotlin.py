# SPDX-FileCopyrightText: FoBE Studio
# SPDX-License-Identifier: Apache-2.0

"""Render native Kotlin/JVM models and codecs for bounded host CDDL rules."""

import re
from pathlib import Path
from textwrap import indent

if __package__:
    from .host_types import camel_identifier, require_unique, rule_references, validate_client_references
else:
    from host_types import camel_identifier, require_unique, rule_references, validate_client_references


_KEYWORDS = set("""
    as break class continue do else false for fun if in interface is null object package return
    super this throw true try typealias typeof val var when while by catch constructor delegate
    dynamic field file finally get import init param property receiver set setparam where
""".split())
_RESERVED_TYPES = set("""
    Any Boolean Byte ByteArray ByteArrayOutputStream ByteString CBORReader CBORValue
    CDDLCodecException CborArray CborEncoder CborMap CharacterCodingException Comparable DataItem
    Double DoublePrecisionFloat Float Int List Long NegativeInteger Nothing Short SimpleValue
    SinglePrecisionFloat String UByte UInt ULong UShort UnicodeString Unit UnsignedInteger
""".split())


def _name(label, upper=False):
    name = camel_identifier(label, "Kotlin", upper=upper)
    return f"`{name}`" if name in _KEYWORDS else name


def _integer(value):
    if type(value) is int or isinstance(value, str) and re.fullmatch(r"-?[0-9]+", value):
        return int(value)
    raise ValueError(f"expected a bounded integer, got {value!r}")


def _storage(low, high):
    for width, signed in ((8, "Byte"), (16, "Short"), (32, "Int"), (64, "Long")):
        if 0 <= low <= high < 1 << width:
            return f"U{signed}"
        if -(1 << (width - 1)) <= low < 0 and low <= high < 1 << (width - 1):
            return signed
    raise ValueError(f"unsupported integer bounds {low}..{high}")


def _literal(value, unsigned):
    if unsigned:
        return f"{value}uL"
    return "Long.MIN_VALUE" if value == -(1 << 63) else f"{value}L"


def _tag(node):
    if node["kind"] != "literal":
        raise ValueError("tagged tuples must start with unsigned literals")
    value = _integer(node["value"])
    if not 0 <= value < 1 << 64:
        raise ValueError("tuple tag exceeds unsigned integer bounds")
    return value


def _length(low, high):
    low, high = _integer(low), _integer(high)
    if not 0 <= low <= high <= 0x7fffffff:
        raise ValueError(f"unsupported length bounds {low}..{high}")
    return f"{low}, {high}"


def _repeated(node):
    items = node["items"]
    if len(items) != 1 or items[0]["type"]["kind"] == "literal":
        raise ValueError("inline arrays must contain one bounded element rule")
    item = items[0]
    return item["type"], _length(item["minCount"], item["maxCount"])


def _fixed(items):
    if any((item["minCount"], item["maxCount"]) != (1, 1) for item in items):
        raise ValueError("fixed tuple items must occur exactly once")


def _block(lines, width=4):
    return indent("\n".join(lines), " " * width)


def _frame(name):
    return [
        f"fun encodeCBOR(): ByteArray = encodeFrame(write{name}(this))",
        "",
        "companion object {",
        f"    fun decodeCBOR(bytes: ByteArray): {name} = decodeFrame(bytes, ::read{name})",
        "}",
    ]


def _conversion(source, target, value):
    if source == target:
        return value
    if value.startswith("-"):
        value = f"({value})"
    return f"{value}.to{target}()"


class _Renderer:
    def __init__(self, types):
        self.types = types
        self.names = {rule: _name(rule, upper=True) for rule in types}
        codecs = [self.names[rule] + "CBOR" for rule, node in types.items() if self.is_alias(node)]
        require_unique([*self.names.values(), *codecs, *_RESERVED_TYPES])
        validate_client_references(types, "Kotlin")

    @staticmethod
    def is_alias(node):
        if node["kind"] == "array":
            items = node["items"]
            return len(items) == 1 and (items[0]["minCount"], items[0]["maxCount"]) != (1, 1)
        return node["kind"] not in ("map", "choice")

    def kotlin_type(self, node):
        match node["kind"]:
            case "ref":
                return self.names[node["name"]]
            case "array":
                member, _ = _repeated(node)
                return f"List<{self.kotlin_type(member)}>"
            case _:
                return self.scalar(node)[0]

    def scalar(self, node):
        match node["kind"]:
            case "integer":
                low, high = _integer(node.get("min")), _integer(node.get("max"))
                storage = _storage(low, high)
                unsigned = storage.startswith("U")
                bounds = ", ".join(_literal(value, unsigned) for value in (low, high))
                return storage, "unsigned" if unsigned else "signed", bounds
            case "boolean":
                return "Boolean", "boolean", ""
            case "bytes" | "text":
                storage, method = ("ByteArray", "byteString") if node["kind"] == "bytes" else ("String", "text")
                return storage, method, _length(node.get("min", 0), node.get("max"))
            case "float" if node["width"] == 32:
                return "Float", "float32", ""
            case "float" if node["width"] == 64:
                return "Double", "float64", ""
            case kind:
                raise ValueError(f"unsupported Kotlin value kind {kind!r}")

    def read(self, node):
        if node["kind"] == "ref":
            return f"read{self.names[node['name']]}(reader)"
        if node["kind"] == "array":
            member, size = _repeated(node)
            return f"reader.array({size}) {{ {self.read(member)} }}"
        storage, method, bounds = self.scalar(node)
        source = {"unsigned": "ULong", "signed": "Long"}.get(method, storage)
        value = self.constrained(node, f"reader.{method}({bounds})", method == "unsigned")
        return _conversion(source, storage, value)

    def write(self, node, value):
        if node["kind"] == "ref":
            return f"write{self.names[node['name']]}({value})"
        if node["kind"] == "array":
            member, size = _repeated(node)
            return f"CBORValue.array({value}, {size}) {{ element -> {self.write(member, 'element')} }}"
        storage, method, bounds = self.scalar(node)
        target = {"unsigned": "ULong", "signed": "Long"}.get(method, storage)
        argument = self.constrained(node, _conversion(storage, target, value), method == "unsigned")
        args = f"{argument}, {bounds}" if bounds else argument
        return f"CBORValue.{method}({args})"

    @staticmethod
    def constrained(node, value, unsigned):
        if "values" in node:
            values = ", ".join(_literal(option, unsigned) for option in node["values"])
            return f"checkedChoice({value}, listOf({values}))"
        if "sizes" in node:
            sizes = ", ".join(f"{low}..{high}" for low, high in node["sizes"])
            return f"checkedByteString({value}, listOf({sizes}))"
        return value

    def alias(self, name, node):
        return [
            f"typealias {name} = {self.kotlin_type(node)}",
            "",
            f"object {name}CBOR {{",
            f"    fun encodeCBOR(value: {name}): ByteArray = encodeFrame(write{name}(value))",
            f"    fun decodeCBOR(bytes: ByteArray): {name} = decodeFrame(bytes, ::read{name})",
            "}",
            "",
            f"private fun read{name}(reader: CBORReader): {name} =",
            f"    {self.read(node)}",
            "",
            f"private fun write{name}(value: {name}): DataItem =",
            f"    {self.write(node, 'value')}",
        ]

    def record(self, name, fields):
        require_unique([field for field, _, _ in fields] + ["encodeCBOR", "decodeCBOR"])
        head = [f"class {name} {{"]
        if fields:
            properties = []
            for field, node, optional in fields:
                field_type = self.kotlin_type(node) + ("? = null" if optional else "")
                properties.append(f"val {field}: {field_type},")
            head = [f"data class {name}(", _block(properties), ") {"]
        return [*head, _block(_frame(name)), "}"]

    def map(self, name, node):
        keys = [field["key"] for field in node["fields"]]
        if any(type(key) is not int or not 0 <= key < 1 << 64 for key in keys):
            raise ValueError("map keys must be unsigned 64-bit integers")
        require_unique(keys)
        fields = [(_name(field["name"]), field["type"], field["optional"]) for field in node["fields"]]
        read = [f"var field{i}: {self.kotlin_type(kind)}? = null" for i, (_, kind, _) in enumerate(fields)]
        read.extend([f"reader.map({len(fields)}) {{ key ->", "    when (key) {"])
        for i, (key, (_, kind, _)) in enumerate(zip(keys, fields)):
            read.append(f"        {key}uL -> field{i} = {self.read(kind)}")
        read.extend(['        else -> invalid("Unknown CBOR key $key")', "    }", "}"])
        if fields:
            read.append(f"return {name}(")
            for i, (key, (field, _, optional)) in enumerate(zip(keys, fields)):
                required = "" if optional else f' ?: invalid("Missing CBOR key {key}")'
                read.append(f"    {field} = field{i}{required},")
            read.append(")")
        else:
            read.append(f"return {name}()")
        write = []
        for key, (field, kind, optional) in sorted(zip(keys, fields)):
            if optional:
                write.extend([
                    f"value.{field}?.let {{ present ->",
                    f"    put(CBORValue.unsigned({key}uL), {self.write(kind, 'present')})",
                    "}",
                ])
            else:
                write.append(f"put(CBORValue.unsigned({key}uL), {self.write(kind, f'value.{field}')})")
        return [
            *self.record(name, fields),
            "",
            f"private fun read{name}(reader: CBORReader): {name} {{",
            _block(read),
            "}",
            "",
            *self.container_writer(name, "CborMap", write),
        ]

    def container_writer(self, name, container, write):
        if not write:
            return [
                '@kotlin.Suppress("UNUSED_PARAMETER")',
                f"private fun write{name}(value: {name}): DataItem = {container}()",
            ]
        return [
            f"private fun write{name}(value: {name}): DataItem = {container}().apply {{",
            _block(write),
            "}",
        ]

    def tuple(self, name, node):
        items = node["items"]
        _fixed(items)
        fields, read, write = [], [], []
        for item in items:
            kind = item["type"]
            if kind["kind"] == "literal":
                tag = _tag(kind)
                read.append(f'if (reader.unsigned() != {tag}uL) invalid("Unexpected CBOR tuple tag")')
                write.append(f"add(CBORValue.unsigned({tag}uL))")
            else:
                field = _name(item["name"])
                read.append(f"val field{len(fields)} = {self.read(kind)}")
                write.append(f"add({self.write(kind, f'value.{field}')})")
                fields.append((field, kind, False))
        args = ", ".join(f"{field} = field{i}" for i, (field, _, _) in enumerate(fields))
        return [
            *self.record(name, fields),
            "",
            f"private fun read{name}(reader: CBORReader): {name} = reader.fixedArray({len(items)}) {{",
            _block([*read, f"{name}({args})"]),
            "}",
            "",
            *self.container_writer(name, "CborArray", write),
        ]

    def enum(self, name, options):
        values = [_integer(option["value"]) for option in options]
        labels = [_name(option.get("name"), upper=True) for option in options]
        require_unique(values)
        require_unique([*labels, "Companion"])
        bounds = {"kind": "integer", "min": min(values), "max": max(values)}
        storage = self.kotlin_type(bounds)
        unsigned = storage.startswith("U")
        source = "ULong" if unsigned else "Long"
        entries = [f"{label}({_conversion(source, storage, _literal(value, unsigned))}),"
                   for label, value in zip(labels, values)]
        return [
            f"enum class {name}(val wireValue: {storage}) {{",
            _block([*entries, ";", "", *_frame(name)]),
            "}",
            "",
            f"private fun read{name}(reader: CBORReader): {name} {{",
            f"    val raw = {self.read(bounds)}",
            f"    return {name}.entries.firstOrNull {{ it.wireValue == raw }}",
            '        ?: invalid("Unknown CBOR enum value $raw")',
            "}",
            "",
            f"private fun write{name}(value: {name}): DataItem =",
            f"    {self.write(bounds, 'value.wireValue')}",
        ]

    def choice(self, name, options):
        variants = []
        for option in options:
            if option["kind"] != "ref" or (array := self.types[option["name"]])["kind"] != "array":
                raise ValueError("choice variants must reference tagged tuples")
            items = array["items"]
            _fixed(items)
            if len(items) < 2 or items[-1]["type"]["kind"] == "literal":
                raise ValueError("a tagged tuple requires tags followed by one payload")
            tags = tuple(_tag(item["type"]) for item in items[:-1])
            label = _name(option.get("name", option["name"]), upper=True)
            variants.append((label, tags, items[-1]["type"]))
        payload_refs = {self.names[ref] for _, _, kind in variants for ref in rule_references(kind)}
        reserved = _RESERVED_TYPES | payload_refs | {"Companion", name}
        require_unique([label for label, _, _ in variants] + list(reserved))
        require_unique([tags for _, tags, _ in variants])
        tag_count = len(variants[0][1])
        if any(len(tags) != tag_count for _, tags, _ in variants):
            raise ValueError("a choice requires equal-length tag prefixes")
        members = []
        read = [f"val tag{i} = reader.unsigned()" for i in range(tag_count)]
        read.append("when {")
        write = []
        for label, tags, kind in variants:
            members.append(f"data class {label}(val payload: {self.kotlin_type(kind)}) : {name}")
            conditions = " && ".join(f"tag{i} == {tag}uL" for i, tag in enumerate(tags))
            read.append(f"    {conditions} -> {name}.{label}({self.read(kind)})")
            write.extend([
                f"is {name}.{label} -> CborArray({tag_count + 1}).apply {{",
                *[f"    add(CBORValue.unsigned({tag}uL))" for tag in tags],
                f"    add({self.write(kind, 'value.payload')})",
                "}",
            ])
        read.extend(['    else -> invalid("Unknown CBOR tuple tag")', "}"])
        return [
            f"sealed interface {name} {{",
            _block([*members, "", *_frame(name)]),
            "}",
            "",
            f"private fun read{name}(reader: CBORReader): {name} = reader.fixedArray({tag_count + 1}) {{",
            _block(read),
            "}",
            "",
            f"private fun write{name}(value: {name}): DataItem = when (value) {{",
            _block(write),
            "}",
        ]

    def render(self, rule, node):
        name = self.names[rule]
        try:
            if self.is_alias(node):
                return self.alias(name, node)
            match node["kind"]:
                case "map":
                    return self.map(name, node)
                case "array":
                    return self.tuple(name, node)
                case "choice":
                    options = node["options"]
                    if not options:
                        raise ValueError("empty choice")
                    if all(option["kind"] == "literal" for option in options):
                        return self.enum(name, options)
                    return self.choice(name, options)
        except ValueError as error:
            raise ValueError(f"unsupported Kotlin host rule {rule!r}: {error}") from error


def render_kotlin(types):
    """Return Kotlin/JVM source that uses cbor-java for the wire encoder."""
    renderer = _Renderer(types)
    runtime = Path(__file__).with_name("host_kotlin_runtime.kt").read_text(encoding="utf-8")
    return "\n\n".join([
        "// Generated by zcbor from CDDL. Requires co.nstant.in:cbor:0.9.",
        runtime.rstrip(),
        *("\n".join(renderer.render(rule, node)) for rule, node in types.items()),
    ]) + "\n"
