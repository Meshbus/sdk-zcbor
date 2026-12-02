/* SPDX-FileCopyrightText: FoBE Studio
 * SPDX-License-Identifier: Apache-2.0 */

#include "batch_decode.h"
#include "batch_encode.h"

#include <assert.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

_Static_assert(_Generic(&((struct batch *)0)->values_count, uint16_t *: 1, default: 0), "count width");
_Static_assert(offsetof(struct batch, values_count) < offsetof(struct batch, values), "count order");
_Static_assert(offsetof(struct entry, has_number) < offsetof(struct entry, number), "presence order");

int main(void)
{
	const uint8_t wire[] = {0x82, 0xa1, 1, 0, 0xa1, 1, 23};
	const uint8_t missing[] = {0x81, 0xa0};
	const uint8_t too_many[] = {0x83, 0xa1, 1, 0, 0xa1, 1, 0, 0xa1, 1, 0};
	uint8_t out[sizeof(wire)];
	struct batch value = {0};
	size_t len;

	assert(cbor_decode_batch(wire, sizeof(wire), &value, &len) == 0 && len == sizeof(wire));
	assert(value.values_count == 2 && value.values[0].has_number && value.values[1].has_number);
	assert(value.values[0].number == 0 && value.values[1].number == 23);
	assert(cbor_encode_batch(out, sizeof(out), &value, &len) == 0 && len == sizeof(wire));
	assert(memcmp(wire, out, len) == 0);
	value.values[1].has_number = false;
	assert(cbor_encode_batch(out, sizeof(out), &value, &len) != 0);
	value.values_count = 3;
	assert(cbor_encode_batch(out, sizeof(out), &value, &len) != 0);
	assert(cbor_decode_batch(missing, sizeof(missing), &value, &len) != 0);
	assert(cbor_decode_batch(too_many, sizeof(too_many), &value, &len) != 0);
	return 0;
}
