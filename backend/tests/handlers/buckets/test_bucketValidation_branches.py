# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Branches of the bucket validation checks that no other test reached (handlers/buckets/bucketValidation.py,
#1735): a bucket with no default encryption (no configuration, or a configuration with no algorithm); the test
object read back with other bytes; its listing refused or not showing it; the canary role not configured or not
assumable; a canary read or write that fails for a reason other than a refusal. Each answers its fixed reason
and never passes."""

import io
from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError

from backend.backend.handlers.buckets import bucketValidation as validation

BUCKET = "team-data"
KEY = "projects/.vams-validation/0e2c1b3a-1d2e-4f5a-8b9c-0123456789ab"
RUN_ID = "0e2c1b3a-1d2e-4f5a-8b9c-0123456789ab"


def _error(code, status=400):
    return ClientError({"Error": {"Code": code}, "ResponseMetadata": {"HTTPStatusCode": status}}, "Call")


def _s3(body=None, listed=None, list_error=None):
    s3 = MagicMock()
    s3.get_object.return_value = {"Body": io.BytesIO(validation._PROBE_BODY if body is None else body)}
    if list_error is not None:
        s3.list_objects_v2.side_effect = list_error
    else:
        s3.list_objects_v2.return_value = {"Contents": [{"Key": KEY}] if listed is None else listed}
    return s3


@pytest.mark.unit
class TestEncryptionWithoutADefault:
    def test_no_encryption_configuration(self):
        s3 = MagicMock()
        s3.get_bucket_encryption.side_effect = _error("ServerSideEncryptionConfigurationNotFoundError", 404)
        assert validation.check_encryption(s3, BUCKET, "") == {
            "check": validation.CHECK_ENCRYPTION, "result": validation.FAIL, "reason": validation.ENCRYPTION_NONE}

    def test_a_configuration_whose_rules_name_no_algorithm(self):
        s3 = MagicMock()
        s3.get_bucket_encryption.return_value = {"ServerSideEncryptionConfiguration": {
            "Rules": [{"BucketKeyEnabled": True}, {"ApplyServerSideEncryptionByDefault": {}}]}}
        entry = validation.check_encryption(s3, BUCKET, "")
        assert (entry["result"], entry["reason"]) == (validation.FAIL, validation.ENCRYPTION_NONE)


@pytest.mark.unit
class TestTheProbeObject:
    def test_read_back_with_other_bytes(self):
        entry, written = validation.write_probe(_s3(body=b"other bytes"), BUCKET, KEY)
        assert (entry["result"], entry["reason"], written) == (validation.FAIL, validation.PROBE_MISMATCH, True)

    def test_a_refused_listing(self):
        entry, written = validation.write_probe(_s3(list_error=_error("AccessDenied", 403)), BUCKET, KEY)
        assert (entry["result"], entry["reason"], written) == (validation.FAIL, validation.PROBE_LIST, True)

    @pytest.mark.parametrize("listed", [[], [{"Key": KEY + "-other"}]], ids=["empty", "another key"])
    def test_a_listing_that_does_not_show_it(self, listed):
        entry, written = validation.write_probe(_s3(listed=listed), BUCKET, KEY)
        assert (entry["result"], entry["reason"], written) == (validation.FAIL, validation.PROBE_LIST, True)

    def test_control_a_probe_written_read_and_listed_passes(self):
        entry, written = validation.write_probe(_s3(), BUCKET, KEY)
        assert (entry["result"], written) == (validation.PASS, True)


@pytest.mark.unit
class TestTheCanary:
    def test_no_canary_role_configured(self):
        with patch.object(validation, "CANARY_ROLE_ARN", ""):
            entry = validation.check_canary(BUCKET, "us-east-1", KEY, RUN_ID)
        assert (entry["result"], entry["reason"]) == (validation.FAIL, validation.RETRY)

    def test_a_canary_role_that_cannot_be_assumed(self):
        with patch.object(validation, "CANARY_ROLE_ARN", "arn:aws:iam::123456789012:role/canary"), \
                patch.object(validation, "_canary_s3_client", side_effect=_error("AccessDenied", 403)):
            entry = validation.check_canary(BUCKET, "us-east-1", KEY, RUN_ID)
        assert (entry["result"], entry["reason"]) == (validation.FAIL, validation.RETRY)

    def test_a_canary_read_failing_for_another_reason(self):
        canary = MagicMock()
        canary.get_object.side_effect = _error("SlowDown", 503)
        with patch.object(validation, "CANARY_ROLE_ARN", "arn:aws:iam::123456789012:role/canary"), \
                patch.object(validation, "_canary_s3_client", return_value=canary):
            entry = validation.check_canary(BUCKET, "us-east-1", KEY, RUN_ID, canary_key=KEY + "-canary")
        assert (entry["result"], entry["reason"]) == (validation.FAIL, validation.RETRY)
        canary.put_object.assert_not_called()

    def test_a_canary_write_failing_for_another_reason(self):
        canary = MagicMock()
        canary.get_object.side_effect = _error("AccessDenied", 403)
        canary.put_object.side_effect = _error("InternalError", 500)
        with patch.object(validation, "CANARY_ROLE_ARN", "arn:aws:iam::123456789012:role/canary"), \
                patch.object(validation, "_canary_s3_client", return_value=canary):
            entry = validation.check_canary(BUCKET, "us-east-1", KEY, RUN_ID, canary_key=KEY + "-canary")
        assert (entry["result"], entry["reason"]) == (validation.FAIL, validation.RETRY)

    def test_control_both_refused_passes(self):
        canary = MagicMock()
        canary.get_object.side_effect = _error("AccessDenied", 403)
        canary.put_object.side_effect = _error("AccessDenied", 403)
        with patch.object(validation, "CANARY_ROLE_ARN", "arn:aws:iam::123456789012:role/canary"), \
                patch.object(validation, "_canary_s3_client", return_value=canary):
            entry = validation.check_canary(BUCKET, "us-east-1", KEY, RUN_ID, canary_key=KEY + "-canary")
        assert entry["result"] == validation.PASS
