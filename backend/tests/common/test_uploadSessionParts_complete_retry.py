# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Completing a session file when S3 refuses a part once (#1528).

A fake S3 returns ETags that are not an MD5 of the data (as with SSE-KMS) and rewrites one part
between the listing and the completion, the way a late request of a killed client does.
"""

from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

from common import uploadSessions as us
from common import uploadSessionParts as parts_module

MIB = 1024 * 1024


def _client_error(code):
    return ClientError({"Error": {"Code": code, "Message": "x"}}, "CompleteMultipartUpload")


class FakeS3:
    """Parts live in a dict. The first ``stale_completions`` completions find the part ETag changed."""

    def __init__(self, count, part_size, last_size, stale_completions=1):
        self.parts = {n: {"PartNumber": n, "ETag": f'"kms-{n:04d}-a"', "Size": part_size} for n in range(1, count)}
        self.parts[count] = {"PartNumber": count, "ETag": f'"kms-{count:04d}-a"', "Size": last_size}
        self.stale = stale_completions
        self.list_calls = 0
        self.complete_calls = []
        self.aborted = False

    def list_parts(self, **kwargs):
        self.list_calls += 1
        return {"Parts": [dict(p) for p in self.parts.values()], "IsTruncated": False}

    def complete_multipart_upload(self, **kwargs):
        sent = kwargs["MultipartUpload"]["Parts"]
        self.complete_calls.append(sent)
        if self.stale > 0:
            self.stale -= 1
            # A late write of part 2 commits after the listing and changes its ETag.
            self.parts[2]["ETag"] = f'"kms-0002-b{self.list_calls}"'
            raise _client_error("InvalidPart")
        for entry in sent:
            assert entry["ETag"] == self.parts[entry["PartNumber"]]["ETag"], "sent an ETag S3 no longer holds"
        return {"VersionId": "v1"}

    def abort_multipart_upload(self, **kwargs):
        self.aborted = True
        self.parts = {}

    def head_object(self, **kwargs):
        raise _client_error("404")


@pytest.fixture
def tables(monkeypatch):
    moved = []

    def transition(files_table, upload_id, file_id, from_states, to_state, extra=None):
        moved.append(to_state)
        return True

    monkeypatch.setattr(parts_module.us, "transition_file", transition)
    monkeypatch.setattr(parts_module, "bump", lambda *a, **k: None)
    return moved


def _item(size, part_size):
    return {"fileId": "f1", "uploadId": "u1", "sizeBytes": size, "partSizeBytes": part_size,
            "partCount": us.part_count(size, part_size), "s3UploadId": "up", "stagedBucket": "b",
            "stagedKey": "k"}


@pytest.mark.unit
class TestCompleteAfterAStalePart:
    def test_one_rejected_completion_is_retried_with_the_parts_listed_again(self, tables):
        size, part = 3 * 8 * MIB - 5, 8 * MIB
        s3 = FakeS3(3, part, size - 2 * part, stale_completions=1)
        status, result = parts_module.complete_staged_file(s3, MagicMock(), MagicMock(), {}, _item(size, part))
        assert (status, result["status"]) == (200, "completed")
        assert s3.list_calls == 2 and len(s3.complete_calls) == 2
        assert s3.complete_calls[0][1]["ETag"] != s3.complete_calls[1][1]["ETag"]
        assert tables == [us.FILE_UPLOADED] and not s3.aborted

    def test_a_second_rejection_fails_the_file_and_aborts_the_upload(self, tables):
        size, part = 3 * 8 * MIB - 5, 8 * MIB
        s3 = FakeS3(3, part, size - 2 * part, stale_completions=2)
        status, result = parts_module.complete_staged_file(s3, MagicMock(), MagicMock(), {}, _item(size, part))
        assert (status, result["status"]) == (422, "mismatch")
        assert s3.aborted and tables == [us.FILE_FAILED] and len(s3.complete_calls) == 2

    def test_etags_are_sent_as_listed_whatever_their_form(self, tables):
        size, part = 3 * 8 * MIB - 5, 8 * MIB
        s3 = FakeS3(3, part, size - 2 * part, stale_completions=0)
        status, _ = parts_module.complete_staged_file(s3, MagicMock(), MagicMock(), {}, _item(size, part))
        assert status == 200
        assert [e["ETag"] for e in s3.complete_calls[0]] == [f'"kms-{n:04d}-a"' for n in (1, 2, 3)]

    def test_entity_too_small_is_not_retried(self, tables):
        size, part = 3 * 8 * MIB - 5, 8 * MIB
        s3 = FakeS3(3, part, size - 2 * part, stale_completions=0)

        def too_small(**kwargs):
            s3.complete_calls.append(kwargs)
            raise _client_error("EntityTooSmall")

        s3.complete_multipart_upload = too_small
        status, _ = parts_module.complete_staged_file(s3, MagicMock(), MagicMock(), {}, _item(size, part))
        assert status == 422 and len(s3.complete_calls) == 1
