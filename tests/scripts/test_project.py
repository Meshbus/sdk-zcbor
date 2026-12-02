# SPDX-FileCopyrightText: FoBE Studio
# SPDX-License-Identifier: Apache-2.0

from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

MODULE = Path(__file__).resolve().parents[2]


def generate_codecs(schemas, entries, out, compact=False):
    with TemporaryDirectory() as directory:
        source = Path(directory)
        for schema in schemas:
            (source / schema.name).write_bytes(schema.read_bytes())
        config = source / "project.toml"
        config.write_text('public = []\nprefix = "sample_"\ncodec = "test"\n')
        subprocess.run(
            [
                sys.executable,
                MODULE / "zcbor/zcbor.py",
                "project",
                "--config",
                config,
                "--schema-dir",
                source,
                "--output-dir",
                out,
                "--entry-types",
                *entries,
                *(["--compact-maps"] if compact else []),
            ],
            check=True,
        )


class SchemaHeaderTests(unittest.TestCase):
    def compile_caller(self, out, header, body):
        for compiler, language, standard in (("cc", "c", "c11"), ("c++", "c++", "c++11")):
            with self.subTest(header=header, language=language):
                subprocess.run(
                    [
                        compiler,
                        "-std=" + standard,
                        "-Werror",
                        "-fsyntax-only",
                        "-I",
                        out,
                        "-I",
                        MODULE / "include",
                        "-x",
                        language,
                        "-",
                    ],
                    input=f'#include "{header}"\n{body}\n',
                    text=True,
                    check=True,
                )

    def test_tagged_payload_bounds(self):
        with TemporaryDirectory() as directory:
            work = Path(directory)
            (work / "project.toml").write_text('public = ["record", "outer"]\n')
            schema = work / "tags.cddl"
            schema.write_text("record = #6.23(bstr .size 8)\nouter = #6.256(record)\n")
            command = self.project_command(work)
            subprocess.run(command, check=True)
            public_header = work / "out/tags.cbor.h"
            header = public_header.read_text()
            for rule, encoded, incoming in [("RECORD", 10, 26), ("OUTER", 13, 35)]:
                self.assertIn(f"#define ZCBOR_{rule}_ENCODED_MAX {encoded}U", header)
                self.assertIn(f"#define ZCBOR_{rule}_INPUT_MAX {incoming}U", header)

            schema.write_text(schema.read_text().replace("#6.256(", "#6.4294967296("))
            result = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            self.assertIn("CBOR tag exceeds uint32", result.stderr)
            self.assertEqual(public_header.read_text(), header)

    def test_schema_edit_updates_both_public_bounds(self):
        with TemporaryDirectory() as directory:
            out = Path(directory)
            schema = out / "sample_settings.cddl"
            for capacity, encoded, incoming in [(23, 54, 91), (24, 58, 93)]:
                schema.write_text(
                    f"item = bstr .size (0..{capacity})\nsample-settings = {{ ? 24 => [0*2 item] }}\n"
                )
                generate_codecs([schema], ["sample-settings"], out)
                header = (out / "sample_settings.cbor.h").read_text()
                self.assertIn(f"#define SAMPLE_SAMPLE_SETTINGS_ENCODED_MAX {encoded}U", header)
                self.assertIn(f"#define SAMPLE_SAMPLE_SETTINGS_INPUT_MAX {incoming}U", header)

            # A definite 256-item array needs a three-byte head. The value
            # -25 uses unsigned argument 24 and therefore two bytes.
            schema.write_text("sample-settings = {1 => [0*256 -25..-1]}\n")
            generate_codecs([schema], ["sample-settings"], out)
            header = (out / "sample_settings.cbor.h").read_text()
            self.assertIn("#define SAMPLE_SAMPLE_SETTINGS_ENCODED_MAX 518U", header)
            self.assertIn("#define SAMPLE_SAMPLE_SETTINGS_INPUT_MAX 2331U", header)

            schema.write_text("sample-settings = {1 => uint .size 1, 2 => 0...24}\n")
            generate_codecs([schema], ["sample-settings"], out)
            header = (out / "sample_settings.cbor.h").read_text()
            self.assertIn("#define SAMPLE_SAMPLE_SETTINGS_ENCODED_MAX 7U", header)
            self.assertIn("#define SAMPLE_SAMPLE_SETTINGS_INPUT_MAX 45U", header)

    def test_bounded_storage_is_independent_of_filename(self):
        with TemporaryDirectory() as directory:
            out = Path(directory)
            source = (
                "secret = (bstr .size 16) / (bstr .size 32)\n"
                "entry = {&(secret: 1) => secret, &(name: 2) => tstr .size (0..31), &(data: 3) => bstr}\n"
            )
            for stem in ("example", "example_settings", "example_record", "example_mgmt"):
                with self.subTest(stem=stem):
                    schema = out / (stem + ".cddl")
                    schema.write_text(source)
                    generate_codecs([schema], ["entry"], out)
                    self.compile_caller(
                        out,
                        stem + ".cbor.h",
                        """
                        void consume(sample_entry *v) {
                            char (*name)[32] = &v->name;
                            uint8_t (*bytes)[32] = &v->secret.bytes;
                            (void)name; (void)bytes;
                            (void)v->data.value;
                        }
                    """,
                    )

    def test_compact_inline_fields_and_callback_fallback(self):
        with TemporaryDirectory() as directory:
            out = Path(directory)
            schema = out / "values.cddl"
            sparse = " / ".join(f"(bstr .size {n})" for n in range(0, 32, 2))
            schema.write_text(
                f"many-lengths = {sparse}\n"
                "two-lengths = (bstr .size 4) / (bstr .size 2)\n"
                "entry = {1 => bstr .size 0, ? 2 => tstr .size (0..8), "
                "3 => two-lengths, 4 => bstr, 5 => many-lengths}\n"
            )
            generate_codecs([schema], ["entry"], out, compact=True)
            fields = re.findall(
                r", (\d+), \(ZCBOR_COMPACT_(\w+) <<", (out / "test_tables.c").read_text()
            )
            self.assertEqual(
                fields,
                [
                    ("1", "INLINE_BSTR"),
                    ("2", "INLINE_TSTR"),
                    ("3", "INLINE_BSTR"),
                    ("4", "BSTR"),
                    ("5", "VALUE"),
                ],
            )

    def test_cross_file_dependencies_in_both_directions(self):
        with TemporaryDirectory() as directory:
            out = Path(directory)
            first, second = out / "first.cddl", out / "second.cddl"
            first.write_text("first = {1 => second-leaf}\nfirst-leaf = [x: int, y: int]\n")
            second.write_text("second = {1 => first-leaf}\nsecond-leaf = [a: bool, b: int]\n")
            generate_codecs([first, second], ["first", "second"], out)
            self.compile_caller(
                out,
                "first.cbor.h",
                """
                int first(const uint8_t *p, size_t n, struct sample_second_leaf *s) {
                    return cbor_decode_first(p, n, s, NULL);
                }
            """,
            )
            self.compile_caller(
                out,
                "second.cbor.h",
                """
                int second(uint8_t *p, size_t n, const struct sample_first_leaf *s) {
                    return cbor_encode_second(p, n, s, NULL);
                }
            """,
            )

    def test_public_dependency_closure(self):
        with TemporaryDirectory() as directory:
            work = Path(directory)
            config = work / "project.toml"
            config.write_text('public = ["report"]\nprefix = "app_"')
            (work / "public.cddl").write_text("report = {&(item: 1) => item}\n")
            (work / "types.cddl").write_text("item = {&(enabled: 1) => bool, &(count: 2) => uint}\n")
            (work / "extra.cddl").write_text("extra = [value: uint]\n")
            out = work / "out"
            command = self.project_command(work)
            subprocess.run([*command, "--compact-maps", "--add-entry", "extra"], check=True)
            self.assertTrue((out / "extra.cbor.h").is_file())
            self.assertTrue((out / "codec_tables.c").is_file())
            subprocess.run([*command, "--public-headers"], check=True)
            self.assertEqual(
                {p.name for p in out.iterdir()}, {"public.cbor.h", "common.cbor.h", "types.cbor.h"}
            )
            self.compile_caller(out, "public.cbor.h", "app_report report;")
            config.write_text(
                config.read_text() + '\n[layout.report.fields]\ntypo = { presence = "flag" }'
            )
            result = subprocess.run(command, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("report.typo", result.stderr)

    def project_command(self, work):
        return [
            sys.executable,
            MODULE / "zcbor/zcbor.py",
            "project",
            "--config",
            work / "project.toml",
            "--schema-dir",
            work,
            "--output-dir",
            work / "out",
        ]

    def test_extended_public_rule_belongs_to_its_base_schema(self):
        for base, extension in (
            ("record = 1 / 2", "record /= payload"),
            ("record = (enabled: bool)", "record //= (data: payload)"),
        ):
            for base_stem, extension_stem in (("a", "b"), ("b", "a")):
                with (
                    self.subTest(extension=extension, base_stem=base_stem),
                    TemporaryDirectory() as directory,
                ):
                    work = Path(directory)
                    out = work / "out"
                    (work / "project.toml").write_text('public = ["record"]\n')
                    (work / f"{base_stem}.cddl").write_text(base + "\n")
                    (work / f"{extension_stem}.cddl").write_text(extension + "\n")
                    (work / "values.cddl").write_text("payload = [valid: bool, sequence: uint]\n")
                    command = self.project_command(work)
                    header = f"{base_stem}.cbor.h"
                    expected = {header, "common.cbor.h", "values.cbor.h"}
                    listing = subprocess.check_output([*command, "--list-public-headers"], text=True)
                    self.assertEqual(set(listing.strip().split(";")), expected)
                    subprocess.run([*command, "--public-headers"], check=True)
                    self.assertEqual({p.name for p in out.iterdir()}, expected)
                    exported = {name: (out / name).read_bytes() for name in expected}
                    self.assertIn(b"#define ZCBOR_RECORD_ENCODED_MAX", exported[header])
                    self.compile_caller(
                        out,
                        header,
                        """
                        int consume(const uint8_t *p, size_t n, zcbor_record *value) {
                            return cbor_decode_record(p, n, value, NULL);
                        }
                        """,
                    )

                    subprocess.run(command, check=True)
                    self.assertEqual({name: (out / name).read_bytes() for name in expected}, exported)
                    self.assertNotIn(
                        b"cbor_decode_record", (out / f"{extension_stem}.cbor.h").read_bytes()
                    )

    def test_configured_c_identifiers_reject_keywords(self):
        with TemporaryDirectory() as directory:
            work = Path(directory)
            config = work / "project.toml"
            (work / "record.cddl").write_text(
                "record = {? &(flag: 1) => bool, &(number: 2) => 0..1}\n"
                "choice-off = 0\nchoice-on = 1\n"
            )
            for keyword, layout in (
                ("while", '[layout.record.fields]\nflag = { name = "while" }'),
                ("class", '[layout.record.fields]\nflag = { presence = "class" }'),
                ("_Atomic", '[layout.record]\ntag = "_Atomic"'),
                ("and", '[layout.record.fields]\nnumber = { enum = "and", literals = "choice-" }'),
            ):
                with self.subTest(keyword=keyword):
                    config.write_text('public = ["record"]\n' + layout)
                    result = subprocess.run(self.project_command(work), capture_output=True, text=True)
                    self.assertEqual(result.returncode, 2)
                    self.assertIn(f"reserved C/C++ identifier: {keyword!r}", result.stderr)
                    self.assertEqual(list((work / "out").iterdir()), [])

            config.write_text(
                'public = ["record"]\nprefix = "struct"\nguard_prefix = "enum"\ncodec = "switch"\n'
                'tag_prefixes = { record = "while" }\n'
                '[layout.record]\noptional_presence_prefix = "class"\n'
                '[layout.record.fields]\nnumber = { name = "atomic_int" }\n'
            )
            subprocess.run(self.project_command(work), check=True)
            self.compile_caller(
                work / "out",
                "switch_types.h",
                "bool present(whilerecord *record) { return record->classflag && record->atomic_int; }",
            )

    def test_composed_c_identifiers_reject_keywords(self):
        with TemporaryDirectory() as directory:
            work = Path(directory)
            config = work / "project.toml"
            schema = work / "test.cddl"
            for definition, settings in (
                ("[flag: bool, value: uint]", 'tag_prefixes = { ile = "wh" }'),
                ("bstr .size 8", 'prefix = "wh"'),
                ('{? &(ile: 1) => bool}', '[layout.ile]\noptional_presence_prefix = "wh"'),
            ):
                with self.subTest(definition=definition):
                    schema.write_text(f"ile = {definition}\n")
                    config.write_text('public = ["ile"]\n' + settings)
                    result = subprocess.run(self.project_command(work), capture_output=True, text=True)
                    self.assertEqual(result.returncode, 2)
                    self.assertIn("reserved C/C++ identifier: 'while'", result.stderr)


if __name__ == "__main__":
    unittest.main()
