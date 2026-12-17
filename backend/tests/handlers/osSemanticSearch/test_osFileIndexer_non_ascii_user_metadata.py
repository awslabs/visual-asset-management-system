# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The file indexer indexes every non-system S3 user-metadata value as its text (#2698).

Amazon S3 returns a non-ASCII user-metadata value as RFC 2047 encoded words. The search field for a custom
key must hold the text, as the primary type's does; on a tree without the decoding it holds the encoded words.
"""

import pytest

from tests.common.s3RealClient import s3_returned
from tests.handlers.osSemanticSearch.test_osFileIndexer_folder_detection import fileIndexer  # noqa: F401

PROJECT = "\u8bbe\u8ba1\u56fe"  # 设计图


def _head(metadata):
    return {"ContentLength": 3, "ContentType": "text/plain", "ETag": '"e"', "VersionId": "v1", "Metadata": metadata}


@pytest.mark.unit
def test_a_q_encoded_custom_value_is_indexed_as_text(fileIndexer):
    info = fileIndexer.file_info_from_head(_head({"project": s3_returned(PROJECT)}))

    assert info["s3_project"] == PROJECT


@pytest.mark.unit
def test_a_b_encoded_custom_value_is_indexed_as_text(fileIndexer):
    long_value = PROJECT * 20  # long enough for S3's several B words
    encoded = s3_returned(long_value)
    assert encoded.startswith("=?UTF-8?B?")

    info = fileIndexer.file_info_from_head(_head({"project": encoded}))

    assert info["s3_project"] == long_value


@pytest.mark.unit
def test_an_ascii_custom_value_and_the_system_keys_are_unchanged(fileIndexer):
    """Control."""
    info = fileIndexer.file_info_from_head(_head({"project": "plain", "assetid": s3_returned("\u8d44\u4ea7-1")}))

    assert info["s3_project"] == "plain"
    assert "s3_assetid" not in info
