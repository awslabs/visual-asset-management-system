# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Garnet file indexer's file information holds every non-system S3 user-metadata value as its text (#2698).

Amazon S3 returns a non-ASCII user-metadata value as RFC 2047 encoded words. The file information for a custom
key must hold the text, as the search file indexer's does; on a tree without the decoding it holds the encoded
words. The Garnet entity itself carries no S3 user metadata.
"""

import pytest

from backend.backend.handlers.addon.garnetFramework import garnetDataIndexFile as gf
from tests.common.s3RealClient import s3_returned

PROJECT = "\u8bbe\u8ba1\u56fe"  # 设计图


def _head(metadata):
    return {"ContentLength": 3, "ContentType": "text/plain", "ETag": '"e"', "VersionId": "v1", "Metadata": metadata}


@pytest.mark.unit
def test_a_q_encoded_custom_value_is_carried_as_text():
    info = gf.file_info_from_head(_head({"project": s3_returned(PROJECT)}))

    assert info["s3_project"] == PROJECT


@pytest.mark.unit
def test_a_b_encoded_custom_value_is_carried_as_text():
    long_value = PROJECT * 20  # long enough for S3's several B words
    encoded = s3_returned(long_value)
    assert encoded.startswith("=?UTF-8?B?")

    info = gf.file_info_from_head(_head({"project": encoded}))

    assert info["s3_project"] == long_value


@pytest.mark.unit
def test_an_ascii_custom_value_and_the_system_keys_are_unchanged():
    """Control."""
    info = gf.file_info_from_head(_head({"project": "plain", "assetid": s3_returned("\u8d44\u4ea7-1")}))

    assert info["s3_project"] == "plain"
    assert "s3_assetid" not in info
