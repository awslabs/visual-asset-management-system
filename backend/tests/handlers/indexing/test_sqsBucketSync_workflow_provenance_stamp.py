# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Bucket sync keeps a workflow's provenance stamp on a direct write: it never copies or rewrites the
object, and the version's history row names the workflow. An unstamped write reads `direct`."""

from unittest.mock import MagicMock

import pytest

from backend.backend.common.workflows.workflowProvenance import build_workflow_provenance_metadata
from tests.handlers.indexing.test_sqsBucketSync_location_attribution import (  # noqa: F401
    _history_rows,
    _restore_module_attrs,
    _record,
    _row,
    _sqs,
    _wire,
)
from tests.handlers.indexing.test_sqsBucketSync_no_copy_tags import _object_writes
from tests.handlers.indexing.test_sqsBucketSync_recreation_guard import _load

STAMP = build_workflow_provenance_metadata("db1", "a1", "SYSTEM_USER", "wf-cat", "E1")
KEY = "a1/catalog/schema.json"


@pytest.fixture(autouse=True)
def _restore(_restore_module_attrs):  # noqa: F811
    yield


def _sync(metadata):
    m = _load()
    _wire(m, live=_row())
    m.s3_client.head_object.side_effect = None
    m.s3_client.head_object.return_value = {
        "VersionId": "v1", "Metadata": dict(metadata), "LastModified": None, "ETag": '"etag-1"',
        "ContentLength": 12}
    response = m.lambda_handler_created({"Records": [_sqs("msg-1", _record(KEY, "v1"))]}, MagicMock())
    return m, response


@pytest.mark.unit
class TestBucketSyncKeepsTheStamp:
    @pytest.mark.parametrize("metadata", [STAMP, {}], ids=["stamped", "unstamped"])
    def test_neither_a_stamped_write_nor_an_unstamped_control_is_copied_or_rewritten(self, metadata):
        m, response = _sync(metadata)
        assert response["batchItemFailures"] == []
        assert _object_writes(m) == []
        assert not hasattr(m, "s3_resource")

    def test_the_unstamped_control_is_recorded_as_direct_and_keeps_its_metadata(self):
        m, _response = _sync({})
        [row] = _history_rows(m)
        assert row["changeSource"] == "direct"
        for name in ("changeWorkflowId", "changeWorkflowExecutionId", "changeUserId"):
            assert name not in row
        assert _object_writes(m) == []

    def test_the_stamped_write_is_recorded_under_its_workflow(self):
        m, _response = _sync(STAMP)
        [row] = _history_rows(m)
        assert row["changeSource"] == "workflowExecution"
        assert row["changeWorkflowId"] == "wf-cat"
        assert row["changeWorkflowExecutionId"] == "E1"
        assert row["changeUserId"] == "SYSTEM_USER"

    def test_the_history_row_names_the_workflow(self):
        m = _load()
        row = m.build_history_record("db1", "a1", "/catalog/schema.json", "v1", dict(STAMP), "")
        assert row["changeSource"] == "workflowExecution"
        assert row["changeWorkflowId"] == "wf-cat"
        assert row["changeWorkflowExecutionId"] == "E1"
        assert row["changeUserId"] == "SYSTEM_USER"
        plain = m.build_history_record("db1", "a1", "/catalog/schema.json", "v1", {}, "")
        assert plain["changeSource"] == "direct"
        assert "changeWorkflowId" not in plain
