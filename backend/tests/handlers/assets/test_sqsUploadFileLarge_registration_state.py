# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A large upload into a bucket registration that is no longer connected (#3018).

The large-upload worker completes an upload the API started earlier. When the destination registration
was removed by a deployment (`retired`), or is a run-time registration that is pending or disabled, by
the time the worker runs, the upload is refused with the answer every other upload path gives
(`BUCKET_NOT_CONNECTED_MESSAGE`): nothing is completed or copied, the staged parts are cleaned up, the
rejection is audited and the upload record says why. An active registration is processed as before, and
a bucket name that does not match is still the mismatch refusal.
"""

import os
from unittest.mock import MagicMock, patch

import pytest

os.environ.setdefault("SEND_EMAIL_FUNCTION_NAME", "test-send-email-function")

from backend.backend.common.bucketRegistrations import BUCKET_NOT_CONNECTED_MESSAGE  # noqa: E402
from backend.backend.handlers.assets import sqsUploadFileLarge as sq  # noqa: E402

BUCKET_ID = "11111111-1111-4111-8111-111111111111"
MESSAGE = {"bucketId": BUCKET_ID, "bucketName": "asset-bucket", "databaseId": "db-1", "assetId": "asset-1",
           "tempS3Key": "temp-uploads/up-1/scan.laz", "uploadIdS3": "s3-upload-1", "uploadId": "up-1"}

NOT_CONNECTED = [
    {"retired": True, "retiredAt": "2026-12-22T00:00:00Z"},
    {"source": "runtime", "status": "pending"},
    {"source": "runtime", "status": "disabled"},
    {"source": "runtime", "status": "disabled", "retired": True},
]
NOT_CONNECTED_IDS = ["removedByADeployment", "runtimePending", "runtimeDisabled", "runtimeDeleted"]


def _registration(**state):
    row = {"bucketId": BUCKET_ID, "bucketName": "asset-bucket"}
    row.update(state)
    return row


def _refusal(row):
    with patch.object(sq, "get_asset_details", return_value={"bucketId": BUCKET_ID}), \
            patch.object(sq, "read_registration", return_value=row):
        return sq.registration_refusal(dict(MESSAGE))


@pytest.mark.unit
class TestRegistrationRefusal:
    @pytest.mark.parametrize("state", NOT_CONNECTED, ids=NOT_CONNECTED_IDS)
    def test_a_registration_that_is_not_connected_is_refused_with_the_not_connected_text(self, state):
        assert _refusal(_registration(**state)) == BUCKET_NOT_CONNECTED_MESSAGE

    @pytest.mark.parametrize("state", [{}, {"source": "static"}, {"source": "runtime", "status": "active"}],
                             ids=["earlierRelease", "static", "runtimeActive"])
    def test_an_active_registration_is_not_refused(self, state):
        assert _refusal(_registration(**state)) == ""

    def test_a_bucket_name_that_does_not_match_is_still_the_mismatch_refusal(self):
        reason = _refusal({"bucketId": BUCKET_ID, "bucketName": "other-bucket", "retired": True})
        assert reason == f"registration {BUCKET_ID} is not bucket asset-bucket"

    def test_the_source_registration_of_a_workflow_output_is_not_held_to_the_state(self):
        # The run bucket's registration stages the file; only the destination must be connected.
        rows = {BUCKET_ID: _registration(), "run-id": {"bucketId": "run-id", "bucketName": "run-bucket",
                                                      "retired": True}}
        with patch.object(sq, "get_asset_details", return_value={"bucketId": BUCKET_ID}), \
                patch.object(sq, "read_registration", side_effect=rows.get):
            assert sq.registration_refusal({**MESSAGE, "sourceBucketId": "run-id",
                                            "sourceBucketName": "run-bucket"}) == ""


@pytest.mark.unit
class TestTheWorkerRefusesTheUpload:
    @pytest.mark.parametrize("state", NOT_CONNECTED, ids=NOT_CONNECTED_IDS)
    def test_nothing_is_completed_the_parts_are_cleaned_up_and_the_upload_says_why(self, state):
        complete, cleanup, audit, outcome = MagicMock(), MagicMock(), MagicMock(), MagicMock()
        with patch.object(sq, "get_asset_details", return_value={"bucketId": BUCKET_ID}), \
                patch.object(sq, "read_registration", return_value=_registration(**state)), \
                patch.object(sq, "already_handed_off", return_value=None), \
                patch.object(sq, "complete_multipart_upload_for_large_file", complete), \
                patch.object(sq, "cleanup_failed_processing", cleanup), \
                patch.object(sq, "audit_rejected_large_file", audit), \
                patch.object(sq, "record_file_outcome", outcome):
            processed = sq.process_large_file(dict(MESSAGE), {"uploadId": "up-1"})
        assert processed is False
        complete.assert_not_called()
        cleanup.assert_called_once()
        assert audit.call_args.args[2] == "Bucket registration not connected"
        assert outcome.call_args.args[1:] == (False, BUCKET_NOT_CONNECTED_MESSAGE)
