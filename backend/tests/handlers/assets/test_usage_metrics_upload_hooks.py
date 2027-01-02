# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Usage metrics upload hooks (#3103, slice 2b): which stored files count as an upload action.

Counted: a user's upload completion (one action per request that stored a file), a user's large file
stored by the queue consumer, a user's large file stored by the copy engine.
Not counted: a workflow output, a SYSTEM_USER write, a file only queued for the large path, a
failed completion, a preview upload.
"""

from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import os

import pytest

os.environ.setdefault("LARGE_OBJECT_COPY_JOBS_STORAGE_TABLE_NAME", "t-copy-jobs")
os.environ.setdefault("ASSET_STORAGE_TABLE_NAME", "assetStorageTable")
os.environ.setdefault("ASSET_UPLOAD_TABLE_NAME", "t-uploads")
os.environ.setdefault("WORKFLOW_EXECUTION_STORAGE_TABLE_V2_NAME", "t-executions")
os.environ.setdefault("SEND_EMAIL_FUNCTION_NAME", "sendEmailFunction")
os.environ.setdefault("PROCESS_WORKFLOW_OUTPUT_LAMBDA_FUNCTION_NAME", "processOutput")

from backend.tests.handlers.assets import test_sqsUploadFileLarge_retry_dead_letter as base
from backend.tests.handlers.assets import test_upload_completion_large_files_only as lf

from backend.backend.handlers.assets import largeObjectCopy  # noqa: F401,E402
from backend.backend.handlers.assets import sqsUploadFileLarge  # noqa: F401,E402
from backend.backend.handlers.assets import uploadFile  # noqa: F401,E402


@contextmanager
def _spy_events(*modules):
    """Spy on the queue sender every hook ends in: patches `record_event` where `record_upload`
    resolves it, and yields the mock."""
    import sys
    producer = sys.modules[modules[0].record_upload.__module__]
    with patch.object(producer, "record_event", return_value=True) as spy:
        yield spy


def _uploads(spy):
    return [c.args for c in spy.call_args_list if c.args[0] == "ul"]


@pytest.mark.unit
class TestCompletionHook:
    def test_a_small_user_upload_counts_one_action(self):
        from backend.backend.handlers.assets import uploadFile as uf
        with _spy_events(uf) as spy:
            response, _ = lf._complete_user("/small.glb")
        assert response.overallSuccess is True
        assert _uploads(spy) == [("ul", "db-1", "asset-1", "alice@corp")]

    def test_several_files_in_one_request_count_one_action(self):
        from backend.backend.handlers.assets import uploadFile as uf
        with _spy_events(uf) as spy:
            lf._complete_user("/small.glb", "/edge.bin")
        assert len(_uploads(spy)) == 1

    def test_a_request_with_only_queued_large_files_counts_nothing_here(self):
        # The consumer counts each large file where it lands.
        from backend.backend.handlers.assets import uploadFile as uf
        with _spy_events(uf) as spy:
            response, m = lf._complete_user("/big.e57")
        assert response.overallSuccess is True
        m["queue"].assert_called_once()
        assert _uploads(spy) == []

    def test_a_failed_copy_counts_nothing(self):
        from backend.backend.handlers.assets import uploadFile as uf
        with _spy_events(uf) as spy:
            with lf._env(lf._user_record(["/small.glb"])) as (uf2, _m):
                with patch.object(uf2, "copy_s3_object", return_value=False):
                    uf2.complete_upload(lf.UPLOAD_ID, lf._user_request("/small.glb"), {})
        assert _uploads(spy) == []

    def test_a_system_user_completion_counts_nothing(self):
        from backend.backend.handlers.assets import uploadFile as uf
        with _spy_events(uf) as spy:
            with lf._env(lf._user_record(["/small.glb"])) as (uf2, _m):
                with patch.object(uf2, "claims_and_roles", {"tokens": ["SYSTEM_USER"]}, create=True):
                    uf2.complete_upload(lf.UPLOAD_ID, lf._user_request("/small.glb"), {})
        assert _uploads(spy) == []

    def test_a_workflow_output_completion_counts_nothing(self):
        from backend.backend.handlers.assets import uploadFile as uf
        with _spy_events(uf) as spy:
            response, _ = lf._complete_external("/small.glb")
        assert response.overallSuccess is True
        assert _uploads(spy) == []

    def test_an_external_completion_without_a_workflow_counts_for_the_user(self):
        from backend.backend.handlers.assets import uploadFile as uf
        from backend.backend.models.assetsV3 import CompleteExternalUploadRequestModel
        request = CompleteExternalUploadRequestModel(
            assetId="asset-1", databaseId="db-1", uploadType="assetFile",
            files=[{"relativeKey": "/small.glb", "tempKey": lf.TEMP_PREFIX + "small.glb"}])
        with _spy_events(uf) as spy:
            with lf._env(lf._external_record()) as (uf2, _m):
                uf2.complete_external_upload(lf.UPLOAD_ID, request, {})
        assert _uploads(spy) == [("ul", "db-1", "asset-1", "alice@corp")]


def _conditional_failure():
    from botocore.exceptions import ClientError
    return ClientError({"Error": {"Code": "ConditionalCheckFailedException", "Message": "x"}}, "UpdateItem")


class _ClaimTable:
    """An upload record that accepts the usage-count claim once, like the conditional write does."""

    def __init__(self):
        self.claims = 0

    def update_item(self, **kwargs):
        if "usageCountedAt" not in kwargs.get("UpdateExpression", ""):
            return {}
        if self.claims:
            raise _conditional_failure()
        self.claims += 1
        return {}

    def __getattr__(self, name):
        return MagicMock()


@pytest.mark.unit
class TestRepeatedCompletionCountsOnce:
    def _complete(self, uf2, table):
        with patch.object(uf2, "asset_upload_table", table):
            uf2.complete_upload(lf.UPLOAD_ID, lf._user_request("/small.glb"), {})

    def test_completing_the_same_upload_again_counts_one_action(self):
        from backend.backend.handlers.assets import uploadFile as uf
        table = _ClaimTable()
        with _spy_events(uf) as spy:
            with lf._env(lf._user_record(["/small.glb"])) as (uf2, _m):
                self._complete(uf2, table)
                self._complete(uf2, table)
        assert len(_uploads(spy)) == 1

    def test_a_claim_that_was_refused_counts_nothing(self):
        from backend.backend.handlers.assets import uploadFile as uf
        table = MagicMock()
        table.update_item.side_effect = _conditional_failure()
        with _spy_events(uf) as spy:
            with lf._env(lf._user_record(["/small.glb"])) as (uf2, _m):
                self._complete(uf2, table)
        assert _uploads(spy) == []

    def test_an_unreadable_claim_still_counts_the_upload(self):
        from backend.backend.handlers.assets import uploadFile as uf
        table = MagicMock()
        table.update_item.side_effect = RuntimeError("table down")
        with _spy_events(uf) as spy:
            with lf._env(lf._user_record(["/small.glb"])) as (uf2, _m):
                self._complete(uf2, table)
        assert len(_uploads(spy)) == 1


@pytest.mark.unit
class TestPreviewCompanionFiles:
    KEY = "/model.glb.previewFile.png"

    def test_the_completion_key_chooser_skips_previews_and_queued_files(self):
        from backend.backend.handlers.assets import uploadFile as uf
        from types import SimpleNamespace as R
        results = [R(success=True, largeFileAsynchronousHandling=False, relativeKey=self.KEY),
                   R(success=True, largeFileAsynchronousHandling=True, relativeKey="/big.e57"),
                   R(success=False, largeFileAsynchronousHandling=False, relativeKey="/bad.glb")]
        assert uf.counted_upload_key(results) is None
        results.append(R(success=True, largeFileAsynchronousHandling=False, relativeKey="/ok.glb"))
        assert uf.counted_upload_key(results) == "/ok.glb"

    def test_a_preview_pattern_file_sent_as_an_asset_file_counts_nothing_on_completion(self):
        from backend.backend.handlers.assets import uploadFile as uf
        with _spy_events(uf) as spy:
            with patch.dict(lf.SIZES, {self.KEY: 1024}):
                with lf._env(lf._user_record([self.KEY])) as (uf2, _m):
                    with patch.object(uf2, "validate_preview_files_with_base_files", return_value=(True, "", [])), \
                            patch.object(uf2, "check_preview_file_size", return_value=(True, "")):
                        uf2.complete_upload(lf.UPLOAD_ID, lf._user_request(self.KEY), {})
        assert _uploads(spy) == []

    def test_the_large_file_consumer_skips_a_preview_pattern_file(self):
        with base._Env() as env:
            with _spy_events(env.sq) as spy:
                env.sq.lambda_handler(base._event(base._user_upload_file_info(relativeKey=self.KEY)),
                                      base._context())
        assert _uploads(spy) == []

    def test_the_copy_engine_skips_a_preview_pattern_file(self):
        with _spy_events(largeObjectCopy) as spy:
            largeObjectCopy._count_upload({"kind": "upload", "databaseId": "db-1", "assetId": "asset-1",
                                           "changeUserId": "user-1", "uploadType": "assetFile",
                                           "relativeKey": self.KEY})
        assert _uploads(spy) == []

    def test_record_upload_skips_a_preview_key_and_counts_a_plain_one(self):
        from backend.backend.common import usageMetrics
        import sys
        producer = sys.modules[usageMetrics.record_upload.__module__]
        with patch.object(producer, "record_event", return_value=True) as events:
            assert producer.record_upload("db", "a1", "alice", relative_key=self.KEY) is False
            events.assert_not_called()
            assert producer.record_upload("db", "a1", "alice", relative_key="/model.glb") is True


@pytest.mark.unit
class TestRecordUploadRules:
    @pytest.fixture
    def spy(self):
        from backend.backend.common import usageMetrics
        import sys
        producer = sys.modules[usageMetrics.record_upload.__module__]
        with patch.object(producer, "record_event", return_value=True) as spy:
            yield producer, spy

    def test_a_user_upload_is_counted(self, spy):
        producer, events = spy
        assert producer.record_upload("db", "a1", "alice") is True
        events.assert_called_once_with("ul", "db", "a1", "alice")

    @pytest.mark.parametrize("kwargs", [
        {"workflow_execution_id": "ex1"},
        {"workflow_id": "wf1"},
        {"upload_type": "assetPreview"},
    ])
    def test_workflow_outputs_and_previews_are_not_counted(self, spy, kwargs):
        producer, events = spy
        assert producer.record_upload("db", "a1", "alice", **kwargs) is False
        events.assert_not_called()

    @pytest.mark.parametrize("user", ["SYSTEM_USER", "", None])
    def test_system_and_unknown_actors_are_not_counted(self, spy, user):
        producer, events = spy
        assert producer.record_upload("db", "a1", user) is False
        events.assert_not_called()

    def test_an_archived_database_partition_is_not_counted(self, spy):
        producer, events = spy
        assert producer.record_upload("db#deleted", "a1", "alice") is False
        events.assert_not_called()

    def test_a_failing_sender_never_raises(self, spy):
        producer, events = spy
        events.side_effect = RuntimeError("boom")
        assert producer.record_upload("db", "a1", "alice") is False


@pytest.mark.unit
class TestLargeFileConsumerHook:
    def _run(self, file_info):
        with base._Env() as env:
            with _spy_events(env.sq) as spy:
                env.sq.lambda_handler(base._event(file_info), base._context())
        return spy

    def test_a_user_large_file_counts_when_stored(self):
        spy = self._run(base._user_upload_file_info())
        assert _uploads(spy) == [("ul", "db-1", "asset-1", "user-1")]

    def test_a_workflow_output_counts_nothing(self):
        spy = self._run(base._external_upload_file_info())
        assert _uploads(spy) == []

    def test_a_system_user_file_counts_nothing(self):
        spy = self._run(base._user_upload_file_info(changeUserId="SYSTEM_USER"))
        assert _uploads(spy) == []

    def test_a_preview_counts_nothing(self):
        spy = self._run(base._user_upload_file_info(uploadType="assetPreview", relativeKey="/p.png"))
        assert _uploads(spy) == []

    def test_a_failed_copy_counts_nothing(self):
        with base._Env(copy_result=False) as env:
            with _spy_events(env.sq) as spy:
                with pytest.raises(Exception):
                    env.sq.lambda_handler(base._event(base._user_upload_file_info()), base._context())
        assert _uploads(spy) == []


@pytest.mark.unit
class TestCopyEngineHook:
    def _job(self, **overrides):
        job = {"jobId": "j1", "kind": "upload", "databaseId": "db-1", "assetId": "asset-1",
               "changeUserId": "user-1", "uploadType": "assetFile", "workflowId": "",
               "workflowExecutionId": ""}
        job.update(overrides)
        return job

    def test_a_landed_user_upload_job_counts(self):
        with _spy_events(largeObjectCopy) as spy:
            largeObjectCopy._count_upload(self._job())
        assert _uploads(spy) == [("ul", "db-1", "asset-1", "user-1")]

    @pytest.mark.parametrize("overrides", [
        {"kind": "workflowOutput"},
        {"workflowExecutionId": "ex1", "workflowId": "wf1"},
        {"changeUserId": "SYSTEM_USER"},
        {"changeUserId": ""},
    ])
    def test_other_jobs_do_not_count(self, overrides):
        with _spy_events(largeObjectCopy) as spy:
            largeObjectCopy._count_upload(self._job(**overrides))
        assert _uploads(spy) == []

    def test_the_count_sits_inside_the_once_only_landing_claim(self):
        import inspect
        source = inspect.getsource(largeObjectCopy._finish)
        claim = source.index('claim_job_flag(jobs_table, job["jobId"], "landedEffectsAt")')
        assert source.index("_count_upload(job)") > claim
        assert source.index("_count_upload(job)") < source.index("_audit_once(job, False")
