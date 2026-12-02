# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A workflow output row records the version of the asset file it became (#1929).

``s3VersionId`` of an output row is the staging object's version (the ingest ledger deletes exactly that
version and the end-state attribution compares it); it was read as the asset file's version. The upload
completion now answers each file's landed ``versionId``, the output step records it as
``assetFileVersionId`` on the output row and the ledger row, and the execution details expose it. A
retried step records it from the ledger. Absent means unknown.

Runs the real output step against the real upload handler on moto (the harness of
test_processOutput_refused_callee).
"""

import pytest
from moto import mock_aws

from backend.tests.handlers.workflows import test_processOutput_retry_records_all_outputs as h
from backend.tests.handlers.workflows.test_processOutput_refused_callee import _run, _states, THROTTLED
from backend.backend.common.workflows import executionOutputs as eo
from backend.backend.common.workflows import executionRecords as er


def _asset_versions(result, name):
    return result["versions"][h._asset_key(name)]


@pytest.mark.unit
@pytest.mark.aws
class TestTheRecordedRowNamesTheAssetFileVersion:
    def test_asset_version_is_the_landed_object_and_s3_version_is_the_staging_copy(self):
        with mock_aws():
            result = _run(real_stamp=True)
        assert result["status"] == "SUCCEEDED"
        rows = {f["relativeFilePath"].lstrip("/"): f for f in result["output_files"]}
        assert set(rows) == set(h.SMALL)
        for name in h.SMALL:
            (landed,) = _asset_versions(result, name)
            assert rows[name]["assetFileVersionId"] == landed
            # The staging locator is kept, and is not the asset's version.
            assert rows[name]["s3VersionId"] and rows[name]["s3VersionId"] != landed

    def test_a_retried_step_records_the_version_from_the_ledger(self):
        with mock_aws():
            result = _run(throttle_upload=lambda attempt, i: attempt == 0 and i == 1, files_per_call=1)
        assert result["raised"] == [THROTTLED]
        rows = {f["relativeFilePath"].lstrip("/"): f for f in result["output_files"]}
        # a.glb was ingested by the first attempt (a ledger row), b.glb by the retry.
        for name in h.SMALL:
            (landed,) = _asset_versions(result, name)
            assert rows[name]["assetFileVersionId"] == landed
        ledger = result["ledgers"][0]
        assert [r.get("assetFileVersionId") for r in ledger.values()] == [_asset_versions(result, h.SMALL[0])[0]]

    def test_the_large_file_row_takes_the_copy_jobs_landed_version(self):
        with mock_aws():
            result = _run(with_large=True)
        large = next(f for f in result["output_files"] if f["relativeFilePath"].lstrip("/") == h.LARGE)
        # The fake engine's job row carries destVersionId; the finalize row takes it.
        (landed,) = _asset_versions(result, h.LARGE)
        assert large["assetFileVersionId"] == landed


@pytest.mark.unit
class TestRecordsAndDetails:
    def test_the_row_carries_the_attribute_only_when_known(self):
        base = dict(pipeline_execution_id="p", file_type="file", relative_file_path="a", s3_bucket="b",
                    s3_key="k", file_size=1, content_type="", s3_version_id="stage")
        assert "assetFileVersionId" not in er.build_output_file_record(**base)
        assert er.build_output_file_record(**base, asset_file_version_id="v1")["assetFileVersionId"] == "v1"

    def test_the_ledger_descriptor_round_trips_it(self):
        row = er.build_output_file_record(pipeline_execution_id="p", file_type="file", relative_file_path="a",
                                          s3_bucket="b", s3_key="k", file_size=1, content_type="",
                                          s3_version_id="stage", asset_file_version_id="v1")
        assert eo.ledger_row_descriptor(row)["assetFileVersionId"] == "v1"
        del row["assetFileVersionId"]
        assert "assetFileVersionId" not in eo.ledger_row_descriptor(row)
