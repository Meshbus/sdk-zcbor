# SPDX-FileCopyrightText: FoBE Studio
# SPDX-License-Identifier: Apache-2.0

"""Apply a project C representation to parsed CDDL rules."""

from dataclasses import dataclass
import re

if __package__:
    from .zcbor import c_keywords, c_keywords_underscore
else:
    from zcbor import c_keywords, c_keywords_underscore

_RESERVED_IDENTIFIERS = frozenset(c_keywords + c_keywords_underscore).union(
    """
    and and_eq asm bitand bitor catch char8_t char16_t char32_t class compl concept
    const_cast consteval constinit co_await co_return co_yield decltype delete dynamic_cast
    explicit export friend mutable namespace new noexcept not not_eq operator or or_eq
    private protected public reinterpret_cast requires static_cast template this throw try
    typeid typename using virtual wchar_t xor xor_eq
    """.split()
)


def identifier(value, *, fragment=False):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", value):
        raise ValueError(f"invalid C identifier: {value!r}")
    if not fragment and value in _RESERVED_IDENTIFIERS:
        raise ValueError(f"reserved C/C++ identifier: {value!r}")
    return value


def valid_keys(table, allowed, name):
    if not isinstance(table, dict):
        raise ValueError(f"{name}: expected a table of options")
    unknown = table.keys() - allowed
    if unknown:
        raise ValueError(f"{name}: unknown options {sorted(unknown)}")


@dataclass(frozen=True, order=True)
class IntegerChoice:
    owner: str
    name: str
    choices: tuple[tuple[str, int], ...]

    @property
    def ctype(self):
        return "enum " + self.name

    @property
    def codec(self):
        return self.name

    def declaration(self):
        members = ",\n".join(f"    {name} = {value}" for name, value in self.choices)
        return f"{self.ctype} {{\n{members}\n}};"

    def helper(self, mode):
        limit = " || ".join(f"raw == {v}" for _, v in self.choices)
        const = "const " if mode == "encode" else ""
        read = (
            "uint32_t raw;\n    if (!zcbor_uint32_decode(state, &raw)) { return false; }"
            if mode == "decode"
            else "uint32_t raw = *value;"
        )
        finish = (
            f"*value = ({self.ctype})raw;\n    return true;"
            if mode == "decode"
            else "return zcbor_uint32_put(state, raw);"
        )
        return (
            f"static inline bool {self.codec}_{mode}(zcbor_state_t *state, {const}{self.ctype} *value)\n"
            f"{{\n    {read}\n    if (!({limit})) {{ ZCBOR_ERR(ZCBOR_ERR_WRONG_VALUE); }}\n    {finish}\n}}\n"
        )


def generator(zcbor, config):
    class ProjectGenerator(zcbor.CodeGenerator):
        public_tag = None
        owned = None
        inline_string_type = zcbor.InlineString
        owned_size_type = "size_t"
        named_map = False

        def raw_type_name(self):
            if self.public_tag:
                return "struct " + self.public_tag
            tag = super().raw_type_name()
            _, name = tag.split(" ", 1)
            for start, prefix in config.tag_prefixes.items():
                if name.startswith(start):
                    return "struct " + identifier(prefix + name)
            return "struct " + identifier(config.prefix + name)

        def multi_val_condition(self):
            return self.named_map or super().multi_val_condition()

        def val_type_name(self):
            return self.owned.ctype if self.owned else super().val_type_name()

        def range_checks(self, access):
            return [] if self.owned else super().range_checks(access)

        def single_func_prim(self, *, res_var, access, union_int=None, ptr_result=False):
            if self.owned:
                return self.owned.codec + "_" + self.mode, zcbor.deref_if_not_null(access)
            return super().single_func_prim(
                res_var=res_var, access=access, union_int=union_int, ptr_result=ptr_result
            )

        def uses_custom_storage(self):
            return self.owned is not None

        def compact_inline_string_ranges(self):
            if isinstance(self.owned, zcbor.InlineString) and self.owned.size_type == "size_t":
                return self.owned.ranges
            return None

    return ProjectGenerator


def configure_types(rules, owners, config):
    shapes = set()

    def configure(node):
        alternatives = node.value if node.type == "UNION" else [node]
        if alternatives and all(
            n.type == alternatives[0].type
            and n.type in ("BSTR", "TSTR")
            and isinstance(n.max_size, int)
            and n.value is None
            and not n.cbor
            and (n is node or not n.tags)
            for n in alternatives
        ):
            kind = alternatives[0].type
            ranges = tuple((n.min_size or 0, n.max_size) for n in alternatives)
            capacity = max(high for _, high in ranges)
            length_name = "_or_".join(f"{low}_{high}" for low, high in ranges)
            suffix = "" if node.owned_size_type == "size_t" else "_" + node.owned_size_type
            shape = node.inline_string_type(
                kind,
                ranges,
                f"{config.prefix}cbor_{kind.lower()}_{capacity}{suffix}",
                f"cbor_{kind.lower()}_{length_name}{suffix}",
                node.owned_size_type,
            )
            shapes.add(shape)
            node.owned = shape
            node.type, node.value = shape.kind, None
            node.min_size = min(low for low, _ in shape.ranges)
            node.max_size = shape.capacity
        elif node.type in ("MAP", "GROUP", "LIST", "UNION"):
            for child in node.value:
                configure(child)

    for name, owner in owners.items():
        node = rules[name]
        node.named_map = name in config.public and node.type == "MAP" and len(node.value) == 1
        if name in config.layout:
            apply_layout(name, node, config.layout[name], owner, config.prefix, shapes)
        configure(node)
        if node.type == "UNION" and node.is_group_enumeration:
            choices = tuple(
                (config.prefix.upper() + c.enum_var_name().removesuffix("_c").upper(), c.value)
                for c in node.value
            )
            if all(isinstance(v, int) and 0 <= v <= 0xFFFFFFFF for _, v in choices):
                choice = IntegerChoice(owner, config.prefix + name.replace("-", "_") + "_value", choices)
                node.type, node.value, node.owned = "UINT", None, choice
                node.min_value, node.max_value = min(v for _, v in choices), max(v for _, v in choices)
                node.group_choice_rule = None
                shapes.add(choice)
    return sorted(shapes, key=lambda shape: shape.codec)


class PublicIntegerChoice(IntegerChoice):
    def declaration(self):
        return super().declaration() + f"\ntypedef {self.ctype} {self.name};"


def apply_layout(name, node, layout, owner, prefix, shapes):
    """Resolve field paths against CDDL labels before changing the C representation."""
    if node.type not in ("MAP", "LIST", "GROUP"):
        raise ValueError(f"{name}: field layout requires a container")
    valid_keys(layout, {"tag", "optional_presence_prefix", "fields"}, name)
    if "tag" in layout:
        node.public_tag = identifier(layout["tag"])
    if "optional_presence_prefix" in layout:
        for child in node.value:
            if child.present_var_condition():
                presence = identifier(layout["optional_presence_prefix"] + child.var_name())
                child.set_member_layout(presence=presence, metadata_first=True)
    fields = layout.get("fields", {})
    if not isinstance(fields, dict):
        raise ValueError(f"{name}: fields must be a table")
    for path, options in fields.items():
        child = node
        for label in path.split("."):
            matches = (
                [c for c in child.value if c.label == label] if isinstance(child.value, list) else []
            )
            if len(matches) != 1:
                raise ValueError(f"{name}.{path}: unknown or ambiguous field {label}")
            child = matches[0]
        valid_keys(
            options,
            {"name", "presence", "metadata_first", "count_type", "size_type", "enum", "literals"},
            f"{name}.{path}",
        )
        binding = {
            k: options[k] for k in ("name", "presence", "metadata_first", "count_type") if k in options
        }
        for k in ("name", "presence"):
            if k in binding:
                identifier(binding[k])
        if "metadata_first" in binding and not isinstance(binding["metadata_first"], bool):
            raise ValueError(f"{name}.{path}: metadata_first must be boolean")
        if binding:
            child.set_member_layout(**binding)
        if "size_type" in options:
            if (
                child.type != "BSTR"
                or options["size_type"] != "uint16_t"
                or not isinstance(child.max_size, int)
                or child.max_size > 65535
            ):
                raise ValueError(f"{name}.{path}: uint16_t size needs a bounded byte string")
            child.owned_size_type = options["size_type"]
        if "enum" in options or "literals" in options:
            if not {"enum", "literals"} <= options.keys() or child.type != "UINT":
                raise ValueError(f"{name}.{path}: expected enum and literals for a uint field")
            choices = tuple(
                (identifier(prefix.upper() + key.replace("-", "_").upper()), rule.value)
                for key, rule in node.my_types.items()
                if key.startswith(options["literals"]) and rule.type == "UINT" and rule.value is not None
            )
            values = {value for _, value in choices}
            if (
                not values
                or min(values) != child.min_value
                or max(values) != child.max_value
                or len(values) != len(choices)
                or len(values) != max(values) - min(values) + 1
            ):
                raise ValueError(f"{name}.{path}: enum literals must cover its wire range")
            child.owned = PublicIntegerChoice(owner, identifier(options["enum"]), choices)
            shapes.add(child.owned)
