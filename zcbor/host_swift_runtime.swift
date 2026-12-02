// SPDX-FileCopyrightText: FoBE Studio
// SPDX-License-Identifier: Apache-2.0

import Foundation
import SwiftCBOR

public enum CDDLCodecError: Error, Equatable {
    case incompleteInput
    case invalidType
    case outOfRange
    case invalidText
    case duplicateKey(UInt64)
    case unknownKey(UInt64)
    case missingKey(UInt64)
    case unknownChoice
    case trailingData
}

private struct CBORReader {
    private let bytes: [UInt8]
    private var offset = 0

    init(_ data: Data) {
        bytes = Array(data)
    }

    var isAtEnd: Bool { offset == bytes.count }

    private mutating func take(_ count: Int) throws -> ArraySlice<UInt8> {
        guard count <= bytes.count - offset else { throw CDDLCodecError.incompleteInput }
        let start = offset
        offset += count
        return bytes[start..<offset]
    }

    private mutating func byte() throws -> UInt8 {
        guard !isAtEnd else { throw CDDLCodecError.incompleteInput }
        let result = bytes[offset]
        offset += 1
        return result
    }

    private mutating func bits(_ width: Int) throws -> UInt64 {
        try take(width).reduce(0) { ($0 << 8) | UInt64($1) }
    }

    private mutating func argument(_ info: UInt8) throws -> UInt64 {
        switch info {
        case 0...23: return UInt64(info)
        case 24...27: return try bits(1 << Int(info - 24))
        default: throw CDDLCodecError.invalidType
        }
    }

    private mutating func major(_ expected: UInt8) throws -> UInt8 {
        let head = try byte()
        guard head >> 5 == expected else { throw CDDLCodecError.invalidType }
        return head & 31
    }

    mutating func unsigned() throws -> UInt64 {
        let info = try major(0)
        return try argument(info)
    }

    mutating func integer<T: FixedWidthInteger>(_ range: ClosedRange<T>) throws -> T {
        let head = try byte()
        let kind = head >> 5
        guard kind == 0 || (kind == 1 && T.isSigned) else { throw CDDLCodecError.invalidType }
        let magnitude = try argument(head & 31)
        guard let converted = T(exactly: magnitude) else { throw CDDLCodecError.outOfRange }
        let value = kind == 0 ? converted : ~converted
        return try checked(value, in: range)
    }

    mutating func boolean() throws -> Bool {
        switch try byte() {
        case 0xf4: return false
        case 0xf5: return true
        default: throw CDDLCodecError.invalidType
        }
    }

    mutating func float32() throws -> Float {
        guard try byte() == 0xfa else { throw CDDLCodecError.invalidType }
        return Float(bitPattern: UInt32(try bits(4)))
    }

    mutating func float64() throws -> Double {
        guard try byte() == 0xfb else { throw CDDLCodecError.invalidType }
        return Double(bitPattern: try bits(8))
    }

    private mutating func sizedString(_ kind: UInt8, _ range: ClosedRange<Int>) throws -> ArraySlice<UInt8> {
        let info = try major(kind)
        let length = try argument(info)
        guard let count = Int(exactly: length) else { throw CDDLCodecError.outOfRange }
        return try take(checked(count, in: range))
    }

    mutating func byteString(_ range: ClosedRange<Int>) throws -> Data {
        try Data(sizedString(2, range))
    }

    mutating func text(_ range: ClosedRange<Int>) throws -> String {
        let utf8 = try sizedString(3, range)
        let value = String(decoding: utf8, as: Swift.UTF8.self)
        guard !utf8.contains(0), value.utf8.elementsEqual(utf8) else {
            throw CDDLCodecError.invalidText
        }
        return value
    }

    private mutating func containerLength(_ kind: UInt8, _ range: ClosedRange<Int>) throws -> Int? {
        let info = try major(kind)
        if info == 31 { return nil }
        let length = try argument(info)
        guard let count = Int(exactly: length) else { throw CDDLCodecError.outOfRange }
        return try checked(count, in: range)
    }

    private mutating func takeBreak() throws -> Bool {
        guard !isAtEnd else { throw CDDLCodecError.incompleteInput }
        guard bytes[offset] == 0xff else { return false }
        offset += 1
        return true
    }

    private mutating func elements(
        _ kind: UInt8, _ range: ClosedRange<Int>, _ read: (inout CBORReader) throws -> Void
    ) throws {
        if let count = try containerLength(kind, range) {
            for _ in 0..<count { try read(&self) }
            return
        }
        var count = 0
        while try !takeBreak() {
            guard count < range.upperBound else { throw CDDLCodecError.outOfRange }
            try read(&self)
            count += 1
        }
        guard count >= range.lowerBound else { throw CDDLCodecError.outOfRange }
    }

    mutating func map(
        maximum: Int, _ read: (UInt64, inout CBORReader) throws -> Void
    ) throws {
        var seen = Set<UInt64>()
        try elements(5, 0...maximum) { reader in
            let key = try reader.unsigned()
            guard seen.insert(key).inserted else { throw CDDLCodecError.duplicateKey(key) }
            try read(key, &reader)
        }
    }

    mutating func array<T>(
        _ range: ClosedRange<Int>, _ read: (inout CBORReader) throws -> T
    ) throws -> [T] {
        var values: [T] = []
        try elements(4, range) { reader in
            values.append(try read(&reader))
        }
        return values
    }

    mutating func fixedArray<T>(
        count: Int, _ read: (inout CBORReader) throws -> T
    ) throws -> T {
        let length = try containerLength(4, count...count)
        let value = try read(&self)
        if length == nil, try !takeBreak() { throw CDDLCodecError.outOfRange }
        return value
    }
}

private struct CBORWriter {
    private(set) var data = Data()

    mutating func unsigned(_ value: UInt64) { data.append(contentsOf: CBOR.unsignedInt(value).encode()) }

    mutating func integer<T: FixedWidthInteger>(_ value: T, _ range: ClosedRange<T>) throws {
        _ = try checked(value, in: range)
        if value < 0 {
            data.append(contentsOf: CBOR.encodeNegativeInt(Int64(value)))
        } else {
            unsigned(UInt64(value))
        }
    }

    mutating func boolean(_ value: Bool) { data.append(contentsOf: CBOR.encodeBool(value)) }
    mutating func float32(_ value: Float) { data.append(contentsOf: CBOR.encodeFloat(value)) }
    mutating func float64(_ value: Double) { data.append(contentsOf: CBOR.encodeDouble(value)) }

    mutating func byteString(_ value: Data, _ range: ClosedRange<Int>) throws {
        _ = try checked(value.count, in: range)
        data.append(contentsOf: CBOR.encodeData(value))
    }

    mutating func text(_ value: String, _ range: ClosedRange<Int>) throws {
        let utf8 = value.utf8
        guard !utf8.contains(0) else { throw CDDLCodecError.invalidText }
        _ = try checked(utf8.count, in: range)
        data.append(contentsOf: CBOR.encodeString(value))
    }

    // SwiftCBOR exposes definite array and map encoding for complete collections.
    private mutating func container(_ kind: UInt8, count: Int) {
        var header = CBOR.unsignedInt(UInt64(count)).encode()
        header[0] |= kind << 5
        data.append(contentsOf: header)
    }

    mutating func map(count: Int) { container(5, count: count) }
    mutating func fixedArray(count: Int) { container(4, count: count) }

    mutating func array<T>(
        _ values: [T], _ range: ClosedRange<Int>, _ write: (T, inout CBORWriter) throws -> Void
    ) throws {
        fixedArray(count: try checked(values.count, in: range))
        for value in values { try write(value, &self) }
    }
}

private func checked<T: Comparable>(_ value: T, in range: ClosedRange<T>) throws -> T {
    guard range.contains(value) else { throw CDDLCodecError.outOfRange }
    return value
}

private func checkedChoice<T: Equatable>(_ value: T, _ choices: [T]) throws -> T {
    guard choices.contains(value) else { throw CDDLCodecError.unknownChoice }
    return value
}

private func checkedByteString(_ value: Data, _ sizes: [ClosedRange<Int>]) throws -> Data {
    guard sizes.contains(where: { $0.contains(value.count) }) else { throw CDDLCodecError.outOfRange }
    return value
}

private func decodeFrame<T>(_ data: Data, _ decode: (inout CBORReader) throws -> T) throws -> T {
    var reader = CBORReader(data)
    let value = try decode(&reader)
    guard reader.isAtEnd else { throw CDDLCodecError.trailingData }
    return value
}

private func encodeFrame(_ encode: (inout CBORWriter) throws -> Void) throws -> Data {
    var writer = CBORWriter()
    try encode(&writer)
    return writer.data
}
