# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Each upload completion path runs the executable header check and reports its own reason.

Three paths complete an upload: ``complete_upload`` (user upload), ``complete_external_upload``
(workflow output, including the files over 1 GiB handed to the large object copy engine) and the
large-file queue consumer ``sqsUploadFileLarge``. The check function's own rule is pinned in
tests/common/test_s3_upload_executable_signature.py; here a stub answers and each path must ask
for the staged key, refuse the file with the dedicated reason and write nothing.
"""

import os
from unittest.mock import MagicMock, patch

import pytest

os.environ.setdefault("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", "test-s3-buckets-table")
os.environ.setdefault("ASSET_UPLOAD_TABLE_NAME", "test-asset-upload-table")
os.environ.setdefault("SEND_EMAIL_FUNCTION_NAME", "test-send-email-function")
os.environ.setdefault("PRESIGNED_URL_TIMEOUT_SECONDS", "3600")

from backend.backend.handlers.assets import uploadFile  # noqa: F401,E402
from backend.backend.handlers.assets import sqsUploadFileLarge  # noqa: F401,E402

import importlib.util  # noqa: E402


def _sibling(name):
    """Load a sibling test module by path: the harnesses (_env, _Env) live there."""
    path = os.path.join(os.path.dirname(__file__), name + ".py")
    spec = importlib.util.spec_from_file_location("_sibling_" + name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


blocklist_tests = _sibling("test_uploadFile_completion_blocklist")
handoff_tests = _sibling("test_uploadFile_large_output_handoff")
sqs_tests = _sibling("test_sqsUploadFileLarge_retry_dead_letter")

REASON = "File content is an executable"
UNREADABLE = "The uploaded file could not be read to check its content."


@pytest.mark.unit
class TestUserUploadCompletion:
    def _run(self, executable):
        rel = "/notes.txt"
        with blocklist_tests._completion_env(blocklist_tests._upload_record([rel])) as (uf, s3, copy):
            with patch.object(uf, "uploadHeaderIsExecutable", return_value=executable) as check, \
                    patch.object(uf, "delete_s3_object") as delete:
                response = uf.complete_upload(
                    blocklist_tests.UPLOAD_ID,
                    blocklist_tests._request(blocklist_tests._multipart(rel)),
                    blocklist_tests._rest_event())
                audit = uf.log_file_upload
        return response, check, delete, copy, audit

    def test_an_executable_header_is_refused_with_its_own_reason_and_audited(self):
        response, check, delete, copy, audit = self._run(True)
        result = response.fileResults[0]
        assert result.success is False and result.error == REASON
        check.assert_called_once()
        assert check.call_args.args[:2] == (blocklist_tests.BUCKET, blocklist_tests._temp_key("/notes.txt"))
        delete.assert_called_once()
        copy.assert_not_called()
        assert audit.call_args.args[5] == REASON and audit.call_args.args[4] is True

    def test_a_read_error_fails_the_file_with_its_own_reason_and_keeps_the_staged_object(self):
        rel = "/notes.txt"
        with blocklist_tests._completion_env(blocklist_tests._upload_record([rel])) as (uf, s3, copy):
            with patch.object(uf, "uploadHeaderIsExecutable", side_effect=RuntimeError("SlowDown")), \
                    patch.object(uf, "delete_s3_object") as delete:
                response = uf.complete_upload(
                    blocklist_tests.UPLOAD_ID,
                    blocklist_tests._request(blocklist_tests._multipart(rel)),
                    blocklist_tests._rest_event())
        result = response.fileResults[0]
        assert result.success is False and result.error == UNREADABLE
        delete.assert_not_called()
        copy.assert_not_called()

    def test_other_content_is_accepted(self):
        response, check, _, copy, _ = self._run(False)
        assert response.fileResults[0].success is True
        check.assert_called_once()
        copy.assert_called_once()


@pytest.mark.unit
class TestExternalUploadCompletion:
    @pytest.mark.parametrize("key", ["small.glb", "big.e57"])
    def test_an_executable_output_is_refused_including_over_1_gib(self, key):
        with handoff_tests._env() as (uf, m):
            with patch.object(uf, "uploadHeaderIsExecutable", return_value=True) as check, \
                    patch.object(uf, "log_file_upload") as audit:
                response = uf.complete_external_upload("up-1", handoff_tests._request(key), {})
        result = handoff_tests._result(response, key)
        assert result.success is False and result.error == REASON
        check.assert_called_once_with("run-bucket", handoff_tests.TEMP_PREFIX + key)
        assert audit.call_args.args[4] is True and audit.call_args.args[5] == REASON
        m["start"].assert_not_called()
        m["copy"].assert_not_called()
        m["queue"].assert_not_called()

    def test_a_read_error_fails_the_file_with_its_own_reason(self):
        with handoff_tests._env() as (uf, m):
            with patch.object(uf, "uploadHeaderIsExecutable", side_effect=RuntimeError("SlowDown")):
                response = uf.complete_external_upload("up-1", handoff_tests._request("big.e57"), {})
        result = handoff_tests._result(response, "big.e57")
        assert result.success is False and result.error == UNREADABLE
        m["start"].assert_not_called()
        m["copy"].assert_not_called()

    def test_other_content_still_reaches_the_copy_engine(self):
        with handoff_tests._env() as (uf, m):
            with patch.object(uf, "uploadHeaderIsExecutable", return_value=False):
                response = uf.complete_external_upload("up-1", handoff_tests._request("big.e57"), {})
        assert handoff_tests._result(response, "big.e57").success is True
        m["start"].assert_called_once()


@pytest.mark.unit
class TestLargeFileQueueConsumer:
    def test_an_executable_header_deletes_the_staged_file_and_refuses(self):
        with sqs_tests._Env() as env:
            with patch.object(env.sq, "uploadHeaderIsExecutable", return_value=True) as check:
                ok = env.sq.validate_and_move_large_file(
                    sqs_tests._user_upload_file_info(), {})
        assert ok is False
        check.assert_called_once_with("asset-bucket", "temp-uploads/up-1/scan.laz")
        assert len(env.deleted_keys()) == 1
        env.copy.assert_not_called()

    def test_the_queue_message_carries_the_reason_to_the_audit_and_the_outcome(self):
        with sqs_tests._Env() as env:
            with patch.object(env.sq, "uploadHeaderIsExecutable", return_value=True):
                env.sq.lambda_handler(sqs_tests._event(sqs_tests._user_upload_file_info()), sqs_tests._context())
        assert env.audit.call_args.args[4] is True and env.audit.call_args.args[5] == REASON
        assert REASON in env.outcome.call_args.args or REASON in env.outcome.call_args.kwargs.values()
        env.copy.assert_not_called()

    @pytest.mark.parametrize("receive_count", [1, 2])
    def test_a_read_error_raises_for_redelivery_and_keeps_the_staged_object(self, receive_count):
        with sqs_tests._Env() as env:
            with patch.object(env.sq, "uploadHeaderIsExecutable", side_effect=RuntimeError("SlowDown")):
                with pytest.raises(Exception):
                    env.sq.lambda_handler(
                        sqs_tests._event(sqs_tests._user_upload_file_info(), receive_count=receive_count),
                        sqs_tests._context())
        env.copy.assert_not_called()
        assert env.deleted_keys() == []
        env.audit.assert_not_called()
