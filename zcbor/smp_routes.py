# SPDX-FileCopyrightText: FoBE Studio
# SPDX-License-Identifier: Apache-2.0

"""Compile versioned SMP group and operation declarations from CDDL."""

from pathlib import Path
import re


def _value(rule, kind: str, name: str):
    if rule.type != kind or set(rule.modifiers) != {"value"}:
        raise ValueError(f"{name}: expected a single {kind.lower()} value")
    return rule.value


def _members(rule, name: str) -> dict:
    members = {}
    for member in _value(rule, "LIST", name):
        if member.label is None or member.label in members:
            raise ValueError(f"{name}: expected unique labels, got {member.label!r}")
        members[member.label] = member
    return members


def read_rules(zcbor, schemas):
    source = "\n".join(schema.read_text(encoding="utf-8") for schema in schemas)
    try:
        return zcbor.CddlParser.from_cddl(cddl_string=source).my_types
    except zcbor.CddlParsingError as error:
        raise ValueError(zcbor.format_parsing_error(error)) from error


def management_groups(rule_names):
    return sorted(
        name.removesuffix("-mgmt-commands") for name in rule_names if name.endswith("-mgmt-commands")
    )


def compile_routes(rules: dict, groups: list[str], macro_prefix: str):
    """Validate private routes shared by the firmware and host generators."""
    declarations = {}
    entries = {}
    routes = []
    group_ids = set()
    versions = set()

    for group in groups:
        group_rule = f"{group}-mgmt-group-id"
        commands_rule = f"{group}-mgmt-commands"
        for name in (group_rule, commands_rule):
            if name not in rules:
                raise ValueError(f"{group}: missing CDDL rule {name}")
        group_id = _value(rules[group_rule], "UINT", group_rule)
        if not 0x0100 < group_id <= 0xFFFF or group_id & 0xFF == 0:
            raise ValueError(f"{group_rule}: version and group bytes must each be in 1..255")
        if group_id in group_ids:
            raise ValueError(f"{group_rule}: duplicate group ID {group_id:#06x}")
        group_ids.add(group_id)
        versions.add(group_id >> 8)

        prefix = macro_prefix + group.upper().replace("-", "_")
        group_macro = f"{prefix}_GROUP"
        if group_macro in declarations:
            raise ValueError(f"{group_rule}: duplicate generated name {group_macro}")
        declarations[group_macro] = f"{group_id:#06x}U"
        commands = _members(rules[commands_rule], commands_rule)
        if not commands:
            raise ValueError(f"{commands_rule}: expected at least one command")
        command_ids = set()
        for command, rule in commands.items():
            name = f"{commands_rule}/{command}"
            if not re.fullmatch(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*", command):
                raise ValueError(f"{name}: invalid command label")
            fields = _members(rule, name)
            if fields.keys() - {"id", "read", "write"} or "id" not in fields or len(fields) < 2:
                raise ValueError(f"{name}: expected id and at least one of read or write")
            command_id = _value(fields["id"], "UINT", f"{name}/id")
            if not 0 <= command_id <= 255:
                raise ValueError(f"{name}/id: expected a command ID in 0..255")
            if command_id in command_ids:
                raise ValueError(f"{name}: duplicate command ID {command_id}")
            command_ids.add(command_id)

            macro = f"{prefix}_{command.upper().replace('-', '_')}"
            if macro == macro_prefix + "PROTOCOL_VERSION" or macro in declarations:
                raise ValueError(f"{name}: duplicate generated name {macro}")
            declarations[macro] = f"{command_id}U"

            for op in ("read", "write"):
                if op in fields:
                    payloads = _members(fields[op], f"{name}/{op}")
                    if payloads.keys() != {"request", "response"}:
                        raise ValueError(f"{name}/{op}: expected request and response")
                    route = {
                        "group_id": group_id,
                        "command_id": command_id,
                        "op": op,
                        "service": group,
                        "command": command,
                    }
                    for direction in ("request", "response"):
                        entry = _value(payloads[direction], "OTHER", f"{name}/{op}/{direction}")
                        entries[entry] = None
                        route[direction] = entry
                    routes.append(route)

    if len(versions) != 1:
        raise ValueError("private SMP groups must share one protocol version")
    (version,) = versions
    return version, declarations, list(entries), routes


def write_routes(output: Path, version, declarations, prefix, guard):
    header = [
        "/* Generated from CDDL by zcbor. */",
        "/* SPDX-License-Identifier: Apache-2.0 */",
        f"#ifndef {guard}",
        f"#define {guard}",
        f"#define {prefix}PROTOCOL_VERSION {version}U",
        *(f"#define {name} {value}" for name, value in declarations.items()),
        "#endif",
        "",
    ]
    output.write_text("\n".join(header), encoding="utf-8")
