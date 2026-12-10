# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The encoding of S3 object metadata values that are not ASCII (#2578), unit by unit.

A non-ASCII value is sent as one RFC 2047 encoded word (``=?UTF-8?B?<base64>?=``); an ASCII value is stored
as it is. Amazon S3 returns the value in its own form (one Q word, or several B words for a long value), so
the decoder decodes any run of well-formed encoded words whose bytes are valid text that is not ASCII, and
returns any other value unchanged. A value already encoded is sent as one B word of its text. Sizes are
measured as sent.
"""

import base64

import pytest
from botocore.exceptions import ClientError, ParamValidationError

from backend.backend.common.s3MetadataKeys import (
    S3_USER_METADATA_LIMIT_BYTES,
    UserMetadataTooLargeError,
    decode_metadata,
    decode_metadata_value,
    encode_metadata,
    encode_metadata_value,
    is_metadata_refusal,
    replace_metadata_copy_args,
    user_metadata_size,
)
from tests.common.s3RealClient import RecordingS3, encoded_word

TEXTS = ["\u8d44\u4ea7-1", "\u30e6\u30fc\u30b6\u30fc", "/\u8bbe\u8ba1/\u0645\u0644\u0641.txt", "caf\u00e9",
         "a\u00a0b", "\U0001F600"]


@pytest.mark.unit
class TestEncode:

    @pytest.mark.parametrize("text", TEXTS)
    def test_a_non_ascii_value_becomes_one_encoded_word(self, text):
        assert encode_metadata_value(text) == encoded_word(text)
        assert encode_metadata_value(text).isascii()

    @pytest.mark.parametrize("value", ["asset-1", "", "/a b/c.txt", "=?UTF-8?B?5Lit?="])
    def test_an_ascii_value_is_stored_as_it_is(self, value):
        assert encode_metadata_value(value) == value

    def test_a_value_that_is_not_a_string_is_left_alone(self):
        assert encode_metadata_value(None) is None

    @pytest.mark.parametrize("text", TEXTS)
    def test_encoding_twice_changes_nothing(self, text):
        once = encode_metadata_value(text)
        assert encode_metadata_value(once) == once

    @pytest.mark.parametrize("returned, text", [
        ("=?UTF-8?Q?=E8=B5=84=E4=BA=A7-fx1?=", "\u8d44\u4ea7-fx1"),
        ("=?UTF-8?B?5Lit5paH?= =?UTF-8?B?5Lit?=", "\u4e2d\u6587\u4e2d"),
    ])
    def test_a_value_carried_as_amazon_s3_returned_it_is_sent_as_one_b_word(self, returned, text):
        # #2578 D2: metadata copied from a source object is sent, and measured, like a value set by the writer.
        assert encode_metadata_value(returned) == encoded_word(text)
        assert user_metadata_size({"assetid": returned}) == user_metadata_size({"assetid": text})

    def test_every_value_a_real_client_sends_is_accepted(self):
        sent = RecordingS3().multipart_with(encode_metadata({f"k{i}": text for i, text in enumerate(TEXTS)}))
        assert sent == {f"k{i}": encoded_word(text) for i, text in enumerate(TEXTS)}


@pytest.mark.unit
class TestDecode:

    @pytest.mark.parametrize("text", TEXTS)
    def test_round_trip(self, text):
        assert decode_metadata_value(encode_metadata_value(text)) == text

    @pytest.mark.parametrize("value", [
        "asset-1",
        "",
        "=?UTF-8?B?not base64?=",                                  # not base64
        "=?UTF-8?B?5Lit=?=",                                      # bad padding
        "=?UTF-8?B?" + base64.b64encode(b"\xff\xfe").decode() + "?=",   # not UTF-8
        "=?UTF-8?B?" + base64.b64encode(b"abc").decode() + "?=",        # ASCII payload: not one VAMS writes
        "x=?UTF-8?B?" + base64.b64encode("\u4e2d".encode()).decode() + "?=",
        "=?UTF-8?B??=",
        "=?UTF-8?Q?a=ZZ?=",                                         # stray '=' in a Q word
        "=?UTF-8?Q?=E4=B8?=",                                        # Q bytes that are not UTF-8 text
        "=?x-not-a-charset?Q?=C3=A9?=",                              # unknown charset
        "=?UTF-8?Q?=E4=B8=AD?= x",                                   # text after the words
        "=?UTF-8?B?5Lit?= =?UTF-8?B?not base64?=",                   # one malformed word of two
    ])
    def test_any_other_value_is_returned_unchanged(self, value):
        assert decode_metadata_value(value) == value

    # What Amazon S3 returns for a value VAMS sent as one B word (#2578 D1): one Q word for a short value...
    @pytest.mark.parametrize("returned, text", [
        ("=?UTF-8?Q?=E8=B5=84=E4=BA=A7-fx1?=", "\u8d44\u4ea7-fx1"),
        ("=?UTF-8?Q?/=E8=AE=BE=E8=AE=A1.txt?=", "/\u8bbe\u8ba1.txt"),
        ("=?utf-8?q?a_b=C3=A9?=", "a b\u00e9"),
        ("=?utf-8?b?" + base64.b64encode("\u4e2d".encode()).decode() + "?=", "\u4e2d"),
    ])
    def test_the_q_form_amazon_s3_returns_is_decoded(self, returned, text):
        assert decode_metadata_value(returned) == text

    def test_the_several_b_words_amazon_s3_returns_for_a_long_value_are_decoded(self):
        # ...and several space-separated B words for a long one (captured from a HeadObject).
        returned = ("=?UTF-8?B?L+mVv+WQjV/mlofku7Yg6ZW/5ZCNXw==?= =?UTF-8?B?5paH5Lu2IOmVv+WQjV/mlofku7Yg6ZW/?= "
                    "=?UTF-8?B?5ZCNX+aWh+S7tiDplb/lkI1f5paH5Lu2?= =?UTF-8?B?IMOpIMO8LnR4dA==?=")
        assert decode_metadata_value(returned) == (
            "/\u957f\u540d_\u6587\u4ef6 \u957f\u540d_\u6587\u4ef6 \u957f\u540d_\u6587\u4ef6 \u957f\u540d_"
            "\u6587\u4ef6 \u957f\u540d_\u6587\u4ef6 \u00e9 \u00fc.txt")

    def test_a_character_split_across_two_words_reads_back_whole(self):
        raw = "\u4e2d\u6587".encode()
        returned = " ".join("=?UTF-8?B?" + base64.b64encode(part).decode() + "?=" for part in (raw[:2], raw[2:]))
        assert decode_metadata_value(returned) == "\u4e2d\u6587"

    def test_a_metadata_dict_is_decoded_value_by_value(self):
        assert decode_metadata({"assetid": encoded_word("\u8d44\u4ea7-1"), "databaseid": "db1"}) == {
            "assetid": "\u8d44\u4ea7-1", "databaseid": "db1"}


@pytest.mark.unit
class TestSize:

    def test_the_size_is_measured_encoded(self):
        text = "\u8d44" * 100  # 300 bytes of UTF-8; 412 bytes encoded
        assert user_metadata_size({"assetid": text}) == len("assetid") + len(encoded_word(text))

    def test_a_copy_whose_metadata_fits_as_text_but_not_encoded_is_refused(self):
        text = "\u8d44" * 600  # 1800 bytes of UTF-8, under 2 KB; 2412 bytes encoded
        assert len("assetid") + len(text.encode()) < S3_USER_METADATA_LIMIT_BYTES
        with pytest.raises(UserMetadataTooLargeError):
            replace_metadata_copy_args({}, {"assetid": text})

    def test_the_copy_arguments_carry_the_encoded_metadata(self):
        args = replace_metadata_copy_args({"ContentType": "text/plain"}, {"assetid": "\u8d44\u4ea7-1"})
        assert args["Metadata"] == {"assetid": encoded_word("\u8d44\u4ea7-1")}
        assert args["MetadataDirective"] == "REPLACE"


@pytest.mark.unit
class TestRefusal:

    def test_refusals_of_metadata_are_recognised(self):
        assert is_metadata_refusal(UserMetadataTooLargeError("x"))
        assert is_metadata_refusal(ParamValidationError(report='Non ascii characters found in S3 metadata'))
        assert is_metadata_refusal(ClientError({"Error": {"Code": "MetadataTooLarge"}}, "PutObject"))

    def test_other_errors_are_not(self):
        assert not is_metadata_refusal(ParamValidationError(report="Missing required parameter Bucket"))
        assert not is_metadata_refusal(ClientError({"Error": {"Code": "AccessDenied"}}, "PutObject"))
        assert not is_metadata_refusal(ValueError("x"))
