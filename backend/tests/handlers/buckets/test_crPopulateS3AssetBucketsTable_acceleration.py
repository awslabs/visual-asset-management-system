# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""S3 Transfer Acceleration (#1610): the populator verifies acceleration on every flagged registration
before it writes the row, in the bucket's own Region, and fails with a message that names the bucket, the
Region and the fix; a row without the flag makes no call, and a Delete never checks.

Moved from the infra test that ran the populator's inline source (`s3TransferAccelerationPopulator`).
"""

import pytest

from backend.tests.handlers.buckets._populatorHarness import client_error, run_case

DENIED = client_error("AccessDenied", "GetBucketAccelerateConfiguration", 403, "Access Denied")
MISSING = client_error("NoSuchBucket", "GetBucketAccelerateConfiguration", 404, "The specified bucket does not exist")
THROTTLED = client_error("SlowDown", "GetBucketAccelerateConfiguration", 503, "Slow Down")


def _bucket(name="vams-x", prefix="/", region="us-east-1", accelerated=True):
    entry = {"bucketName": name, "prefix": prefix, "bucketRegion": region}
    if accelerated:
        entry["isAccelerated"] = True
    return entry


def _case(accelerate, request_type, buckets):
    return run_case([], buckets, request_type=request_type, accelerate=accelerate, with_asset_table=False,
                    deployment_account=None, with_stack_id=False)


def _rows(result):
    return [{"bucketName": entry["sortKey"].split(":")[0], "isAccelerated": entry["isAccelerated"]}
            for entry in result["rows"]]


@pytest.mark.unit
class TestAccelerationCheck:
    @pytest.mark.parametrize("request_type", ["Create", "Update"])
    def test_enabled_passes_writes_is_accelerated_and_calls_once(self, request_type):
        result = _case({"Status": "Enabled"}, request_type, [_bucket()])
        assert result["ok"] is True
        assert _rows(result) == [{"bucketName": "vams-x", "isAccelerated": True}]
        assert result["accelerateCalls"] == [{"region": "us-east-1", "bucket": "vams-x"}]

    @pytest.mark.parametrize("answer,status", [({"Status": "Suspended"}, "Suspended"), ({}, "not configured")],
                             ids=["suspended", "empty"])
    def test_fails_naming_the_bucket_the_region_and_the_fix_and_writes_no_row(self, answer, status):
        result = _case(answer, "Create", [_bucket()])
        assert result["ok"] is False
        for text in ("bucket vams-x", "Region us-east-1", f"status is {status}", "Transfer acceleration",
                     "set useS3TransferAcceleration to false"):
            assert text in result["error"]
        assert result["rows"] == []

    def test_access_denied_fails_with_the_bucket_the_region_the_code_and_the_exact_grant(self):
        result = _case(DENIED, "Create", [_bucket()])
        assert result["ok"] is False
        # The CloudFormation failure reason is this message, not the botocore one.
        assert result["errorType"] == "Exception"
        for text in ("bucket vams-x", "Region us-east-1", "(AccessDenied)", "s3:GetAccelerateConfiguration",
                     "bucket policy"):
            assert text in result["error"]
        assert result["rows"] == []

    def test_no_such_bucket_fails_with_the_fix_without_suggesting_a_grant(self):
        result = _case(MISSING, "Update", [_bucket()])
        assert result["ok"] is False
        assert result["errorType"] == "Exception"
        for text in ("bucket vams-x", "Region us-east-1", "(NoSuchBucket)", "does not exist in that Region"):
            assert text in result["error"]
        assert "bucket policy" not in result["error"]

    def test_any_other_client_error_also_names_the_bucket_and_the_region(self):
        result = _case(THROTTLED, "Create", [_bucket()])
        assert result["ok"] is False
        assert result["errorType"] == "Exception"
        assert "bucket vams-x" in result["error"] and "(SlowDown)" in result["error"]

    def test_a_cross_region_bucket_is_checked_in_its_own_region(self):
        passed = _case({"Status": "Enabled"}, "Create", [_bucket(region="us-west-2")])
        assert passed["ok"] is True
        assert passed["accelerateCalls"] == [{"region": "us-west-2", "bucket": "vams-x"}]
        failed = _case({"Status": "Suspended"}, "Create", [_bucket(region="eu-west-1")])
        assert failed["ok"] is False
        assert failed["accelerateCalls"] == [{"region": "eu-west-1", "bucket": "vams-x"}]
        assert "Region eu-west-1" in failed["error"]

    def test_a_row_without_the_flag_makes_no_call_and_writes_no_attribute(self):
        result = _case({}, "Create", [_bucket(accelerated=False)])
        assert result["ok"] is True
        assert result["accelerateCalls"] == []
        assert _rows(result) == [{"bucketName": "vams-x", "isAccelerated": None}]

    @pytest.mark.parametrize("answer", [{"Status": "Suspended"}, DENIED], ids=["deleteSuspended", "deleteDenied"])
    def test_a_delete_event_never_runs_the_check_so_deletion_is_not_blocked(self, answer):
        result = _case(answer, "Delete", [_bucket()])
        assert result["ok"] is True
        assert result["accelerateCalls"] == []

    def test_one_bucket_registered_under_two_prefixes_is_checked_per_row_and_both_rows_agree(self):
        result = _case({"Status": "Enabled"}, "Create", [_bucket(prefix="a/"), _bucket(prefix="b/")])
        assert result["ok"] is True
        assert _rows(result) == [{"bucketName": "vams-x", "isAccelerated": True},
                                 {"bucketName": "vams-x", "isAccelerated": True}]
        assert len(result["accelerateCalls"]) == 2
