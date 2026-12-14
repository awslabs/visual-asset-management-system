# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Garnet file indexer carries a primary type stored encoded as its text (#2578).

A primary type set with "other" is free text, so it can be non-ASCII; VAMS stores such a value in the object's
S3 metadata as an RFC 2047 encoded word, and Amazon S3 returns it in its own encoded form. The entity property
must hold the text, as the search file indexer's field does; on a tree without the decoding it holds the
encoded word.
"""

import pytest

from backend.backend.handlers.addon.garnetFramework import garnetDataIndexFile as gf
from tests.common.s3RealClient import s3_returned

PRIMARY_TYPE = "\u8bbe\u8ba1"  # 设计


def _head(metadata):
    return {"ContentLength": 3, "ContentType": "text/plain", "ETag": '"e"', "VersionId": "v1", "Metadata": metadata}


@pytest.mark.unit
def test_an_encoded_primary_type_is_carried_as_text():
    info = gf.file_info_from_head(_head({"vams-primarytype": s3_returned(PRIMARY_TYPE),
                                         "assetid": s3_returned("\u8d44\u4ea7-1")}))

    assert info["s3_vams-primarytype"] == PRIMARY_TYPE
    # The system keys stay out of the entity, as before
    assert "s3_assetid" not in info


@pytest.mark.unit
def test_a_long_encoded_primary_type_is_carried_as_text():
    long_type = "\u8bbe\u8ba1" * 40
    info = gf.file_info_from_head(_head({"vams-primarytype": s3_returned(long_type)}))

    assert info["s3_vams-primarytype"] == long_type


@pytest.mark.unit
def test_an_ascii_primary_type_is_carried_as_stored():
    """Control."""
    info = gf.file_info_from_head(_head({"vams-primarytype": "lod1", "x-custom": "plain"}))

    assert info["s3_vams-primarytype"] == "lod1"
    assert info["s3_x-custom"] == "plain"
