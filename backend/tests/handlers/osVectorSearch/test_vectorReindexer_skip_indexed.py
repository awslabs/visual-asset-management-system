# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""vectorReindexer `skipIndexed` (#2165): a repeat enqueue leaves out the files a first run finished.

A file counts as indexed when its CURRENT S3 version has a whole-file vector item written by this
deployment's embedding model. A file with no item, an item of another version, or an item written by
another model is enqueued again, so a first run that failed for some files is finished by the second and
a changed embedding model re-analyzes everything. Without the flag nothing is skipped.
"""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from tests.handlers.osVectorSearch.vectorsearch_support import FakeVectorStore, load_handler, seeded_item

MODEL = "amazon.titan-embed-text-v2:0"


def _context(remaining_ms=600000):
    context = MagicMock()
    context.get_remaining_time_in_millis.return_value = remaining_ms
    return context


def _ref(asset_id, relative_file_key, database_id="db1"):
    return SimpleNamespace(database_id=database_id, asset_id=asset_id, relative_file_key=relative_file_key,
                           bucket_name="assets", base_assets_prefix="prefix-a/",
                           s3_key=f"prefix-a/{asset_id}{relative_file_key}", bucket_id="bucket-guid")


def _bodies(sqs_client):
    return [json.loads(entry["MessageBody"])
            for call in sqs_client.send_message_batch.call_args_list
            for entry in call.kwargs["Entries"]]


def _item(reindexer, asset_id, path, version, model=MODEL):
    key = reindexer.build_vector_file_version_key(path, version)
    return seeded_item(f"db1:{asset_id}", key, version, embedding_model_id=model)


@pytest.fixture
def reindexer():
    m = load_handler("vectorReindexer")
    m.lambda_client = MagicMock()
    m.sqs_client = MagicMock()
    m.sqs_client.send_message_batch.return_value = {"Successful": [], "Failed": []}
    m.workflow_storage_table_v2 = MagicMock()
    m.workflow_storage_table_v2.get_item.return_value = {"Item": {
        "databaseId": "GLOBAL", "workflowId": "system-genai-metadata",
        "specifiedPipelines": [{"pipelineDatabaseId": "GLOBAL", "pipelineId": "system-genai-metadata"}],
        "systemConfig": {"inputFileFilters": {"allow": ["*.glb"], "exclude": []}}}}
    m.pipeline_storage_table_v2 = MagicMock()
    m.pipeline_storage_table_v2.get_item.return_value = {"Item": {"systemConfig": {}}}
    m.enumerate_latest_live_files = MagicMock(return_value=(
        [_ref("a1", "/done.glb"), _ref("a2", "/never.glb"), _ref("a3", "/old-model.glb"),
         _ref("a4", "/new-version.glb")], None))
    # The current version of each file: an unversioned bucket answers none (stored as "null").
    versions = {"prefix-a/a1/done.glb": "v1", "prefix-a/a2/never.glb": "v1",
                "prefix-a/a3/old-model.glb": "v1", "prefix-a/a4/new-version.glb": "v2"}
    m.s3_client = MagicMock()
    m.s3_client.head_object.side_effect = lambda Bucket, Key: {"VersionId": versions[Key]}
    m.vector_store = FakeVectorStore(seed=[
        _item(m, "a1", "/done.glb", "v1"),
        _item(m, "a3", "/old-model.glb", "v1", model="some-other-model"),
        _item(m, "a4", "/new-version.glb", "v1"),
    ])
    return m


@pytest.mark.unit
class TestSkipIndexed:
    def test_only_files_without_a_current_model_vector_are_enqueued(self, reindexer):
        body = json.loads(reindexer.lambda_handler({"operation": "enqueue", "skipIndexed": True}, _context())["body"])
        assert sorted(m["assetId"] for m in _bodies(reindexer.sqs_client)) == ["a2", "a3", "a4"]
        assert body["enqueued"] == 3 and body["skipped"] == 1

    def test_without_the_flag_every_file_is_enqueued_and_nothing_is_read(self, reindexer):
        body = json.loads(reindexer.lambda_handler({"operation": "enqueue"}, _context())["body"])
        assert body["enqueued"] == 4 and "skipped" not in body
        reindexer.s3_client.head_object.assert_not_called()
        assert reindexer.vector_store.calls == []

    def test_the_comparison_names_the_deployments_embedding_model(self, reindexer):
        reindexer.lambda_handler({"operation": "enqueue", "skipIndexed": True}, _context())
        models = {call[3] for call in reindexer.vector_store.calls if call[0] == "item_exists_for_model"}
        assert models == {MODEL}

    def test_a_dry_run_counts_the_skipped_files_and_sends_nothing(self, reindexer):
        body = json.loads(reindexer.lambda_handler(
            {"operation": "enqueue", "skipIndexed": True, "dryRun": True}, _context())["body"])
        reindexer.sqs_client.send_message_batch.assert_not_called()
        assert body["enqueued"] == 3 and body["skipped"] == 1

    def test_a_second_run_after_the_first_finished_everything_enqueues_nothing(self, reindexer):
        # The first run's workflow executions wrote an item of the current version for every file.
        reindexer.vector_store = FakeVectorStore(seed=[
            _item(reindexer, "a1", "/done.glb", "v1"), _item(reindexer, "a2", "/never.glb", "v1"),
            _item(reindexer, "a3", "/old-model.glb", "v1"), _item(reindexer, "a4", "/new-version.glb", "v2")])
        body = json.loads(reindexer.lambda_handler(
            {"operation": "enqueue", "skipIndexed": True, "dryRun": True}, _context())["body"])
        assert body["enqueued"] == 0 and body["skipped"] == 4

    def test_a_file_whose_check_fails_is_enqueued_not_skipped(self, reindexer):
        reindexer.s3_client.head_object.side_effect = RuntimeError("denied")
        body = json.loads(reindexer.lambda_handler({"operation": "enqueue", "skipIndexed": True}, _context())["body"])
        assert body["enqueued"] == 4 and body["skipped"] == 0

    def test_an_unversioned_bucket_matches_the_null_version_item(self, reindexer):
        reindexer.s3_client.head_object.side_effect = lambda Bucket, Key: {}
        reindexer.vector_store = FakeVectorStore(seed=[_item(reindexer, "a1", "/done.glb", "null")])
        body = json.loads(reindexer.lambda_handler({"operation": "enqueue", "skipIndexed": True}, _context())["body"])
        assert body["skipped"] == 1 and body["enqueued"] == 3

    def test_limit_counts_only_the_files_that_are_enqueued(self, reindexer):
        body = json.loads(reindexer.lambda_handler(
            {"operation": "enqueue", "skipIndexed": True, "limit": 2}, _context())["body"])
        assert body["enqueued"] == 2 and body["skipped"] == 1

    def test_the_flag_travels_in_the_continuation(self, reindexer):
        reindexer.enumerate_latest_live_files.return_value = ([_ref("a2", "/never.glb")], "token")
        reindexer.lambda_handler({"operation": "enqueue", "skipIndexed": True}, _context())
        payload = json.loads(reindexer.lambda_client.invoke.call_args.kwargs["Payload"])
        assert payload["skipIndexed"] is True and payload["continuation"]["skipped"] == 0

    @pytest.mark.parametrize("payload, fragment", [
        ({"operation": "enqueue", "skipIndexed": "yes"}, "skipIndexed must be a boolean"),
        ({"operation": "both", "skipIndexed": True}, "skipIndexed applies to operation 'enqueue' only"),
        ({"operation": "clear", "skipIndexed": True}, "skipIndexed applies to operation 'enqueue' only"),
    ])
    def test_invalid_use_is_refused_before_any_work(self, reindexer, payload, fragment):
        response = reindexer.lambda_handler(payload, _context())
        assert response["statusCode"] == 400 and fragment in json.loads(response["body"])["error"]
        reindexer.sqs_client.send_message_batch.assert_not_called()


@pytest.mark.unit
def test_skip_indexed_is_refused_while_vector_search_is_off(monkeypatch):
    monkeypatch.setenv("VECTOR_SEARCH_ENABLED", "false")
    m = load_handler("vectorReindexer")
    m.sqs_client = MagicMock()
    response = m.lambda_handler({"operation": "enqueue", "skipIndexed": True}, _context())
    assert response["statusCode"] == 400 and "no file has a vector to skip" in json.loads(response["body"])["error"]
    m.sqs_client.send_message_batch.assert_not_called()
