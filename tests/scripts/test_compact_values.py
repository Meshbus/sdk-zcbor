# SPDX-FileCopyrightText: FoBE Studio
# SPDX-License-Identifier: Apache-2.0

import ctypes
import re
import struct
import subprocess
import sys
from contextlib import ExitStack
from pathlib import Path
from runpy import run_path
from runpy import run_path
from shutil import which
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless

import cbor2


ROOT = Path(__file__).resolve().parents[2]
SCHEMA = """
wide = {1 => 0..18446744073709551615}
signed-wide = {1 => -9223372036854775808..9223372036854775807}
bounded = {&(counter: 1) => 4294967296..18446744073709551614,
           &(offset: 2) => -9000000000000..-5000000000}
optional = {? 3 => 0..18446744073709551615}
base = {1 => bool, 2 => tstr}
wrapped = {1 => base}
mixed = {1 => [0*3 base], ? 2 => [0*2 int], 3 => (tstr / uint), 4 => float64}
floats = {1 => float16, 2 => float32, 3 => float64, 4 => float}
special = {1 => nil, 2 => undefined, 3 => true, 4 => "ok", 5 => 42, 6 => nint}
tagged = {1 => #6.42(tstr), 2 => bstr .size (1..8)}
constant = {1 => nil}
empty = {}
sparse = &(one: 1, nine: 9)
enums = {1 => sparse, 2 => &(blue: 0, red: 1)}
optional-union = {? 1 => (int / tstr)}
list = {1 => [0*3 int]}
sub = {1 => {"count": uint, "ok": bool}, 2 => uint}
embedded = {1 => bstr .cbor [uint, tstr]}
"""


def build_roundtrip(generated, stem, canonical):
    """Compile a typed C caller against each generated API and return a Python probe."""
    header = (generated / f"{stem}_decode.h").read_text()
    entries = re.findall(r"int cbor_decode_(\w+)\(\s*const uint8_t \*payload, size_t payload_len,"
                         r"\s*([\w ]+) \*result,", header)
    assert entries
    driver = generated / "probe.c"
    code = [f'#include "{stem}_decode.h"', f'#include "{stem}_encode.h"',
            "int probe(unsigned id, const uint8_t *p, size_t n, uint8_t *out, size_t cap,",
            "          size_t *read, size_t *written) {", "switch (id) {"]
    for i, (name, ctype) in enumerate(entries):
        code.append(f"case {i}: {{")
        value = "NULL"
        if ctype != "void":
            code.append(f"{ctype} value = {{0}};")
            value = "&value"
        code += [f"int err = cbor_decode_{name}(p, n, {value}, read);",
                 f"return err ? err : cbor_encode_{name}(out, cap, {value}, written);", "}"]
    driver.write_text("\n".join(code + ["default: return -1;", "}", "}"]))
    binary = generated / f"roundtrip-{canonical}.so"
    sources = sorted(generated.glob(f"{stem}_*.c"))
    subprocess.run([
        "cc", "-std=c11", "-shared", "-fPIC", "-DZCBOR_MAP_SMART_SEARCH",
        *(["-DZCBOR_CANONICAL"] if canonical else []), "-I", ROOT / "include", driver,
        *sources, *sorted((ROOT / "src").glob("*.c")), "-o", binary,
    ], check=True)
    probe = ctypes.CDLL(str(binary)).probe
    ptr_size = ctypes.POINTER(ctypes.c_size_t)
    probe.argtypes = [ctypes.c_uint, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_void_p,
                      ctypes.c_size_t, ptr_size, ptr_size]
    ids = {name: i for i, (name, _) in enumerate(entries)}

    def run(name, data, capacity=None):
        buf = ctypes.create_string_buffer(len(data) * 4 + 128 if capacity is None else capacity)
        read = ctypes.c_size_t()
        written = ctypes.c_size_t()
        err = probe(ids[name], data, len(data), buf, len(buf), ctypes.byref(read),
                    ctypes.byref(written))
        return None if err else (read.value, buf.raw[:written.value])

    return run


@skipUnless(which("cc"), "a host C compiler is required")
class TestCompactValues(TestCase):
    def test_storage_helpers_follow_selected_codec_calls(self):
        with TemporaryDirectory() as tmp:
            work = Path(tmp)
            config = work / "project.toml"
            config.write_text('prefix = "sample_"\ncodec = "sample"\npublic = ["entry"]\n')
            (work / "values.cddl").write_text(
                'entry = {&(direct: 1) => bstr .size 4, &(deep: 2) => nested}\n'
                'nested = [0*2 item: inner]\n'
                'inner = [blob: bstr .size 2, "cbor_bstr_5_5_encode(", "cbor_bstr_5_5_decode("]\n'
                'unused = bstr .size 5\n'
            )
            items = [[b"xy", "cbor_bstr_5_5_encode(", "cbor_bstr_5_5_decode("]]
            good = ", ".join(map(str, cbor2.dumps({1: b"abcd", 2: items})))
            bad = ", ".join(map(str, cbor2.dumps({1: b"abc", 2: items})))
            probe = work / "probe.c"
            probe.write_text(f"""
#include <assert.h>
#include <string.h>
#include "values.cbor.h"
#include "zcbor_common.h"

_Static_assert(sizeof(((sample_cbor_bstr_5 *)0)->bytes) == 5, "bounded storage type");

int main(void)
{{
    const uint8_t good[] = {{{good}}};
    const uint8_t bad[] = {{{bad}}};
    uint8_t output[sizeof(good)];
    sample_entry value = {{0}};
    size_t used;

    assert(cbor_decode_entry(good, sizeof(good), &value, &used) == 0);
    assert(used == sizeof(good) && value.deep.item_count == 1);
    assert(value.deep.item[0].blob.size == 2);
    assert(cbor_encode_entry(output, sizeof(output), &value, &used) == 0);
    assert(used == sizeof(good) && memcmp(output, good, used) == 0);
    value.direct.size--;
    assert(cbor_encode_entry(output, sizeof(output), &value, NULL) == ZCBOR_ERR_WRONG_RANGE);
    assert(cbor_decode_entry(bad, sizeof(bad), &value, NULL) == ZCBOR_ERR_WRONG_RANGE);
}}
""")
            headers = []
            for compact in (False, True):
                with self.subTest(compact=compact):
                    out = work / str(compact)
                    subprocess.run([
                        sys.executable, "-B", ROOT / "zcbor/zcbor.py", "project", "--config", config,
                        "--schema-dir", work, "--output-dir", out,
                        *(["--compact-maps"] if compact else []),
                    ], check=True)
                    headers.append({file.name: file.read_bytes() for file in out.glob("*.h")})
                    binary = out / "probe"
                    subprocess.run([
                        "cc", "-std=c11", "-DZCBOR_CANONICAL", "-DZCBOR_MAP_SMART_SEARCH",
                        "-I", ROOT / "include", "-I", out, probe,
                        *sorted(out.glob("*.c")), *sorted((ROOT / "src").glob("*.c")), "-o", binary,
                    ], check=True)
                    subprocess.run([binary], check=True)
                    for mode in ("encode", "decode"):
                        source = (out / f"sample_{mode}.c").read_text()
                        helpers = set(re.findall(r"static inline bool (\w+)\(", source))
                        expected = {f"cbor_bstr_2_2_{mode}"}
                        if not compact:
                            expected.add(f"cbor_bstr_4_4_{mode}")
                        self.assertEqual(helpers, expected)
            self.assertEqual(headers[0], headers[1])

    def test_project_enums_share_wire_and_value_validation(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "entry.cddl").write_text(
                "declared-zero = 0\n"
                "declared-one = 1\n"
                "named-choice = &(named-zero: 0, named-one: 1)\n"
                "entry = {&(declared: 1) => 0..1, &(named: 2) => named-choice}\n"
            )
            config = directory / "project.toml"
            config.write_text(
                'prefix = "sample_"\ncodec = "entry"\npublic = ["entry"]\n'
                '[layout.entry.fields]\n'
                'declared = {enum = "sample_declared", literals = "declared-"}\n'
            )
            for compact in (False, True):
                out = directory / str(compact)
                subprocess.run([
                    sys.executable, ROOT / "zcbor/zcbor.py", "project", "--config", config,
                    "--schema-dir", directory, "--output-dir", out,
                    *(["--compact-maps"] if compact else []),
                ], check=True)
                for flag, size in (("-fshort-enums", 1), ("-fno-short-enums", 4)):
                    with self.subTest(compact=compact, enum_flag=flag):
                        exe = out / "enum_probe"
                        subprocess.run([
                            "cc", "-std=c11", flag, f"-DEXPECTED_ENUM_SIZE={size}",
                            "-DZCBOR_MAP_SMART_SEARCH", "-I", ROOT / "include", "-I", out,
                            Path(__file__).with_name("project_enum.c"),
                            *sorted(out.glob("*.c")), *sorted((ROOT / "src").glob("*.c")),
                            "-o", exe,
                        ], check=True)
                        subprocess.run([exe], check=True)

    def test_reversed_repeat_bounds_are_rejected_before_decoding(self):
        with TemporaryDirectory() as tmp:
            exe = Path(tmp) / "repeat_bounds"
            subprocess.run([
                "cc", "-std=c11", "-DZCBOR_STOP_ON_ERROR", "-I", ROOT / "include",
                Path(__file__).with_name("repeat_bounds.c"),
                ROOT / "src/zcbor_decode.c", ROOT / "src/zcbor_common.c", ROOT / "src/zcbor_print.c",
                "-o", exe,
            ], check=True)
            subprocess.run([exe], check=True)

    def test_public_member_layout_in_both_directions(self):
        api = run_path(str(ROOT / "zcbor/zcbor.py"))
        modes = ["encode", "decode"]
        schema = """entry = { &(number: 1) => 0..255 }
                    batch = [0*2 item: entry]
                    single = [0*1 item: entry]
                    native = [0*1 word: uint]
                    optional = [? word: uint]
                    large = [0*65536 item: uint]"""
        roots = ["batch", "single", "native", "optional"]
        entries = {}
        for mode in modes:
            rules = api["CodeGenerator"].from_cddl(
                mode=mode, cddl_string=schema, entry_type_names=roots,
                short_names=True, unordered_maps=True,
            ).my_types
            rules["entry"].value[0].set_member_layout(presence="has_number", metadata_first=True)
            rules["batch"].value[0].set_member_layout(name="values", count_type="uint16_t", metadata_first=True)
            item = rules["single"].value[0]
            with self.assertRaisesRegex(ValueError, "presence"):
                item.set_member_layout(count_type="uint16_t", presence="has_value")
            item.set_member_layout(name="values", count_type="uint16_t", metadata_first=True)
            rules["native"].value[0].set_member_layout(name="words", count_type="size_t")
            with self.assertRaisesRegex(ValueError, "uint16_t"):
                rules["large"].value[0].set_member_layout(count_type="uint16_t")
            entries[mode] = [rules[name] for name in roots]

        for compact in (False, True):
            with self.subTest(compact=compact), TemporaryDirectory() as tmp:
                out = Path(tmp)
                with ExitStack() as files:
                    def create(name):
                        return files.enter_context((out / name).open("w"))

                    headers = {m: create(f"batch_{m}.h") for m in modes}
                    sources = {m: create(f"batch_{m}.c") for m in modes}
                    if compact:
                        sources["tables"] = create("batch_tables.c")
                    api["CodeRenderer"](entry_types=entries, modes=modes, compact_maps=compact).render(
                        modes, headers, sources, create("batch_types.h"), "", quiet=True)
                exe = out / "probe"
                subprocess.run(["cc", "-std=c11", "-DZCBOR_CANONICAL", "-DZCBOR_MAP_SMART_SEARCH",
                                "-I", ROOT / "include", "-I", out, Path(__file__).with_name("member_layout.c"),
                                *out.glob("*.c"), *sorted((ROOT / "src").glob("*.c")), "-o", exe], check=True)
                subprocess.run([exe], check=True)

    def test_narrow_inline_string_capacity_in_each_direction(self):
        inline_string = run_path(str(ROOT / "zcbor/zcbor.py"))["InlineString"]
        for mode in ("encode", "decode"):
            for capacity in (255, 256):
                with self.subTest(mode=mode, capacity=capacity):
                    codec = inline_string("BSTR", ((0, capacity),), "bytes_t", "bounded", "uint8_t")
                    source = (f'#include "zcbor_{mode}.h"\n#include "zcbor_compact.h"\n'
                              f'{codec.declaration()}\n{codec.helper(mode)}')
                    cc = subprocess.run(["cc", "-std=c11", "-I", ROOT / "include",
                                         "-x", "c", "-fsyntax-only", "-"],
                                        input=source, capture_output=True, text=True)
                    if capacity == 255:
                        self.assertEqual(cc.returncode, 0, cc.stderr)
                    else:
                        self.assertNotEqual(cc.returncode, 0)
                        self.assertIn("inline byte string length too narrow", cc.stderr)

    def test_inline_strings_in_unaligned_storage(self):
        with TemporaryDirectory() as tmp:
            exe = Path(tmp) / "inline"
            subprocess.run(["cc", "-std=c11", "-DZCBOR_CANONICAL", "-DZCBOR_MAP_SMART_SEARCH",
                            "-I", ROOT / "include", Path(__file__).with_name("compact_inline.c"),
                            *sorted((ROOT / "src").glob("*.c")), "-o", exe], check=True)
            subprocess.run([exe], check=True)

    def check_directional_link(self, out, mode):
        test = """
    uint64_t time = 0;
    uint8_t data[] = {0xa1, 1, 0x1b, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff};
    assert(cbor_decode_wide(data, sizeof(data), &time, NULL) == 0 && time == UINT64_MAX);
""" if mode == "decode" else """
    uint8_t data[32];
    uint64_t time = UINT64_MAX;
    struct bounded b = {.counter = UINT64_MAX - 1, .offset = -INT64_C(9000000000000)};
    assert(cbor_encode_bounded(data, sizeof(data), &b, NULL) == 0);
    b.counter = UINT64_MAX;
    assert(cbor_encode_bounded(data, sizeof(data), &b, NULL) == ZCBOR_ERR_WRONG_RANGE);
    b.counter = UINT64_C(4294967296);
    b.offset--;
    assert(cbor_encode_bounded(data, sizeof(data), &b, NULL) == ZCBOR_ERR_WRONG_RANGE);
    assert(cbor_encode_wide(data, 1, &time, NULL) == ZCBOR_ERR_NO_PAYLOAD);
"""
        main = out / "main.c"
        main.write_text(f'#include <assert.h>\n#include "value_{mode}.h"\n'
                        f'#include "zcbor_common.h"\nint main(void) {{{test}}}\n')
        exe = out / "direction"
        subprocess.run(["cc", "-std=c11", "-DZCBOR_MAP_SMART_SEARCH", "-DZCBOR_CANONICAL",
                        "-I", ROOT / "include", main, out / f"value_{mode}.c", out / "value_tables.c",
                        ROOT / f"src/zcbor_{mode}.c", ROOT / "src/zcbor_common.c",
                        ROOT / "src/zcbor_print.c", "-o", exe], check=True)
        subprocess.run([exe], check=True)

    def test_shared_tables_match_the_typed_reference_codecs(self):
        u64 = (1 << 64) - 1
        i64 = 1 << 63
        obj = {1: True, 2: "a"}
        good = {
            "wide": [{1: n} for n in (0, 1 << 32, 1795910499123, u64)],
            "signed_wide": [{1: n} for n in (-i64, -(1 << 32), 0, i64 - 1)],
            "bounded": [{1: 1 << 32, 2: -9000000000000}, {1: u64 - 1, 2: -5000000000}],
            "optional": [{}, {3: u64}], "base": [obj, {1: True, 2: "a\0b"}], "wrapped": [{1: obj}],
            "mixed": [{1: [], 3: 42, 4: 1.25}, {4: 1.25, 3: "s", 2: [1, -2], 1: [obj] * 3}],
            "floats": [b"\xa4\x01\xf9" + struct.pack(">e", 1.25) + b"\x02\xfa"
                       + struct.pack(">f", -2.5) + b"\x03\xfb" + struct.pack(">d", 1.25)
                       + b"\x04\xf9" + struct.pack(">e", 1.5)],
            "special": [{1: None, 2: cbor2.undefined, 3: True, 4: "ok", 5: 42, 6: -5}],
            "tagged": [{2: b"data", 1: cbor2.CBORTag(42, "hello")}], "constant": [{1: None}],
            "empty": [{}], "enums": [{1: 9, 2: 0}], "optional_union": [{}, {1: -3}, {1: "s"}],
            "list": [{1: []}, {1: [-1, 0, 1]}], "sub": [{2: 3, 1: {"ok": False, "count": 5}}],
            "embedded": [{1: cbor2.dumps([23, "z"])}],
        }
        bad = {
            "wide": [{}, {1: -1}, {1: True}, {1: 0, 2: 5}, bytes.fromhex("a201000101")],
            "signed_wide": [{1: i64}, {1: -i64 - 1}],
            "bounded": [{1: u64, 2: -5000000000}, {1: 1 << 32, 2: -4999999999},
                        {1: (1 << 32) - 1, 2: -9000000000000}, {1: 1 << 32, 2: -9000000000001}],
            "wrapped": [{1: {2: "s"}}], "list": [{1: [0] * 4}], "enums": [{1: 5, 2: 0}],
            "tagged": [{1: "hello", 2: b"x"}], "special": [{**good["special"][0], 5: 0}],
            "empty": [{1: None}], "constant": [{1: 0}], "embedded": [{1: b"\x01"}],
        }
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            schema = directory / "fixture.cddl"
            schema.write_text(SCHEMA)
            for compact in (False, True):
                out = directory / str(compact)
                subprocess.run([
                    sys.executable, ROOT / "zcbor/zcbor.py", "code", "-c", schema,
                    "-t", *(name.replace("_", "-") for name in good), "--encode", "--decode",
                    "--unordered-maps", "--short-names", *(["--compact-maps"] if compact else []),
                    "--output-c", out / "value.c", "--output-h", out / "value.h",
                ], check=True, capture_output=True)
            regular, compact = directory / "False", directory / "True"
            for header in regular.glob("*.h"):
                self.assertEqual(header.read_bytes(), (compact / header.name).read_bytes())
            tables = (compact / "value_tables.c").read_text()
            for name in good:
                self.assertRegex(tables, rf"const struct zcbor_compact_map \w+_{name} =")
            for mode in ("encode", "decode"):
                self.check_directional_link(compact, mode)
            for canonical in (False, True):
                reference = build_roundtrip(regular, "value", canonical)
                shared = build_roundtrip(compact, "value", canonical)
                for expected, samples in [(True, good), (False, bad)]:
                    for name, vectors in samples.items():
                        for vector in vectors:
                            data = vector if isinstance(vector, bytes) else cbor2.dumps(vector)
                            with self.subTest(canonical=canonical, name=name, value=vector):
                                result = reference(name, data)
                                self.assertEqual(expected, result is not None)
                                self.assertEqual(result, shared(name, data))
                                if expected:
                                    self.assertEqual(len(data), result[0])
                                    self.assertIsNone(shared(name, data[:-1]))
                                    self.assertIsNone(shared(name, data, len(result[1]) - 1))
