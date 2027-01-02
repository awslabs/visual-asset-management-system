# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The pipeline's asset root agrees with the backend's and with the manifest's, and the eligibility constants
follow the Athena probe record."""

import importlib.util
from pathlib import Path

import pytest

from common import addonAssetCapabilities as lane
from common.assetLocations import is_folder_location
from common.catalogPaths import asset_root_key
from common.fileAttribution import stored_location
from common.workflows.executionRecords import build_manifest_output_target

pytestmark = pytest.mark.unit

CATALOG_LAYOUT_PATH = (Path(__file__).resolve().parents[5] / "backendPipelines" / "system" / "assetDataCatalog"
                       / "lambda" / "catalogLayout.py")
assert CATALOG_LAYOUT_PATH.is_file()
_spec = importlib.util.spec_from_file_location("sysdata_catalog_layout_agreement", CATALOG_LAYOUT_PATH)
catalogLayout = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(catalogLayout)

FLAT = {"baseAssetsPrefix": "/", "assetLayout": "{assetId}"}
BY_DATABASE = {"baseAssetsPrefix": "team1/", "assetLayout": "{databaseId}/{assetId}"}
EXISTING = {"baseAssetsPrefix": "/", "assetLayout": "{assetId}"}


def _row(key, asset_id="a1"):
    return {"databaseId": "dbA", "assetId": asset_id, "assetLocation": {"Key": key}}


CASES = [
    (_row("a1/"), FLAT, "a1/"),
    (_row("/scans/a1/"), FLAT, "scans/a1/"),
    (_row("team1/dbA/a9/", "a9"), BY_DATABASE, "team1/dbA/a9/"),
    (_row("assets/projects/p7/"), EXISTING, "assets/projects/p7/"),
]


def roots(row, registration, root_fn):
    return [
        root_fn(row),
        asset_root_key(row, registration),
        stored_location(row, registration),
        build_manifest_output_target(asset_id=row["assetId"], database_id=row["databaseId"],
                                     asset_root_s3_key=row["assetLocation"]["Key"])["assetRootS3Key"],
    ]


def disagreements(root_fn):
    return [row for row, registration, root in CASES if set(roots(row, registration, root_fn)) != {root}]


def test_pipeline_asset_root_agrees_with_the_backend_and_the_manifest():
    assert disagreements(catalogLayout.asset_root) == []


def test_the_check_detects_a_different_root_rule():
    assert disagreements(lambda row: "assets/" + row["assetId"] + "/") != []


@pytest.mark.parametrize("row", [{"databaseId": "dbA", "assetId": "a1", "assetLocation": {"Key": "a1"}},
                                 {"databaseId": "dbA", "assetId": "a1"}])
def test_rows_without_a_folder_location_are_refused_on_both_sides(row):
    with pytest.raises(ValueError):
        catalogLayout.asset_root(row)
    assert is_folder_location((row.get("assetLocation") or {}).get("Key")) is False


ROOTS = ["assets/a1/", "assets/_tmp/a1/", "assets/.x/a1/", "assets/a_1/", "assets/day 1/a1/", "assets/o'brien/",
         "assets/a+b/", "assets/100%/", "assets/n#2/", "assets/données/"]


def test_eligibility_location_constants_follow_the_s0a_record():
    # Athena probe (2026-12-11): both roots read, so a hidden root segment is supported; no character is unreadable.
    assert lane.HIDDEN_ROOT_SEGMENTS_SUPPORTED is True
    assert lane.UNSUPPORTED_LOCATION_CHARACTERS == ()
    assert catalogLayout.LOCATION_ENCODING == "raw"


@pytest.mark.parametrize("root", ROOTS)
def test_the_hidden_segment_rule_has_one_definition_on_both_sides(root):
    assert lane.has_hidden_root_segment(root) == catalogLayout.has_hidden_segment(root)
    assert not any(character in root for character in lane.UNSUPPORTED_LOCATION_CHARACTERS)


def test_registration_is_active_agrees_with_the_backend_status_rule():
    from common.bucketRegistrations import bucket_status

    rows = [{}, {"source": "runtime", "status": "active"}, {"source": "runtime", "status": "pending"},
            {"source": "runtime", "status": "disabled"}, {"source": "runtime"}, {"retired": True},
            {"retired": True, "source": "runtime", "status": "active"}, {"status": "disabled"}]
    results = [catalogLayout.registration_is_active(row) for row in rows]
    assert results == [bucket_status(row) == "active" for row in rows]
    assert len(set(results)) == 2  # the control: the rows distinguish the rule
    assert catalogLayout.registration_is_active(None) is True
    assert bucket_status(None) == "active"


def test_unsupported_location_characters_follow_the_lane():
    assert tuple(catalogLayout.UNSUPPORTED_LOCATION_CHARACTERS) == tuple(lane.UNSUPPORTED_LOCATION_CHARACTERS)
