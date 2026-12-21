# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Compliance reads the keys of an asset whose stored location starts with ``/`` (#2240).

For a stored location ``/scans/``, uploads and the file routes use the location without its leading ``/``:
``/model.stl`` is the key ``scans/model.stl``. The compliance current-file listing (``get_current_files``,
read by the file-structure and version-coverage rules) and the file-key listing (``list_file_keys_under``,
read by ``list_asset_file_keys`` and by the pipeline-rule input selection of ``start_pipeline_rule_executions``)
listed the stored location as written, the S3 prefix ``/scans/``, and then kept only the keys the location
holds without its ``/``. So such an asset was evaluated as having no file.

The listings run against a versioned moto bucket that holds the asset's files (``scans/...``), one key
spelled with the leading ``/`` (as releases up to v2.6.7 or another tool wrote it) and another asset's file.
An asset stored at ``/scans/`` must read exactly what an asset stored at ``scans/`` reads; the ``scans/``
cases are the control.
"""

import boto3
import pytest
from moto import mock_aws

from backend.tests.handlers.compliance._harness import ASSET, DB
from backend.tests.handlers.compliance.test_complianceEvaluationStore import (
    BARE_WORKFLOW,
    CONVERSION_PIPELINE,
    PIPELINE_RULE,
)
from handlers.compliance import complianceEvaluationStore as store

BUCKET = "vams-test-assets"
FILES = ("scans/model.stl", "scans/sub/notes.txt")
# A key spelled with the stored leading '/': written by v2.6.7 or earlier, or by another tool
LITERAL = "/scans/lit.stl"
OTHER_ASSET = "A1/other.stl"
RELATIVE_KEYS = ["/model.stl", "/sub/notes.txt"]

STORED = pytest.mark.parametrize("stored", ["/scans/", "scans/"], ids=["leading-slash", "control-no-slash"])


@pytest.fixture
def s3(monkeypatch):
    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET)
        client.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
        for key in FILES + (LITERAL, "scans/", OTHER_ASSET):
            client.put_object(Bucket=BUCKET, Key=key, Body=b"content")
        monkeypatch.setattr(store, "s3_client", client)
        yield client


@pytest.mark.unit
class TestComplianceReadsTheAssetFiles:
    @STORED
    def test_the_current_files_are_the_files_the_routes_act_on(self, s3, monkeypatch, stored):
        monkeypatch.setattr(store, "asset_s3_location", lambda asset: (BUCKET, stored))
        files = store.get_current_files(DB, ASSET, asset={"assetId": ASSET})
        assert [f.relativeKey for f in files] == RELATIVE_KEYS
        assert all(f.versionId for f in files)

    @STORED
    def test_the_file_keys_are_the_files_the_routes_act_on(self, s3, stored):
        assert store.list_file_keys_under(BUCKET, stored) == RELATIVE_KEYS

    @STORED
    def test_the_asset_file_keys_are_the_files_the_routes_act_on(self, s3, monkeypatch, stored):
        monkeypatch.setattr(store, "resolve_asset_s3_location", lambda database_id, asset_id: (BUCKET, stored))
        assert store.list_asset_file_keys(DB, ASSET) == RELATIVE_KEYS

    @STORED
    def test_a_pipeline_rule_selects_the_asset_file(self, s3, stored):
        """The input selection reads the file keys as `start_pipeline_rule_executions` lists them."""
        inputs, error = store.resolve_pipeline_rule_inputs(
            PIPELINE_RULE, DB, ASSET, BARE_WORKFLOW, CONVERSION_PIPELINE, None,
            lambda: store.list_file_keys_under(BUCKET, stored))
        assert error is None
        assert inputs == [{"databaseId": DB, "assetId": ASSET, "relativeFileKey": "/model.stl"}]
