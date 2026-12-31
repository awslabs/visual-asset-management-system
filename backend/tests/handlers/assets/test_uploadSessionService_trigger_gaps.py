# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The session view shows the files an uploadSession trigger did not launch (#2933, O3).

One trigger starts at most a bounded number of runs for one session; the files beyond it are recorded on the session
head. ``GET /uploads/sessions/{uploadId}`` returns ``filesNotLaunchedByTriggers`` when any are recorded: the total,
the workflows the caller may read with their counts, and how many other workflows hold the rest, without naming them.
"""

import os

import pytest
from moto import mock_aws

os.environ.setdefault("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", "test-s3-buckets-table")
os.environ.setdefault("ASSET_UPLOAD_TABLE_NAME", "test-asset-upload-table")

from backend.backend.handlers.assets import uploadSessionService as svc  # noqa: E402
from backend.tests.uploadSessionHarness import ASSET_ID, FakeEnforcer  # noqa: E402

MIB = 1024 * 1024
us = svc.us


@pytest.fixture
def env(monkeypatch):
    from backend.tests.uploadSessionHarness import SessionEnv
    with mock_aws():
        yield SessionEnv(svc, monkeypatch)


def _record(env, sid, claims):
    env.uploads.update_item(Key={"uploadId": sid, "assetId": ASSET_ID},
                            UpdateExpression="SET #c = :claims",
                            ExpressionAttributeNames={"#c": us.TRIGGER_LAUNCHES_ATTRIBUTE},
                            ExpressionAttributeValues={":claims": claims})


def _get(env, sid):
    status, body, _ = env.call("GET", f"/uploads/sessions/{sid}")
    assert status == 200, body
    return body


READABLE = ("db1", "wfReadable")
HIDDEN = ("db2", "wfHidden")


class _WorkflowEnforcer(FakeEnforcer):
    """Allows every workflow but HIDDEN (Tier 2), and the workflow GET route of every workflow."""

    def enforce(self, obj, action):
        if obj.get("object__type") == "workflow":
            FakeEnforcer.checks.append(("workflow", obj.get("workflowId"), action, self.user))
            return (obj.get("databaseId"), obj.get("workflowId")) != HIDDEN and action == "GET"
        return super().enforce(obj, action)


def _overflow(database_id, workflow_id, files):
    return {"filesNotLaunched": files, "recordedAt": "2026-12-25T00:00:00Z",
            "workflowDatabaseId": database_id, "workflowId": workflow_id}


@pytest.mark.unit
class TestTriggerGaps:
    def test_no_field_when_every_trigger_launched_every_file(self, env):
        sid = env.create(partSizeBytes=5 * MIB)
        _record(env, sid, {"abc-0": {"claimedAt": 1, "launchedAt": "x"}})
        assert "filesNotLaunchedByTriggers" not in _get(env, sid)

    def test_readable_workflow_is_named_and_the_other_only_counted(self, env, monkeypatch):
        monkeypatch.setattr(svc, "CasbinEnforcer", _WorkflowEnforcer)
        sid = env.create(partSizeBytes=5 * MIB)
        _record(env, sid, {
            "aaa-0": {"claimedAt": 1, "launchedAt": "x"},
            "aaa-overflow": _overflow(*READABLE, 1200),
            "bbb-overflow": _overflow(*HIDDEN, 300),
        })
        body = _get(env, sid)
        gaps = body["filesNotLaunchedByTriggers"]
        assert gaps == {"totalFiles": 1500, "otherWorkflows": 1,
                        "workflows": [{"databaseId": "db1", "workflowId": "wfReadable", "filesNotLaunched": 1200}]}
        assert "wfHidden" not in str(body) and "db2" not in str(body)

    def test_the_workflow_get_route_must_also_be_allowed(self, env):
        FakeEnforcer.deny_api_paths = {"/database/db1/workflows/wfReadable"}
        sid = env.create(partSizeBytes=5 * MIB)
        _record(env, sid, {"aaa-overflow": _overflow(*READABLE, 7)})
        assert _get(env, sid)["filesNotLaunchedByTriggers"] == {"totalFiles": 7, "workflows": [],
                                                                "otherWorkflows": 1}

    def test_a_record_without_workflow_ids_is_counted_not_named(self, env):
        sid = env.create(partSizeBytes=5 * MIB)
        _record(env, sid, {"aaa-overflow": {"filesNotLaunched": 4, "recordedAt": "x"}})
        assert _get(env, sid)["filesNotLaunchedByTriggers"] == {"totalFiles": 4, "workflows": [],
                                                                "otherWorkflows": 1}

    def test_a_failing_check_counts_the_workflow(self, env, monkeypatch):
        class Broken(FakeEnforcer):
            def enforce(self, obj, action):
                if obj.get("object__type") == "workflow":
                    raise RuntimeError("policy load failed")
                return super().enforce(obj, action)
        monkeypatch.setattr(svc, "CasbinEnforcer", Broken)
        sid = env.create(partSizeBytes=5 * MIB)
        _record(env, sid, {"aaa-overflow": _overflow(*READABLE, 2)})
        assert _get(env, sid)["filesNotLaunchedByTriggers"]["workflows"] == []

    def test_the_session_list_does_not_carry_it(self, env):
        sid = env.create(partSizeBytes=5 * MIB)
        _record(env, sid, {"aaa-overflow": _overflow(*READABLE, 2)})
        status, body, _ = env.call("GET", "/uploads/sessions")
        assert status == 200, body
        rows = body.get("sessions") or body.get("Items") or []
        assert rows and all("filesNotLaunchedByTriggers" not in row for row in rows)

    def test_trigger_gaps_reads_only_overflow_records_with_a_count(self):
        head = {us.TRIGGER_LAUNCHES_ATTRIBUTE: {
            "k-0": {"claimedAt": 1},
            "k-overflow": {"filesNotLaunched": 0},
            "m-overflow": {"filesNotLaunched": 3, "workflowDatabaseId": "d", "workflowId": "w"},
            "n-overflow": "not a record",
        }}
        assert us.trigger_gaps(head) == [{"workflowDatabaseId": "d", "workflowId": "w", "filesNotLaunched": 3}]
        assert us.trigger_gaps({}) == []
