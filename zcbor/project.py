# SPDX-FileCopyrightText: FoBE Studio
# SPDX-License-Identifier: Apache-2.0

"""Generate a multi-file CDDL project with a declarative public C layout."""

from dataclasses import dataclass
from importlib import import_module
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import tomllib

if __package__:
    from .project_headers import file_dependencies, generate_codecs, schema_header
    from .project_layout import identifier, valid_keys
    from .host_types import host_types
    from .smp_routes import compile_routes, management_groups, read_rules, write_routes
else:
    from project_headers import file_dependencies, generate_codecs, schema_header
    from project_layout import identifier, valid_keys
    from host_types import host_types
    from smp_routes import compile_routes, management_groups, read_rules, write_routes


@dataclass
class Project:
    prefix: str
    guard_prefix: str
    codec: str
    public: list
    tag_prefixes: dict
    layout: dict
    header_notice: str

    @classmethod
    def load(cls, path):
        with path.open("rb") as stream:
            conf = tomllib.load(stream)
        valid_keys(
            conf,
            {"prefix", "guard_prefix", "codec", "public", "tag_prefixes", "layout", "header_notice"},
            path,
        )
        if not isinstance(conf.get("public"), list) or not all(
            isinstance(v, str) for v in conf["public"]
        ):
            raise ValueError(f"{path}: public must be an array of rule names")
        for key in ("tag_prefixes", "layout"):
            if not isinstance(conf.get(key, {}), dict):
                raise ValueError(f"{path}: {key} must be a table")
        tags = {identifier(k): identifier(v) for k, v in conf.get("tag_prefixes", {}).items()}
        notice = conf.get("header_notice", "")
        if not isinstance(notice, str) or "*/" in notice:
            raise ValueError(f"{path}: invalid C header notice")
        return cls(
            identifier(conf.get("prefix", "zcbor_")),
            identifier(conf.get("guard_prefix", "ZCBOR_")),
            identifier(conf.get("codec", "codec")),
            conf["public"],
            dict(sorted(tags.items(), key=lambda item: -len(item[0]))),
            conf.get("layout", {}),
            notice,
        )


def add_parser(subparsers, zcbor):
    parser = subparsers.add_parser("project", help=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--schema-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--entry-types", nargs="+", help="Override default public codec entries")
    parser.add_argument(
        "--add-entry", action="append", default=[], help="Add another codec or model root"
    )
    parser.add_argument("--smp", nargs="*", help="Include versioned SMP routes (default: all groups)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--public-headers", action="store_true")
    mode.add_argument("--list-public-headers", action="store_true")
    mode.add_argument(
        "--host-model", action="store_true", help="Print JSON types and SMP routes to stdout"
    )
    mode.add_argument(
        "--client-language",
        choices=("swift", "kotlin", "typescript"),
        help="Generate host types and CBOR codecs for the selected entry types",
    )
    parser.add_argument("--compact-maps", action="store_true")

    def process(args):
        try:
            generate(zcbor, args)
        except zcbor.CddlParsingError as exc:
            parser.error(zcbor.format_parsing_error(exc))
        except (OSError, ValueError) as exc:
            parser.error(str(exc))

    parser.set_defaults(process=process)


def generate(zcbor, args):
    config = Project.load(args.config)
    schemas = sorted(args.schema_dir.glob("*.cddl"))
    if not schemas or any(s.stem == "common" for s in schemas):
        raise ValueError("expected CDDL files; common is reserved for shared declarations")
    owners = {
        rule: path.stem
        for path in schemas
        for rule in zcbor.CddlParser.get_types(path.read_text(encoding="utf-8"))
    }
    entries = list(config.public if args.entry_types is None else args.entry_types)
    if args.host_model or (args.client_language and args.smp is not None):
        entries = list(args.entry_types or [])
    entries.extend(args.add_entry)
    unknown = (set(config.public) | set(entries) | config.layout.keys()) - owners.keys()
    if unknown:
        raise ValueError(f"unknown configured rules: {sorted(unknown)}")
    if args.public_headers or args.list_public_headers:
        if args.smp is not None or args.add_entry or args.entry_types or args.compact_maps:
            raise ValueError("public header exports take their roots from the project configuration")
        rules = read_rules(zcbor, schemas)
        deps = file_dependencies(rules, owners, (s.stem for s in schemas))
        public_files = {"common", *(owners[name] for name in config.public)}
        pending = list(public_files)
        while pending:
            missing = deps[pending.pop()] - public_files
            public_files.update(missing)
            pending.extend(missing)
        public_headers = {schema_header(stem) for stem in public_files}
    if args.list_public_headers:
        print(";".join(sorted(public_headers)))
        return
    version, declarations, routes = None, {}, []
    macro = config.prefix.upper() + "SMP_"
    if args.smp is not None or args.host_model or args.client_language:
        rules = read_rules(zcbor, schemas)
        if args.smp is not None:
            version, declarations, operation_entries, routes = compile_routes(
                rules, args.smp or management_groups(rules), macro
            )
            entries.extend(operation_entries)
    entries = list(dict.fromkeys(entries))
    if args.host_model:
        print(json.dumps({"version": version, "types": host_types(rules, entries), "routes": routes}))
        return
    if not args.output_dir:
        raise ValueError("--output-dir is required for generated code")
    out = args.output_dir
    if args.client_language:
        if args.compact_maps:
            raise ValueError("--compact-maps applies only to C output")
        if not entries:
            raise ValueError("client generation needs at least one entry type")
        language = args.client_language
        filenames = {"swift": "Models.swift", "kotlin": "Models.kt", "typescript": "models.ts"}
        module = import_module(f"{__package__ + '.' if __package__ else ''}host_{language}")
        source = getattr(module, f"render_{language}")(host_types(rules, entries, for_client=True))
        out.mkdir(parents=True, exist_ok=True)
        target = out / filenames[language]
        data = source.encode("utf-8")
        if not target.exists() or target.read_bytes() != data:
            with TemporaryDirectory(dir=out) as temp:
                staged = Path(temp) / target.name
                staged.write_bytes(data)
                staged.replace(target)
        return
    out.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=out) as temp:
        stage = Path(temp)
        if version is not None:
            write_routes(
                stage / "smp_routes.h",
                version,
                declarations,
                macro,
                config.guard_prefix + "SMP_ROUTES_H_",
            )
        generate_codecs(zcbor, schemas, entries, stage, config, args.compact_maps)
        expected = public_headers if args.public_headers else {f.name for f in stage.iterdir()}
        for source in stage.iterdir():
            if source.name not in expected:
                continue
            target = out / source.name
            if not target.exists() or target.read_bytes() != source.read_bytes():
                source.replace(target)
        candidates = set(out.glob("*.cbor.h"))
        for suffix in ("types.h", "decode.h", "encode.h", "decode.c", "encode.c", "tables.c"):
            candidates.add(out / f"{config.codec}_{suffix}")
        candidates.add(out / "smp_routes.h")
        for path in candidates:
            if path.name not in expected and path.is_file():
                data = path.read_bytes()
                if data.startswith(
                    (b"/* Generated from CDDL by zcbor. */", b"/*\n * Generated using zcbor version")
                ):
                    path.unlink()
