# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""One terminal-status set and one asset-root rule across the workflow handlers (#2368).

The terminal statuses used to be written out in four handlers, so a status added to one copy never
reached the others. Each handler now reads `executionRecords.TERMINAL_EXECUTION_STATUSES`; these tests
fail if a handler goes back to a copy of its own. The asset-root helper of the launcher falls back to
the registration-derived folder the output write-back uses, so one run reads and writes under one root.
"""

from unittest.mock import patch

import pytest

import os

for _name, _value in [
    ("PIPELINE_EXECUTION_INPUT_FILES_STORAGE_TABLE_NAME", "t-pin-files"),
    ("PIPELINE_EXECUTION_OUTPUT_FILES_STORAGE_TABLE_NAME", "t-of"),
    ("PIPELINE_EXECUTION_OUTPUT_METADATA_STORAGE_TABLE_NAME", "t-om"),
    ("PIPELINE_EXECUTION_OUTPUT_RESULTS_STORAGE_TABLE_NAME", "t-or"),
    ("PIPELINE_EXECUTION_LOGS_STORAGE_TABLE_NAME", "t-logs"),
    ("WORKFLOW_STORAGE_TABLE_NAME", "t-workflows"),
    ("PIPELINE_STORAGE_TABLE_NAME", "t-pipelines"),
    ("EXECUTE_WORKFLOW_V2_LAMBDA_FUNCTION_NAME", "t-execv2"),
]:
    os.environ.setdefault(_name, _value)

# The executeWorkflow test module seeds the rest of the environment the handlers read at import.
from backend.tests.handlers.workflows.test_executeWorkflow import ewv2 as ew  # noqa: E402
from backend.backend.common.assetLocations import derive_location  # noqa: E402
from backend.backend.common.workflows import executionOutputs as eo  # noqa: E402
from backend.backend.common.workflows import executionRecords as er  # noqa: E402
from backend.backend.handlers.workflows import executionService as es  # noqa: E402
from backend.tests.handlers.osVectorSearch.vectorsearch_support import load_handler  # noqa: E402


@pytest.mark.unit
class TestOneTerminalStatusSet:
    def test_the_shared_set_holds_every_ended_status(self):
        assert set(er.TERMINAL_EXECUTION_STATUSES) == {
            "SUCCEEDED", "FAILED", "ABORTED", "TIMED_OUT", er.EXECUTION_STATUS_SKIPPED}

    def test_every_handler_reads_the_shared_set(self):
        launcher = load_handler("systemWorkflowLauncher")
        assert tuple(eo.TERMINAL_STATUSES) == tuple(er.TERMINAL_EXECUTION_STATUSES)
        assert tuple(es.TERMINAL_STATUSES) == tuple(er.TERMINAL_EXECUTION_STATUSES)
        assert ew._HOLDER_ENDED_STATUSES == frozenset(er.TERMINAL_EXECUTION_STATUSES)
        assert launcher._ENDED_STATUSES == frozenset(er.TERMINAL_EXECUTION_STATUSES)


    def test_no_handler_writes_the_set_out_again(self):
        """The module can be loaded under two import roots, so equality above cannot tell a shared
        set from a copy with the same members: the source must name the shared constant, and a status
        list starting SUCCEEDED, FAILED, ABORTED in a handler is a copy."""
        root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "backend")
        for relative in ("common/workflows/executionOutputs.py", "handlers/workflows/executionService.py",
                         "handlers/workflows/executeWorkflow.py", "handlers/osVectorSearch/systemWorkflowLauncher.py"):
            with open(os.path.join(root, relative), encoding="utf-8") as handle:
                source = handle.read()
            assert "TERMINAL_EXECUTION_STATUSES" in source, relative
            assert '"SUCCEEDED", "FAILED", "ABORTED"' not in source, relative


@pytest.mark.unit
class TestAssetRootKey:
    def test_a_stored_location_is_used_as_is(self):
        assert ew._asset_root_key({"assetLocation": {"Key": "root/"}, "assetId": "a1"}) == "root/"

    def test_a_row_without_a_location_derives_the_registration_folder(self):
        details = {"bucketName": "b", "baseAssetsPrefix": "base/", "assetLayout": "{assetId}"}
        asset = {"assetId": "a1", "databaseId": "db1", "bucketId": "bk"}
        with patch.object(ew, "_asset_bucket_details", return_value=details):
            assert ew._asset_root_key(asset) == derive_location(details, "db1", "a1") == "base/a1/"

    def test_the_database_layout_is_followed(self):
        details = {"bucketName": "b", "baseAssetsPrefix": "", "assetLayout": "{databaseId}/{assetId}"}
        asset = {"assetId": "a1", "databaseId": "db1", "bucketId": "bk"}
        with patch.object(ew, "_asset_bucket_details", return_value=details):
            assert ew._asset_root_key(asset) == "db1/a1/"

    def test_nothing_to_derive_from_stays_empty(self):
        assert ew._asset_root_key({}) == ""
        with patch.object(ew, "_asset_bucket_details",
                          side_effect=ew.VAMSGeneralErrorResponse("unresolved")):
            assert ew._asset_root_key({"assetId": "a1", "bucketId": "bk"}) == ""

    def test_an_unconnected_bucket_still_refuses(self):
        with patch.object(ew, "_asset_bucket_details",
                          side_effect=ew.BucketNotConnectedError("not connected")):
            with pytest.raises(ew.BucketNotConnectedError):
                ew._asset_root_key({"assetId": "a1", "bucketId": "bk"})
