# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The file indexer indexes a primary type stored encoded as its text (#2578).

A primary type set with "other" is free text, so it can be non-ASCII; VAMS stores such a value in the object's
S3 metadata as an RFC 2047 encoded word (S3 metadata must be ASCII). The search field must hold the text; on a
tree without the decoding it holds the encoded word.
"""

import pytest

from tests.common.s3RealClient import encoded_word
from tests.handlers.osSemanticSearch.test_osFileIndexer_folder_detection import fileIndexer  # noqa: F401

PRIMARY_TYPE = "\u8bbe\u8ba1"  # 设计


@pytest.mark.unit
def test_an_encoded_primary_type_is_indexed_as_text(fileIndexer):
    info = fileIndexer.file_info_from_head({
        "ContentLength": 3,
        "ContentType": "text/plain",
        "ETag": '"e"',
        "VersionId": "v1",
        "Metadata": {"vams-primarytype": encoded_word(PRIMARY_TYPE), "assetid": encoded_word("\u8d44\u4ea7-1")},
    })

    assert info["s3_vams-primarytype"] == PRIMARY_TYPE
    # The system keys stay out of the search fields, as before
    assert "s3_assetid" not in info


@pytest.mark.unit
def test_an_ascii_primary_type_is_indexed_as_stored(fileIndexer):
    """Control."""
    info = fileIndexer.file_info_from_head({
        "ContentLength": 3, "ContentType": "text/plain", "ETag": '"e"', "VersionId": "v1",
        "Metadata": {"vams-primarytype": "lod1"},
    })

    assert info["s3_vams-primarytype"] == "lod1"
