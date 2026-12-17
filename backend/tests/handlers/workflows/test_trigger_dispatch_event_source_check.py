# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The fileUpload dispatcher drops a buffered EventBridge envelope the standing rule did not deliver:
its source must sit under this deployment's event-source prefix and its account must be the
dispatcher's own."""

import json
import os
import sys
import types
from unittest.mock import patch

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

PREFIX = "vams.dep1"
ACCOUNT = "111122223333"
DETAIL = {"bucket": {"name": "b1"}, "object": {"key": "a1/x.glb"}}


def _event(source, account=ACCOUNT, **extra):
    envelope = {"source": source, "account": account, "detail-type": "asset.file.uploaded",
                "detail": DETAIL, **extra}
    return {"Records": [{"body": json.dumps(envelope)}]}


@pytest.fixture(autouse=True)
def _configured():
    with patch.object(wd, "_event_source_prefix", PREFIX), patch.object(wd, "_own_account_id", ACCOUNT):
        yield


def _objects(event):
    return list(wd._iter_stamped_uploaded_objects(event))


@pytest.mark.unit
class TestEnvelopeSourceCheck:
    def test_the_rules_own_envelope_is_accepted(self):
        """Positive control: the refusals below only mean something if this yields the object."""
        assert [o[:2] for o in _objects(_event(PREFIX + ".trigger.fileUpload"))] == [("b1", "a1/x.glb")]

    def test_a_foreign_source_is_dropped(self):
        assert _objects(_event("vams.other.trigger.fileUpload")) == []
        assert _objects(_event("custom.app")) == []

    def test_a_prefix_lookalike_is_dropped(self):
        assert _objects(_event(PREFIX + "x.trigger.fileUpload")) == []

    def test_a_foreign_account_is_dropped(self):
        assert _objects(_event(PREFIX + ".trigger.fileUpload", account="999988887777")) == []

    def test_a_missing_source_or_account_is_dropped(self):
        body = {"detail": DETAIL}
        assert _objects({"Records": [{"body": json.dumps(body)}]}) == []
        assert _objects(_event(PREFIX + ".trigger.fileUpload", account=None)) == []

    def test_a_direct_invocation_is_checked_too(self):
        assert _objects({"source": "custom.app", "account": ACCOUNT, "detail": DETAIL}) == []
        assert len(_objects({"source": PREFIX + ".trigger.fileUpload", "account": ACCOUNT,
                             "detail": DETAIL})) == 1

    def test_without_a_configured_prefix_the_check_is_off(self):
        with patch.object(wd, "_event_source_prefix", ""):
            assert len(_objects({"Records": [{"body": json.dumps({"detail": DETAIL})}]})) == 1


@pytest.mark.unit
class TestAccountFromContext:
    def test_the_account_comes_from_the_invoked_function_arn(self):
        ctx = types.SimpleNamespace(
            invoked_function_arn=f"arn:aws:lambda:us-east-1:{ACCOUNT}:function:dispatch")
        with patch.object(wd, "_own_account_id", ""), \
             patch.object(wd, "_list_fileupload_triggers", return_value=[{"x": 1}]), \
             patch.object(wd, "_resolve_asset_relative_key", return_value=("db1", "a1", "/x.glb", "", "")), \
             patch.object(wd, "_launch_matching_triggers", return_value=1) as dispatch:
            wd.lambda_handler(_event(PREFIX + ".trigger.fileUpload", account="999988887777"), ctx)
            assert dispatch.call_count == 0
            wd.lambda_handler(_event(PREFIX + ".trigger.fileUpload"), ctx)
            assert dispatch.call_count == 1
