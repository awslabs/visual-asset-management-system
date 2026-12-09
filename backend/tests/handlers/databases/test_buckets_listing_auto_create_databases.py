#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""`GET /buckets` reports `autoCreateDatabases` true only on a `{databaseId}/{assetId}` registration (#1979).

Bucket sync creates databases only where the first folder names the database. When an existing `{assetId}`
registration's entry sets `assetLayout: "{databaseId}/{assetId}"` and `autoCreateDatabases: true`, the stored
layout wins and the deployment still writes the flag, so the row read `autoCreateDatabases: true` on a
registration where it has no effect, and `vamscli database list-buckets` showed it as on. The listing reports it
false unless the stored layout is `{databaseId}/{assetId}`.
"""

import pytest

from tests.handlers.databases.test_buckets_listing_accelerated import _bucket_reader, _list, _row  # noqa: F401


def _listed(**row):
    [item] = _list([_row("bucket-a", **row)]).Items
    return item


@pytest.mark.unit
class TestAutoCreateDatabasesFollowsTheStoredLayout:
    @pytest.mark.parametrize("layout", [None, "{assetId}", "{databaseId}"])
    def test_an_assetid_registration_reports_false(self, layout):
        # A row with no layout, the `{assetId}` layout or a value this release does not write is `{assetId}`.
        row = {"autoCreateDatabases": True, **({"assetLayout": layout} if layout else {})}
        item = _listed(**row)
        assert item.assetLayout == "{assetId}"
        assert item.autoCreateDatabases is False

    def test_a_database_layout_registration_reports_the_stored_flag(self):
        assert _listed(assetLayout="{databaseId}/{assetId}", autoCreateDatabases=True).autoCreateDatabases is True
        assert _listed(assetLayout="{databaseId}/{assetId}", autoCreateDatabases=False).autoCreateDatabases is False
        assert _listed(assetLayout="{databaseId}/{assetId}").autoCreateDatabases is False

    def test_control_auto_create_assets_is_unchanged(self):
        assert _listed(autoCreateAssets=False, autoCreateDatabases=True).autoCreateAssets is False
        assert _listed(autoCreateDatabases=True).autoCreateAssets is True
