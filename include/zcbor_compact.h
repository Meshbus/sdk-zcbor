/*
 * SPDX-FileCopyrightText: FoBE Studio
 * SPDX-License-Identifier: Apache-2.0
 */

#ifndef ZCBOR_COMPACT_H__
#define ZCBOR_COMPACT_H__

#include "zcbor_common.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Internal interface for generated compact maps and inline string storage. */
enum zcbor_compact_kind {
	ZCBOR_COMPACT_UINT,
	ZCBOR_COMPACT_INT,
	ZCBOR_COMPACT_BOOL,
	ZCBOR_COMPACT_BSTR,
	ZCBOR_COMPACT_TSTR,
	ZCBOR_COMPACT_FLOAT32,
	ZCBOR_COMPACT_VALUE,
	ZCBOR_COMPACT_UINT64,
	ZCBOR_COMPACT_INT64,
	ZCBOR_COMPACT_INLINE_BSTR,
	ZCBOR_COMPACT_INLINE_TSTR,
};

struct zcbor_compact_field {
	uint16_t offset;
	uint16_t present;
	uint16_t key;
	/* High nibble: kind. Low nibble: integer width or inline length-range count (1..15). */
	uint8_t kind_size;
	uint8_t range;
};

/* 64-bit bounds occupy two consecutive entries, low words first.
 * Inline strings use consecutive, sorted ranges. The final maximum is their
 * capacity in bytes. Inline text has one extra byte for its terminator.
 * Inline byte strings have a size_t length immediately followed by the bytes.
 */
struct zcbor_compact_range {
	uint32_t min;
	uint32_t max;
};

struct zcbor_compact_map {
	const struct zcbor_compact_field *fields;
	const struct zcbor_compact_range *ranges;
	uint8_t count;
};

/* A flat map needs one container backup. Its scalar fields need none. */
#define ZCBOR_COMPACT_STATES (1 + ZCBOR_EXTRA_STATES)

void zcbor_compact_entry_start(zcbor_state_t *states, const uint8_t *payload,
		size_t payload_len, size_t elem_count);
int zcbor_entry_function_result(zcbor_state_t *states, bool ret,
		const uint8_t *payload, size_t payload_len, size_t *payload_len_out);
bool zcbor_compact_in_range(const void *data, uint8_t kind_size,
		const struct zcbor_compact_range *range);
bool zcbor_compact_length_valid(size_t length, const struct zcbor_compact_range *ranges,
		uint8_t count);
bool zcbor_inline_length_valid(size_t length, const struct zcbor_compact_range *ranges,
		size_t count);
/* Sorted inclusive ranges bound the inline buffer. For text, capacity also
 * includes a terminator and the length is determined from its first NUL.
 */
bool zcbor_inline_string_encode(zcbor_state_t *state, const uint8_t *bytes,
		size_t length, bool text, const struct zcbor_compact_range *ranges, size_t count);
bool zcbor_inline_string_decode(zcbor_state_t *state, uint8_t *bytes, size_t *length,
		bool text, const struct zcbor_compact_range *ranges, size_t count);
bool zcbor_compact_text_valid(const uint8_t *text, size_t length);
typedef bool zcbor_compact_decode_value_t(zcbor_state_t *state, void *data, uint16_t key);
typedef bool zcbor_compact_encode_value_t(zcbor_state_t *state, const void *data, uint16_t key);

bool zcbor_compact_map_decode(zcbor_state_t *state, void *result,
		const struct zcbor_compact_map *map);
bool zcbor_compact_map_decode_with_values(zcbor_state_t *state, void *result,
		const struct zcbor_compact_map *map, zcbor_compact_decode_value_t *value_cb);
bool zcbor_compact_map_encode(zcbor_state_t *state, const void *input,
		const struct zcbor_compact_map *map);
bool zcbor_compact_map_encode_with_values(zcbor_state_t *state, const void *input,
		const struct zcbor_compact_map *map, zcbor_compact_encode_value_t *value_cb);
int zcbor_compact_decode(const uint8_t *payload, size_t payload_len, void *result,
		size_t *payload_len_out, const struct zcbor_compact_map *map);
int zcbor_compact_encode(uint8_t *payload, size_t payload_len, const void *input,
		size_t *payload_len_out, const struct zcbor_compact_map *map);

#ifdef __cplusplus
}
#endif

#endif /* ZCBOR_COMPACT_H__ */
