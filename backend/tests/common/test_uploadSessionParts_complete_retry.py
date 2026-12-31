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

    def test_a_second_invalid_part_keeps_the_file_pending_and_answers_parts_changed(self, tables):
        # Another client keeps sending the same parts (SSE-KMS gives each rewrite a new ETag): every part S3
        # holds is good, so nothing is aborted and the client is told to complete the file again later.
        size, part = 3 * 8 * MIB - 5, 8 * MIB
        s3 = FakeS3(3, part, size - 2 * part, stale_completions=2)
        status, result = parts_module.complete_staged_file(s3, MagicMock(), MagicMock(), {}, _item(size, part))
        assert (status, result["status"], result["state"]) == (409, "partsChanged", us.FILE_PENDING)
        assert result["missingParts"] == 0 and "another upload" in result["message"]
        assert not s3.aborted and tables == [] and len(s3.complete_calls) == 2

    def test_after_parts_changed_a_later_completion_succeeds(self, tables):
        size, part = 3 * 8 * MIB - 5, 8 * MIB
        s3 = FakeS3(3, part, size - 2 * part, stale_completions=2)
        first, _ = parts_module.complete_staged_file(s3, MagicMock(), MagicMock(), {}, _item(size, part))
        again, result = parts_module.complete_staged_file(s3, MagicMock(), MagicMock(), {}, _item(size, part))
        assert (first, again, result["status"]) == (409, 200, "completed")
        assert tables == [us.FILE_UPLOADED] and not s3.aborted

    def test_a_second_bad_digest_still_fails_the_file_and_aborts_the_upload(self, tables):
        size, part = 3 * 8 * MIB - 5, 8 * MIB
        s3 = FakeS3(3, part, size - 2 * part, stale_completions=0)

        def bad_digest(**kwargs):
            s3.complete_calls.append(kwargs)
            raise _client_error("BadDigest")

        s3.complete_multipart_upload = bad_digest
        status, result = parts_module.complete_staged_file(s3, MagicMock(), MagicMock(), {}, _item(size, part))
        assert (status, result["status"]) == (422, "mismatch")
        assert s3.aborted and tables == [us.FILE_FAILED] and len(s3.complete_calls) == 2

    def test_parts_absent_at_completion_answer_409_naming_the_missing_count(self, tables):
        # 144 parts planned, S3 holds 1..20: the answer names 124 missing parts and completes nothing.
        part = 8 * MIB
        size = 144 * part - 7
        s3 = FakeS3(144, part, size - 143 * part, stale_completions=0)
        for number in range(21, 145):
            del s3.parts[number]
        status, result = parts_module.complete_staged_file(s3, MagicMock(), MagicMock(), {}, _item(size, part))
        assert (status, result["status"], result["missingParts"]) == (409, "incomplete", 124)
        assert "124 part(s)" in result["message"]
        assert s3.complete_calls == [] and not s3.aborted and tables == []

    def test_a_listing_over_several_pages_is_read_whole_before_completing(self, tables):
        part = 8 * MIB
        size = 2500 * part
        s3 = FakeS3(2500, part, part, stale_completions=0)
        pages = []

        def paged(**kwargs):
            pages.append(kwargs.get("PartNumberMarker", 0))
            start = kwargs.get("PartNumberMarker", 0)
            numbers = [n for n in sorted(s3.parts) if n > start][: kwargs["MaxParts"]]
            more = numbers and numbers[-1] < max(s3.parts)
            return {"Parts": [dict(s3.parts[n]) for n in numbers], "IsTruncated": bool(more),
                    "NextPartNumberMarker": numbers[-1] if numbers else 0}

        s3.list_parts = paged
        status, _ = parts_module.complete_staged_file(s3, MagicMock(), MagicMock(), {}, _item(size, part))
        assert status == 200 and len(pages) == 3 and len(s3.complete_calls[0]) == 2500

    def test_the_rejection_log_names_the_listed_count_and_range_not_a_cut_list(self, tables):
        size, part = 3 * 8 * MIB - 5, 8 * MIB
        s3 = FakeS3(3, part, size - 2 * part, stale_completions=1)
        warnings = []
        original = parts_module.logger.warning
        parts_module.logger.warning = lambda text, *a, **k: warnings.append(text)
        try:
            parts_module.complete_staged_file(s3, MagicMock(), MagicMock(), {}, _item(size, part))
        finally:
            parts_module.logger.warning = original
        assert warnings and "3 listed (parts 1 to 3)" in warnings[0]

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
