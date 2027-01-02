# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Parity: the catalog pipeline's execution.outputs.json is what core's process-output step accepts and records.

The pipeline module is loaded by path (it imports only the standard library); the manifest it builds goes through
core's own parser and direct-write row builder, so a drift on either side fails here."""

import importlib.util
import os
import types
from unittest.mock import MagicMock, patch

import pytest

from backend.backend.common.workflows import executionRecords as er
from backend.backend.handlers.addon.assetDataCatalog import dataCatalogKeys
from tests.handlers.workflows.test_processOutput_execution_status_file import po

pytestmark = pytest.mark.unit

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "..", ".."))
MODULE = os.path.join(REPO, "backendPipelines", "system", "assetDataCatalog", "lambda", "outputsManifest.py")
ROOT = "assets/asset1/"
BUCKET = "asset-bucket"
ASSET = {"databaseId": "db1", "assetId": "asset1", "bucketId": "b1", "assetLocation": {"Key": ROOT}}
REGISTRATION = {"bucketId": "b1", "bucketName": BUCKET, "baseAssetsPrefix": "assets/"}


def _module():
    spec = importlib.util.spec_from_file_location("catalog_outputs_manifest_parity", MODULE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


WRITES = [
    {"key": ROOT + ".vams-catalog/tables/imu/aaaaaaaaaaaa/part-0123456789ab-00000.parquet", "versionId": "v1",
     "bytes": 100, "unchangedCopy": False},
    {"key": ROOT + ".vams-catalog/tables/imu/aaaaaaaaaaaa/part-ba9876543210-00000.parquet", "versionId": "v2",
     "bytes": 50, "unchangedCopy": True},
    {"key": ROOT + ".vams-catalog/tables/file_index/aaaaaaaaaaaa/part-all-00000.parquet", "versionId": "v3",
     "bytes": 7, "unchangedCopy": False},
]
SCHEMA = {"key": ROOT + ".vams-catalog/schema.json", "versionId": "v0", "bytes": 33}


def _rows(manifest):
    keep = MagicMock(return_value=types.SimpleNamespace(keep=lambda key: True))
    with patch.object(po, "nested_locations_of_asset", keep):
        return po._direct_write_descriptors(manifest, ASSET, REGISTRATION, BUCKET, [BUCKET])


def test_core_accepts_the_manifest_and_records_every_entry():
    m = _module()
    manifest, omitted = m.build_outputs_manifest(SCHEMA, WRITES, ROOT)
    parsed = po._parse_execution_outputs_manifest(m.serialise(manifest))
    rows, dropped = _rows(parsed)
    assert omitted == 0 and dropped == 0 and len(rows) == 4
    types_ = [row["fileType"] for row in rows]
    assert types_ == [er.OUTPUT_FILE_TYPE_DIRECT_WRITE] * 3 + [er.OUTPUT_FILE_TYPE_DIRECT_WRITE_COPY]
    by_version = {row["assetFileVersionId"]: row for row in rows}
    for write in [SCHEMA] + WRITES:
        row = by_version[write["versionId"]]
        assert row["fileSize"] == write["bytes"] and row["s3Key"] == write["key"]


def test_no_catalog_entry_has_an_empty_segment_and_core_drops_one_that_does():
    m = _module()
    manifest, _ = m.build_outputs_manifest(SCHEMA, WRITES, ROOT)
    assert not any(dataCatalogKeys.has_empty_segment(e["relativeFileKey"]) for e in manifest["directWrites"])
    manifest["directWrites"].append({"relativeFileKey": "/catalog//x.parquet", "versionId": "vx", "bytes": 1})
    rows, dropped = _rows(po._parse_execution_outputs_manifest(m.serialise(manifest)))
    assert dropped == 1 and len(rows) == 4
