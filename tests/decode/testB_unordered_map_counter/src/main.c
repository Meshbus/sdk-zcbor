/*
 * Copyright (c) 2026 Nordic Semiconductor ASA
 *
 * SPDX-License-Identifier: Apache-2.0
 */

#include <zephyr/ztest.h>
#include <zcbor_common.h>
#include <zcbor_print.h>
#include "unordered_map_counter_decode.h"
#include <common_test.h>

#ifdef ZCBOR_MAP_SMART_SEARCH
#error "This test is for unordered maps without ZCBOR_MAP_SMART_SEARCH."
#endif

/* The failed map15_bad finds key 1 before failing on key 3. The count of processed elements must
 * be restored, or it no longer matches the number of elements in the map. */
ZTEST(cbor_decode_testB, test_unordered_map16)
{
	const uint8_t payload_unordered_map16[] = {
		MAP(2),
		0x01, 0x05,
		0x04, 0xF5,
		END
	};
	const uint8_t payload_unordered_map16_inv1[] = {
		MAP(3),
		0x01, 0x05,
		0x03, 0x61, 'a',
		0x04, 0xF5,
		END
	};
	/* Key 9 is not in the CDDL. */
	const uint8_t payload_unordered_map16_inv2[] = {
		MAP(3),
		0x01, 0x05,
		0x04, 0xF5,
		0x09, 0x00,
		END
	};

	struct UnorderedMap16 unordered_map16;

	int err = cbor_decode_UnorderedMap16(payload_unordered_map16,
			sizeof(payload_unordered_map16), &unordered_map16, NULL);
	zassert_equal(ZCBOR_SUCCESS, err, "%s %d\n", zcbor_error_str(err), err);
	zassert_false(unordered_map16.UnorderedMap16_map15_bad_m_present);
	zassert_equal(5, unordered_map16.UnorderedMap16_uint1uint);
	zassert_true(unordered_map16.UnorderedMap16_uint4bool);

	err = cbor_decode_UnorderedMap16(payload_unordered_map16_inv1,
			sizeof(payload_unordered_map16_inv1), &unordered_map16, NULL);
	zassert_not_equal(ZCBOR_SUCCESS, err);

	err = cbor_decode_UnorderedMap16(payload_unordered_map16_inv2,
			sizeof(payload_unordered_map16_inv2), &unordered_map16, NULL);
	zassert_not_equal(ZCBOR_SUCCESS, err);
}

ZTEST(cbor_decode_testB, test_unordered_map19)
{
	const uint8_t all_present[] = {
		MAP(4),
		4, 0xF4,
		3, 0,
		2, 0x38, 59,
		1, 1,
		END
	};
	const uint8_t required_only[] = {
		MAP(2),
		2, 0,
		1, 0,
		END
	};
	const uint8_t count_absent[] = {
		MAP(3),
		4, 0xF5,
		1, 1,
		2, 0,
		END
	};
	struct UnorderedMap19 result;
	size_t consumed;

	int err = cbor_decode_UnorderedMap19(all_present, sizeof(all_present), &result, &consumed);
	zassert_equal(ZCBOR_SUCCESS, err, "%s", zcbor_error_str(err));
	zassert_equal(sizeof(all_present), consumed);
	zassert_equal(map19_mode_uint1_c, result.UnorderedMap19_map19_mode_key.map19_mode_choice);
	zassert_equal(-60, result.UnorderedMap19_map19_offset_key);
	zassert_true(result.UnorderedMap19_map19_count_key_present);
	zassert_equal(0, result.UnorderedMap19_map19_count_key);
	zassert_true(result.UnorderedMap19_map19_enabled_key_present);
	zassert_false(result.UnorderedMap19_map19_enabled_key);

	err = cbor_decode_UnorderedMap19(required_only, sizeof(required_only), &result, &consumed);
	zassert_equal(ZCBOR_SUCCESS, err, "%s", zcbor_error_str(err));
	zassert_equal(sizeof(required_only), consumed);
	zassert_equal(map19_mode_uint0_c, result.UnorderedMap19_map19_mode_key.map19_mode_choice);
	zassert_equal(0, result.UnorderedMap19_map19_offset_key);
	zassert_false(result.UnorderedMap19_map19_count_key_present);
	zassert_false(result.UnorderedMap19_map19_enabled_key_present);

	err = cbor_decode_UnorderedMap19(count_absent, sizeof(count_absent), &result, &consumed);
	zassert_equal(ZCBOR_SUCCESS, err, "%s", zcbor_error_str(err));
	zassert_equal(sizeof(count_absent), consumed);
	zassert_false(result.UnorderedMap19_map19_count_key_present);
	zassert_true(result.UnorderedMap19_map19_enabled_key_present);
	zassert_true(result.UnorderedMap19_map19_enabled_key);

	for (size_t len = 0; len < sizeof(all_present); len++) {
		err = cbor_decode_UnorderedMap19(all_present, len, &result, NULL);
		zassert_not_equal(ZCBOR_SUCCESS, err, "accepted truncated map at length %zu", len);
	}
}

ZTEST(cbor_decode_testB, test_unordered_map19_invalid)
{
	const uint8_t duplicate_required[] = {MAP(3), 2, 0, 1, 0, 1, 1, END};
	const uint8_t duplicate_optional[] = {MAP(4), 3, 0, 2, 0, 3, 1, 1, 0, END};
	const uint8_t unknown_key[] = {MAP(3), 2, 0, 5, 0, 1, 0, END};
	const uint8_t missing_required[] = {MAP(2), 3, 0, 2, 0, END};
	const uint8_t invalid_required[] = {MAP(2), 2, 0xF4, 1, 0, END};
	const uint8_t invalid_optional[] = {MAP(3), 4, 0, 2, 0, 1, 0, END};
	struct UnorderedMap19 result;

	zassert_not_equal(ZCBOR_SUCCESS, cbor_decode_UnorderedMap19(duplicate_required,
			sizeof(duplicate_required), &result, NULL));
	zassert_not_equal(ZCBOR_SUCCESS, cbor_decode_UnorderedMap19(duplicate_optional,
			sizeof(duplicate_optional), &result, NULL));
	zassert_not_equal(ZCBOR_SUCCESS, cbor_decode_UnorderedMap19(unknown_key,
			sizeof(unknown_key), &result, NULL));
	zassert_not_equal(ZCBOR_SUCCESS, cbor_decode_UnorderedMap19(missing_required,
			sizeof(missing_required), &result, NULL));
	zassert_not_equal(ZCBOR_SUCCESS, cbor_decode_UnorderedMap19(invalid_required,
			sizeof(invalid_required), &result, NULL));
	zassert_not_equal(ZCBOR_SUCCESS, cbor_decode_UnorderedMap19(invalid_optional,
			sizeof(invalid_optional), &result, NULL));
}

ZTEST_SUITE(cbor_decode_testB, NULL, NULL, NULL, NULL, NULL);
