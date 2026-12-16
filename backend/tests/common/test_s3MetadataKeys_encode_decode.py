# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The S3 user-metadata encoding the Asset Data Catalog needs (in-dev D20), the scheme core adopted in #2578.

The vectors are core's: a non-ASCII value is sent as one RFC 2047 ``B`` word, an ASCII value as it is, and any run of
well-formed encoded words (the ``Q`` or several ``B`` words Amazon S3 returns) decodes.
"""

import base64

import pytest

from backend.backend.common.s3MetadataKeys import (
    decode_metadata,
    decode_metadata_value,
    encode_metadata,
    encode_metadata_value,
)

TEXTS = ["\u8d44\u4ea7-1", "\u30e6\u30fc\u30b6\u30fc", "/\u8bbe\u8ba1/\u0645\u0644\u0641.txt", "caf\u00e9",
         "a\u00a0b", "\U0001F600"]


def word(text):
    return "=?UTF-8?B?" + base64.b64encode(text.encode()).decode() + "?="


@pytest.mark.unit
@pytest.mark.parametrize("text", TEXTS)
def test_a_non_ascii_value_is_one_encoded_word_and_round_trips(text):
    assert encode_metadata_value(text) == word(text)
    assert decode_metadata_value(encode_metadata_value(text)) == text
    assert encode_metadata_value(encode_metadata_value(text)) == word(text)


@pytest.mark.unit
@pytest.mark.parametrize("value", ["asset-1", "", "/a b/c.txt", "=?UTF-8?Q?a=ZZ?=",
                                   "=?UTF-8?B?not base64?=", "=?UTF-8?Q?=E4=B8=AD?= x"])
def test_an_ascii_or_malformed_value_is_unchanged(value):
    assert decode_metadata_value(value) == value
    assert encode_metadata_value(value) == value


@pytest.mark.unit
def test_the_q_form_amazon_s3_returns_is_decoded():
    assert decode_metadata_value("=?UTF-8?Q?=E8=B5=84=E4=BA=A7-fx1?=") == "\u8d44\u4ea7-fx1"
    assert encode_metadata_value("=?UTF-8?Q?=E8=B5=84=E4=BA=A7-fx1?=") == word("\u8d44\u4ea7-fx1")


@pytest.mark.unit
def test_a_dict_is_encoded_and_decoded_value_by_value():
    assert encode_metadata({"assetid": "\u8d44\u4ea7-1", "databaseid": "db1"}) == {
        "assetid": word("\u8d44\u4ea7-1"), "databaseid": "db1"}
    assert decode_metadata({"assetid": word("\u8d44\u4ea7-1"), "databaseid": "db1"}) == {
        "assetid": "\u8d44\u4ea7-1", "databaseid": "db1"}
    assert encode_metadata(None) == {} and decode_metadata(None) == {}
