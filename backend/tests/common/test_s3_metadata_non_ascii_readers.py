# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Readers of S3 object metadata read a value VAMS stored encoded as the text it carries (#2578).

A non-ASCII asset ID, user ID, file path or primary type is stored as an RFC 2047 encoded word, because S3
user metadata must be ASCII. Each test gives one reader an object whose metadata holds the encoded word
(computed in the test, not with the code under test) and checks the reader answers with the text. On a tree
without the decoding each reader answers with the encoded word instead, and the test fails.
"""

import sys
from unittest.mock import MagicMock

import pytest

from backend.backend.common.s3MetadataKeys import (
    VAMS_CHANGE_ASSET_FILE_PATH_FROM_METADATA_KEY,
    VAMS_CHANGE_ASSET_FILE_VERSION_FROM_METADATA_KEY,
    VAMS_CHANGE_ASSET_ID_FROM_METADATA_KEY,
    VAMS_CHANGE_DATABASE_ID_FROM_METADATA_KEY,
    VAMS_CHANGE_SOURCE_FILE_MOVE,
    VAMS_CHANGE_SOURCE_FILE_RELOCATE,
    VAMS_CHANGE_SOURCE_METADATA_KEY,
    VAMS_CHANGE_USER_ID_METADATA_KEY,
    change_fields_from_metadata,
)
from tests.common.fileAttributionFakes import (
    AttributionAssetTable,
    AttributionBucketsTable,
    asset_row,
    registration,
)
from tests.common.s3RealClient import encoded_word

ASSET_ID = "\u8d44\u4ea7-1"          # 资产-1
USER_ID = "\u30e6\u30fc\u30b6\u30fc"  # ユーザー
FILE_PATH = "/\u8bbe\u8ba1.txt"       # /设计.txt
BUCKET = "asset-bucket"


@pytest.mark.unit
class TestChangeFields:
    """File history, file info and bucket sync's version rows show the provenance as text."""

    def test_encoded_provenance_reads_as_text(self):
        fields = change_fields_from_metadata({
            VAMS_CHANGE_SOURCE_METADATA_KEY: VAMS_CHANGE_SOURCE_FILE_MOVE,
            VAMS_CHANGE_USER_ID_METADATA_KEY: encoded_word(USER_ID),
            VAMS_CHANGE_ASSET_ID_FROM_METADATA_KEY: encoded_word(ASSET_ID),
            VAMS_CHANGE_ASSET_FILE_PATH_FROM_METADATA_KEY: encoded_word(FILE_PATH),
        })

        assert fields["changeUserId"] == USER_ID
        assert fields["changeAssetIdFrom"] == ASSET_ID
        assert fields["changeAssetFilePathFrom"] == FILE_PATH

    def test_ascii_provenance_reads_as_stored(self):
        """Control: an object written before the encoding, with ASCII values, reads the same as before."""
        fields = change_fields_from_metadata({
            VAMS_CHANGE_SOURCE_METADATA_KEY: VAMS_CHANGE_SOURCE_FILE_MOVE,
            VAMS_CHANGE_USER_ID_METADATA_KEY: "alice@example.com",
            VAMS_CHANGE_ASSET_FILE_PATH_FROM_METADATA_KEY: "/a/b.txt",
        })

        assert fields["changeUserId"] == "alice@example.com"
        assert fields["changeAssetFilePathFrom"] == "/a/b.txt"


@pytest.mark.unit
class TestAttributionStamp:
    """Before the location index is ready, attribution falls back to the asset the metadata names."""

    @pytest.fixture(autouse=True)
    def _fresh(self, monkeypatch):
        fa = sys.modules["common.fileAttribution"]
        al = sys.modules["common.assetLocations"]
        fa.clear_registration_cache()
        al.clear_location_cache()
        monkeypatch.setattr(fa, "index_ready", lambda table_name: False)
        yield
        fa.clear_registration_cache()
        al.clear_location_cache()

    def _attribute(self, stamp):
        fa = sys.modules["common.fileAttribution"]
        # The asset is at a folder its first segment does not name, so only the stamp can attribute the key.
        rows = [asset_row("db1", ASSET_ID, "reg-root", "projects/site-a/", BUCKET, indexed=False)]
        return fa.attribute_object(BUCKET, "projects/site-a/m.glb",
                                   asset_table=AttributionAssetTable(rows),
                                   buckets_table=AttributionBucketsTable([registration("reg-root", BUCKET, "/")]),
                                   binding=None, include_archived=False, read_stamp=lambda: stamp)

    def test_an_encoded_asset_id_in_the_stamp_attributes_the_file(self):
        fa = sys.modules["common.fileAttribution"]
        result = self._attribute({"databaseid": "db1", "assetid": encoded_word(ASSET_ID)})

        assert (result.database_id, result.asset_id, result.resolved_by) == ("db1", ASSET_ID, fa.RESOLVED_BY_STAMP)


@pytest.mark.unit
class TestRelocatedSourceVersion:
    """An asset location conversion recognises its own relocated copy by the source asset its metadata names."""

    def test_an_encoded_source_asset_id_matches_the_asset(self):
        from backend.backend.common import assetLocationConversion as alc
        s3 = MagicMock()
        s3.head_object.return_value = {"Metadata": {
            VAMS_CHANGE_SOURCE_METADATA_KEY: VAMS_CHANGE_SOURCE_FILE_RELOCATE,
            VAMS_CHANGE_DATABASE_ID_FROM_METADATA_KEY: "db1",
            VAMS_CHANGE_ASSET_ID_FROM_METADATA_KEY: encoded_word(ASSET_ID),
            VAMS_CHANGE_ASSET_FILE_VERSION_FROM_METADATA_KEY: "src-v1",
        }}

        assert alc._named_source(s3, BUCKET, ASSET_ID + "/m.glb", "v2", "db1", ASSET_ID) == "src-v1"
