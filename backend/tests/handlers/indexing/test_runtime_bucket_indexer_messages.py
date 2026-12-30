# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A run-time registered bucket's file changes reach every consumer of the indexer messages exactly as a
configured bucket's do (#1735).

A run-time registered bucket reports its changes through Amazon EventBridge, so its event reaches bucket
sync as the SQS body itself, where a configured bucket's arrives as the S3 event notification inside the
SNS `Notification` of the bucket's topic. Bucket sync forwards each SQS record it received to the file
indexer topic, so the two would differ there unless bucket sync rewrote the run-time body into the
configured one, which it does (`common/s3EventBridge.normalize_sqs_event`). The search, vector, Garnet and
Physna file indexers and the compliance trigger read the file indexer topic; the workflow trigger
dispatcher reads the orchestration bus's `asset.file.uploaded` detail, which bucket sync builds from the
records it already unwrapped. Each consumer has a parity test of its own handler beside its other tests
(the add-ons' in the add-on folders); the inventory test below fails when a subscriber of either is added
without one.

The messages are what bucket sync publishes when it runs over the same object of the same registration on
each path (`runtimeBucketMessages.bucket_sync_messages`).
"""

import json
import pathlib
import re

import pytest

from common import s3EventBridge as eb
from tests.handlers.indexing.runtimeBucketMessages import (
    ASSET_ID,
    BUCKET,
    CHANGES,
    DATABASE_ID,
    KEY,
    REGISTRATION_ID,
    bucket_sync_messages,
    bucket_sync_world,
    s3_notification_record,
    without_origin,
)

REPO = pathlib.Path(__file__).resolve().parents[4]
BACKEND_TESTS = REPO / "backend" / "tests"

# Each subscriber of the file indexer topic (the CDK file that subscribes its queue) and the parity test of
# the handler that reads the queue.
FILE_INDEXER_TOPIC_SUBSCRIBERS = {
    "infra/lib/nestedStacks/searchAndIndexing/searchBuilder-nestedStack.ts":
        "handlers/osSemanticSearch/test_osFileIndexer_runtime_bucket_messages.py",
    "infra/lib/nestedStacks/searchAndIndexing/constructs/vectorIndexing-construct.ts":
        "handlers/osVectorSearch/test_vectorIndexer_runtime_bucket_messages.py",
    "infra/lib/lambdaBuilder/complianceFunctions.ts":
        "handlers/compliance/test_complianceTrigger_runtime_bucket_messages.py",
    "infra/lib/nestedStacks/addon/assetDataCatalog/assetDataCatalogBuilder-nestedStack.ts":
        "handlers/addon/assetDataCatalog/test_assetDataCatalogFileSync_runtime_bucket_messages.py",
    "infra/lib/nestedStacks/addon/garnetFramework/garnetFrameworkBuilder-nestedStack.ts":
        "handlers/addon/garnetFramework/test_garnetDataIndexFile_runtime_bucket_messages.py",
    "infra/lib/nestedStacks/addon/physna/physnaSyncBuilder-nestedStack.ts":
        "handlers/addon/physna/test_physnaFileSync_runtime_bucket_messages.py",
}
# Each rule on the orchestration bus for `asset.file.uploaded` and the parity test of its target.
FILE_UPLOADED_RULES = {
    "infra/lib/lambdaBuilder/workflowFunctions.ts":
        "handlers/workflows/test_trigger_dispatch_runtime_bucket_messages.py",
}


def _infra_files_matching(pattern):
    return sorted(str(path.relative_to(REPO)) for path in (REPO / "infra" / "lib").rglob("*.ts")
                  if re.search(pattern, path.read_text(encoding="utf-8")))


@pytest.fixture
def messages():
    return {change: bucket_sync_messages(change) for change in CHANGES}


@pytest.mark.unit
class TestBucketSyncForwardsTheConfiguredEnvelope:
    @pytest.mark.parametrize("change", CHANGES)
    def test_control_the_configured_bucket_change_is_forwarded_once(self, messages, change):
        [message] = messages[change]["configured"]["file_indexer"]
        published = json.loads(message)
        assert (published["ASSET_BUCKET_NAME"], published["ASSET_BUCKET_ID"]) == (BUCKET, REGISTRATION_ID)
        [sqs_record] = published["Records"]
        body = json.loads(sqs_record["body"])
        assert body["Type"] == "Notification"
        [record] = json.loads(body["Message"])["Records"]
        assert record["s3"]["object"]["key"] == s3_notification_record(change)["s3"]["object"]["key"]
        assert record["vamsBinding"]["bucketId"] == REGISTRATION_ID

    @pytest.mark.parametrize("change", CHANGES)
    def test_the_runtime_bucket_message_is_the_configured_message(self, messages, change):
        # Field for field, nested JSON text included; only the record's origin marker tells them apart.
        [configured] = messages[change]["configured"]["file_indexer"]
        [runtime] = messages[change]["runtime"]["file_indexer"]
        assert without_origin(runtime) == without_origin(configured)

    @pytest.mark.parametrize("change", CHANGES)
    def test_the_runtime_bucket_body_is_the_bucket_topic_notification(self, messages, change):
        [runtime] = messages[change]["runtime"]["file_indexer"]
        [sqs_record] = json.loads(runtime)["Records"]
        body = json.loads(sqs_record["body"])
        assert sorted(body) == ["Message", "Type"] and body["Type"] == "Notification"
        [record] = json.loads(body["Message"])["Records"]
        # It is the run-time path's record: built from the EventBridge event.
        assert record[eb.RECORD_ORIGIN_FIELD] == eb.RECORD_ORIGIN_EVENTBRIDGE
        assert record["eventName"] == ("ObjectCreated:Put" if change == "created"
                                       else "ObjectRemoved:DeleteMarkerCreated")

    def test_control_the_bus_detail_is_the_same_on_both_paths(self, messages):
        [configured] = messages["created"]["configured"]["bus"]
        [runtime] = messages["created"]["runtime"]["bus"]
        assert without_origin(runtime) == without_origin(configured)
        [record] = json.loads(runtime)["Records"]
        assert (record["vamsBinding"]["databaseId"], record["vamsBinding"]["assetId"]) == (DATABASE_ID, ASSET_ID)

    def test_control_a_folder_import_page_uses_the_same_envelope(self):
        with bucket_sync_world() as (m, _, _):
            record = s3_notification_record("created")
            m._send_import_page([record])
            [call] = m.sqs_client.send_message.call_args_list
        assert json.loads(call.kwargs["MessageBody"]) == {"Type": "Notification",
                                                          "Message": json.dumps({"Records": [record]})}


@pytest.mark.unit
class TestEveryConsumerHasAParityTest:
    def test_every_subscriber_of_the_file_indexer_topic(self):
        assert _infra_files_matching(r"fileIndexerSnsTopic\.addSubscription\(") == sorted(
            FILE_INDEXER_TOPIC_SUBSCRIBERS)
        for test in FILE_INDEXER_TOPIC_SUBSCRIBERS.values():
            assert (BACKEND_TESTS / test).is_file(), test

    def test_every_rule_on_the_file_uploaded_event(self):
        assert _infra_files_matching(r"detailType:\s*\[\s*\"asset\.file\.uploaded\"") == sorted(FILE_UPLOADED_RULES)
        for test in FILE_UPLOADED_RULES.values():
            assert (BACKEND_TESTS / test).is_file(), test

    def test_the_object_key_needs_encoding_so_the_parity_covers_it(self):
        assert s3_notification_record("created")["s3"]["object"]["key"] != KEY
