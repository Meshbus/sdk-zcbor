# SPDX-FileCopyrightText: FoBE Studio
# SPDX-License-Identifier: Apache-2.0

import cbor2
import subprocess
import sys
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless


ROOT = Path(__file__).resolve().parents[2]
SCHEMA = """
sample = {
    &(enabled: 0) => bool,
    &(signed-value: 7) => -300..300,
    ? &(token: 24) => bstr .size (1..6),
    &(mode: 22) => mode,
    &(label: 65535) => tstr .size (1..8),
}
mode = &(off: 0, on: 1, automatic: 2)
wrapper = {"nested": sample}
"""


def c_bytes(data):
    return ", ".join(str(byte) for byte in data)


@skipUnless(which("cc"), "a host C compiler is required")
class TestCompactMaps(TestCase):
    def test_regular_and_compact_accept_the_same_payloads(self):
        mandatory = {0: False, 7: -300, 22: 2, 65535: "example"}
        full = {**mandatory, 24: b"token"}
        ordered = {key: full[key] for key in (0, 7, 24, 22, 65535)}
        reverse = dict(reversed(list(full.items())))
        good = [mandatory, full, reverse]
        bad = [
            {key: value for key, value in full.items() if key != 7},
            {**full, 7: -301}, {**full, 65535: ""},
            {**full, 0: 1}, {**full, 22: 3},
            {**full, 24: b""}, {**full, 33: 0},
        ]
        full_bytes = cbor2.dumps(full)
        duplicate = bytes([0xA6]) + full_bytes[1:] + bytes([0, 0xF5])
        indefinite = bytes([0xBF]) + cbor2.dumps(reverse)[1:] + bytes([0xFF])
        # Replace the first key (0) with an eight-byte argument.
        wide_key = bytes([0x1B]) + (0).to_bytes(8, "big")
        high_key = cbor2.dumps(1 << 32)
        wide = full_bytes[:1] + wide_key + full_bytes[2:]
        unknown = full_bytes[:1] + high_key + full_bytes[2:]
        mixed_width_duplicate = bytes([0xA6]) + full_bytes[1:] + wide_key + bytes([0xF5])
        truncated_key = full_bytes[:1] + wide_key[:-1]
        cases = [(cbor2.dumps(case), True) for case in good]
        cases.extend((cbor2.dumps(case), False) for case in bad)
        cases.extend((case, False) for case in (
            duplicate, full_bytes[:-1], unknown, mixed_width_duplicate, truncated_key,
        ))
        with TemporaryDirectory() as temporary:
            work = Path(temporary)
            (work / "test.cddl").write_text(SCHEMA, encoding="utf-8")
            for compact in (False, True):
                with self.subTest(compact=compact):
                    output = work / ("compact" if compact else "regular")
                    output.mkdir()
                    arguments = [
                        "code", "--encode", "--decode", "--unordered-maps", "--short-names",
                        "--cddl", str(work / "test.cddl"), "--entry-types", "sample", "wrapper",
                        "--output-c", str(output / "test.c"), "--output-h", str(output / "test.h"),
                        "--copy-sources",
                    ]
                    if compact:
                        arguments.append("--compact-maps")
                    subprocess.run([sys.executable, ROOT / "zcbor/zcbor.py", *arguments],
                                   check=True, capture_output=True)
                    generated = (output / "test_decode.c").read_text(encoding="utf-8")
                    self.assertEqual(compact, "zcbor_compact_map_decode(state" in generated)
                    self.assertIn("zcbor_unordered_map_start_decode(state)", generated)
                    for canonical in (False, True):
                        with self.subTest(canonical=canonical):
                            active = [*cases, (indefinite, not canonical), (wide, not canonical)]
                            self.run_cases(output, active, ordered, reverse, canonical)

    def test_link_each_direction_independently(self):
        with TemporaryDirectory() as temporary:
            work = Path(temporary)
            schema = work / "pair.cddl"
            schema.write_text("pair = {1 => int, 2 => uint}", encoding="utf-8")
            for modes in (["encode"], ["decode"], ["encode", "decode"]):
                for unordered in (False, True):
                    with self.subTest(modes=modes, unordered=unordered):
                        output = work / ("-".join(modes) + str(unordered))
                        cmake = output / "pair.cmake"
                        args = [
                            sys.executable, ROOT / "zcbor/zcbor.py", "code", "-c", schema,
                            "-t", "pair", "--compact-maps", "--output-cmake", cmake,
                            "--copy-sources", *["--" + mode for mode in modes],
                        ]
                        if unordered:
                            args.append("--unordered-maps")
                        subprocess.run(args, check=True, capture_output=True)

                        src = output / "src"
                        tables = src / "pair_tables.c"
                        combined = len(modes) == 2
                        self.assertEqual(combined, tables.exists())
                        self.assertEqual(combined, "pair_tables.c" in cmake.read_text())
                        if combined:
                            descriptors = tables.read_text()
                            self.assertEqual(1, descriptors.count("const struct zcbor_compact_map "))
                            self.assertEqual(1, descriptors.count("const struct zcbor_compact_range "))
                        for mode in modes:
                            generated = src / f"pair_{mode}.c"
                            body = generated.read_text()
                            compact = unordered or mode == "encode"
                            self.assertEqual(compact, f"return zcbor_compact_{mode}(" in body)
                            self.assertEqual(compact and combined,
                                             "extern const struct zcbor_compact_map " in body)
                            if compact:
                                self.assertNotIn(f"static bool {mode}_pair(", body)
                            self.link_direction(output, generated, mode, [tables] if combined else [])

    def test_two_schemas_can_reuse_a_private_map_name(self):
        with TemporaryDirectory() as temporary:
            work = Path(temporary)
            sources = []
            for i, entry in enumerate(("first", "second"), start=1):
                schema = work / f"{entry}.cddl"
                schema.write_text(f"{entry} = [shared]\nshared = {{1 => 0..{i}, 2 => bool}}")
                subprocess.run([
                    sys.executable, ROOT / "zcbor/zcbor.py", "code", "-c", schema, "-t", entry,
                    "--encode", "--decode", "--unordered-maps", "--compact-maps", "--short-names",
                    "--output-c", work / f"{entry}.c", "--output-h", work / f"{entry}.h",
                ], check=True, capture_output=True)
                tables = work / f"{entry}_tables.c"
                self.assertIn("const struct zcbor_compact_map ", tables.read_text())
                sources.extend([work / f"{entry}_encode.c", work / f"{entry}_decode.c", tables])
                # C types are local to each generated API. Link both APIs into one executable.
                probe = work / f"probe_{entry}.c"
                probe.write_text(f'''#include "{entry}_decode.h"
int probe_{entry}(void)
{{
    struct shared value;
    uint8_t payload[] = {{0x81, 0xa2, 1, {i}, 2, 0xf5}};
    if (cbor_decode_{entry}(payload, sizeof(payload), &value, NULL)) return 1;
    ++payload[3];
    return cbor_decode_{entry}(payload, sizeof(payload), &value, NULL) == 0;
}}
''', encoding="utf-8")
                sources.append(probe)
            main = work / "main.c"
            main.write_text("int probe_first(void); int probe_second(void);\n"
                            "int main(void) { return probe_first() || probe_second(); }")
            binary = work / "check"
            subprocess.run([
                "cc", "-std=c11", "-DZCBOR_MAP_SMART_SEARCH", "-I", ROOT / "include", main,
                *sources, *sorted((ROOT / "src").glob("*.c")), "-o", binary,
            ], check=True)
            subprocess.run([binary], check=True)

    def link_direction(self, output, generated, mode, tables):
        # Link only this direction's runtime and generated API, without section GC.
        src = output / "src"
        vector = "{0xa2, 1, 0, 2, 0}"
        if mode == "encode":
            exercise = """
    uint8_t output[sizeof(vector)];
    assert(cbor_encode_pair(output, sizeof(output), &pair, &used) == ZCBOR_SUCCESS);
    assert(used == sizeof(vector) && !memcmp(output, vector, used));
    assert(cbor_encode_pair(output, 1, &pair, NULL) != ZCBOR_SUCCESS);"""
        else:
            exercise = """
    assert(cbor_decode_pair(vector, sizeof(vector), &pair, &used) == ZCBOR_SUCCESS);
    assert(used == sizeof(vector));
    assert(cbor_decode_pair(vector, 2, &pair, NULL) != ZCBOR_SUCCESS);"""
        driver = output / "check.c"
        driver.write_text(f'''#include <assert.h>
#include "zcbor_common.h"
#include "pair_{mode}.h"
int main(void)
{{
    struct pair pair = {{0}};
    const uint8_t vector[] = {vector};
    size_t used;
    {exercise}
}}
''', encoding="utf-8")
        binary = output / "check"
        subprocess.run([
            "cc", "-std=c11", "-Wall", "-Werror=unused-function", "-DZCBOR_CANONICAL",
            "-DZCBOR_MAP_SMART_SEARCH", "-I", output / "include", generated, *tables,
            src / f"zcbor_{mode}.c", src / "zcbor_common.c", src / "zcbor_print.c",
            driver, "-o", binary,
        ], check=True)
        subprocess.run([binary], check=True, capture_output=True)

    def run_cases(self, output, cases, ordered, reverse, canonical):
        def encoded(name, data):
            return f"static const uint8_t {name}[] = {{{c_bytes(data)}}};"

        data = [encoded(f"payload_{i}", case) for i, (case, _) in enumerate(cases)]
        checks = [
            f"assert((cbor_decode_sample(payload_{i}, sizeof(payload_{i}), &sample, &used)"
            f" == ZCBOR_SUCCESS) == {str(ok).lower()});"
            for i, (_, ok) in enumerate(cases)
        ]
        program = """
#include <assert.h>
#include "test_decode.h"
#include "test_encode.h"
"""
        program += "\n".join([
            *data, encoded("wrapped", cbor2.dumps({"nested": reverse})),
            encoded("expected", cbor2.dumps(ordered) if canonical else
                    bytes([0xBF]) + cbor2.dumps(ordered)[1:] + bytes([0xFF])),
            """
int main(void)
{
    struct sample sample;
    uint8_t result[64];
    size_t used;
""",
            'assert(cbor_decode_sample(payload_0, sizeof(payload_0), &sample, &used) == ZCBOR_SUCCESS);',
            "assert(!sample.token_present);",
            'assert(cbor_decode_sample(payload_1, sizeof(payload_1), &sample, &used) == ZCBOR_SUCCESS);',
            "assert(sample.token_present && sample.signed_value == -300);",
            "assert(cbor_encode_sample(result, sizeof(result), &sample, &used) == ZCBOR_SUCCESS);",
        ])
        program += "\nassert(used == sizeof(expected) && !memcmp(result, expected, used));"
        program += """
    sample.signed_value = -301;
    assert(cbor_encode_sample(result, sizeof(result), &sample, &used) != ZCBOR_SUCCESS);
"""
        program += "\n".join([
            "",
            "assert(cbor_decode_wrapper(wrapped, sizeof(wrapped), &sample, &used) == ZCBOR_SUCCESS);",
            "assert(used == sizeof(wrapped));",
            *checks, "return 0;", "}\n",
        ])
        driver = output / "main.c"
        driver.write_text(program, encoding="utf-8")
        executable = output / "check"
        options = ["-DZCBOR_CANONICAL"] if canonical else []
        subprocess.run([
            "cc", "-std=c11", "-DZCBOR_MAP_SMART_SEARCH", *options, "-I", str(output),
            *sorted(output.glob("*.c")), "-o", str(executable),
        ], check=True, capture_output=True)
        subprocess.run([executable], check=True, capture_output=True)
