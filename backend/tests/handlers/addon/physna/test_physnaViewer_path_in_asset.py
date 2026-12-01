# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Physna viewer route looks a file up by its path in the asset (#2166).

The Physna file sync registers a file at ``{databaseId}/{assetId}/{path in asset}``, the path
``relative_path_in`` gives against the asset's stored location. The viewer route used to strip only a leading
``{assetId}/`` from the key the web viewer sent, so for an asset under a base prefix (``team1/asset-1/``) or on the
``{databaseId}/{assetId}`` layout (``db-one/asset-1/``) the lookup path kept the extra folders and matched no record.
For an asset with a stored location the route now takes the value as the path in the asset, which the web viewer
reads against the location and sends; a path that repeats the asset's own folders names that file. Only an asset
record with no stored location keeps the earlier key form, whose leading ``/{assetId}`` is removed.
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
    @pytest.mark.parametrize("location", ["team1/asset-1/", "db-one/asset-1/", "team1/db-one/asset-1/", "asset-1/"])
    def test_the_path_in_the_asset_is_looked_up_as_sent(self, location):
        assert _lookup_path("asset-1", location, "/models/x.glb") == "db-one/asset-1/models/x.glb"

    @pytest.mark.parametrize("location,relative_path,path", [
        # A path in the asset that repeats the asset's own folders (key `{location}{path}`)
        ("db-one/asset-1/", "/db-one/asset-1/x.glb", "db-one/asset-1/db-one/asset-1/x.glb"),
        ("team1/asset-1/", "/team1/asset-1/x.glb", "db-one/asset-1/team1/asset-1/x.glb"),
        # A folder named like the asset, also at the root of an {assetId} registration
        ("asset-1/", "/asset-1/x.glb", "db-one/asset-1/asset-1/x.glb"),
        ("db-one/asset-1/", "/asset-1/x.glb", "db-one/asset-1/asset-1/x.glb"),
    ])
    def test_a_path_that_repeats_the_asset_folders_names_that_file(self, location, relative_path, path):
        assert _lookup_path("asset-1", location, relative_path) == path

    @pytest.mark.parametrize("relative_path,path", [
        # A single-file asset: its own object (path `/{file name}`) and a file of its companion folder
        ("/model.glb", "db-one/asset-1/model.glb"),
        ("/parts/p.glb", "db-one/asset-1/parts/p.glb"),
    ])
    def test_a_single_file_asset_is_looked_up_as_the_file_sync_registers_it(self, relative_path, path):
        assert _lookup_path("asset-1", "team1/model.glb", relative_path) == path

    @pytest.mark.parametrize("relative_path,path", [
        ("/asset-1/models/x.glb", "db-one/asset-1/models/x.glb"),
        ("/models/x.glb", "db-one/asset-1/models/x.glb"),
    ])
    def test_control_a_record_without_a_stored_location_keeps_the_key_form(self, relative_path, path):
        assert _lookup_path("asset-1", None, relative_path) == path


@pytest.mark.unit
class TestViewerPathInAsset:
    @pytest.mark.parametrize("relative_path,location,path", [
        ("/x.glb", "team1/asset-1/", "/x.glb"),
        ("/team1/asset-1/x.glb", "team1/asset-1/", "/team1/asset-1/x.glb"),
        ("/asset-1/x.glb", "asset-1/", "/asset-1/x.glb"),
        ("/asset-1/x.glb", "", "/x.glb"),
        ("/asset-1/x.glb", None, "/x.glb"),
    ])
    def test_cases(self, relative_path, location, path):
        assert _pv.viewer_path_in_asset(relative_path, "asset-1", location) == path
