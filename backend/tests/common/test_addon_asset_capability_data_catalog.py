# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The add-on lane entry ``dataCatalogued``, its eligibility and its location check lane."""

import ast
import importlib.util
import os
import sys
from unittest.mock import patch

import pytest

import common.assetCapabilities as caps
from common.apiRoutes import ALL_API_ROUTES

pytestmark = pytest.mark.unit

CAPABILITY_ID = "dataCatalogued"
_LANE_PATH = os.path.join(os.path.dirname(caps.__file__), "addonAssetCapabilities.py")


def _load_lane():
    """The lane file loaded by path, as the file itself is the unit under test (the harness registers
    ``common.assetCapabilities`` again for each test)."""
    spec = importlib.util.spec_from_file_location("addon_lane_under_test", _LANE_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules["addon_lane_under_test"] = module
    spec.loader.exec_module(module)
    return module


lane = _load_lane()

FOLDER_FACTS = {"location": "assets/a1/", "isStored": True, "isDerived": True, "indexReady": True,
                "hasLocationAttributes": True, "coOwners": [], "pendingMove": False}
GOOD_BUCKET = {"bucketRegion": "us-east-1", "isVersioningEnabled": True}


@pytest.fixture(autouse=True)
def _environment(monkeypatch):
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("VAMS_AVAILABLE_ASSET_CAPABILITIES", CAPABILITY_ID)
    # The registry the validator reads is the real merged one, with the real lane entry and check.
    monkeypatch.setattr(caps, "ASSET_CAPABILITIES", caps.ASSET_CAPABILITIES)


def _validate(requested=(CAPABILITY_ID,), stored=(), bucket=None, derived=True, expected_root="assets/a1/",
              facts=None, allowed=(CAPABILITY_ID,)):
    caps.validate_added_capabilities(
        list(requested), list(stored), GOOD_BUCKET if bucket is None else bucket, derived,
        database_allowed=list(allowed), expected_root=expected_root, location_facts=facts)


def _entry():
    return caps.capability_by_id(CAPABILITY_ID)


def test_entry_carries_the_spec_values():
    assert _entry() == {
        "id": "dataCatalogued",
        "kind": "optIn",
        "requiredFeature": "ASSET_DATA_CATALOG_ADDON",
        "coreAvailability": False,
        "governingRoute": {"method": "POST",
                           "pathTemplate": "/addon/data-catalog/database/{databaseId}/assets/{assetId}/reprocess"},
        "eligibility": {"sameRegionBucketOnly": True, "versionedBucketOnly": True, "derivedRootOnly": False},
        "label": "Data Catalog",
        "description": ("Builds a queryable catalog of this asset's data files in its .vams-catalog/ folder and "
                        "registers it with AWS Glue, so the files can be queried with Amazon Athena directly "
                        "or through new capability features in the web, CLI, MCP, and API."),
        "filesConsidered": ["Parquet (.parquet)", "CSV (.csv)", "JSON Lines (.jsonl, .ndjson)", "MCAP (.mcap)",
                            "ROS 1 bag (.bag)", "ROS 2 bag (.db3, .db3.zstd)", ".vams-catalog/schema.json", "Every other file, for the file index"],
        "produces": [".vams-catalog/schema.json, inferred when absent",
                     "Parquet tables under .vams-catalog/tables/ for MCAP, bag, db3 and mixed folders",
                     "AWS Glue tables and a file index entry",
                     "data-catalog-catalog-report.json in each execution's results, and "
                     "execution.outputs.json listing the files written directly into the asset"],
        "systemWorkflowIds": ["system-asset-data-catalog"],
        "removalEffect": "Queries are blocked and Glue registrations are removed. Files under .vams-catalog/ are kept.",
        "retired": False,
        "allowedOnNewDatabases": False,
    }


def test_cross_region_bucket_is_refused_for_an_added_id():
    with pytest.raises(caps.CapabilityNotAvailableError) as raised:
        _validate(bucket={"bucketRegion": "eu-west-1", "isVersioningEnabled": True})
    assert raised.value.error_code == "CAPABILITY_NOT_AVAILABLE_FOR_ASSET"
    assert "another Region" in str(raised.value)


@pytest.mark.parametrize("bucket", [{"bucketRegion": "us-east-1", "isVersioningEnabled": True},
                                    {"isVersioningEnabled": True}])
def test_same_region_or_unset_region_is_accepted(bucket):
    _validate(bucket=bucket)


@pytest.mark.parametrize("versioning", [False, "true", None])
def test_unversioned_bucket_is_refused(versioning):
    bucket = {"bucketRegion": "us-east-1"}
    if versioning is not None:
        bucket["isVersioningEnabled"] = versioning
    with pytest.raises(caps.CapabilityNotAvailableError) as raised:
        _validate(bucket=bucket)
    assert raised.value.error_code == "CAPABILITY_NOT_AVAILABLE_FOR_ASSET"
    assert "S3 versioning" in str(raised.value)


def test_non_derived_root_is_accepted_while_derivedRootOnly_is_false():
    bucket = {"isVersioningEnabled": True, "baseAssetsPrefix": "assets/"}
    _validate(bucket=bucket, derived=False, expected_root="assets/a1/")
    _validate(bucket=bucket, derived=False, expected_root="assets/db1/a1/")


def test_a_stored_id_is_not_rechecked():
    _validate(requested=(CAPABILITY_ID,), stored=(CAPABILITY_ID,),
              bucket={"bucketRegion": "eu-west-1", "isVersioningEnabled": False})


def test_unavailable_deployment_refuses_with_capability_not_available(monkeypatch):
    monkeypatch.setenv("VAMS_AVAILABLE_ASSET_CAPABILITIES", "")
    with pytest.raises(caps.CapabilityNotAvailableError) as raised:
        _validate()
    assert raised.value.error_code == "CAPABILITY_NOT_AVAILABLE"


def test_database_that_does_not_allow_it_refuses():
    with pytest.raises(caps.CapabilityNotAvailableError) as raised:
        _validate(allowed=())
    assert raised.value.error_code == "CAPABILITY_NOT_ALLOWED_IN_DATABASE"


def test_governing_route_is_the_reprocess_route():
    from common.addonApiRoutes import API_ADDON_DATA_CATALOG_ASSET_REPROCESS as route
    assert caps.governing_route(CAPABILITY_ID) == ("POST", route.path)
    assert any(r.path == route.path and "POST" in r.methods for r in ALL_API_ROUTES)


def test_the_id_constant_names_the_lane_entry():
    assert lane.DATA_CATALOG_INDEXABLE_CAPABILITY_ID == CAPABILITY_ID
    # Exactly one entry, and it is the one the constant names.
    assert [entry["id"] for entry in lane.ADDON_ASSET_CAPABILITIES] == [lane.DATA_CATALOG_INDEXABLE_CAPABILITY_ID]


@pytest.mark.parametrize("change,expected", [
    ({}, None),
    ({"location": "", "isStored": False}, "locationNotStored"),
    ({"location": "assets/a1"}, "locationNotFolder"),
    ({"pendingMove": True}, "locationPendingMove"),
    ({"location": "team1/_scratch/a9/"}, None),
    ({"location": "team1/.x/a9/"}, None),
    ({"location": "team1/a_b/a9/"}, None),
    ({"coOwners": ["a2"]}, "locationShared"),
    ({"coOwners": ["a2"], "location": "assets/a1"}, "locationNotFolder"),
    ({"isDerived": False, "indexReady": False, "hasLocationAttributes": False}, "locationIndexNotReady"),
    ({"isDerived": False, "indexReady": False, "hasLocationAttributes": True}, None),
    ({"isDerived": False, "indexReady": True, "hasLocationAttributes": False}, None),
    ({"isDerived": True, "indexReady": False, "hasLocationAttributes": False}, None),
])
def test_location_refusal_reasons(change, expected):
    assert lane.data_catalog_location_refusal({**FOLDER_FACTS, **change}) == expected


def test_unsupported_characters_are_refused_once_listed(monkeypatch):
    facts = {**FOLDER_FACTS, "location": "assets/a#1/"}
    assert lane.data_catalog_location_refusal(facts) is None
    monkeypatch.setattr(lane, "UNSUPPORTED_LOCATION_CHARACTERS", ("#",))
    assert lane.data_catalog_location_refusal(facts) == "locationUnsupportedCharacter"


def test_hidden_root_segments_are_accepted_as_the_s0a_record_says():
    facts = {**FOLDER_FACTS, "location": "team1/_scratch/a9/"}
    assert lane.HIDDEN_ROOT_SEGMENTS_SUPPORTED is True
    assert lane.data_catalog_location_refusal(facts) is None


def test_hidden_segments_are_refused_when_the_support_is_switched_off(monkeypatch):
    facts = {**FOLDER_FACTS, "location": "team1/_scratch/a9/"}
    monkeypatch.setattr(lane, "HIDDEN_ROOT_SEGMENTS_SUPPORTED", False)
    assert lane.data_catalog_location_refusal(facts) == "locationHiddenSegment"


def test_the_check_is_registered_and_refuses_through_core():
    registered = caps.ADDON_ASSET_CAPABILITY_LOCATION_CHECKS
    assert set(registered) == {CAPABILITY_ID}
    assert registered[CAPABILITY_ID].__name__ == "data_catalog_location_refusal"
    assert set(lane.ADDON_ASSET_CAPABILITY_LOCATION_CHECKS) == {CAPABILITY_ID}
    shared = {**FOLDER_FACTS, "coOwners": ["a2"]}
    with pytest.raises(caps.CapabilityNotAvailableError) as raised:
        _validate(facts=shared)
    assert raised.value.error_code == "CAPABILITY_NOT_AVAILABLE_FOR_ASSET"
    assert str(raised.value).endswith("its location is not supported.")
    assert "assets/a1/" not in str(raised.value) and "locationShared" not in str(raised.value)
    _validate(facts=FOLDER_FACTS)
    _validate(requested=(CAPABILITY_ID,), stored=(CAPABILITY_ID,), facts=shared)


def test_a_check_that_raises_is_a_refusal():
    with pytest.raises(caps.CapabilityNotAvailableError) as raised:
        _validate(facts={})
    assert raised.value.error_code == "CAPABILITY_NOT_AVAILABLE_FOR_ASSET"
    assert str(raised.value).endswith("its location is not supported.")


def test_the_check_makes_no_call():
    refusals = [lane.data_catalog_location_refusal({**FOLDER_FACTS, **change})
                for change in ({}, {"coOwners": ["a2"]}, {"location": "assets/a1"})]
    with patch("boto3.client", side_effect=AssertionError("AWS call")), \
            patch("boto3.resource", side_effect=AssertionError("AWS call")):
        again = [lane.data_catalog_location_refusal({**FOLDER_FACTS, **change})
                 for change in ({}, {"coOwners": ["a2"]}, {"location": "assets/a1"})]
    assert again == refusals == [None, "locationShared", "locationNotFolder"]


def _imported_modules(path):
    with open(path, encoding="utf-8") as handle:
        tree = ast.parse(handle.read())
    names = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            names.append(node.module)
    return names


def test_the_module_imports_only_typing():
    assert _imported_modules(_LANE_PATH) == ["typing"]
    # Control: the same walk finds imports in the core registry file.
    assert _imported_modules(caps.__file__)
