// SPDX-FileCopyrightText: FoBE Studio
// SPDX-License-Identifier: Apache-2.0

import assert from "node:assert/strict";
import { test } from "node:test";
import { runInNewContext } from "node:vm";
import { CDDLCodecError, RecordCBOR } from "./models.js";

const basicFrame = Uint8Array.of(0xa1, 0x01, 0xf5);
const secretFrame = Uint8Array.of(0xa2, 0x01, 0xf5, 0x03, 0x42, 0xab, 0xcd);

test("an inherited optional getter contributes a map entry", () => {
    class Indexed {
        active = true;
        get index() { return 7; }
    }
    assert.deepEqual(RecordCBOR.encode(new Indexed()), Uint8Array.of(0xa2, 0x01, 0xf5, 0x02, 0x07));
});

test("an inherited required getter satisfies the model", () => {
    class Active {
        get active() { return true; }
    }
    assert.deepEqual(RecordCBOR.encode(new Active()), basicFrame);
});

test("an optional accessor that yields undefined does not create a map entry", () => {
    class WithoutIndex {
        active = true;
        get index() { return undefined; }
    }
    assert.deepEqual(RecordCBOR.encode(new WithoutIndex()), basicFrame);
});

test("known own properties take priority over prototype properties", () => {
    class WithName {
        active = true;
        toString = false;
    }
    assert.deepEqual(RecordCBOR.encode(new WithName()), Uint8Array.of(0xa2, 0x01, 0xf5, 0x04, 0xf4));
    assert.deepEqual(RecordCBOR.encode({ active: true }), basicFrame);
});

test("a model can explicitly inherit a data property named toString", () => {
    const model = Object.assign(Object.create({ toString: true }), { active: true });
    assert.deepEqual(RecordCBOR.encode(model), Uint8Array.of(0xa2, 0x01, 0xf5, 0x04, 0xf5));
});

test("invalid map shapes and unknown own properties still fail", () => {
    for (const value of [null, [], {}, { active: undefined }, { active: true, unknown: 1 }]) {
        assert.throws(() => RecordCBOR.encode(value), CDDLCodecError);
    }
});

test("decode accepts a genuine Uint8Array view from another realm", () => {
    const frame = runInNewContext("new Uint8Array([0, 0xa1, 0x01, 0xf5, 0]).subarray(1, 4)");
    assert.deepEqual(RecordCBOR.decode(frame), { active: true });
});

test("encode accepts a genuine Uint8Array field from another realm", () => {
    const secret = runInNewContext("new Uint8Array([0, 0xab, 0xcd, 0]).subarray(1, 3)");
    assert.deepEqual(RecordCBOR.encode({ active: true, secret }), secretFrame);
});

test("byte fields and frames reject spoofed brands and other typed arrays", () => {
    const tagAsUint8Array = (value) => Object.defineProperty(value, Symbol.toStringTag, { value: "Uint8Array" });
    const invalid = [
        new Uint8ClampedArray(basicFrame),
        tagAsUint8Array(new Uint8ClampedArray(basicFrame)),
        tagAsUint8Array({ 0: 0xa1, 1: 0x01, 2: 0xf5, length: 3 }),
        Object.create(Uint8Array.prototype),
    ];
    for (const frame of invalid) {
        assert.throws(() => RecordCBOR.decode(frame), {
            name: "CDDLCodecError",
            message: "Expected a Uint8Array",
        });
    }
    const invalidFields = [
        new Uint8ClampedArray([0xab, 0xcd]),
        tagAsUint8Array(new Uint8ClampedArray([0xab, 0xcd])),
        tagAsUint8Array({ 0: 0xab, 1: 0xcd, length: 2 }),
        Object.create(Uint8Array.prototype),
    ];
    for (const secret of invalidFields) {
        assert.throws(() => RecordCBOR.encode({ active: true, secret }), CDDLCodecError);
    }
});

test("decode reports an oversized byte array separately from an invalid type", () => {
    assert.throws(() => RecordCBOR.decode(new Uint8Array(1024)), {
        name: "CDDLCodecError",
        message: "CBOR frame exceeds the schema size",
    });
});
