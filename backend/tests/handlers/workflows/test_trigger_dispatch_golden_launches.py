# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Golden test: the fileUpload dispatcher launches exactly what it launched before dispatch metrics.

One mixed batch (matches, filter misses, an archived and a missing workflow, a lock-refused launch, a
failing launch, a skipped key and an unattributed object) runs through the real handler with the
executeWorkflowV2 Invoke answered per workflow. The execute invocations the handler makes, in order, are
pinned as a literal list, so a metrics change that alters when or what the dispatcher launches fails here.
The same file runs unchanged against the release before the metrics were added.
"""

import json
import os
import sys
import types
from unittest.mock import MagicMock, patch

import pytest

os.environ.setdefault("WORKFLOW_TRIGGERS_STORAGE_TABLE_NAME", "t-triggers")
os.environ.setdefault("ASSET_STORAGE_TABLE_NAME", "t-assets")
os.environ.setdefault("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", "t-buckets")
os.environ.setdefault("EXECUTE_WORKFLOW_V2_LAMBDA_FUNCTION_NAME", "t-execv2")

if "common.workflows.stepfunctions_builder" not in sys.modules:
    _stub = types.ModuleType("common.workflows.stepfunctions_builder")
    _stub.get_task_builder = lambda *a, **k: None
    sys.modules["common.workflows.stepfunctions_builder"] = _stub

from backend.backend.handlers.workflows.sfn import workflowTriggerDispatch as wd  # noqa: E402
from backend.backend.common.workflows import executionLocks as el  # noqa: E402

DMOD = "backend.backend.handlers.workflows.sfn.workflowTriggerDispatch"


def _trigger(workflow_id, allow, database_id="GLOBAL"):
    return {"triggerType": "fileUpload", "triggerBaseType": "fileUpload",
            "workflowDatabaseId": database_id, "workflowId": workflow_id, "enabled": True,
            "triggerConfig": {"inputFileFilters": {"allow": allow}, "defaultTemplateIds": {}}}


TRIGGERS = [
    _trigger("wfGlb", [".glb"]),
    _trigger("wfAny", []),
    _trigger("wfArchived", [".glb"]),
    _trigger("wfMissing", [".glb"]),
    _trigger("wfLocked", [".e57"]),
    _trigger("wfBroken", [".e57"]),
]

WORKFLOW_ROWS = {
    "wfGlb": {"enabled": True, "systemConfig": {"inputFileArity": "one"}},
    "wfAny": {"enabled": True, "systemConfig": {"inputFileArity": "one"}},
    "wfArchived": {"enabled": False, "archived": True, "systemConfig": {}},
    "wfMissing": None,
    "wfLocked": {"enabled": True, "systemConfig": {"inputFileArity": "one"}},
    "wfBroken": {"enabled": True, "systemConfig": {"inputFileArity": "one"}},
}

RESOLVED_BY_KEY = {
    "p/a1/model.glb": ("db1", "a1", "/model.glb", "", ""),
    "p/a1/scan.e57": ("db1", "a1", "/scan.e57", "", ""),
    "p/a2/notes.txt": ("db1", "a2", "/notes.txt", "", ""),
}

LOCK_MESSAGE = sorted(set(el.LOCK_CONFLICT_MESSAGE_BY_SCOPE.values()) | {el.LOCK_CONFLICT_MESSAGE})[0]


def _answer(status, message="x"):
    payload = MagicMock()
    payload.read.return_value = json.dumps(
        {"statusCode": status, "body": json.dumps({"message": message})}).encode("utf-8")
    return {"Payload": payload}


def _lambda_invoke(**kwargs):
    event = json.loads(kwargs["Payload"].decode("utf-8"))
    workflow_id = event["pathParameters"]["workflowId"]
    if workflow_id == "wfLocked":
        return _answer(400, LOCK_MESSAGE)
    if workflow_id == "wfBroken":
        return _answer(500, "boom")
    return _answer(200, "ok")


def _event():
    keys = ["p/a1/model.glb", "p/a1/scan.e57", "p/a2/notes.txt", "p/gone/other.glb", "folder/"]
    return {"Records": [
        {"messageId": f"m{i}", "body": json.dumps({"detail": {"Records": [
            {"s3": {"bucket": {"name": "b1"}, "object": {"key": key, "versionId": f"v{i}"}}}]}})}
        for i, key in enumerate(keys)]}


def _resolve(bucket, key, version_id="", binding=None, registration_bucket_id=""):
    return RESOLVED_BY_KEY.get(key)


def _run():
    wd._workflow_row_cache.clear()

    def get_item(Key):
        row = WORKFLOW_ROWS[Key["workflowId"]]
        return {"Item": row} if row is not None else {}

    invoke = MagicMock(side_effect=_lambda_invoke)
    with patch.object(wd, "_event_source_prefix", ""), \
         patch(f"{DMOD}._list_fileupload_triggers", return_value=TRIGGERS), \
         patch(f"{DMOD}._resolve_asset_relative_key", side_effect=_resolve), \
         patch.object(wd.workflow_storage_table_v2, "get_item", side_effect=get_item), \
         patch.object(wd.lambda_client, "invoke", invoke):
        response = wd.lambda_handler(_event(), MagicMock())
    launches = []
    for call in invoke.call_args_list:
        event = json.loads(call.kwargs["Payload"].decode("utf-8"))
        launches.append((event["pathParameters"]["workflowId"], json.loads(event["body"])))
    return response, launches


def _body(asset_id, key, version_id):
    return {
        "triggerType": "fileUpload",
        "inputFiles": [{"databaseId": "db1", "assetId": asset_id, "relativeFileKey": key,
                        "versionId": version_id}],
        "outputAssetId": asset_id,
        "outputDatabaseId": "db1",
        "pipelineExecutionParameters": {},
    }


@pytest.mark.unit
class TestGoldenLaunches:
    def test_the_mixed_batch_launches_what_it_launched_before(self):
        response, launches = _run()
        assert response["statusCode"] == 200
        assert json.loads(response["body"]) == {
            "message": "File-upload triggers dispatched", "filesProcessed": 5, "workflowsLaunched": 4}
        assert response["batchItemFailures"] == []
        names = [(workflow_id) for workflow_id, _ in launches]
        # model.glb: wfGlb + wfAny launch; wfArchived and wfMissing never reach an Invoke.
        # scan.e57: wfAny launches, wfLocked is refused, wfBroken fails. notes.txt: wfAny launches.
        assert names == ["wfGlb", "wfAny", "wfAny", "wfLocked", "wfBroken", "wfAny"]
        # every launch body, in order: file, asset and version of the upload that fired it
        assert [body for _, body in launches] == [
            _body("a1", "/model.glb", "v0"),  # wfGlb
            _body("a1", "/model.glb", "v0"),  # wfAny
            _body("a1", "/scan.e57", "v1"),  # wfAny
            _body("a1", "/scan.e57", "v1"),  # wfLocked (refused by its lock)
            _body("a1", "/scan.e57", "v1"),  # wfBroken (the execute handler answered 500)
            _body("a2", "/notes.txt", "v2"),  # wfAny
        ]
