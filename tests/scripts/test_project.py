# SPDX-FileCopyrightText: FoBE Studio
# SPDX-License-Identifier: Apache-2.0

import json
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

    def test_public_dependency_closure_and_smp_exports(self):
        with TemporaryDirectory() as directory:
            work = Path(directory)
            config = work / "project.toml"
            config.write_text('public = ["report"]\nprefix = "app_"')
            (work / "public.cddl").write_text("report = {&(item: 1) => item}\n")
            (work / "types.cddl").write_text("item = {&(enabled: 1) => bool, &(count: 2) => uint}\n")
            service = work / "service.cddl"
            routes = (
                "demo-mgmt-group-id = 0x0102\n"
                "demo-mgmt-commands = [status: [id: 3, read: [request: report, response: report]]]"
            )
            service.write_text(routes)
            out = work / "out"
            command = [
                sys.executable,
                MODULE / "zcbor/zcbor.py",
                "project",
                "--config",
                config,
                "--schema-dir",
                work,
                "--output-dir",
                out,
            ]
            subprocess.run([*command, "--smp", "--compact-maps"], check=True)
            smp = (out / "smp_routes.h").read_text()
            model = json.loads(subprocess.check_output([*command, "--smp", "--host-model"]))
            (route,) = model["routes"]
            self.assertEqual(set(model["types"]), {"report", "item"})
            self.assertIn(f"APP_SMP_DEMO_GROUP {route['group_id']:#06x}U", smp)
            self.assertIn(f"APP_SMP_DEMO_STATUS {route['command_id']}U", smp)
            self.assertEqual(
                (route["op"], route["request"], route["response"]), ("read", "report", "report")
            )
            service.write_text(routes.replace("id: 3", "id: 256"))
            for flags in (["--smp"], ["--smp", "--host-model"]):
                result = subprocess.run([*command, *flags], capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("command ID", result.stderr)
            self.assertEqual(smp, (out / "smp_routes.h").read_text())
            service.write_text(routes)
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


if __name__ == "__main__":
    unittest.main()
