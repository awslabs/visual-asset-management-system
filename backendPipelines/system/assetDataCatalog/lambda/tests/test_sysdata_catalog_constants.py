#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""catalogConstants against the sources it restates (a pipeline Lambda imports no backend module)."""

import ast
import json
import os
import re

import pytest

from sysdata_catalog_harness import LAMBDA_DIR, PIPELINE_ROOT, REPO_ROOT, load_local

pytestmark = pytest.mark.unit

BACKEND = os.path.join(REPO_ROOT, "backend", "backend")


def _read(*parts):
    with open(os.path.join(REPO_ROOT, *parts), encoding="utf-8") as handle:
        return handle.read()


@pytest.fixture(scope="module")
def constants():
    return load_local("catalogConstants")


def _one(pattern, source):
    matches = re.findall(pattern, source, re.M)
    assert len(matches) == 1, (pattern, matches)
    return matches[0]


def test_ids_match_the_add_on_constants(constants):
    ts = _read("infra", "common", "addonSystemPipelines.ts")
    py = _read("backend", "backend", "common", "addonConstants.py")
    for suffix, expected in (("PIPELINE_ID", constants.CATALOG_PIPELINE_ID),
                             ("WORKFLOW_ID", constants.CATALOG_WORKFLOW_ID),
                             ("TEMPLATE_ID", constants.CATALOG_TEMPLATE_ID)):
        name = f"SYSTEM_ASSET_DATA_CATALOG_CATALOG_{suffix}"
        assert _one(rf'{name}\s*=\s*"([^"]+)"', ts) == expected
        assert _one(rf'^{name}\s*=\s*"([^"]+)"', py) == expected
    assert constants.CATALOG_PIPELINE_ID == constants.CATALOG_WORKFLOW_ID
    assert constants.WORKFLOW_DATABASE_ID == "GLOBAL"


def test_terminal_statuses_match_core(constants):
    """core's TERMINAL_STATUSES is TERMINAL_EXECUTION_STATUSES in executionRecords, whose last member is
    EXECUTION_STATUS_SKIPPED; both are resolved here, and anything else fails the test."""
    records = ast.parse(_read("backend", "backend", "common", "workflows", "executionRecords.py"))
    strings = {}
    elements = None
    for node in records.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                strings[name] = node.value.value
            if name == "TERMINAL_EXECUTION_STATUSES":
                elements = node.value.elts
    assert elements is not None
    resolved = []
    for element in elements:
        if isinstance(element, ast.Constant) and isinstance(element.value, str):
            resolved.append(element.value)
        elif isinstance(element, ast.Name) and element.id in strings:
            resolved.append(strings[element.id])
        else:
            pytest.fail(f"unresolved element {ast.dump(element)}")
    output = _read("backend", "backend", "common", "workflows", "executionOutputs.py")
    assert _one(r"^TERMINAL_STATUSES = (er\.TERMINAL_EXECUTION_STATUSES)$", output)
    assert tuple(resolved) == constants.TERMINAL_EXECUTION_STATUSES
    assert "SKIPPED" in resolved  # control: the attribute was resolved, not dropped


def test_run_id_pattern_matches_the_template_schema(constants):
    with open(os.path.join(LAMBDA_DIR, "schema", "catalog-template-v1.json"), encoding="utf-8") as handle:
        schema = json.load(handle)
    assert schema["properties"]["runId"]["pattern"] == "^$|" + constants.RUN_ID_PATTERN
    assert constants.DIRECT_RUN_ID == "direct"
    assert re.match(constants.RUN_ID_PATTERN, constants.DIRECT_RUN_ID)


def test_template_reasons_are_the_launcher_reasons_plus_direct(constants):
    tree = ast.parse(_read("backend", "backend", "handlers", "addon", "assetDataCatalog", "catalogLaunch.py"))
    core = None
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "LAUNCH_REASONS"
                                                for t in node.targets):
            core = ast.literal_eval(node.value)
    assert core is not None
    assert set(constants.TEMPLATE_LAUNCH_REASONS) == set(core) | {"direct"}
    assert len(constants.TEMPLATE_LAUNCH_REASONS) == 8
    assert constants.TEMPLATE_LAUNCH_REASONS[-1] == "direct" and "direct" not in core
    assert constants.DEFAULT_REASON == "direct"


EXPECTED_CODES = (
    ("ERROR_ASSET_NOT_SET_FOR_DATA_CATALOG", "AssetNotSetForDataCatalog"),
    ("ERROR_CATALOG_FOLDER_CONFLICT", "DataCatalogFolderConflict"),
    ("ERROR_SCHEMA_INCOMPATIBLE", "DataCatalogSchemaIncompatible"),
    ("ERROR_BUCKET_KEY_NOT_CONFIGURED", "DataCatalogBucketKeyNotConfigured"),
    ("ERROR_ASSET_LOCATION_NOT_SUPPORTED", "DataCatalogAssetLocationNotSupported"),
    ("ERROR_CATALOG_COMMIT_CONFLICT", "DataCatalogCommitConflict"),
    ("ERROR_CATALOG_COMMIT_FAILED", "DataCatalogCommitFailed"),
    ("ERROR_ASSET_BUCKET_CROSS_REGION", "DataCatalogAssetBucketCrossRegion"),
    ("ERROR_ASSET_BUCKET_NOT_VERSIONED", "DataCatalogAssetBucketNotVersioned"),
    ("ERROR_TEMPLATE_VALUE_INVALID", "DataCatalogTemplateValueInvalid"),
    ("ERROR_TABLE_REGISTRATION_FAILED", "DataCatalogTableRegistrationFailed"),
    ("ERROR_GLUE_CATALOG_ACCESS_DENIED", "DataCatalogGlueCatalogAccessDenied"),
    ("ERROR_ASSET_LOCATION_SHARED", "DataCatalogAssetLocationShared"),
    ("ERROR_CATALOG_RUN_FAILED", "DataCatalogRunFailed"),
)


def test_the_fourteen_catalog_codes(constants):
    assert constants.CATALOG_ERROR_CODES == tuple(value for _, value in EXPECTED_CODES)
    attributes = {name: getattr(constants, name) for name in dir(constants) if name.startswith("ERROR_")}
    assert attributes == dict(EXPECTED_CODES)
    for value in constants.CATALOG_ERROR_CODES:
        assert re.match(r"^[A-Z][A-Za-z]+$", value)
    assert "glueCatalogAccessDenied" not in constants.CATALOG_ERROR_CODES
    assert constants.SKIP_BUCKET_NOT_CONNECTED not in constants.CATALOG_ERROR_CODES
    assert constants.SKIP_EMPTY_SEGMENT not in constants.CATALOG_ERROR_CODES


def test_location_index_names_match_core(constants):
    source = _read("backend", "backend", "common", "assetLocations.py")
    assert _one(r'^LOCATION_INDEX_NAME = "([^"]+)"', source) == constants.ASSET_LOCATION_INDEX
    assert _one(r'^LOCATION_BUCKET_ATTRIBUTE = "([^"]+)"', source) == constants.LOCATION_BUCKET_ATTRIBUTE
    assert _one(r'^LOCATION_KEY_ATTRIBUTE = "([^"]+)"', source) == constants.LOCATION_KEY_ATTRIBUTE
    assert _one(r'^ARCHIVED_DATABASE_SUFFIX = "([^"]+)"', source) == constants.ARCHIVED_DATABASE_SUFFIX


def test_skip_reasons_match_their_sources(constants):
    keys = load_local("dataCatalogKeys")
    assert constants.SKIP_EMPTY_SEGMENT == keys.EMPTY_SEGMENT_REASON == "emptySegment"
    assert constants.SKIP_BUCKET_NOT_CONNECTED == "bucketNotConnected"


def test_the_context_key_matches_core():
    """vamsExecute restates core's manifest key for the system execution context."""
    source = _read("backend", "backend", "common", "workflows", "systemPipelines.py")
    core = _one(r'^SYSTEM_EXECUTION_CONTEXT_MANIFEST_KEY = "([^"]+)"', source)
    pipeline = open(os.path.join(LAMBDA_DIR, "vamsExecuteAssetDataCatalogPipeline.py"), encoding="utf-8").read()
    assert _one(r'^SYSTEM_EXECUTION_CONTEXT_MANIFEST_KEY = "([^"]+)"', pipeline) == core
    assert os.path.isdir(PIPELINE_ROOT)
