/* SPDX-FileCopyrightText: FoBE Studio
 * SPDX-License-Identifier: Apache-2.0 */

#include "zcbor_decode.h"

#include <assert.h>

static bool decode_item(zcbor_state_t *state, void *result)
{
	return zcbor_uint8_decode(state, result);
}

static void test_reversed(size_t max, bool backup, bool previous_error)
{
	const uint8_t data[] = {7};
	ZCBOR_STATE_D(state, 1, data, sizeof(data), 1, 0);
	const int error = previous_error ? ZCBOR_ERR_WRONG_VALUE : ZCBOR_ERR_WRONG_RANGE;
	uint8_t result = 90;
	uint16_t small_count = 99;
	size_t count = 99;

	state->constant_state->stop_on_error = previous_error;
	if (previous_error) {
		zcbor_error(state, error);
	}
	assert(!zcbor_multi_decode_uint16(max + 1, max, &small_count, decode_item, state,
					&result, sizeof(result), backup));
	assert(zcbor_pop_error(state) == error);
	assert(small_count == 99 && result == 90 && state->payload == data);
	assert(state->elem_count == 1 && zcbor_get_backup_num(state) == 0);
	if (previous_error) {
		zcbor_error(state, error);
	}
	bool ok = backup ? zcbor_multi_decode_w_backup(max + 1, max, &count, decode_item, state,
						      &result, sizeof(result))
			 : zcbor_multi_decode(max + 1, max, &count, decode_item, state,
					      &result, sizeof(result));
	assert(!ok && zcbor_pop_error(state) == error);
	assert(count == 99 && result == 90 && state->payload == data);
	assert(state->elem_count == 1 && zcbor_get_backup_num(state) == 0);
}

static void test_ordered(bool backup)
{
	const uint8_t data[] = {7};
	ZCBOR_STATE_D(state, 1, data, sizeof(data), 1, 0);
	uint8_t result[2] = {90, 91};
	uint16_t count = 99;

	assert(zcbor_multi_decode_uint16(0, 0, &count, decode_item, state, result, 1, backup));
	assert(count == 0 && result[0] == 90 && state->payload == data);
	assert(!zcbor_multi_decode_uint16(0, (size_t)UINT16_MAX + 1, &count, decode_item,
					state, result, 1, backup));
	assert(zcbor_pop_error(state) == ZCBOR_ERR_WRONG_RANGE && count == 0);
	state->constant_state->stop_on_error = true;
	zcbor_error(state, ZCBOR_ERR_WRONG_VALUE);
	assert(!zcbor_multi_decode_uint16(0, (size_t)UINT16_MAX + 1, &count, decode_item,
					state, result, 1, backup));
	assert(zcbor_pop_error(state) == ZCBOR_ERR_WRONG_VALUE);
	assert(count == 0 && result[0] == 90 && state->payload == data);
	state->constant_state->stop_on_error = false;
	assert(!zcbor_multi_decode_uint16(2, 2, &count, decode_item, state, result, 1, backup));
	assert(zcbor_pop_error(state) == ZCBOR_ERR_ITERATIONS && count == 0);
	assert(result[0] == 7 && result[1] == 91 && state->payload == data + sizeof(data));
}

int main(void)
{
	for (int backup = 0; backup <= 1; ++backup) {
		test_reversed(0, backup, false);
		test_reversed(1, backup, false);
		test_reversed(1, backup, true);
		test_ordered(backup);
	}
	return 0;
}
