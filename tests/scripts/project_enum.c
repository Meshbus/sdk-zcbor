/* SPDX-FileCopyrightText: FoBE Studio
 * SPDX-License-Identifier: Apache-2.0 */

#include "entry.cbor.h"
#include "zcbor_common.h"

#include <assert.h>
#include <string.h>

_Static_assert(sizeof(((sample_entry *)0)->declared) == EXPECTED_ENUM_SIZE, "declared enum ABI");
_Static_assert(sizeof(((sample_entry *)0)->named) == EXPECTED_ENUM_SIZE, "named enum ABI");

static void test_decode(bool named, const uint8_t *mode, size_t mode_len, int error)
{
	uint8_t data[13] = {0xa2, 1};
	size_t len = 2;
	if (named) {
		data[len++] = 0;
		data[len++] = 2;
	}
	memcpy(data + len, mode, mode_len);
	len += mode_len;
	if (!named) {
		data[len++] = 2;
		data[len++] = 0;
	}

	const bool success = error == ZCBOR_SUCCESS;
	sample_entry value = {.declared = !named && !success, .named = named && !success};
	size_t consumed = 99;
	assert(cbor_decode_entry(data, len, &value, &consumed) == error);
	assert(consumed == (success ? len : 99));
	assert(value.declared == !named);
	assert(value.named == named);
}

static void test_encode(void)
{
	const uint8_t bytes[] = {0xbf, 1, 1, 2, 1, 0xff};
	uint8_t data[sizeof(bytes)];
	sample_entry value = {.declared = 1, .named = 1};
	size_t written;

	assert(cbor_encode_entry(data, sizeof(data), &value, &written) == ZCBOR_SUCCESS);
	assert(written == sizeof(bytes) && memcmp(data, bytes, sizeof(bytes)) == 0);
	value.declared = 2;
	written = 99;
	assert(cbor_encode_entry(data, sizeof(data), &value, &written) == ZCBOR_ERR_WRONG_VALUE);
	assert(written == 99);
	value.declared = 1;
	value.named = 2;
	assert(cbor_encode_entry(data, sizeof(data), &value, &written) == ZCBOR_ERR_WRONG_VALUE);
	assert(written == 99);
}

int main(void)
{
	for (int named = 0; named <= 1; ++named) {
		test_decode(named, (uint8_t[]){1}, 1, ZCBOR_SUCCESS);
		test_decode(named, (uint8_t[]){0x18, 1}, 2, ZCBOR_SUCCESS);
		test_decode(named, (uint8_t[]){0x19, 0, 1}, 3, ZCBOR_SUCCESS);
		test_decode(named, (uint8_t[]){0x1a, 0, 0, 0, 1}, 5, ZCBOR_SUCCESS);
		test_decode(named, (uint8_t[]){0x1b, 0, 0, 0, 0, 0, 0, 0, 1}, 9, ZCBOR_ERR_INT_SIZE);
		test_decode(named, (uint8_t[]){2}, 1, ZCBOR_ERR_WRONG_VALUE);
		test_decode(named, (uint8_t[]){0x19, 0, 2}, 3, ZCBOR_ERR_WRONG_VALUE);
		test_decode(named, (uint8_t[]){0xf5}, 1, ZCBOR_ERR_WRONG_TYPE);
	}
	test_encode();
	return 0;
}
