# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Physna viewer route looks a file up by its path in the asset (#2166).

The Physna file sync registers a file at ``{databaseId}/{assetId}/{path in asset}``, the path
``relative_path_in`` gives against the asset's stored location. The viewer route used to strip only a leading
``{assetId}/`` from the key the web viewer sent, so for an asset under a base prefix (``team1/asset-1/``) or on the
``{databaseId}/{assetId}`` layout (``db-one/asset-1/``) the lookup path kept the extra folders and matched no record.
The route now reads the value against the stored location: the path in the asset the web viewer sends, and the
full key a viewer sends when it could not read the location. For an asset at ``{assetId}/`` the strip stays.
"""

import json
from unittest.mock import MagicMock, patch

import pytest

from backend.backend.handlers.addon.physna import physnaViewer as _pv  # noqa: F401


def _event(asset_id, relative_path, database_id="db-one"):
    return {
        "requestContext": {
            "http": {"method": "GET", "path": "/addon/physna/viewer"},
            "domainName": "vams.example.com",
            "stage": "$default",
        },
        "queryStringParameters": {
            "databaseId": database_id,
            "assetId": asset_id,
            "relativePath": relative_path,
        },
        "headers": {"authorization": "Bearer test-token"},
    }


def _lookup_path(asset_id, location, relative_path):
    """The Physna path the route looks up for a file of an asset stored at `location`."""
    table = MagicMock()
    table.get_item.return_value = {"Item": {
        "databaseId": "db-one", "assetId": asset_id, "assetName": "a",
        **({"assetLocation": {"Key": location}} if location is not None else {})}}
    enforcer = MagicMock()
    enforcer.enforce.return_value = True
    enforcer.enforceAPI.return_value = True
    lookup = MagicMock(return_value=None)
    with patch.object(_pv, "asset_storage_table", table), \
            patch.object(_pv, "_CasbinEnforcer", return_value=enforcer), \
            patch.object(_pv, "lookup_physna_asset_id", lookup), \
            patch.object(_pv, "PhysnaClient") as client_cls:
        client_cls.return_value = MagicMock()
        response = _pv.lambda_handler(_event(asset_id, relative_path), MagicMock())
    assert response["statusCode"] == 200, response["body"]
    assert json.loads(response["body"])["status"] == "not_synced"
    lookup.assert_called_once()
    return lookup.call_args.args[2]


@pytest.mark.unit
class TestViewerLooksUpThePathInTheAsset:
    @pytest.mark.parametrize("location,relative_path", [
        # The path in the asset, as the web viewer sends it
        ("team1/asset-1/", "/models/x.glb"),
        ("db-one/asset-1/", "/models/x.glb"),
        ("team1/db-one/asset-1/", "/models/x.glb"),
        # The full key with its "/", as a viewer sends it when it could not read the location (the route
        # requires the leading "/")
        ("team1/asset-1/", "/team1/asset-1/models/x.glb"),
        ("db-one/asset-1/", "/db-one/asset-1/models/x.glb"),
        ("team1/db-one/asset-1/", "/team1/db-one/asset-1/models/x.glb"),
    ])
    def test_an_asset_not_at_the_bucket_root_is_looked_up_by_its_path_in_the_asset(self, location, relative_path):
        assert _lookup_path("asset-1", location, relative_path) == "db-one/asset-1/models/x.glb"

    def test_a_folder_named_like_the_asset_keeps_its_name(self):
        assert _lookup_path("asset-1", "db-one/asset-1/", "/asset-1/x.glb") == "db-one/asset-1/asset-1/x.glb"
        assert _lookup_path("asset-1", "team1/asset-1/", "/asset-1/x.glb") == "db-one/asset-1/asset-1/x.glb"

    @pytest.mark.parametrize("location,relative_path,path", [
        # A single-file asset: its own object and a file of its companion folder
        ("team1/model.glb", "/model.glb", "db-one/asset-1/model.glb"),
        ("team1/model.glb", "/team1/model.glb", "db-one/asset-1/model.glb"),
        ("team1/model.glb", "/parts/p.glb", "db-one/asset-1/parts/p.glb"),
    ])
    def test_a_single_file_asset_is_looked_up_as_the_file_sync_registers_it(self, location, relative_path, path):
        assert _lookup_path("asset-1", location, relative_path) == path

    @pytest.mark.parametrize("relative_path,path", [
        # The full key form, which the web viewer sends for an asset at `{assetId}/`, and the path form
        ("/asset-1/models/x.glb", "db-one/asset-1/models/x.glb"),
        ("/models/x.glb", "db-one/asset-1/models/x.glb"),
        # A folder named like the asset, in the full key form
        ("/asset-1/asset-1/x.glb", "db-one/asset-1/asset-1/x.glb"),
    ])
    def test_control_an_asset_at_the_root_keeps_the_strip(self, relative_path, path):
        assert _lookup_path("asset-1", "asset-1/", relative_path) == path

    def test_control_without_a_stored_location_the_strip_is_the_fallback(self):
        assert _lookup_path("asset-1", None, "/asset-1/models/x.glb") == "db-one/asset-1/models/x.glb"


@pytest.mark.unit
class TestViewerPathInAsset:
    @pytest.mark.parametrize("relative_path,location,path", [
        ("/x.glb", "team1/asset-1/", "/x.glb"),
        ("/team1/asset-1/x.glb", "team1/asset-1/", "/x.glb"),
        ("/team1/asset-1/x.glb", "/team1/asset-1/", "/x.glb"),
        ("/asset-1/x.glb", "asset-1/", "/x.glb"),
        ("/asset-1/x.glb", "", "/x.glb"),
        ("/asset-1/x.glb", None, "/x.glb"),
    ])
    def test_cases(self, relative_path, location, path):
        assert _pv.viewer_path_in_asset(relative_path, "asset-1", location) == path
