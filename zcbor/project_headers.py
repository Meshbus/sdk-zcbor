# SPDX-FileCopyrightText: FoBE Studio
# SPDX-License-Identifier: Apache-2.0

"""Generate public C headers by schema, with a single set of codec sources."""

from collections import defaultdict
from contextlib import ExitStack
from graphlib import CycleError, TopologicalSorter
from pathlib import Path

if __package__:
    from .project_layout import configure_types, generator
    from .wire_bounds import UnboundedPayload, payload_bound
else:
    from project_layout import configure_types, generator
    from wire_bounds import UnboundedPayload, payload_bound


def _references(node):
    if node.type == "OTHER":
        yield node.value
    if node.bits:
        yield node.bits.value
    for child in (node.key, node.cbor, node.default):
        if child:
            yield from _references(child)
    if node.type in ("MAP", "LIST", "GROUP", "UNION"):
        for child in node.value:
            yield from _references(child)


def file_dependencies(rules, rule_files, files):
    deps = {name: set() for name in ["common", *files]}
    for name, owner in rule_files.items():
        for ref in _references(rules[name]):
            other = rule_files.get(ref, "common")
            if other != owner:
                deps[owner].add(other)
    return deps


def _header_groups(deps):
    # Acyclic C types can still have cyclic dependencies between source files.
    # Keep their original declaration order in one header within each cycle.
    group = {name: name for name in deps}
    while True:
        graph = {leader: set() for leader in group.values()}
        for source, required in deps.items():
            graph[group[source]].update(group[r] for r in required if group[r] != group[source])
        try:
            TopologicalSorter(graph).prepare()
            return group, graph
        except CycleError as error:
            cycle = set(error.args[1])
            leader = min(cycle)
            group = {name: leader if old in cycle else old for name, old in group.items()}


def _header(config, guard, includes, body=""):
    notice = f"/* {config.header_notice.rstrip()}\n */\n" if config.header_notice else ""
    return (
        f"/* Generated from CDDL by zcbor. */\n{notice}#ifndef {guard}\n#define {guard}\n\n"
        + "".join(f"#include {item}\n" for item in includes)
        + (f"\n{body}\n" if body else "")
        + f"\n#endif /* {guard} */\n"
    )


def schema_header(stem):
    return f"{stem}.cbor.h"


def _write_headers(renderer, modes, rules, rule_files, files, entries, bounds, out, config):
    common = "common"
    deps = file_dependencies(rules, rule_files, files)
    type_files = {}
    visited = set()

    def visit(name):
        if name in visited:
            return
        visited.add(name)
        owner = rule_files.get(name, common)  # The zcbor prelude has no input file.
        node = rules[name]
        for ref in _references(node):
            visit(ref)
        for _, tag in node.type_def():
            # type_def includes the referenced rules' declarations, already visited.
            type_files.setdefault(tag, owner)
        if name in node.my_control_groups:
            for _, tag in node.my_control_groups[name].type_def_bits():
                type_files[tag] = owner

    for name in entries:
        visit(name)
    group, graph = _header_groups(deps)
    bodies = defaultdict(list)
    for name, (encoded, incoming) in bounds.items():
        prefix = config.prefix.upper() + name.replace("-", "_").upper()
        bodies[group[rule_files[name]]].append(
            f"#define {prefix}_ENCODED_MAX {encoded}U\n#define {prefix}_INPUT_MAX {incoming}U"
        )
    mode = modes[0]
    for tag, declaration in renderer.rendered_type_definitions(mode):
        owner = rule_files[tag] if tag in rule_files else type_files[tag]
        if tag.startswith("struct "):
            declaration += f"\n\ntypedef {tag} {tag.split()[1]};"
        bodies[group[owner]].append(declaration)

    # Name bounded scalar entry values after their rule, so a capacity change
    # automatically updates callers that allocate a request or response.
    for name, node in zip(entries, renderer.entry_types[mode], strict=True):
        value_type = node.full_type_name()
        if value_type and value_type.startswith(
            (config.prefix + "cbor_bstr_", config.prefix + "cbor_tstr_")
        ):
            alias = config.prefix + name.replace("-", "_")
            bodies[rule_files[name]].append(f"typedef {value_type} {alias};")

    for direction in modes:
        for name, node in zip(entries, renderer.entry_types[direction], strict=True):
            bodies[rule_files[name]].append(node.public_xcode_func_sig().strip() + ";")

    for owner, declarations in renderer.storage_types.items():
        bodies[group[owner]][0:0] = sorted(declarations)
    for name in [common, *files]:
        includes = []
        if name == common:
            includes.extend(("<stdbool.h>", "<stddef.h>", "<stdint.h>"))
        else:
            includes.append('"common.cbor.h"')
        required = graph[name] if group[name] == name else {group[name]}
        includes.extend(f'"{schema_header(dep)}"' for dep in sorted(required - {common}))
        body = "\n\n".join(bodies[name])
        if "struct zcbor_string" in body:
            includes.append("<zcbor_common.h>")
        if body:
            body = (
                f'#ifdef __cplusplus\nextern "C" {{\n#endif\n\n{body}\n\n#ifdef __cplusplus\n}}\n#endif'
            )
        if name == common:
            body = f"#define {renderer.default_max_qty_define} {renderer.default_max_qty}\n" + body
        filename = schema_header(name)
        (out / filename).write_text(
            _header(config, config.guard_prefix + renderer.header_guard(filename), includes, body),
            encoding="utf-8",
        )


def generate_codecs(zcbor, schemas, entries, out: Path, config, compact=False):
    modes = ["decode", "encode"]
    files = {schema.stem: schema.read_text(encoding="utf-8") for schema in schemas}
    rule_files = {}
    for name, source in files.items():
        for rule in zcbor.CddlParser.get_types(source):
            rule_files.setdefault(rule, name)
    source = "\n".join(files.values())
    qty = zcbor.defaults["default_max_qty"]
    qty_define = config.prefix.upper() + "CBOR_DEFAULT_MAX_QTY"
    codegen = generator(zcbor, config)
    rules = {
        mode: codegen.from_cddl(
            mode=mode,
            cddl_string=source,
            entry_type_names=entries,
            short_names=True,
            unordered_maps=True,
            default_max_qty_define=qty_define,
        ).my_types
        for mode in modes
    }

    # Measure the wire schema before applying the inline C storage.
    definitions = rules["encode"]
    bounds = {}
    for name in entries:
        node = definitions[name]
        try:
            bounds[name] = (
                payload_bound(node, definitions, input_budget=False),
                payload_bound(node, definitions, input_budget=True),
            )
        except UnboundedPayload:
            # A borrowed string or open repetition has no finite wire budget.
            continue

    for definitions in rules.values():
        shapes = configure_types(definitions, rule_files, config)

    class SchemaRenderer(zcbor.CodeRenderer):
        storage_codecs = shapes
        storage_types = defaultdict(set)
        for shape in shapes:
            if declaration := shape.declaration():
                storage_types[getattr(shape, "owner", "common")].add(declaration)

        def render_h_file(self, type_def_file, header_guard, mode):
            return _header(config, header_guard, [f'"{type_def_file}"'])

        def render_type_file(self, header_guard, modes):
            _write_headers(self, modes, rules[modes[0]], rule_files, files, entries, bounds, out, config)
            return _header(config, header_guard, [f'"{schema_header(name)}"' for name in files])

    renderer = SchemaRenderer(
        modes=modes,
        entry_types={m: [rules[m][e] for e in entries] for m in modes},
        default_max_qty=qty,
        default_max_qty_define=qty_define,
        **({"compact_maps": True} if compact else {}),
    )
    with ExitStack() as stack:

        def output(name):
            return stack.enter_context((out / name).open("w", encoding="utf-8"))

        headers = {m: output(f"{config.codec}_{m}.h") for m in modes}
        sources = {m: output(f"{config.codec}_{m}.c") for m in modes}
        if compact:
            sources["tables"] = output(f"{config.codec}_tables.c")
        renderer.render(modes, headers, sources, output(f"{config.codec}_types.h"), "", quiet=True)
