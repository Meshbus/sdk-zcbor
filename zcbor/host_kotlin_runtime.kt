// SPDX-FileCopyrightText: FoBE Studio
// SPDX-License-Identifier: Apache-2.0

import co.nstant.`in`.cbor.CborEncoder
import co.nstant.`in`.cbor.model.Array as CborArray
import co.nstant.`in`.cbor.model.ByteString
import co.nstant.`in`.cbor.model.DataItem
import co.nstant.`in`.cbor.model.DoublePrecisionFloat
import co.nstant.`in`.cbor.model.Map as CborMap
import co.nstant.`in`.cbor.model.NegativeInteger
import co.nstant.`in`.cbor.model.SimpleValue
import co.nstant.`in`.cbor.model.SinglePrecisionFloat
import co.nstant.`in`.cbor.model.UnicodeString
import co.nstant.`in`.cbor.model.UnsignedInteger
import java.io.ByteArrayOutputStream
import java.nio.charset.CharacterCodingException

class CDDLCodecException(message: String) : IllegalArgumentException(message)

private fun invalid(message: String): Nothing = throw CDDLCodecException(message)

private fun <T : Comparable<T>> checked(value: T, min: T, max: T): T {
    if (value < min || value > max) invalid("Value outside $min..$max")
    return value
}

private fun <T> checkedChoice(value: T, choices: List<T>): T {
    if (value !in choices) invalid("Unknown CBOR choice")
    return value
}

private fun checkedByteString(value: ByteArray, sizes: List<IntRange>): ByteArray {
    if (sizes.none { value.size in it }) invalid("Invalid CBOR byte string length")
    return value
}

private class CBORReader(private val bytes: ByteArray) {
    private var offset = 0
    val atEnd get() = offset == bytes.size

    private fun peek(): Int {
        if (atEnd) invalid("Incomplete CBOR input")
        return bytes[offset].toInt() and 0xff
    }

    private fun byte(): Int = peek().also { offset++ }

    private fun bits(width: Int): ULong {
        var value = 0uL
        repeat(width) { value = (value shl 8) or byte().toULong() }
        return value
    }

    private fun argument(info: Int): ULong = when (info) {
        in 0..23 -> info.toULong()
        in 24..27 -> bits(1 shl (info - 24))
        else -> invalid("Invalid CBOR argument")
    }

    private fun major(expected: Int): Int {
        val head = byte()
        if (head ushr 5 != expected) invalid("Unexpected CBOR type")
        return head and 31
    }

    fun unsigned(min: ULong = 0uL, max: ULong = ULong.MAX_VALUE): ULong =
        checked(argument(major(0)), min, max)

    fun signed(min: Long, max: Long): Long {
        val head = byte()
        val kind = head ushr 5
        if (kind != 0 && kind != 1) invalid("Expected CBOR integer")
        val magnitude = checked(argument(head and 31), 0uL, Long.MAX_VALUE.toULong()).toLong()
        return checked(if (kind == 0) magnitude else magnitude.inv(), min, max)
    }

    fun boolean(): Boolean = when (byte()) {
        0xf4 -> false
        0xf5 -> true
        else -> invalid("Expected CBOR boolean")
    }

    fun float32(): Float {
        if (byte() != 0xfa) invalid("Expected 32-bit CBOR float")
        return Float.fromBits(bits(4).toInt())
    }

    fun float64(): Double {
        if (byte() != 0xfb) invalid("Expected 64-bit CBOR float")
        return Double.fromBits(bits(8).toLong())
    }

    private fun length(info: Int, min: Int, max: Int): Int =
        checked(argument(info), min.toULong(), max.toULong()).toInt()

    private fun sized(kind: Int, min: Int, max: Int): ByteArray {
        val count = length(major(kind), min, max)
        if (count > bytes.size - offset) invalid("Incomplete CBOR string")
        val end = offset + count
        return bytes.copyOfRange(offset, end).also { offset = end }
    }

    fun byteString(min: Int, max: Int): ByteArray = sized(2, min, max)

    fun text(min: Int, max: Int): String {
        val utf8 = sized(3, min, max)
        if (0.toByte() in utf8) invalid("NUL in CBOR text")
        return try {
            utf8.decodeToString(throwOnInvalidSequence = true)
        } catch (_: CharacterCodingException) {
            invalid("Invalid UTF-8 in CBOR text")
        }
    }

    private fun takeBreak(): Boolean {
        if (peek() != 0xff) return false
        offset++
        return true
    }

    private fun elements(kind: Int, min: Int, max: Int, read: () -> Unit) {
        val info = major(kind)
        if (info != 31) {
            repeat(length(info, min, max)) { read() }
            return
        }
        var count = 0
        while (!takeBreak()) {
            if (count == max) invalid("Too many CBOR elements")
            read()
            count++
        }
        if (count < min) invalid("Value outside $min..$max")
    }

    fun map(max: Int, read: (ULong) -> Unit) {
        val seen = mutableSetOf<ULong>()
        elements(5, 0, max) {
            val key = unsigned()
            if (!seen.add(key)) invalid("Duplicate CBOR key $key")
            read(key)
        }
    }

    fun <T> array(min: Int, max: Int, read: () -> T): List<T> = buildList {
        elements(4, min, max) { add(read()) }
    }

    fun <T> fixedArray(count: Int, read: () -> T): T {
        val info = major(4)
        if (info != 31) length(info, count, count)
        val value = read()
        if (info == 31 && !takeBreak()) invalid("Too many CBOR tuple items")
        return value
    }
}

private object CBORValue {
    fun unsigned(value: ULong, min: ULong = 0uL, max: ULong = ULong.MAX_VALUE): UnsignedInteger =
        UnsignedInteger(checked(value, min, max).toString().toBigInteger())

    fun signed(value: Long, min: Long, max: Long): DataItem {
        checked(value, min, max)
        return if (value < 0) NegativeInteger(value) else UnsignedInteger(value)
    }

    fun boolean(value: Boolean): SimpleValue = if (value) SimpleValue.TRUE else SimpleValue.FALSE
    fun float32(value: Float): SinglePrecisionFloat = SinglePrecisionFloat(value)
    fun float64(value: Double): DoublePrecisionFloat = DoublePrecisionFloat(value)

    fun byteString(value: ByteArray, min: Int, max: Int): ByteString {
        checked(value.size, min, max)
        return ByteString(value)
    }

    fun text(value: String, min: Int, max: Int): UnicodeString {
        if ('\u0000' in value) invalid("NUL in CBOR text")
        val utf8 = try {
            value.encodeToByteArray(throwOnInvalidSequence = true)
        } catch (_: CharacterCodingException) {
            invalid("Invalid Unicode in CBOR text")
        }
        checked(utf8.size, min, max)
        return UnicodeString(value)
    }

    fun <T> array(values: List<T>, min: Int, max: Int, write: (T) -> DataItem): CborArray =
        CborArray(checked(values.size, min, max)).apply { values.forEach { add(write(it)) } }
}

private fun <T> decodeFrame(bytes: ByteArray, read: (CBORReader) -> T): T {
    val reader = CBORReader(bytes)
    val result = read(reader)
    if (!reader.atEnd) invalid("Trailing CBOR input")
    return result
}

private fun encodeFrame(value: DataItem): ByteArray {
    val output = ByteArrayOutputStream()
    // Generated maps insert only unsigned keys, in ascending wire order.
    CborEncoder(output).nonCanonical().encode(value)
    return output.toByteArray()
}
