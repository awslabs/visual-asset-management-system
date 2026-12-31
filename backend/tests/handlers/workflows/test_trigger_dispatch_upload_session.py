# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The trigger dispatcher's handling of an upload session that ended (#2933).

A completion event fires the enabled uploadSession trigger rows once: the landed files are read from the
session, split into launches, and each launch is claimed on the session head before it starts, goes through
the same launch rate and execute handler as a fileUpload launch (whose run cap and fair queue then apply), and
is retried later when the workflow's concurrency restriction or the queue refuses it."""

import io
import json
import os
from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws

os.environ.setdefault("WORKFLOW_TRIGGERS_STORAGE_TABLE_NAME", "t-triggers")
os.environ.setdefault("ASSET_STORAGE_TABLE_NAME", "t-assets")
os.environ.setdefault("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", "t-buckets")
os.environ.setdefault("EXECUTE_WORKFLOW_V2_LAMBDA_FUNCTION_NAME", "t-execv2")

from backend.backend.common import uploadSessionEvents as use  # noqa: E402
from backend.backend.common.workflows import dispatchMetrics as dm  # noqa: E402
from backend.backend.common.workflows import executionLocks as el  # noqa: E402
from backend.backend.common.workflows import executionQueue as eq  # noqa: E402
from backend.backend.common.workflows import launchThrottle as lt  # noqa: E402
from backend.backend.common.workflows import uploadSessionTrigger as ust  # noqa: E402
from backend.backend.handlers.workflows.sfn import workflowTriggerDispatch as wd  # noqa: E402

REGION = os.environ.get("AWS_DEFAULT_REGION", "us-east-1")
SESSION = "11111111-2222-3333-4444-555555555555"
PREFIX = "vams-test"


def _row(workflow="wf", database="db", sort_key="uploadSession", enabled=True, **config):
    return {"workflowDatabaseId": database, "workflowId": workflow, "triggerType": sort_key,
            "triggerBaseType": "uploadSession", "enabled": enabled, "triggerConfig": config}


def _detail(status="COMPLETED", done=3, skipped=0, database="db", asset="asset1"):
    return {"version": 1, "sessionId": SESSION, "databaseId": database, "assetId": asset, "status": status,
            "counts": {"DONE": done, "SKIPPED": skipped}}


def _envelope(detail, source=None):
    return {"detail-type": use.DETAIL_TYPE_COMPLETED, "source": source or f"{PREFIX}.uploadSession.{SESSION}",
            "account": "123456789012", "detail": detail}


def _record(detail, message_id="m1", source=None):
    return {"messageId": message_id, "body": json.dumps(_envelope(detail, source))}


def _answer(status=200, message="ok"):
    payload = json.dumps({"statusCode": status, "body": json.dumps({"message": message})}).encode("utf-8")
    return {"Payload": io.BytesIO(payload)}


@pytest.fixture(autouse=True)
def _fresh():
    wd._counters.reset()
    wd._workflow_row_cache.clear()
    yield


@pytest.fixture
def tables():
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name=REGION)
        uploads = resource.create_table(
            TableName="uploads",
            KeySchema=[{"AttributeName": "uploadId", "KeyType": "HASH"},
                       {"AttributeName": "assetId", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "uploadId", "AttributeType": "S"},
                                  {"AttributeName": "assetId", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST")
        files = resource.create_table(
            TableName="files",
            KeySchema=[{"AttributeName": "uploadId", "KeyType": "HASH"},
                       {"AttributeName": "fileId", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "uploadId", "AttributeType": "S"},
                                  {"AttributeName": "fileId", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST")
        uploads.put_item(Item={"uploadId": SESSION, "assetId": "asset1", "resumable": True, "status": "COMPLETED"})
        yield uploads, files


def _land(files, count, state="DONE", prefix="/f"):
    for index in range(count):
        files.put_item(Item={"uploadId": SESSION, "fileId": f"{state}-{prefix}-{index:06d}", "state": state,
                             "relativeKey": f"{prefix}{index}.glb", "sizeBytes": 10, "finalVersionId": f"v{index}"})


def _land_unslashed(files, count, final_prefix="db/asset1/"):
    for index in range(count):
        files.put_item(Item={"uploadId": SESSION, "fileId": f"DONE-u-{index:06d}", "state": "DONE",
                             "relativeKey": f"dir/f{index}.glb", "finalKey": f"{final_prefix}dir/f{index}.glb",
                             "sizeBytes": 10, "finalVersionId": f"v{index}"})


class _Env:
    """The dispatcher with its reads and the execute invoke replaced; `answers` are the invoke answers in order."""

    def __init__(self, tables, answers=None, arity="multi", capabilities=None, workflow_row=None):
        self.uploads, self.files = tables
        self.bodies = []
        self.answers = list(answers or [])
        self.sent = MagicMock()
        self.arity = arity
        self.capabilities = capabilities
        self.workflow_row = workflow_row if workflow_row is not None else {"workflowId": "wf", "enabled": True}
        self.started = set()  # the execution groups the execute handler started

    def invoke(self, client, function, payload, log):
        event = json.loads(payload.decode("utf-8"))
        body = json.loads(event["body"])
        self.bodies.append(body)
        answer = self.answers.pop(0) if self.answers else _answer()
        if isinstance(answer, Exception):
            # The call timed out; `started` says whether the execute handler had already started the run.
            if getattr(answer, "started", False):
                self.started.add(body.get("executionGroupId", ""))
            raise answer
        if json.loads(answer["Payload"].getvalue())["statusCode"] == 200:
            self.started.add(body.get("executionGroupId", ""))
            answer["Payload"].seek(0)
        else:
            answer["Payload"].seek(0)
        return answer

    def __enter__(self):
        asset = {"databaseId": "db", "assetId": "asset1", "assetName": "Chair-1"}
        if getattr(self, "asset_location", None):
            asset["assetLocation"] = self.asset_location
        if self.capabilities is not None:
            asset["assetCapabilities"] = self.capabilities
        self.patches = [
            patch.object(wd, "_uploads_table", lambda: self.uploads),
            patch.object(wd, "_files_table", lambda: self.files),
            patch.object(wd, "read_asset_row", lambda *a, **k: (asset, False)),
            patch.object(wd, "_workflow_row", lambda database, workflow: self.workflow_row),
            patch.object(wd, "_workflow_input_file_arity", lambda database, workflow: self.arity),
            patch.object(wd.ewi, "invoke_execute_workflow", self.invoke),
            patch.object(wd, "_send_deferred_launch", self.sent),
            patch.object(wd, "_execution_exists", lambda group: group in self.started),
            patch.object(wd, "_dispatch_queue_url", "q"), patch.object(wd, "_dispatch_dlq_url", "dlq"),
            patch.object(wd, "_event_source_prefix", PREFIX),
        ]
        for item in self.patches:
            item.start()
        return self

    def __exit__(self, *exc):
        for item in self.patches:
            item.stop()

    def claims(self):
        return self.uploads.get_item(Key={"uploadId": SESSION, "assetId": "asset1"})["Item"].get(
            ust.CLAIMS_ATTRIBUTE, {})


@pytest.mark.unit
class TestFiring:
    def test_a_completed_session_launches_with_the_landed_files_and_versions(self, tables):
        _land(tables[1], 3)
        _land(tables[1], 2, state="FAILED", prefix="/bad")
        with _Env(tables) as env:
            launched, retry = wd._dispatch_upload_session(_detail(), [_row()])
        assert (launched, retry) == (1, False)
        body = env.bodies[0]
        assert body["triggerType"] == "uploadSession" and body["executionGroupId"] == f"us-{SESSION}-{ust.claim_key(_row(), 0)}"
        assert [f["relativeFileKey"] for f in body["inputFiles"]] == ["/f0.glb", "/f1.glb", "/f2.glb"]
        assert [f["versionId"] for f in body["inputFiles"]] == ["v0", "v1", "v2"]
        assert all(f["databaseId"] == "db" and f["assetId"] == "asset1" for f in body["inputFiles"])
        assert wd._counters.snapshot()[dm.UPLOAD_SESSIONS_SEEN] == 1

    @pytest.mark.parametrize("status", ["COMPLETED_WITH_ERRORS", "FAILED", "CANCELLED"])
    def test_a_session_that_did_not_complete_launches_nothing(self, tables, status):
        _land(tables[1], 3)
        with _Env(tables) as env:
            assert wd._dispatch_upload_session(_detail(status=status), [_row()]) == (0, False)
        assert env.bodies == []

    def test_completed_with_skips_fires_an_any_outcome_trigger(self, tables):
        _land(tables[1], 2)
        with _Env(tables) as env:
            assert wd._dispatch_upload_session(_detail(done=2, skipped=1), [_row()]) == (1, False)
        assert len(env.bodies) == 1

    def test_the_outcome_filter_is_applied(self, tables):
        _land(tables[1], 2)
        with _Env(tables) as env:
            assert wd._dispatch_upload_session(
                _detail(done=2, skipped=1), [_row(outcome="completed")]) == (0, False)
        assert env.bodies == []

    def test_an_asset_name_pattern_is_applied(self, tables):
        _land(tables[1], 2)
        with _Env(tables) as env:
            assert wd._dispatch_upload_session(
                _detail(done=2), [_row(assetNamePattern="Table*")]) == (0, False)
            assert wd._dispatch_upload_session(
                _detail(done=2), [_row(assetNamePattern="chair*")]) == (1, False)
        assert len(env.bodies) == 1

    def test_the_file_filters_choose_the_launch_files(self, tables):
        _land(tables[1], 2)
        tables[1].put_item(Item={"uploadId": SESSION, "fileId": "DONE-z", "state": "DONE",
                                 "relativeKey": "/notes.txt", "sizeBytes": 1, "finalVersionId": ""})
        row = _row(inputFileFilters={"allow": ["*.glb"], "exclude": []})
        with _Env(tables) as env:
            wd._dispatch_upload_session(_detail(done=3), [row])
        assert [f["relativeFileKey"] for f in env.bodies[0]["inputFiles"]] == ["/f0.glb", "/f1.glb"]

    def test_an_arity_none_workflow_launches_once_with_no_files(self, tables):
        _land(tables[1], 3)
        with _Env(tables, arity="none") as env:
            assert wd._dispatch_upload_session(_detail(), [_row()]) == (1, False)
        assert env.bodies[0]["inputFiles"] == []

    def test_an_arity_one_workflow_launches_per_file(self, tables):
        _land(tables[1], 3)
        with _Env(tables, arity="one") as env:
            assert wd._dispatch_upload_session(_detail(), [_row()]) == (3, False)
        assert [len(body["inputFiles"]) for body in env.bodies] == [1, 1, 1]

    def test_a_large_session_launches_in_chunks_of_one_thousand(self, tables):
        _land(tables[1], 2300)
        with _Env(tables) as env:
            assert wd._dispatch_upload_session(_detail(done=2300), [_row()]) == (3, False)
        assert [len(body["inputFiles"]) for body in env.bodies] == [1000, 1000, 300]
        keys = [f["relativeFileKey"] for body in env.bodies for f in body["inputFiles"]]
        assert len(keys) == len(set(keys)) == 2300

    def test_files_beyond_the_launch_bound_are_counted_and_recorded(self, tables):
        _land(tables[1], ust.MAX_LAUNCHES_PER_SESSION_TRIGGER + 4)
        with _Env(tables, arity="one") as env:
            launched, _ = wd._dispatch_upload_session(
                _detail(done=ust.MAX_LAUNCHES_PER_SESSION_TRIGGER + 4), [_row()])
            claims = env.claims()
        assert launched == ust.MAX_LAUNCHES_PER_SESSION_TRIGGER
        assert wd._counters.snapshot()[dm.UPLOAD_SESSION_FILES_NOT_LAUNCHED] == 4
        assert claims[ust.overflow_key(_row())]["filesNotLaunched"] == 4
        # The record names its workflow, so the session view can name it to a reader who may read that workflow.
        assert claims[ust.overflow_key(_row())]["workflowDatabaseId"] == "db"
        assert claims[ust.overflow_key(_row())]["workflowId"] == "wf"

    def test_an_asset_capability_the_trigger_excludes_stops_the_launch(self, tables):
        _land(tables[1], 2)
        row = _row(excludeAssetCapabilities=["noAutoRun"])
        with _Env(tables, capabilities=["noAutoRun"]) as env:
            assert wd._dispatch_upload_session(_detail(done=2), [row]) == (0, False)
        assert env.bodies == []
        assert wd._counters.snapshot()[dm.LAUNCHES_EXCLUDED_BY_CAPABILITY] == 1

    def test_an_archived_or_disabled_workflow_is_not_launched(self, tables):
        _land(tables[1], 2)
        with _Env(tables, workflow_row={"workflowId": "wf", "archived": True}) as env:
            assert wd._dispatch_upload_session(_detail(done=2), [_row()]) == (0, False)
        assert env.bodies == []
        assert wd._counters.snapshot()[dm.LAUNCHES_NOT_DISPATCHABLE] == 1

    def test_two_triggers_of_one_workflow_each_launch(self, tables):
        _land(tables[1], 2)
        rows = [_row(), _row(sort_key="uploadSession#second")]
        with _Env(tables) as env:
            assert wd._dispatch_upload_session(_detail(done=2), rows) == (2, False)
        assert len(env.bodies) == 2


@pytest.mark.unit
class TestKeyForm:
    """Registration accepts a file path with or without the leading slash and the move writes the same object
    (`object_key_for_request`), so a session can hold either spelling. The launch always sends the asset-relative
    path with the slash (W6-D1: an unslashed key made the execute handler refuse the launch)."""

    def test_an_unslashed_registered_key_launches_with_the_slash(self, tables):
        _land_unslashed(tables[1], 2)
        with _Env(tables) as env:
            assert wd._dispatch_upload_session(_detail(done=2), [_row()]) == (1, False)
        assert [f["relativeFileKey"] for f in env.bodies[0]["inputFiles"]] == ["/dir/f0.glb", "/dir/f1.glb"]

    def test_the_path_comes_from_the_final_key_when_the_asset_location_is_known(self, tables):
        # A full key registered without the slash: the stored spelling is not a path in the asset.
        tables[1].put_item(Item={"uploadId": SESSION, "fileId": "DONE-x", "state": "DONE",
                                 "relativeKey": "db/asset1/sub/a.glb", "finalKey": "db/asset1/sub/a.glb",
                                 "sizeBytes": 1, "finalVersionId": "v"})
        env = _Env(tables)
        env.asset_location = {"Key": "db/asset1/"}
        with env:
            wd._dispatch_upload_session(_detail(done=1), [_row()])
        assert env.bodies[0]["inputFiles"][0]["relativeFileKey"] == "/sub/a.glb"

    def test_the_file_filters_see_the_canonical_path(self, tables):
        _land_unslashed(tables[1], 2)
        row = _row(inputFileFilters={"allow": ["/dir/*"], "exclude": []})
        with _Env(tables) as env:
            assert wd._dispatch_upload_session(_detail(done=2), [row]) == (1, False)
        assert len(env.bodies[0]["inputFiles"]) == 2

    def test_a_slashed_key_is_unchanged(self, tables):
        _land(tables[1], 1)
        with _Env(tables) as env:
            wd._dispatch_upload_session(_detail(done=1), [_row()])
        assert env.bodies[0]["inputFiles"][0]["relativeFileKey"] == "/f0.glb"


@pytest.mark.unit
class TestClaimFirst:
    def test_an_event_repeat_launches_nothing_more(self, tables):
        _land(tables[1], 2)
        with _Env(tables) as env:
            assert wd._dispatch_upload_session(_detail(done=2), [_row()]) == (1, False)
            assert wd._dispatch_upload_session(_detail(done=2), [_row()]) == (0, False)
        assert len(env.bodies) == 1
        assert wd._counters.snapshot()[dm.UPLOAD_SESSION_LAUNCHES_DUPLICATE] == 1

    def test_the_launch_is_claimed_before_it_is_started(self, tables):
        _land(tables[1], 2)
        seen = {}
        with _Env(tables) as env:
            original = env.invoke

            def invoke(client, function, payload, log):
                seen["claims"] = dict(env.claims())
                return original(client, function, payload, log)
            with patch.object(wd.ewi, "invoke_execute_workflow", invoke):
                wd._dispatch_upload_session(_detail(done=2), [_row()])
            confirmed = env.claims()
        key = ust.claim_key(_row(), 0)
        assert key in seen["claims"] and "launchedAt" not in seen["claims"][key]
        assert "launchedAt" in confirmed[key]

    def test_a_throttled_launch_releases_its_claim_and_asks_for_a_retry(self, tables):
        _land(tables[1], 2)
        with _Env(tables, answers=[_answer(429, "busy")]) as env:
            assert wd._dispatch_upload_session(_detail(done=2), [_row()]) == (0, True)
            assert ust.claim_key(_row(), 0) not in env.claims()
            assert wd._dispatch_upload_session(_detail(done=2), [_row()]) == (1, False)
        assert len(env.bodies) == 2

    def test_one_failing_chunk_does_not_repeat_the_chunks_that_launched(self, tables):
        _land(tables[1], 2)
        with _Env(tables, arity="one", answers=[_answer(), _answer(429, "busy")]) as env:
            assert wd._dispatch_upload_session(_detail(done=2), [_row()]) == (1, True)
            assert wd._dispatch_upload_session(_detail(done=2), [_row()]) == (1, False)
        assert [body["inputFiles"][0]["relativeFileKey"] for body in env.bodies] == ["/f0.glb", "/f1.glb", "/f1.glb"]

    def test_a_session_whose_head_is_gone_launches_nothing(self, tables):
        _land(tables[1], 2)
        tables[0].delete_item(Key={"uploadId": SESSION, "assetId": "asset1"})
        with _Env(tables) as env:
            assert wd._dispatch_upload_session(_detail(done=2), [_row()]) == (0, False)
        assert env.bodies == [] and tables[0].scan()["Count"] == 0


def _timeout(started):
    error = TimeoutError("read timed out")
    error.started = started
    return error


@pytest.mark.unit
class TestExecuteTimeout:
    """An execute call that ends without an answer may follow an execution that started: the claim stays,
    and a redelivered event must not launch a second run."""

    def test_a_timeout_after_the_run_started_is_read_back_and_confirmed(self, tables):
        _land(tables[1], 2)
        with _Env(tables, answers=[_timeout(True)]) as env:
            assert wd._dispatch_upload_session(_detail(done=2), [_row()]) == (1, False)
            claims = env.claims()
        assert "launchedAt" in claims[ust.claim_key(_row(), 0)]
        assert len(env.bodies) == 1

    def test_a_redelivery_after_a_timeout_that_started_a_run_launches_nothing(self, tables):
        _land(tables[1], 2)
        with _Env(tables, answers=[_timeout(True)]) as env:
            wd._dispatch_upload_session(_detail(done=2), [_row()])
            assert wd._dispatch_upload_session(_detail(done=2), [_row()]) == (0, False)
        assert len(env.bodies) == 1

    def test_a_timeout_before_anything_started_keeps_the_claim_and_asks_for_a_retry(self, tables):
        _land(tables[1], 2)
        with _Env(tables, answers=[_timeout(False)]) as env:
            assert wd._dispatch_upload_session(_detail(done=2), [_row()]) == (0, True)
            claims = env.claims()
            # The redelivery finds a fresh claim and does not launch while the first call may still be running.
            assert wd._dispatch_upload_session(_detail(done=2), [_row()]) == (0, False)
        assert "launchedAt" not in claims[ust.claim_key(_row(), 0)]
        assert len(env.bodies) == 1
        assert wd._counters.snapshot()[dm.UPLOAD_SESSION_LAUNCHES_UNKNOWN] == 1

    def test_a_stale_claim_whose_run_started_is_confirmed_not_launched_again(self, tables):
        _land(tables[1], 2)
        with _Env(tables, answers=[_timeout(False)]) as env:
            wd._dispatch_upload_session(_detail(done=2), [_row()])
            key = ust.claim_key(_row(), 0)
            # The first call finished after all, and the claim has gone stale.
            env.started.add(env.bodies[0]["executionGroupId"])
            env.uploads.update_item(
                Key={"uploadId": SESSION, "assetId": "asset1"},
                UpdateExpression="SET #c.#k.claimedAt = :old", ExpressionAttributeNames={"#c": ust.CLAIMS_ATTRIBUTE, "#k": key},
                ExpressionAttributeValues={":old": 1})
            assert wd._dispatch_upload_session(_detail(done=2), [_row()]) == (0, False)
            claims = env.claims()
        assert len(env.bodies) == 1 and "launchedAt" in claims[key]

    def test_a_stale_claim_with_no_run_is_launched_after_the_read_back(self, tables):
        _land(tables[1], 2)
        with _Env(tables, answers=[_timeout(False)]) as env:
            wd._dispatch_upload_session(_detail(done=2), [_row()])
            key = ust.claim_key(_row(), 0)
            env.uploads.update_item(
                Key={"uploadId": SESSION, "assetId": "asset1"},
                UpdateExpression="SET #c.#k.claimedAt = :old", ExpressionAttributeNames={"#c": ust.CLAIMS_ATTRIBUTE, "#k": key},
                ExpressionAttributeValues={":old": 1})
            assert wd._dispatch_upload_session(_detail(done=2), [_row()]) == (1, False)
        assert len(env.bodies) == 2

    def test_a_5xx_answer_keeps_the_claim(self, tables):
        _land(tables[1], 2)
        with _Env(tables, answers=[_answer(500, "boom")]) as env:
            assert wd._dispatch_upload_session(_detail(done=2), [_row()]) == (0, True)
            assert ust.claim_key(_row(), 0) in env.claims()

    def test_a_4xx_refusal_proves_nothing_started_and_releases_the_claim(self, tables):
        _land(tables[1], 2)
        with _Env(tables, answers=[_answer(403, "no")]) as env:
            wd._dispatch_upload_session(_detail(done=2), [_row()])
            assert ust.claim_key(_row(), 0) not in env.claims()

    def test_each_launch_has_its_own_group_for_the_read_back(self, tables):
        _land(tables[1], 3)
        with _Env(tables, arity="one") as env:
            wd._dispatch_upload_session(_detail(done=3), [_row()])
        groups = [body["executionGroupId"] for body in env.bodies]
        assert len(set(groups)) == 3 and all(len(g) <= 64 for g in groups)


@pytest.mark.unit
class TestDeadLetterVisibility:
    def test_a_permanent_refusal_goes_to_the_dead_letter_queue_with_a_readable_reason(self, tables):
        _land(tables[1], 2)
        with _Env(tables, answers=[_answer(400, "Workflow is disabled and cannot be executed.")]) as env:
            assert wd._dispatch_upload_session(_detail(done=2), [_row()]) == (0, False)
            claims = env.claims()
        args, kwargs = env.sent.call_args
        assert args[0] == "dlq" and kwargs["reason"] == wd.LAUNCH_REFUSED_REASON == "launchRefused"
        extra = kwargs["extra"]
        assert extra["refusalStatus"] == 400
        assert extra["refusalMessage"] == "Workflow is disabled and cannot be executed."
        assert extra["sessionLaunch"]["sessionId"] == SESSION
        assert ust.claim_key(_row(), 0) not in claims
        assert wd._counters.snapshot()[dm.LAUNCHES_REFUSED_DEAD_LETTERED] == 1

    def test_the_reason_is_a_message_attribute_of_the_real_send(self):
        sent = MagicMock()
        # The unpatched sender: reason becomes a message attribute and the refusal is in the body.
        with patch.object(wd, "sqs_client", sent):
            wd._send_deferred_launch("dlq", "db", "wf", {"triggerType": "uploadSession"}, 2,
                                     reason=wd.LAUNCH_REFUSED_REASON,
                                     extra={"refusalStatus": 400, "refusalMessage": "no"})
        kwargs = sent.send_message.call_args.kwargs
        assert kwargs["MessageAttributes"]["reason"]["StringValue"] == "launchRefused"
        descriptor = json.loads(kwargs["MessageBody"])[wd.DEFERRED_LAUNCH_KEY]
        assert descriptor["refusalMessage"] == "no" and descriptor["reason"] == "launchRefused"

    def test_a_refusal_whose_dead_letter_send_fails_is_retried_not_lost(self, tables):
        _land(tables[1], 2)
        with _Env(tables, answers=[_answer(400, "no")]) as env:
            env.sent.side_effect = RuntimeError("sqs down")
            assert wd._dispatch_upload_session(_detail(done=2), [_row()]) == (0, True)

    def test_a_file_upload_refusal_is_not_dead_lettered(self):
        sent = MagicMock()
        with patch.object(wd.ewi, "invoke_execute_workflow", lambda *a: _answer(400, "no")), \
             patch.object(wd, "_send_deferred_launch", sent):
            assert wd._invoke_execute("db", "wf", {"triggerType": "fileUpload"}) is False
        sent.assert_not_called()

    def test_a_redriven_refused_launch_starts_with_a_full_budget(self, tables):
        with _Env(tables, answers=[_answer(400, el.LOCK_CONFLICT_MESSAGE)]) as env:
            ust.ensure_claim_map(env.uploads, SESSION, "asset1")
            wd._replay_deferred_launch(_descriptor(defer_count=lt.MAX_RATE_DEFERS, reason=wd.LAUNCH_REFUSED_REASON),
                                       [], [_row()])
        args, _ = env.sent.call_args
        assert args[0] == "q" and args[4] == 1


@pytest.mark.unit
class TestDeferral:
    def test_a_lock_conflict_is_retried_later_not_dropped(self, tables):
        _land(tables[1], 2)
        with _Env(tables, answers=[_answer(400, el.LOCK_CONFLICT_MESSAGE)]) as env:
            assert wd._dispatch_upload_session(_detail(done=2), [_row()]) == (0, False)
            claims = env.claims()
        args, kwargs = env.sent.call_args
        assert args[0] == "q" and args[4] == 1 and kwargs["delay_seconds"] > 0
        assert kwargs["extra"]["sessionLaunch"] == {
            "sessionId": SESSION, "assetId": "asset1", "claimKey": ust.claim_key(_row(), 0)}
        assert ust.claim_key(_row(), 0) not in claims
        assert wd._counters.snapshot()[dm.LAUNCHES_LOCK_DEFERRED] == 1
        assert wd._counters.snapshot()[dm.LAUNCHES_LOCK_REFUSED] == 0

    def test_a_fileupload_lock_conflict_is_still_dropped(self):
        sent = MagicMock()
        with patch.object(wd.ewi, "invoke_execute_workflow", lambda *a: _answer(400, el.LOCK_CONFLICT_MESSAGE)), \
             patch.object(wd, "_send_deferred_launch", sent):
            assert wd._invoke_execute("db", "wf", {"triggerType": "fileUpload"}) is False
        sent.assert_not_called()
        assert wd._counters.snapshot()[dm.LAUNCHES_LOCK_REFUSED] == 1

    def test_past_the_bound_a_lock_conflict_goes_to_the_dead_letter_queue_with_a_reason(self, tables):
        with _Env(tables, answers=[_answer(400, el.LOCK_CONFLICT_MESSAGE)]) as env:
            ust.ensure_claim_map(env.uploads, SESSION, "asset1")
            session = {"sessionId": SESSION, "assetId": "asset1", "claimKey": "k-0"}
            assert wd._launch_session_chunk("db", "wf", {"triggerType": "uploadSession"}, session,
                                            defer_count=lt.MAX_RATE_DEFERS) == "deferred"
        args, kwargs = env.sent.call_args
        assert args[0] == "dlq" and kwargs["reason"] == wd.LOCK_DEFER_LIMIT_REASON
        assert kwargs["extra"]["sessionLaunch"]["claimKey"] == "k-0"

    def test_a_full_execution_queue_defers_the_launch_and_frees_the_claim(self, tables):
        _land(tables[1], 2)
        with _Env(tables, answers=[_answer(429, eq.QUEUE_FULL_MESSAGE)]) as env:
            assert wd._dispatch_upload_session(_detail(done=2), [_row()]) == (0, False)
            claims = env.claims()
        assert env.sent.call_args[0][0] == "q"
        assert ust.claim_key(_row(), 0) not in claims
        assert wd._counters.snapshot()[dm.LAUNCHES_QUEUE_FULL_DEFERRED] == 1

    def test_a_launch_over_its_rate_waits_without_taking_the_claim(self, tables):
        _land(tables[1], 2)
        with _Env(tables) as env:
            with patch.object(wd, "_admit_launch", lambda *a, **k: False):
                assert wd._dispatch_upload_session(_detail(done=2), [_row()]) == (0, False)
            assert env.bodies == [] and env.claims() == {}

    def test_the_launch_rate_check_names_the_session_for_a_deferred_replay(self, tables):
        _land(tables[1], 2)
        seen = {}

        def admit(database, workflow, body, defer_count=0, extra=None):
            seen["extra"] = extra
            return True
        with _Env(tables) as env, patch.object(wd, "_admit_launch", admit):
            wd._dispatch_upload_session(_detail(done=2), [_row()])
        assert seen["extra"]["sessionLaunch"]["sessionId"] == SESSION
        assert len(env.bodies) == 1


def _descriptor(body=None, defer_count=1, reason="", **session):
    descriptor = {"version": wd.DEFERRED_LAUNCH_VERSION, "workflowDatabaseId": "db", "workflowId": "wf",
                  "body": body or {"triggerType": "uploadSession", "outputDatabaseId": "db",
                                   "outputAssetId": "asset1", "inputFiles": []},
                  "deferCount": defer_count,
                  "sessionLaunch": {"sessionId": SESSION, "assetId": "asset1", "claimKey": "k-0", **session}}
    if reason:
        descriptor["reason"] = reason
    return descriptor


@pytest.mark.unit
class TestReplay:
    def test_a_deferred_launch_runs_when_its_trigger_is_still_enabled(self, tables):
        with _Env(tables) as env:
            ust.ensure_claim_map(env.uploads, SESSION, "asset1")
            assert wd._replay_deferred_launch(_descriptor(), [], [_row()]) == 1
        assert len(env.bodies) == 1 and "launchedAt" in env.claims()["k-0"]

    def test_a_deferred_launch_is_dropped_when_the_trigger_was_disabled(self, tables):
        with _Env(tables) as env:
            ust.ensure_claim_map(env.uploads, SESSION, "asset1")
            assert wd._replay_deferred_launch(_descriptor(), [], [_row(enabled=False)]) == 0
        assert env.bodies == []
        assert wd._counters.snapshot()[dm.LAUNCHES_NOT_DISPATCHABLE] == 1

    def test_a_replay_of_a_launch_that_already_started_launches_nothing(self, tables):
        with _Env(tables) as env:
            ust.ensure_claim_map(env.uploads, SESSION, "asset1")
            assert wd._replay_deferred_launch(_descriptor(), [], [_row()]) == 1
            assert wd._replay_deferred_launch(_descriptor(), [], [_row()]) == 0
        assert len(env.bodies) == 1

    @pytest.mark.parametrize("reason", [lt.RATE_DEFER_LIMIT_REASON, wd.LOCK_DEFER_LIMIT_REASON])
    def test_a_redriven_launch_starts_again_with_a_full_budget(self, tables, reason):
        with _Env(tables, answers=[_answer(400, el.LOCK_CONFLICT_MESSAGE)]) as env:
            ust.ensure_claim_map(env.uploads, SESSION, "asset1")
            wd._replay_deferred_launch(_descriptor(defer_count=lt.MAX_RATE_DEFERS, reason=reason), [], [_row()])
        args, _ = env.sent.call_args
        assert args[0] == "q" and args[4] == 1

    def test_a_malformed_descriptor_launches_nothing(self, tables):
        with _Env(tables) as env:
            assert wd._replay_deferred_launch(_descriptor(sessionId="not-a-session"), [], [_row()]) == 0
            assert wd._replay_deferred_launch(_descriptor(defer_count=-1), [], [_row()]) == 0
            broken = _descriptor()
            del broken["sessionLaunch"]
            assert wd._replay_deferred_launch(broken, [], [_row()]) == 0
        assert env.bodies == []

    def test_a_failed_replay_raises_so_the_message_is_retried(self, tables):
        with _Env(tables, answers=[_answer(429, "busy")]) as env:
            ust.ensure_claim_map(env.uploads, SESSION, "asset1")
            with pytest.raises(RuntimeError):
                wd._replay_deferred_launch(_descriptor(), [], [_row()])
            assert "k-0" not in env.claims()


@pytest.mark.unit
class TestHandler:
    def _run(self, env, event, session_rows, file_rows=None):
        with patch.object(wd, "_list_fileupload_triggers",
                          lambda base_type="fileUpload": session_rows if base_type == "uploadSession"
                          else (file_rows or [])), \
             patch.object(wd, "_own_account_id", "123456789012"):
            context = MagicMock(invoked_function_arn="arn:aws:lambda:us-east-1:123456789012:function:f")
            return wd.lambda_handler.__wrapped__(event, context) if hasattr(wd.lambda_handler, "__wrapped__") \
                else wd.lambda_handler(event, context)

    def test_a_session_event_in_the_queue_launches_with_no_fileupload_trigger_at_all(self, tables):
        _land(tables[1], 2)
        event = {"Records": [_record(_detail(done=2))]}
        with _Env(tables) as env:
            response = self._run(env, event, [_row()])
        assert len(env.bodies) == 1
        assert json.loads(response["body"])["workflowsLaunched"] == 1

    def test_an_event_of_another_source_is_ignored(self, tables):
        _land(tables[1], 2)
        event = {"Records": [_record(_detail(done=2), source="someone-else.uploadSession.x")]}
        with _Env(tables) as env:
            self._run(env, event, [_row()])
        assert env.bodies == []

    def test_a_failed_launch_reports_the_message_for_retry(self, tables):
        _land(tables[1], 2)
        event = {"Records": [_record(_detail(done=2), message_id="m-retry")]}
        with _Env(tables, answers=[_answer(500, "boom")]) as env:
            response = self._run(env, event, [_row()])
        assert response["batchItemFailures"] == [{"itemIdentifier": "m-retry"}]

    def test_a_session_event_does_not_read_the_session_trigger_rows_for_a_file_event(self, tables):
        listed = []

        def listing(base_type="fileUpload"):
            listed.append(base_type)
            return []
        with _Env(tables), patch.object(wd, "_list_fileupload_triggers", listing):
            wd.lambda_handler({"Records": []}, MagicMock(invoked_function_arn="arn:aws:lambda:r:1:function:f"))
        assert listed == ["fileUpload"]

    def test_a_deferred_session_launch_in_the_queue_is_replayed(self, tables):
        record = {"messageId": "m-deferred", "body": json.dumps({wd.DEFERRED_LAUNCH_KEY: _descriptor()})}
        with _Env(tables) as env:
            ust.ensure_claim_map(env.uploads, SESSION, "asset1")
            response = self._run(env, {"Records": [record]}, [_row()])
        assert len(env.bodies) == 1
        assert json.loads(response["body"])["workflowsLaunched"] == 1


def _raw_answer(status, body):
    payload = json.dumps({"statusCode": status, "body": json.dumps(body)}).encode("utf-8")
    return {"Payload": io.BytesIO(payload)}


@pytest.mark.unit
class TestStructuredRefusalText:
    """W7-D1: a refusal whose body is structured reaches the dead-letter descriptor and the log readable."""

    def test_a_structured_validation_refusal_is_dead_lettered_with_its_text(self, tables):
        _land(tables[1], 2)
        body = {"message": {"executionValidationErrors": [
            "Pipeline 'db1:pipe1' is disabled and cannot run in this workflow."]}}
        with _Env(tables, answers=[_raw_answer(400, body)]) as env, \
             patch.object(wd.logger, "warning") as warn:
            assert wd._dispatch_upload_session(_detail(done=2), [_row()]) == (0, False)
        extra = env.sent.call_args.kwargs["extra"]
        assert "is disabled and cannot run in this workflow" in extra["refusalMessage"]
        assert "db1:pipe1" not in extra["refusalMessage"]
        logged = " ".join(str(c.args[0]) for c in warn.call_args_list)
        assert "is disabled and cannot run in this workflow" in logged and "db1:pipe1" not in logged

    def test_a_template_refusal_is_dead_lettered_with_its_text(self, tables):
        _land(tables[1], 2)
        body = {"message": {"templateResolutionErrors": ["pipeline 'db1:pipe1': option 'x' is not allowed"]}}
        with _Env(tables, answers=[_raw_answer(400, body)]) as env:
            wd._dispatch_upload_session(_detail(done=2), [_row()])
        text = env.sent.call_args.kwargs["extra"]["refusalMessage"]
        assert "option 'x' is not allowed" in text and "db1:pipe1" not in text

    def test_error_and_errors_fields_are_read_and_the_text_is_capped_and_masked(self):
        assert wd._refusal_text(_json_inner({"error": "bad input"})) == "bad input"
        assert wd._refusal_text(_json_inner({"errors": ["a", "b"]})) == "a; b"
        assert wd._refusal_text(_json_inner({"message": "see https://x.example/k?sig=1 now"})) == "see <url> now"
        assert len(wd._refusal_text(_json_inner({"message": "x" * 5000}))) == 512
        assert wd._refusal_text({"body": "not json"}) == "" and wd._refusal_text({"body": "[1]"}) == ""


def _json_inner(body):
    return {"statusCode": 400, "body": json.dumps(body)}


@pytest.mark.unit
class TestLaunchLogNamesTheTrigger:
    """W7-L1: the launch log line names the real trigger type."""

    def test_an_upload_session_launch_is_not_logged_as_file_upload(self):
        with patch.object(wd.ewi, "invoke_execute_workflow", lambda *a: _answer()), \
             patch.object(wd.logger, "info") as info:
            assert wd._invoke_execute("db", "wf", {"triggerType": "uploadSession"}) is True
        logged = " ".join(str(c.args[0]) for c in info.call_args_list)
        assert "uploadSession trigger launched" in logged and "fileUpload" not in logged

    def test_a_file_upload_launch_still_says_file_upload(self):
        with patch.object(wd.ewi, "invoke_execute_workflow", lambda *a: _answer()), \
             patch.object(wd.logger, "info") as info:
            wd._invoke_execute("db", "wf", {"triggerType": "fileUpload"})
        assert "fileUpload trigger launched" in " ".join(str(c.args[0]) for c in info.call_args_list)
