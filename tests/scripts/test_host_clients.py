# SPDX-FileCopyrightText: FoBE Studio
# SPDX-License-Identifier: Apache-2.0

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


MODULE = Path(__file__).resolve().parents[2]
CLIENTS = {"swift": "Models.swift", "kotlin": "Models.kt", "typescript": "models.ts"}
UINT64_MAX = 18446744073709551615
SCHEMA = f"""
record = measured / counted
measured = [{UINT64_MAX}, 0, payload: reading]
counted = [{UINT64_MAX}, 1, payload: reading]
reading = {{
    &(single: 1) => float32,
    &(double: 2) => float64,
    &(count: 3) => 0..{UINT64_MAX},
    &(rate: 4) => 1 / 2 / 4 / 5 / 10,
    &(secret: 5) => secret,
    &(position: 6) => position,
}}
secret = (bstr .size 0) / (bstr .size (8..16))
position = [offset: -100..100, length: 0..100]
"""


class HostClientTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        work = Path(directory.name)
        self.schema = work / "records.cddl"
        config = work / "project.toml"
        config.write_text('public = ["record"]\n', encoding="utf-8")
        self.output = work / "generated"
        self.command = [
            sys.executable, "-B", MODULE / "zcbor/zcbor.py", "project",
            "--config", config, "--schema-dir", work,
        ]

    def generate(self, language):
        return subprocess.run(
            [*self.command, "--output-dir", self.output, "--client-language", language],
            capture_output=True, text=True,
        )

    def test_unsupported_clients_preserve_previous_output(self):
        self.schema.write_text(SCHEMA, encoding="utf-8")
        previous = {}
        for language, filename in CLIENTS.items():
            with self.subTest(language=language):
                result = self.generate(language)
                self.assertEqual(result.returncode, 0, result.stderr)
                generated = (self.output / filename).read_bytes()
                self.assertIn(str(UINT64_MAX).encode(), generated)
                previous[filename] = generated

        replacements = (
            ("record = float\n", "require exactly float32 or float64"),
            ("record = float16\n", "require exactly float32 or float64"),
            ("record = float16-32\n", "require exactly float32 or float64"),
            ("record = float32-64\n", "require exactly float32 or float64"),
            (SCHEMA.replace("float32", "float32 .ge 0.0"), "float bounds"),
            (SCHEMA.replace("float64", "float64 .lt 1.0"), "float bounds"),
            (
                SCHEMA.replace("float32", "sample") + "sample = float32 .ge 0.0\n",
                "float bounds",
            ),
            ("record = 0.0..10.0\n", "float bounds"),
            ("record = {? &(count: 1) => (0..255) .default 0}\n", "CDDL .default"),
            ('record = &(low: "0", high: "1")\n', "literal of type TSTR"),
            (SCHEMA.replace(str(UINT64_MAX) + ", 0", '"1", 0'), "literal of type TSTR"),
            (
                "record = {&(value: 1) => #6.1 sample}\nsample = float32\n",
                "host CDDL control",
            ),
            ("record = {&(count: #6.1 1) => 0..255}\n", "host map member"),
            ("record = ? 0..255\n", "require one unkeyed item"),
            ("record = (? 0) / 1\n", "require one unkeyed item"),
            (SCHEMA.replace("measured / counted", "measured // counted"), "group choice"),
            ("record = {? &(next: 1) => link}\nlink = [item: record]\n", "recursive "),
            (
                "record = {&(a-b: 1) => 0..255, &(a_b: 2) => 0..255}\n",
                "identifiers or wire values collide",
            ),
        )
        for schema, message in replacements:
            self.schema.write_text(schema, encoding="utf-8")
            for language in CLIENTS:
                with self.subTest(language=language, schema=schema):
                    result = self.generate(language)
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertIn(message, result.stderr)
                    self.assertNotIn("Traceback", result.stderr)
            self.assertEqual({file.name: file.read_bytes() for file in self.output.iterdir()}, previous)

    def test_json_projection_stays_compatible(self):
        self.schema.write_text(
            f"""
record = {{
    ? &(count: 1) => (0..{UINT64_MAX}) .default 0,
    &(sample: 2) => float16-32,
    &(tag: 3) => {UINT64_MAX},
    &(text: 4) => "{UINT64_MAX}",
}}
""",
            encoding="utf-8",
        )
        result = subprocess.run(
            [*self.command, "--host-model", "--entry-types", "record"],
            capture_output=True, text=True, check=True,
        )
        self.assertEqual(json.loads(result.stdout), {
            "types": {"record": {"kind": "map", "fields": [
                {"name": "count", "key": 1, "optional": True,
                 "type": {"kind": "integer", "min": 0, "max": str(UINT64_MAX)}},
                {"name": "sample", "key": 2, "optional": False,
                 "type": {"kind": "float", "width": 32}},
                {"name": "tag", "key": 3, "optional": False,
                 "type": {"kind": "literal", "value": str(UINT64_MAX)}},
                {"name": "text", "key": 4, "optional": False,
                 "type": {"kind": "literal", "value": str(UINT64_MAX)}},
            ]}},
        })

    def test_typescript_tuple_labels_can_use_reserved_words(self):
        self.schema.write_text("record = [class: bool, tracking-flags: 0..255]\n", encoding="utf-8")
        result = self.generate("typescript")
        self.assertEqual(result.returncode, 0, result.stderr)
        generated = (self.output / CLIENTS["typescript"]).read_text(encoding="utf-8")
        self.assertIn("readonly [_class: boolean, trackingFlags: number]", generated)

    def test_typescript_models_cannot_shadow_runtime_globals(self):
        for name in ("math", "symbol"):
            with self.subTest(name=name):
                self.schema.write_text(
                    f"record = {{&(op: 1) => {name}, &(value: 2) => float32}}\n"
                    f"{name} = &(sum: 0, difference: 1)\n",
                    encoding="utf-8",
                )
                result = self.generate("typescript")
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("identifiers or wire values collide", result.stderr)
                self.assertFalse((self.output / CLIENTS["typescript"]).exists())

    def test_typescript_runtime_accepts_structural_models_and_cross_realm_bytes(self):
        node = shutil.which("node")
        node_modules = Path(os.environ.get("ZCBOR_TYPESCRIPT_NODE_MODULES", MODULE / "node_modules")).resolve()
        compiler = os.environ.get("TSC") or shutil.which("tsc", path=os.pathsep.join([
            str(node_modules / ".bin"), os.environ.get("PATH", ""),
        ]))
        if not node or not compiler or not (node_modules / "@cbortech/cbor/package.json").is_file():
            self.skipTest("Node.js, TypeScript and @cbortech/cbor are required")
        self.schema.write_text(
            """
record = {
    &(active: 1) => bool,
    ? &(index: 2) => 0..255,
    ? &(secret: 3) => (bstr .size 2),
    ? &(to-string: 4) => bool,
}
""",
            encoding="utf-8",
        )
        result = self.generate("typescript")
        self.assertEqual(result.returncode, 0, result.stderr)
        (self.output.parent / "node_modules").symlink_to(node_modules, target_is_directory=True)
        (self.output.parent / "package.json").write_text('{"type":"module"}\n', encoding="utf-8")
        fixture = Path(__file__).with_name("host_typescript.test.mjs")
        shutil.copy(fixture, self.output)
        subprocess.run(
            [compiler, "--strict", "--exactOptionalPropertyTypes", "--target", "es2022",
             "--module", "esnext", "--moduleResolution", "bundler", "--skipLibCheck", "models.ts"],
            cwd=self.output, check=True,
        )
        result = subprocess.run(
            [node, "--test", self.output / fixture.name],
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_kotlin_companion_collision_preserves_previous_output(self):
        self.schema.write_text(SCHEMA, encoding="utf-8")
        result = self.generate("kotlin")
        self.assertEqual(result.returncode, 0, result.stderr)
        model = self.output / CLIENTS["kotlin"]
        previous = model.read_bytes()

        self.schema.write_text(
            "record = {&(item: 1) => companion}\n"
            "companion = {&(value: 1) => bool}\n",
            encoding="utf-8",
        )
        result = self.generate("kotlin")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("identifiers or wire values collide: 'Companion'", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(model.read_bytes(), previous)


if __name__ == "__main__":
    unittest.main()
