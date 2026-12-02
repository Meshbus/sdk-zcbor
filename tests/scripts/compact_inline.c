/*
 * SPDX-FileCopyrightText: FoBE Studio
 * SPDX-License-Identifier: Apache-2.0
 */

#include <assert.h>
#include <string.h>
#include "zcbor_compact.h"

enum { byte_capacity = 4, text_offset = sizeof(size_t) + byte_capacity, text_capacity = 3 };
static const struct zcbor_compact_range ranges[] = {{0, 0}, {4, 4}, {1, text_capacity}};
static const struct zcbor_compact_field fields[] = {
	{0, UINT16_MAX, 1, (ZCBOR_COMPACT_INLINE_BSTR << 4) | 2, 0},
	{text_offset, UINT16_MAX, 2, (ZCBOR_COMPACT_INLINE_TSTR << 4) | 1, 2},
};
static const struct zcbor_compact_map map = {fields, ranges, 2};

int main(void)
{
	/* The length immediately precedes the bytes, even in a packed record. */
	_Alignas(size_t) uint8_t guarded[1 + text_offset + text_capacity + 1 + 1];
	uint8_t *record = guarded + 1;
	const uint8_t good[] = {0xa2, 1, 0x44, 0, 1, 2, 3, 2, 0x63, 0xe9, 0x9b, 0xaa};
	uint8_t output[sizeof(good)];
	size_t used, count;

	memset(guarded, 0xad, sizeof(guarded));
	assert(zcbor_compact_decode(good, sizeof(good), record, &used, &map) == 0);
	assert(used == sizeof(good));
	memcpy(&count, record, sizeof(count));
	assert(count == 4 && memcmp(record + sizeof(size_t), good + 3, count) == 0);
	assert(memcmp(record + text_offset, "\xe9\x9b\xaa", text_capacity + 1) == 0);
	assert(guarded[0] == 0xad && guarded[sizeof(guarded) - 1] == 0xad);
	assert(zcbor_compact_encode(output, sizeof(output), record, &used, &map) == 0);
	assert(used == sizeof(good) && memcmp(output, good, used) == 0);

	count = SIZE_MAX;
	memcpy(record, &count, sizeof(count));
	assert(zcbor_compact_encode(output, sizeof(output), record, &used, &map) ==
	       ZCBOR_ERR_WRONG_RANGE);
	const uint8_t gap[] = {0xa2, 1, 0x42, 0, 1, 2, 0x61, 'x'};
	assert(zcbor_compact_decode(gap, sizeof(gap), record, &used, &map) ==
	       ZCBOR_ERR_WRONG_RANGE);

	const uint8_t empty[] = {0xa2, 1, 0x40, 2, 0x61, 'x'};
	assert(zcbor_compact_decode(empty, sizeof(empty), record, &used, &map) == 0);
	assert(zcbor_compact_encode(output, sizeof(output), record, &used, &map) == 0);
	assert(used == sizeof(empty) && memcmp(output, empty, used) == 0);
	const uint8_t bad_utf8[] = {0xa2, 1, 0x40, 2, 0x62, 0xc0, 0x80};
	assert(zcbor_compact_decode(bad_utf8, sizeof(bad_utf8), record, &used, &map) ==
	       ZCBOR_ERR_WRONG_VALUE);
	const uint8_t nul[] = {0xa2, 1, 0x40, 2, 0x63, 'a', 0, 'b'};
	assert(zcbor_compact_decode(nul, sizeof(nul), record, &used, &map) ==
	       ZCBOR_ERR_WRONG_VALUE);
	return 0;
}
