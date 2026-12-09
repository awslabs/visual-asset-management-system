# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Execution details list an output file's asset version next to the staging copy's (#1929)."""

import os

import pytest

os.environ.setdefault("ASSET_STORAGE_TABLE_NAME", "t-assets")
os.environ.setdefault("WORKFLOW_EXECUTION_STORAGE_TABLE_V2_NAME", "t-exec-v2")
os.environ.setdefault("WORKFLOW_EXECUTION_INPUTS_STORAGE_TABLE_NAME", "t-wf-inputs")
os.environ.setdefault("PIPELINE_EXECUTIONS_STORAGE_TABLE_NAME", "t-pexec")
os.environ.setdefault("WORKFLOW_EXECUTION_CONFIGURATION_STORAGE_TABLE_NAME", "t-wf-cfg")
os.environ.setdefault("PIPELINE_EXECUTION_INPUT_FILES_STORAGE_TABLE_NAME", "t-pin-files")
os.environ.setdefault("PIPELINE_EXECUTION_INPUT_METADATA_STORAGE_TABLE_NAME", "t-pin-md")
os.environ.setdefault("PIPELINE_EXECUTION_INPUT_CONFIGURATION_STORAGE_TABLE_NAME", "t-pin-cfg")
os.environ.setdefault("PIPELINE_EXECUTION_OUTPUT_FILES_STORAGE_TABLE_NAME", "t-of")
os.environ.setdefault("PIPELINE_EXECUTION_OUTPUT_METADATA_STORAGE_TABLE_NAME", "t-om")
os.environ.setdefault("PIPELINE_EXECUTION_OUTPUT_RESULTS_STORAGE_TABLE_NAME", "t-or")
os.environ.setdefault("PIPELINE_EXECUTION_LOGS_STORAGE_TABLE_NAME", "t-logs")
os.environ.setdefault("WORKFLOW_STORAGE_TABLE_NAME", "t-workflows")
os.environ.setdefault("PIPELINE_STORAGE_TABLE_NAME", "t-pipelines")
os.environ.setdefault("EXECUTE_WORKFLOW_V2_LAMBDA_FUNCTION_NAME", "t-execv2")

from backend.backend.handlers.workflows import executionService as svc  # noqa: E402


@pytest.mark.unit
class TestOutputFileScrub:
    def test_execution_details_expose_it_next_to_the_staging_version(self):
        out = svc._scrub_output_file({"relativeFilePath": "a", "fileType": "file", "s3VersionId": "stage",
                                      "assetFileVersionId": "v1", "s3Key": "internal"})
        assert out["assetFileVersionId"] == "v1" and out["s3VersionId"] == "stage" and "s3Key" not in out

    def test_absent_when_unknown(self):
        assert "assetFileVersionId" not in svc._scrub_output_file({"relativeFilePath": "a", "fileType": "file"})


@pytest.mark.unit
class TestHistoryJoinFillsOnlyRowsWithoutTheVersion:
    CONFIG = {"outputLocationType": "asset", "outputDatabaseId": "db1", "outputAssetId": "a1"}

    def _enrich(self, files, history):
        from unittest.mock import patch
        with patch.object(svc, "get_produced_file_versions", return_value=history):
            return svc._enrich_output_files_with_asset_versions(files, "exec1", self.CONFIG)

    def test_the_version_recorded_at_write_back_wins_over_history(self):
        (out,) = self._enrich([{"relativeFilePath": "a.glb", "assetFileVersionId": "row-v"}],
                              {("db1", "a1", "/a.glb"): "hist-v"})
        assert out["assetFileVersionId"] == "row-v"

    def test_a_row_without_it_takes_the_history_version(self):
        (out,) = self._enrich([{"relativeFilePath": "a.glb"}], {("db1", "a1", "/a.glb"): "hist-v"})
        assert out["assetFileVersionId"] == "hist-v"

    def test_a_row_without_it_and_no_history_has_none(self):
        (out,) = self._enrich([{"relativeFilePath": "a.glb"}], {})
        assert "assetFileVersionId" not in out
