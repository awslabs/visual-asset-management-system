# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The catalog launch module: message v1, the execute event, the answer classification and the schedules."""

import hashlib
import json
import os
import re

import pytest

from backend.backend.handlers.addon.assetDataCatalog import catalogLaunch as cl
from common import bucketRegistrations
from common.validators import id_pattern
from common.workflows import executionLocks as el
from common.workflows import systemPipelines as sp
from models import common as models_common

pytestmark = pytest.mark.unit


def _message(**overrides):
    body = {"schemaVersion": 1, "databaseId": "db1", "assetId": "ast1", "relativeFileKey": "/bag/run1.mcap",
            "versionId": "v1", "runId": "run1", "chunk": 0, "reason": "upload"}
    body.update(overrides)
    return cl.parse_launch_message(json.dumps(body))


def _answer(status, body=None, as_string=False):
    if body is None:
        return {"statusCode": status}
    return {"statusCode": status, "body": json.dumps(body) if as_string else body}


def _stale_deployment_message():
    """STALE_DEPLOYMENT_MESSAGE of executeWorkflow.py, read from its source: the handler module imports
    handlers.auth, which the unit harness mocks, so it cannot be imported here."""
    import ast
    path = os.path.join(os.path.dirname(cl.__file__), "..", "..", "workflows", "executeWorkflow.py")
    with open(path, encoding="utf-8") as f:
        for node in ast.parse(f.read()).body:
            if isinstance(node, ast.Assign) and any(
                    isinstance(t, ast.Name) and t.id == "STALE_DEPLOYMENT_MESSAGE" for t in node.targets):
                return ast.literal_eval(node.value)
    raise AssertionError("STALE_DEPLOYMENT_MESSAGE not found")


class TestClassification:
    @pytest.mark.parametrize("payload,expected", [
        ({"statusCode": 200}, "launched"),
        (_answer(400, {"code": "EXECUTION_LOCK_CONFLICT", "message": "x"}), "conflict"),
        (_answer(400, {"message": el.LOCK_CONFLICT_MESSAGE}), "conflict"),
        *[(_answer(400, {"message": text}), "conflict") for text in el.LOCK_CONFLICT_MESSAGE_BY_SCOPE.values()],
        (_answer(400, {"message": "Workflow is disabled and cannot be executed."}), "rejected"),
        # The real shapes of executeWorkflow.py: the envelope sits under `message`.
        (_answer(400, {"message": {"executionValidationErrors": [{"field": "x"}]}}), "rejected"),
        (_answer(400, {"message": {"templateResolutionErrors": [{"templateId": "t"}]}}), "rejected"),
        (_answer(400, {"message": "The output asset bucket is invalid."}), "rejected"),
        (_answer(400, {"message": "A referenced pipeline uses the DeadlineCloud execution type, which is "
                                  "not enabled for this deployment."}), "rejected"),
        # The envelope keys at the top of the body are not a shape the handler sends.
        (_answer(400, {"executionValidationErrors": [{"field": "x"}]}), "retry"),
        # A dict message that is not an envelope is not a known refusal.
        (_answer(400, {"message": {"other": 1}}), "retry"),
        (_answer(429, {"message": el.SYSTEM_SLOTS_BUSY_MESSAGE}), "wait"),
        (_answer(409, {"message": bucketRegistrations.BUCKET_NOT_CONNECTED_MESSAGE}), "rejected"),
        # negative controls
        (_answer(400, {"message": "Some other text"}), "retry"),
        ({"statusCode": 400, "body": "not json"}, "retry"),
        (_answer(400, {"message": "The workflow run bucket could not be resolved."}), "retry"),
        (_answer(429, {"message": "Rate exceeded"}), "retry"),
        (_answer(429, {"message": "The workflow execution queue is full. Try again later.",
                       "code": "WORKFLOW_EXECUTION_QUEUE_FULL"}), "wait"),
        (_answer(503, {"message": "The workflow execution queue is busy. Try again.",
                       "code": "WORKFLOW_EXECUTION_QUEUE_BUSY"}), "wait"),
        (_answer(503, {"message": "down"}), "retry"),
        (_answer(500, {"code": "WORKFLOW_EXECUTION_QUEUE_FULL"}), "retry"),
        (_answer(403, {"message": "no"}), "retry"),
        (_answer(404, {"message": "no"}), "retry"),
        (_answer(409, {"message": "another"}), "retry"),
        ({"statusCode": 409}, "retry"),
        (_answer(400, {"message": bucketRegistrations.BUCKET_NOT_CONNECTED_MESSAGE}), "retry"),
        (_answer(500, {"message": "boom"}), "retry"),
        ({"body": "{}"}, "retry"),
    ])
    def test_classification_table(self, payload, expected):
        assert cl.classify_execute_response(payload) == expected

    def test_a_stale_deployment_409_is_retry(self):
        assert cl.classify_execute_response(_answer(409, {"message": _stale_deployment_message()})) == "retry"

    def test_a_string_body_and_a_dict_body_classify_alike(self):
        for body in ({"code": "EXECUTION_LOCK_CONFLICT", "message": "x"},
                     {"message": el.SYSTEM_SLOTS_BUSY_MESSAGE},
                     {"message": bucketRegistrations.BUCKET_NOT_CONNECTED_MESSAGE}):
            for status in (400, 409, 429):
                assert (cl.classify_execute_response(_answer(status, body, as_string=True))
                        == cl.classify_execute_response(_answer(status, body)))

    def test_the_envelope_answers_are_built_from_the_handler_source(self):
        """Parse the two validation_error(...) sites of executeWorkflow.py, build the body each sends and
        classify it: the tests never pin a shape the handler does not send."""
        import ast
        path = os.path.join(os.path.dirname(cl.__file__), "..", "..", "workflows", "executeWorkflow.py")
        tree = ast.parse(open(path, encoding="utf-8").read())
        envelopes = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "validation_error":
                for keyword in node.keywords:
                    if keyword.arg == "body" and isinstance(keyword.value, ast.Dict):
                        for key, value in zip(keyword.value.keys, keyword.value.values):
                            if (isinstance(key, ast.Constant) and key.value == "message"
                                    and isinstance(value, ast.Dict)):
                                envelopes.update(k.value for k in value.keys if isinstance(k, ast.Constant))
        assert envelopes == set(cl.PRE_START_REFUSAL_ENVELOPES)
        for name in envelopes:
            assert cl.classify_execute_response(_answer(400, {"message": {name: ["x"]}})) == "rejected"
            assert cl.classify_execute_response(_answer(400, {"message": {name: ["x"]}}, as_string=True)) == "rejected"

    ODD_VALUES = [None, True, 0, 1.5, "", "text", [], ["a"], [{"a": 1}], {}, {"a": 1}, {"message": {}},
                  {"message": []}, {"message": None}, {"message": 5}, {"message": [{"x": 1}]},
                  {"message": {"executionValidationErrors": {"a": [1]}}}, {"message": {"": {"": ""}}},
                  {"code": {"x": 1}}, {"code": ["EXECUTION_LOCK_CONFLICT"]}]

    @pytest.mark.parametrize("status", [200, 400, 403, 404, 409, 429, 500, 503, None, "400", 400.0, True, [], {}])
    def test_no_shape_can_raise(self, status):
        valid = {"launched", "conflict", "rejected", "wait", "retry"}
        for value in self.ODD_VALUES:
            for payload in ({"statusCode": status, "body": value},
                            {"statusCode": status, "body": json.dumps(value)},
                            {"statusCode": status, "body": json.dumps({"message": value})},
                            {"statusCode": status, "body": {"message": value}}):
                assert cl.classify_execute_response(payload) in valid, payload

    @pytest.mark.parametrize("payload", [None, [], "x", 5, {"statusCode": 400, "body": "{" * 100000}, {}])
    def test_a_non_answer_is_retry(self, payload):
        assert cl.classify_execute_response(payload) == "retry"

    def test_an_unknown_or_non_integer_status_is_never_classified_by_text(self):
        for status in ("400", 400.0, True):
            assert cl.classify_execute_response(
                {"statusCode": status, "body": {"message": el.LOCK_CONFLICT_MESSAGE}}) == "retry"

    def test_a_non_object_body_is_retry(self):
        assert cl.classify_execute_response({"statusCode": 400, "body": "[1]"}) == "retry"
        assert cl.classify_execute_response({"statusCode": 400, "body": None}) == "retry"

    def test_the_bucket_not_connected_text_is_the_core_constant(self):
        assert cl.BUCKET_NOT_CONNECTED_MESSAGE is bucketRegistrations.BUCKET_NOT_CONNECTED_MESSAGE
        answer = models_common.bucket_not_connected_error(
            models_common.BucketNotConnectedError(bucketRegistrations.BUCKET_NOT_CONNECTED_MESSAGE), {})
        assert answer["statusCode"] == 409
        assert cl.classify_execute_response(
            {"statusCode": answer["statusCode"], "body": answer["body"]}) == "rejected"

    def test_the_lock_conflict_code_mirrors_the_core_constant(self):
        assert cl.ERROR_CODE_EXECUTION_LOCK_CONFLICT == models_common.ERROR_CODE_EXECUTION_LOCK_CONFLICT

    def test_the_pre_start_list_holds_the_lock_texts_and_the_system_text(self):
        assert sp.SYSTEM_EXECUTION_INVALID_MESSAGE in cl.PRE_START_REFUSAL_MESSAGES
        assert el.LOCK_CONFLICT_MESSAGE in cl.PRE_START_REFUSAL_MESSAGES


class TestSchedules:
    # Throughput item 5: 30 s doubling to at most 120 s, each jittered to between half and all of it.
    def test_defer_schedule(self, mocker):
        mocker.patch.object(cl.random, "uniform", side_effect=lambda low, high: high)
        message = _message()
        delays = []
        while True:
            step = cl.next_defer(message)
            if step is None:
                break
            delay, message = step
            delays.append((delay, message.deferCount))
        assert delays == [(30, 1), (60, 2)] + [(120, n) for n in range(3, cl.MAX_DEFERS + 1)]
        assert cl.MAX_DEFERS == 10 and cl.next_defer(message) is None

    def test_slot_wait_schedule(self, mocker):
        mocker.patch.object(cl.random, "uniform", side_effect=lambda low, high: high)
        delays = []
        for waits in range(7):
            delay, again = cl.next_slot_wait(_message(slotWaits=waits))
            assert again.slotWaits == waits + 1
            delays.append(delay)
        assert delays == [30, 60, 120, 120, 120, 120, 120]

    def test_the_delay_is_jittered_between_half_and_all_of_it(self):
        for attempt in range(8):
            ceiling = min(120, 30 * 2 ** attempt)
            for _ in range(50):
                assert ceiling // 2 <= cl.backoff_delay(attempt) <= ceiling

    def test_the_slot_wait_limit(self):
        _delay, again = cl.next_slot_wait(_message(slotWaits=cl.MAX_SLOT_WAITS - 1))
        assert again.slotWaits == cl.MAX_SLOT_WAITS == 180
        assert cl.next_slot_wait(_message(slotWaits=cl.MAX_SLOT_WAITS)) is None
        # The total wait is bounded by the catalog's claim lifetime (6 hours) at the 120 s cap.
        assert cl.MAX_SLOT_WAITS * 120 <= 21600

    def test_the_next_message_keeps_every_other_field(self):
        _delay, again = cl.next_defer(_message(slotWaits=3, chunk=2))
        assert (again.slotWaits, again.chunk, again.runId, again.reason) == (3, 2, "run1", "upload")


class TestMessages:
    @pytest.mark.parametrize("body", [
        "not json", "[]", json.dumps({"databaseId": "db1"}),
        json.dumps({"schemaVersion": 2, "databaseId": "d", "assetId": "a", "relativeFileKey": "/f",
                    "runId": "r", "reason": "upload"}),
        json.dumps({"schemaVersion": 1, "databaseId": "d", "assetId": "a", "relativeFileKey": "/f", "runId": "r"}),
        json.dumps({"schemaVersion": 1, "databaseId": "d", "assetId": "a", "relativeFileKey": "/f",
                    "runId": "r", "reason": "other"}),
        json.dumps({"schemaVersion": 1, "databaseId": "d", "assetId": "a", "relativeFileKey": "/f",
                    "runId": "a/b", "reason": "upload"}),
        json.dumps({"schemaVersion": 1, "databaseId": "d", "assetId": "a", "relativeFileKey": "f",
                    "runId": "r", "reason": "upload"}),
        json.dumps({"databaseId": "db1", "assetId": "ast1", "relativeFileKey": "/f",
                    "reindexRunId": "unarchive-0123456789ab", "chunk": 0}),
        None,
    ])
    def test_invalid_messages(self, body):
        with pytest.raises(cl.InvalidLaunchMessage):
            cl.parse_launch_message(body)

    @pytest.mark.parametrize("override", [
        {"schemaVersion": True}, {"schemaVersion": "1"}, {"schemaVersion": 1.0},
        {"chunk": True}, {"chunk": "0"}, {"chunk": -1}, {"deferCount": False}, {"slotWaits": "1"},
        {"databaseId": ""}, {"assetId": ""}, {"databaseId": "a"}, {"databaseId": "my db"}, {"assetId": "x" * 257},
        {"assetId": "a<b"}, {"assetId": "a/b"}, {"assetId": "trailing."}, {"assetId": " "},
        {"databaseId": 5}, {"relativeFileKey": ""}, {"relativeFileKey": "/" + "k" * 1024},
        {"relativeFileKey": "/" + "\u00e9" * 600}, {"versionId": "v" * 1025}, {"versionId": 7},
        {"runId": ""}, {"runId": "r" * 65}, {"reason": 3}, {"reason": None}, {"unknownKey": 1}])
    def test_strict_validation(self, override):
        with pytest.raises(cl.InvalidLaunchMessage):
            _message(**override)

    @pytest.mark.parametrize("asset_id", ["ab", "My Asset.v2", "drone scan, 2026", "it's-1", "bucket.sync.folder",
                                          "a" * 100, "x1a2b3c4d5", "a" * 255])
    def test_every_asset_id_the_api_accepts_is_accepted(self, asset_id):
        """The launch model uses the API's asset id rule, not the database id pattern: bucket sync names new
        assets under it, so a narrower rule would send their launches to the DLQ."""
        from common.validators import validate_asset_id
        assert validate_asset_id("assetId", asset_id)[0]
        assert _message(assetId=asset_id).assetId == asset_id

    def test_the_limits_themselves_are_valid(self):
        assert _message(relativeFileKey="/" + "k" * 1023, versionId="v" * 1024, runId="r" * 64,
                        assetId="x" * 63).chunk == 0

    def test_every_reason_parses(self):
        for reason in cl.LAUNCH_REASONS:
            assert _message(reason=reason).reason == reason

    def test_the_whole_asset_key_parses(self):
        assert _message(relativeFileKey="/", versionId="").relativeFileKey == "/"

    def test_group_id(self):
        assert cl.compose_execution_group_id("run1") == "ana-" + hashlib.sha1(b"run1").hexdigest()[:16]
        long_id = cl.compose_execution_group_id("r" * 64)
        assert len(long_id) == 20 and re.match(id_pattern, long_id)

    def test_slot_request(self):
        for count in (5, 16):
            assert cl.slot_request(count) == {"count": count}
        for count in (17, 1000):
            for _ in range(50):
                request = cl.slot_request(count)
                candidates = request["candidates"]
                assert request["count"] == count
                assert len(candidates) == len(set(candidates)) == 16
                assert all(0 <= c < count for c in candidates)

    def test_the_launch_reasons_are_a_literal_tuple(self):
        import ast
        import inspect
        tree = ast.parse(inspect.getsource(cl))
        assigned = [n for n in tree.body if isinstance(n, ast.Assign)
                    and any(isinstance(t, ast.Name) and t.id == "LAUNCH_REASONS" for t in n.targets)]
        assert ast.literal_eval(assigned[0].value) == cl.LAUNCH_REASONS


class TestEvents:
    def _event(self, **overrides):
        return cl.build_execute_event(
            _message(**overrides), workflow_database_id="GLOBAL", workflow_id="system-asset-data-catalog",
            pipeline_id="system-asset-data-catalog", template_id="system-asset-data-catalog-default", slot_count=5)

    def test_every_launch_is_marked(self):
        event = self._event()
        assert event["requestContext"]["http"] == {
            "method": "POST", "path": "/workflows/GLOBAL/system-asset-data-catalog/execute"}
        assert event["pathParameters"] == {"workflowDatabaseId": "GLOBAL", "workflowId": "system-asset-data-catalog"}
        assert event["queryStringParameters"] == {}
        assert event["lambdaCrossCall"] == {"userName": "SYSTEM_USER", "source": "vamsSystemPipeline"}
        system = event["systemExecution"]
        assert system == {"triggerType": "System-AssetDataCatalog",
                          "context": {"v": 1, "reason": "upload", "runId": "run1", "chunk": 0},
                          "concurrencySlots": {"count": 5}}
        assert sp.is_system_trigger("System-AssetDataCatalog")
        assert sp.is_system_pipeline_call(event)
        assert len(sp.serialize_context(system["context"]).encode("utf-8")) <= sp.MAX_SYSTEM_EXECUTION_CONTEXT_BYTES

    def test_the_trigger_value_is_the_one_the_core_accepts(self):
        assert cl.ASSET_DATA_CATALOG_SYSTEM_TRIGGER == "System-AssetDataCatalog"
        assert sp.is_system_trigger(cl.ASSET_DATA_CATALOG_SYSTEM_TRIGGER)

    def test_execute_body(self):
        body = json.loads(self._event()["body"])
        assert body == {
            "inputFiles": [{"databaseId": "db1", "assetId": "ast1", "relativeFileKey": "/bag/run1.mcap",
                            "versionId": "v1"}],
            "outputAssetId": "ast1", "outputDatabaseId": "db1", "triggerType": "manual",
            "executionGroupId": cl.compose_execution_group_id("run1"),
            "pipelineExecutionParameters": {
                "system-asset-data-catalog": {"templateId": "system-asset-data-catalog-default"}}}
        assert "templateTags" not in body and "systemExecution" not in body

    @pytest.mark.parametrize("extra", [{"workflowId": "evil"}, {"pipelineId": "evil"}, {"templateId": "evil"},
                                       {"conflictPolicy": "drop"}, {"triggerType": "System-Evil"}])
    def test_ids_never_from_message(self, extra):
        """A message that names one is invalid (never ignored), so it cannot select what runs."""
        with pytest.raises(cl.InvalidLaunchMessage):
            self._event(**extra)

    def test_a_large_slot_count_names_candidates(self):
        event = cl.build_execute_event(
            _message(), workflow_database_id="GLOBAL", workflow_id="w", pipeline_id="p", template_id="t",
            slot_count=100)
        slots = event["systemExecution"]["concurrencySlots"]
        assert slots["count"] == 100 and len(slots["candidates"]) == 16

    def test_abort_and_details_events(self):
        assert cl.build_abort_event("exec1") == {
            "requestContext": {"http": {"method": "DELETE", "path": "/workflows/executions/exec1"}},
            "pathParameters": {"executionId": "exec1"}, "queryStringParameters": {},
            "lambdaCrossCall": {"userName": "SYSTEM_USER"}}
        assert cl.build_execution_details_event("exec1") == {
            "requestContext": {"http": {"method": "GET", "path": "/workflows/executions/exec1/details"}},
            "pathParameters": {"executionId": "exec1"}, "queryStringParameters": {},
            "lambdaCrossCall": {"userName": "SYSTEM_USER"}}
        assert "groupId" not in cl.build_abort_event("exec1")["queryStringParameters"]
