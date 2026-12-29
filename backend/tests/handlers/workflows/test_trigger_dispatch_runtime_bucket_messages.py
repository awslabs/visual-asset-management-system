# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The fileUpload trigger dispatcher reads a run-time registered bucket's `asset.file.uploaded` detail
exactly as a configured bucket's, and logs and counts a body it cannot read (#1735).

Bucket sync builds the detail from the S3 records it already unwrapped, so it has one shape on both
ingest paths. The details are the ones bucket sync publishes for one object of one registration on each
path (`tests/handlers/indexing/runtimeBucketMessages.py`), buffered as the standing rule delivers them;
the dispatcher's own handler reads them, with the trigger listing, the attribution and the launch
stubbed.
"""

import copy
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
from tests.handlers.indexing.runtimeBucketMessages import (  # noqa: E402
    UNREADABLE_KEY,
    UNREADABLE_VALUE,
    bucket_sync_messages,
    from_bus,
    unreadable_counts,
    without_origin,
)

CONSUMER = "workflowTriggerDispatch"
PREFIX = "vams"
CONTEXT = MagicMock(invoked_function_arn="arn:aws:lambda:us-east-1:123456789012:function:dispatch")


@pytest.fixture
def messages():
    return bucket_sync_messages("created")


def _run(*records):
    """([resolver arguments] per uploaded object, handler response, logger stand-in) for one batch."""
    handed = []

    def resolve(bucket_name, s3_key, version_id="", binding=None, registration_bucket_id=""):
        handed.append(copy.deepcopy((bucket_name, s3_key, version_id, binding, registration_bucket_id)))
        return ("db1", "a1", "/x.glb", "", "")

    log = MagicMock()
    with patch.object(wd, "_event_source_prefix", PREFIX), \
            patch.object(wd, "_list_fileupload_triggers", return_value=[{"workflowId": "w1"}]), \
            patch.object(wd, "_resolve_asset_relative_key", side_effect=resolve), \
            patch.object(wd, "_launch_matching_triggers", return_value=1), \
            patch.object(wd, "logger", log):
        response = wd.lambda_handler({"Records": list(records)}, CONTEXT)
    return handed, response, log


def _logged(log):
    return "\n".join(repr(call) for call in log.mock_calls)


@pytest.mark.unit
class TestARuntimeBucketUploadTriggersAsAConfiguredOne:
    def test_the_resolver_gets_the_same_object(self, messages):
        [configured] = messages["configured"]["bus"]
        [runtime] = messages["runtime"]["bus"]
        configured_handed, configured_response, _ = _run(from_bus(configured))
        runtime_handed, runtime_response, _ = _run(from_bus(runtime))
        assert len(configured_handed) == 1  # control: the configured upload is resolved
        assert without_origin(runtime_handed) == without_origin(configured_handed)
        assert runtime_response == configured_response


@pytest.mark.unit
class TestABodyItCannotReadIsLoggedOnceAndCounted:
    def test_the_body_is_logged_with_its_shape_and_counted(self, messages, capsys):
        [readable] = messages["configured"]["bus"]
        bad = {"messageId": "bad", "eventSource": "aws:sqs",
               "body": '{"unexpectedField": "%s", "objectKey": "%s"}' % (UNREADABLE_VALUE, UNREADABLE_KEY)}
        handed, response, log = _run(bad, from_bus(readable, "good"))
        warnings = [call for call in log.warning.call_args_list if CONSUMER in str(call)]
        assert len(warnings) == 1
        assert "objectKey" in str(warnings[0]) and "unexpectedField" in str(warnings[0])
        assert UNREADABLE_VALUE not in _logged(log) and UNREADABLE_KEY not in _logged(log)
        assert unreadable_counts(capsys.readouterr().out, CONSUMER) == [1]
        # Control: the readable upload of the same batch is dispatched; the unreadable one is not retried.
        assert len(handed) == 1 and response.get("batchItemFailures", []) == []

    def test_a_body_that_is_not_json_is_logged_and_counted(self, capsys):
        _, _, log = _run({"messageId": "x", "eventSource": "aws:sqs", "body": "not json"})
        warnings = [call for call in log.warning.call_args_list if CONSUMER in str(call)]
        assert len(warnings) == 1 and "not JSON" in str(warnings[0])
        assert unreadable_counts(capsys.readouterr().out, CONSUMER) == [1]

    def test_control_a_refused_envelope_is_logged_for_its_source_and_not_counted(self, messages, capsys):
        [readable] = messages["configured"]["bus"]
        _, _, log = _run(from_bus(readable, "foreign", source="custom.app.trigger.fileUpload"))
        assert any("source" in str(call) for call in log.warning.call_args_list)
        assert unreadable_counts(capsys.readouterr().out, CONSUMER) == []

    def test_control_a_readable_batch_writes_no_count(self, messages, capsys):
        [readable] = messages["runtime"]["bus"]
        _run(from_bus(readable))
        assert unreadable_counts(capsys.readouterr().out, CONSUMER) == []
