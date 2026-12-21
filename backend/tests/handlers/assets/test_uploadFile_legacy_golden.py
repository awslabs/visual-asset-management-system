# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The legacy upload initialize request contract, replayed from cases recorded on a stack running
``development`` before upload sessions (#1528). ``golden/legacy_init_requests.json`` holds, per case, the
request body (identifiers and keys redacted) and what the stack answered: 200 for a request the model
accepts, 400 with the model's own message for one it refuses. A case the stack decided after the model
(a missing asset, a key too long for the bucket's prefix, the 1,000-file request that timed out at API
Gateway) is listed with its status and is not replayed here: its behaviour belongs to handler code that
upload sessions leave unchanged."""

import json
import os
import pathlib

import pytest
from aws_lambda_powertools.utilities.parser import ValidationError, parse

os.environ.setdefault("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", "test-s3-buckets-table")
os.environ.setdefault("ASSET_UPLOAD_TABLE_NAME", "test-asset-upload-table")

from backend.backend.models import assetsV3 as m  # noqa: E402
from backend.backend.models.common import validation_error_message  # noqa: E402

CASES = json.loads((pathlib.Path(__file__).parent / "golden" / "legacy_init_requests.json").read_text())
REPLAYED = [c for c in CASES if "note" not in c and isinstance(c.get("body"), dict)]


def _body(case):
    body = json.loads(json.dumps(case["body"]))
    files = body.get("files")
    if isinstance(files, dict) and "generate" in files:
        template = files["file"]
        body["files"] = [{"file_size": template["file_size"], "num_parts": template["num_parts"],
                          "relativeKey": template["keyPattern"].format(index=i)} for i in range(files["generate"])]
    return body


@pytest.mark.unit
@pytest.mark.parametrize("case", REPLAYED, ids=[c["id"] for c in REPLAYED])
def test_the_request_model_answers_as_the_recorded_stack_did(case):
    if case["status"] == 200:
        assert parse(_body(case), model=m.InitializeUploadRequestModel).files
        return
    with pytest.raises(ValidationError) as caught:
        parse(_body(case), model=m.InitializeUploadRequestModel)
    assert validation_error_message(caught.value) == case["message"]


@pytest.mark.unit
class TestRecordedBehavioursKept:
    def _case(self, case_id):
        return next(c for c in CASES if c["id"] == case_id)

    def test_a_leading_slash_is_accepted(self):
        assert self._case("init-leading-slash")["status"] == 200
        assert parse(_body(self._case("init-leading-slash")), model=m.InitializeUploadRequestModel).files

    def test_a_key_of_1024_characters_passes_the_model_and_is_refused_by_the_handler_for_its_prefix(self):
        case = self._case("init-key-1024")
        assert case["status"] == 400 and "File key is too long" in case["message"]
        assert parse(_body(case), model=m.InitializeUploadRequestModel).files

    def test_the_1000_file_request_was_a_gateway_timeout_not_a_validation_answer(self):
        case = self._case("init-files-1000")
        assert case["status"] == 504 and "message" not in case
        assert m.MAX_FILES_PER_UPLOAD_REQUEST == 1000

    def test_every_recorded_init_case_is_accounted_for(self):
        assert len(CASES) >= 38 and len({c["id"] for c in CASES}) == len(CASES)
