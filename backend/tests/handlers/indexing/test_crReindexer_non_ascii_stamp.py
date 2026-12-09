# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The re-index fallback reads an encoded asset ID in the object metadata as the asset's ID (#2578).

Before the location index is ready, the bucket walk binds a key whose first folder names no asset to the asset
its object metadata names, when that asset's location holds the key. A non-ASCII asset ID is stored there as an
RFC 2047 encoded word (S3 metadata must be ASCII). The walk has to touch the record of the asset the word
names; on a tree without the decoding it touches a record under the encoded word, an asset that does not exist.
"""

from unittest.mock import MagicMock, patch

import pytest

from tests.common.s3RealClient import encoded_word
from tests.handlers.indexing.test_crReindexer_batch_and_response import (  # noqa: F401 (fixture)
    _utility,
    crReindexer,
)

ASSET_ID = "\u8d44\u4ea7-1"  # 资产-1
LOCATION = "projects/site-a/"


@pytest.mark.unit
def test_the_walk_touches_the_record_of_the_asset_the_encoded_id_names(crReindexer):
    m = crReindexer
    s3 = MagicMock()
    s3.get_paginator.return_value.paginate.return_value = [{"Contents": [{"Key": LOCATION + "m.glb"}]}]
    s3.head_object.return_value = {"Metadata": {"assetid": encoded_word(ASSET_ID), "databaseid": "db1"}}
    table = MagicMock()
    table.get_item.return_value = {"Item": {"databaseId": "db1", "assetId": ASSET_ID, "bucketId": "b1",
                                            "assetLocation": {"Key": LOCATION}}}
    dynamodb_resource = MagicMock()
    dynamodb_resource.Table.return_value = table
    written = []

    def capture(files, timestamp):
        written.extend(dict(entry) for entry in files)
        return {"success": len(files), "failed": 0, "errors": []}

    with patch.object(m, "s3_client", s3), \
            patch.object(m, "dynamodb_resource", dynamodb_resource), \
            patch.object(m, "index_ready", return_value=False), \
            patch.object(m.ReindexUtility, "_resolve_database_id", return_value=None), \
            patch.object(m.ReindexUtility, "_update_files_in_metadata_table", side_effect=capture):
        _utility(m)._process_bucket("bucket", "", dry_run=False, bucket_id="b1")

    assert [(entry["databaseId"], entry["assetId"], entry["relative_path"]) for entry in written] == [
        ("db1", ASSET_ID, "/m.glb")]
