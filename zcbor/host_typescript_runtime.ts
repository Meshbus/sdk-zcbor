// SPDX-FileCopyrightText: FoBE Studio
// SPDX-License-Identifier: Apache-2.0

import { CBOR } from "@cbortech/cbor";
import {
    CborArray,
    CborByteString,
    CborFloat,
    CborMap,
    CborNint,
    CborSimple,
    CborTextString,
    CborUint,
    type CborItem,
    type FloatPrecision,
} from "@cbortech/cbor/ast";

export class CDDLCodecError extends Error {
    override readonly name = "CDDLCodecError";
}

// The intrinsic getter checks the typed-array brand across realms without trusting a user tag.
const typedArrayTag = Object.getOwnPropertyDescriptor(
    Object.getPrototypeOf(Uint8Array.prototype), Symbol.toStringTag,
)?.get;

function isUint8Array(value: unknown): value is Uint8Array {
    return typedArrayTag?.call(value) === "Uint8Array";
}

// Check framing before handing the bytes to the library's recursive AST decoder.
function checkFrame(bytes: Uint8Array, maxDepth: number): void {
    // A synthetic root expects one item. A negative count marks an indefinite container.
    const remaining = [1];
    let offset = 0;
    while (remaining.length > 0) {
        const last = remaining.length - 1;
        const count = remaining[last] ?? 0;
        if (count === 0) {
            remaining.pop();
            continue;
        }
        const initial = bytes[offset++];
        if (initial === undefined) {
            throw new CDDLCodecError("Truncated CBOR frame");
        }
        if (initial === 0xff && count < 0) {
            remaining.pop();
            continue;
        }
        if (count > 0) {
            remaining[last] = count - 1;
        }
        const major = initial >> 5;
        const info = initial & 31;
        const container = major === 4 || major === 5;
        if (major === 6 || (info === 31 && !container) || (info >= 28 && info <= 30)) {
            throw new CDDLCodecError("Unsupported CBOR item header");
        }
        if (container && remaining.length > maxDepth) {
            throw new CDDLCodecError("CBOR frame exceeds the schema depth");
        }
        if (info === 31) {
            remaining.push(-1);
            continue;
        }

        const extra = info < 24 ? 0 : 1 << (info - 24);
        if (offset + extra > bytes.length) {
            throw new CDDLCodecError("Truncated CBOR argument");
        }
        if (major >= 2 && major <= 5) {
            let length = info < 24 ? info : 0;
            for (let end = offset + extra; offset < end; offset++) {
                length = 256 * length + (bytes[offset] ?? 0);
                if (length > bytes.length) {
                    throw new CDDLCodecError("CBOR length exceeds the frame size");
                }
            }
            if (container) {
                remaining.push(major === 5 ? 2 * length : length);
            } else {
                offset += length;
            }
        } else {
            offset += extra;
        }
        if (offset > bytes.length) {
            throw new CDDLCodecError("Truncated CBOR string");
        }
    }
    if (offset !== bytes.length) {
        throw new CDDLCodecError("Trailing bytes after the CBOR frame");
    }
}

function decodeFrame<T>(
    bytes: Uint8Array, maxBytes: number, maxDepth: number, read: (item: CborItem) => T,
): T {
    if (!isUint8Array(bytes)) {
        throw new CDDLCodecError("Expected a Uint8Array");
    }
    if (bytes.length > maxBytes) {
        throw new CDDLCodecError("CBOR frame exceeds the schema size");
    }
    const input = new Uint8Array(bytes);
    checkFrame(input, maxDepth);
    let item: CborItem;
    try {
        item = CBOR.fromCBOR(input, { strict: true, silent: true, builtinExtensions: false });
    } catch (cause) {
        throw new CDDLCodecError("Invalid CBOR frame", { cause });
    }
    return read(item);
}

function readInteger(item: CborItem): bigint {
    if (item instanceof CborUint || item instanceof CborNint) {
        return item.value;
    }
    throw new CDDLCodecError("Expected a CBOR integer");
}

function checkedInteger(value: bigint, min: bigint, max: bigint): bigint {
    if (value < min || value > max) {
        throw new CDDLCodecError(`Integer must be in ${min}..${max}`);
    }
    return value;
}

function checkedChoice<T extends number | bigint>(value: unknown, choices: readonly T[]): T {
    for (const choice of choices) {
        if (value === choice) {
            return choice;
        }
    }
    throw new CDDLCodecError("Unknown CBOR choice");
}

function encodeInteger(value: bigint): CborItem {
    return value < 0n ? new CborNint(value) : new CborUint(value);
}

function writeBigInt(value: unknown, min: bigint, max: bigint): CborItem {
    if (typeof value !== "bigint") {
        throw new CDDLCodecError("Expected a bigint");
    }
    return encodeInteger(checkedInteger(value, min, max));
}

function writeNumber(value: unknown, min: bigint, max: bigint): CborItem {
    if (typeof value !== "number" || !Number.isSafeInteger(value)) {
        throw new CDDLCodecError("Expected a safe integer");
    }
    return encodeInteger(checkedInteger(BigInt(value), min, max));
}

function readLiteral<T extends number | bigint>(item: CborItem, expected: T): T {
    if (readInteger(item) !== BigInt(expected)) {
        throw new CDDLCodecError(`Expected integer literal ${expected}`);
    }
    return expected;
}

function writeLiteral(value: unknown, expected: number | bigint): CborItem {
    if (value !== expected) {
        throw new CDDLCodecError(`Expected integer literal ${expected}`);
    }
    return encodeInteger(BigInt(expected));
}

function readBoolean(item: CborItem): boolean {
    if (item instanceof CborSimple && (item.value === 20 || item.value === 21)) {
        return item.value === 21;
    }
    throw new CDDLCodecError("Expected a CBOR boolean");
}

function writeBoolean(value: unknown): CborItem {
    if (typeof value !== "boolean") {
        throw new CDDLCodecError("Expected a boolean");
    }
    return value ? CborSimple.TRUE : CborSimple.FALSE;
}

function readFloat(item: CborItem, precision: FloatPrecision): number {
    if (item instanceof CborFloat && item.precision === precision) {
        return item.value;
    }
    throw new CDDLCodecError(`Expected a CBOR ${precision}-precision float`);
}

function writeFloat(value: unknown, precision: FloatPrecision): CborFloat {
    if (typeof value !== "number") {
        throw new CDDLCodecError("Expected a number");
    }
    if (precision === "single" && Number.isFinite(value) && !Number.isFinite(Math.fround(value))) {
        throw new CDDLCodecError("Number exceeds the float32 range");
    }
    return new CborFloat(value, { precision });
}

function checkLength(length: number, min: number, max: number): void {
    if (length < min || length > max) {
        throw new CDDLCodecError(`Length must be in ${min}..${max}`);
    }
}

function checkByteStringLength(
    length: number, min: number, max: number, sizes?: ReadonlyArray<readonly [number, number]>,
): void {
    checkLength(length, min, max);
    if (sizes !== undefined && !sizes.some(([low, high]) => low <= length && length <= high)) {
        throw new CDDLCodecError("Invalid CBOR byte string length");
    }
}

function readBytes(
    item: CborItem, min: number, max: number, sizes?: ReadonlyArray<readonly [number, number]>,
): Uint8Array {
    if (!(item instanceof CborByteString)) {
        throw new CDDLCodecError("Expected a definite CBOR byte string");
    }
    checkByteStringLength(item.value.length, min, max, sizes);
    return Uint8Array.from(item.value);
}

function writeBytes(
    value: unknown, min: number, max: number, sizes?: ReadonlyArray<readonly [number, number]>,
): CborByteString {
    if (!isUint8Array(value)) {
        throw new CDDLCodecError("Expected a Uint8Array");
    }
    checkByteStringLength(value.length, min, max, sizes);
    return new CborByteString(value);
}

const utf8Encoder = new TextEncoder();
const utf8Decoder = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true });

function checkText(value: string, min: number, max: number): void {
    checkLength(value.length, 0, max);
    if (value.includes("\0")) {
        throw new CDDLCodecError("Text contains NUL");
    }
    const bytes = utf8Encoder.encode(value);
    checkLength(bytes.length, min, max);
    if (utf8Decoder.decode(bytes) !== value) {
        throw new CDDLCodecError("Text contains an unpaired UTF-16 surrogate");
    }
}

function readText(item: CborItem, min: number, max: number): string {
    if (!(item instanceof CborTextString)) {
        throw new CDDLCodecError("Expected a definite CBOR text string");
    }
    checkText(item.value, min, max);
    return item.value;
}

function writeText(value: unknown, min: number, max: number): CborTextString {
    if (typeof value !== "string") {
        throw new CDDLCodecError("Expected a string");
    }
    checkText(value, min, max);
    return new CborTextString(value);
}

function readArray(item: CborItem, min: number, max: number): CborItem[] {
    if (!(item instanceof CborArray)) {
        throw new CDDLCodecError("Expected a CBOR array");
    }
    checkLength(item.items.length, min, max);
    return item.items;
}

function readItem(items: readonly CborItem[], index: number): CborItem {
    const item = items[index];
    if (item === undefined) {
        throw new CDDLCodecError(`Missing tuple item ${index}`);
    }
    return item;
}

function checkArray(value: unknown, min: number, max: number): void {
    if (!Array.isArray(value)) {
        throw new CDDLCodecError("Expected an array");
    }
    checkLength(value.length, min, max);
}

function writeArray<T>(
    values: readonly T[], min: number, max: number, write: (value: T) => CborItem,
): CborArray {
    checkArray(values, min, max);
    const items = Array.from({ length: values.length }, (_, index) => {
        const value = values[index];
        if (value === undefined) {
            throw new CDDLCodecError(`Missing array item ${index}`);
        }
        return write(value);
    });
    return new CborArray(items);
}

function unknownTuple(_value: never): never {
    throw new CDDLCodecError("Unknown tuple tag");
}

function readMap(item: CborItem, known: readonly bigint[]): Map<bigint, CborItem> {
    if (!(item instanceof CborMap)) {
        throw new CDDLCodecError("Expected a CBOR map");
    }
    checkLength(item.entries.length, 0, known.length);
    const fields = new Map<bigint, CborItem>();
    for (const [key, value] of item.entries) {
        if (!(key instanceof CborUint) || !known.includes(key.value)) {
            throw new CDDLCodecError("Unknown CBOR map key");
        }
        if (fields.has(key.value)) {
            throw new CDDLCodecError(`Duplicate CBOR map key ${key.value}`);
        }
        fields.set(key.value, value);
    }
    return fields;
}

function readRequired(fields: ReadonlyMap<bigint, CborItem>, key: bigint): CborItem {
    const item = fields.get(key);
    if (item === undefined) {
        throw new CDDLCodecError(`Missing CBOR map key ${key}`);
    }
    return item;
}

function hasModelProperty(value: object, key: string): boolean {
    if (!Object.hasOwn(Object.prototype, key)) {
        return key in value;
    }
    if (Object.hasOwn(value, key)) {
        return true;
    }
    // Do not mistake implicit methods such as toString or constructor for CDDL fields.
    let prototype: object | null = Object.getPrototypeOf(value);
    while (prototype !== null) {
        const descriptor = Object.getOwnPropertyDescriptor(prototype, key);
        if (descriptor !== undefined) {
            return typeof descriptor.value !== "function";
        }
        prototype = Object.getPrototypeOf(prototype);
    }
    return false;
}

function checkObject(value: unknown, known: readonly string[], required: readonly string[]): void {
    if (typeof value !== "object" || value === null || Array.isArray(value)) {
        throw new CDDLCodecError("Expected a model object");
    }
    for (const key of Object.getOwnPropertyNames(value)) {
        if (!known.includes(key)) {
            throw new CDDLCodecError(`Unknown model property ${key}`);
        }
    }
    for (const key of required) {
        if (!hasModelProperty(value, key)) {
            throw new CDDLCodecError(`Missing model property ${key}`);
        }
    }
}
