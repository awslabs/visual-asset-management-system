# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Workflow, metadata and output paths for an asset whose registration left the configuration (#1769, #1907).

- Workflow execute answers 409 before any execution row or lock is written. Before this change a disconnected
  registration reached S3 (a HeadObject 403 became the 500 of #1907), and the lookups that swallowed a
  general error turned it into "missing input" or an empty bucket name.
- The workflow output step of a run that started before the disconnect fails the run (the state's Catch
  routes it) with the same message.
- File metadata writes, which check the file in S3, answer 409.
"""

from unittest.mock import MagicMock, patch

import pytest

from backend.tests.handlers.workflows.test_executeWorkflow import ewv2
from backend.tests.handlers.workflows.test_processOutput_failure_and_paging import po

pytestmark = pytest.mark.unit

DISCONNECTED = {"bucketId": "b1", "bucketName": "bkt", "baseAssetsPrefix": "/", "retired": True}
ACTIVE = {"bucketId": "b1", "bucketName": "bkt", "baseAssetsPrefix": "/"}


def _table(row):
    table = MagicMock()
    table.query.return_value = {"Items": [dict(row)]}
    return table


class TestExecuteWorkflow:
    def test_the_lookup_refuses_a_disconnected_registration(self):
        ewv2._bucket_details_cache.clear()
        with patch.object(ewv2, "_buckets_table", return_value=_table(DISCONNECTED)):
            with pytest.raises(Exception) as raised:
                ewv2._asset_bucket_details("b1")
        assert type(raised.value).__name__ == "BucketNotConnectedError"
        assert raised.value.status_code == 409

    def test_a_connected_registration_resolves_and_is_remembered(self):
        ewv2._bucket_details_cache.clear()
        table = _table(ACTIVE)
        with patch.object(ewv2, "_buckets_table", return_value=table):
            assert ewv2._asset_bucket_details("b1")["bucketName"] == "bkt"
            ewv2._asset_bucket_details("b1")
        assert table.query.call_count == 1

    def test_verification_does_not_turn_the_409_into_a_missing_input(self):
        """`_verify_inputs_exist` used to catch the general error and report the input as missing."""
        ewv2._bucket_details_cache.clear()
        selected = [{"databaseId": "db", "assetId": "a1", "relativeFileKey": "/f.glb", "versionId": ""}]
        assets = {("db", "a1"): {"bucketId": "b1", "assetLocation": {"Key": "a1/"}}}
        with patch.object(ewv2, "_buckets_table", return_value=_table(DISCONNECTED)):
            with pytest.raises(Exception) as raised:
                ewv2._verify_inputs_exist(selected, assets)
        assert type(raised.value).__name__ == "BucketNotConnectedError"

    def test_the_expansion_does_not_read_the_409_as_an_empty_bucket(self):
        ewv2._bucket_details_cache.clear()
        grouped = {("db", "a1"): [{"relativeFileKey": "/folder/", "databaseId": "db", "assetId": "a1"}]}
        assets = {("db", "a1"): {"bucketId": "b1", "assetLocation": {"Key": "a1/"}}}
        with patch.object(ewv2, "_buckets_table", return_value=_table(DISCONNECTED)), \
                patch.object(ewv2, "_is_expansion_selection", return_value=True):
            with pytest.raises(Exception) as raised:
                ewv2._expand_asset_selections([("db", "a1")], grouped, assets)
        assert type(raised.value).__name__ == "BucketNotConnectedError"


class TestWorkflowOutput:
    def test_the_output_step_fails_the_run_with_the_message(self):
        original = po.buckets_table
        po.buckets_table = _table(DISCONNECTED)
        try:
            with pytest.raises(Exception) as raised:
                po.get_default_bucket_details("b1")
        finally:
            po.buckets_table = original
        assert type(raised.value).__name__ == "BucketNotConnectedError"
        assert "not connected" in str(raised.value)

    def test_a_connected_registration_resolves(self):
        original = po.buckets_table
        po.buckets_table = _table(ACTIVE)
        try:
            assert po.get_default_bucket_details("b1")["bucketName"] == "bkt"
        finally:
            po.buckets_table = original
