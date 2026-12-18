# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Catalog-state records against moto's DynamoDB: the table keys, the commit lease and the pending whole-asset
run, including the conditional write races."""

import json
import os
from datetime import datetime, timezone
from unittest.mock import MagicMock

import boto3
import pytest
from moto import mock_aws

from backend.backend.handlers.addon.assetDataCatalog import catalogLaunch as cl
from backend.backend.handlers.addon.assetDataCatalog import dataCatalogState as st

pytestmark = pytest.mark.unit

REGION = os.environ.get("AWS_DEFAULT_REGION", "us-east-1")
DB, ASSET = "db1", "a1"
T = 1_800_000_000
NOW_ISO = "2026-12-11T10:00:00Z"
QUEUE_URL = "https://sqs.us-east-1.amazonaws.com/123456789012/launcher"


def _create_table(name="t-catalog-state"):
    # The shape storageBuilder-nestedStack.ts deploys: the key pair and both sparse GSIs.
    ddb = boto3.resource("dynamodb", region_name=REGION)
    table = ddb.create_table(
        TableName=name,
        BillingMode="PAY_PER_REQUEST",
        KeySchema=[{"AttributeName": "databaseId:assetId", "KeyType": "HASH"},
                   {"AttributeName": "recordKey", "KeyType": "RANGE"}],
        AttributeDefinitions=[{"AttributeName": "databaseId:assetId", "AttributeType": "S"},
                              {"AttributeName": "recordKey", "AttributeType": "S"},
                              {"AttributeName": "catalogedDatabaseId", "AttributeType": "S"},
                              {"AttributeName": "assetId", "AttributeType": "S"},
                              {"AttributeName": "allListPartition", "AttributeType": "S"},
                              {"AttributeName": "dateModified", "AttributeType": "S"}],
        GlobalSecondaryIndexes=[
            {"IndexName": "CatalogedAssetsByDatabaseGSI",
             "KeySchema": [{"AttributeName": "catalogedDatabaseId", "KeyType": "HASH"},
                           {"AttributeName": "assetId", "KeyType": "RANGE"}],
             "Projection": {"ProjectionType": "ALL"}},
            {"IndexName": "CatalogedAssetsGSI",
             "KeySchema": [{"AttributeName": "allListPartition", "KeyType": "HASH"},
                           {"AttributeName": "dateModified", "KeyType": "RANGE"}],
             "Projection": {"ProjectionType": "ALL"}},
        ],
    )
    return table


@pytest.fixture
def table():
    with mock_aws():
        yield _create_table()


def _seed_asset(table, **extra):
    item = {**st.catalog_state_key(DB, ASSET, st.ASSET_RECORD_KEY), "databaseId": DB, "assetId": ASSET,
            "state": st.STATE_ENABLED, "generation": 1, **extra}
    table.put_item(Item=item)
    return item


def _asset(table):
    return st.get_asset_record(table, DB, ASSET)


def _sqs():
    return MagicMock()


def test_partition_and_record_keys():
    assert st.partition_key("db1", "a1") == "db1:a1"
    assert st.table_record_key("events") == "TABLE#events"
    assert st.ASSET_RECORD_KEY == "ASSET"
    assert (st.STATE_ENABLING, st.STATE_ENABLED, st.STATE_DEREGISTERING, st.STATE_DEREGISTERED) == (
        "enabling", "enabled", "deregistering", "deregistered")
    assert st.CATALOG_LIST_PARTITION == "assetCatalog"
    assert (st.COMMIT_LEASE_SECONDS, st.CLAIM_TTL_SECONDS, st.OPEN_RUNS_MAX) == (960, 21600, 20)
    assert st.WHOLE_ASSET_PENDING_REASONS == ("schemaChange", "capabilityEnabled", "reconcile", "coalesced")


def test_the_claim_ttl_equals_the_pipelines():
    """The backend holds a literal and the pipeline computes the value (state machine timeout plus 900 s): the two
    lanes read the same ``openRuns`` entries, so they must agree (C-L2)."""
    import importlib.util
    from pathlib import Path
    path = (Path(__file__).resolve().parents[5]
            / "backendPipelines/system/assetDataCatalog/lambda/catalogConstants.py")
    spec = importlib.util.spec_from_file_location("catalogConstantsForTtlCheck", path)
    constants = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(constants)
    assert constants.CLAIM_TTL_SECONDS == st.CLAIM_TTL_SECONDS


def test_catalog_state_key_is_the_table_key(table):
    assert st.catalog_state_key("db1", "a1", "ASSET") == {"databaseId:assetId": "db1:a1", "recordKey": "ASSET"}
    seeded = _seed_asset(table)
    assert table.get_item(Key=st.catalog_state_key(DB, ASSET, "ASSET"))["Item"] == seeded


def test_catalog_instance_id_is_utc_iso():
    assert st.catalog_instance_id(datetime(2026, 11, 7, 10, 0, 5, tzinfo=timezone.utc)) == "2026-11-07T10:00:05Z"
    # A naive time is read as UTC; an aware one in another zone is converted.
    assert st.catalog_instance_id(datetime(2026, 11, 7, 10, 0, 5)) == "2026-11-07T10:00:05Z"
    from datetime import timedelta
    zone = timezone(timedelta(hours=2))
    assert st.catalog_instance_id(datetime(2026, 11, 7, 12, 0, 5, tzinfo=zone)) == "2026-11-07T10:00:05Z"


def test_current_catalog_instance_id_reads_the_glue_database():
    glue = MagicMock()
    glue.get_database.return_value = {"Database": {"CreateTime": datetime(2026, 11, 7, 10, 0, tzinfo=timezone.utc)}}
    assert st.current_catalog_instance_id(glue, "catalog_db") == "2026-11-07T10:00:00Z"
    glue.get_database.assert_called_once_with(Name="catalog_db")


def test_the_table_name_comes_from_the_resource_name_lookup(monkeypatch):
    monkeypatch.setenv("ASSET_DATA_CATALOG_STATE_STORAGE_TABLE_NAME", "from-the-lookup")
    assert st.catalog_state_table_name() == "from-the-lookup"
    source = open(st.__file__, encoding="utf-8").read()
    # The one place the name is read is the lookup; no literal name or table construction sits in the module.
    assert source.count("get_table_name(") == 1
    assert 'Table("' not in source and ".Table(" not in source


def test_commit_lease_is_exclusive_until_it_expires(table):
    _seed_asset(table)
    assert st.acquire_commit_lease(table, DB, ASSET, "A", T) is True
    assert _asset(table)["commitLeaseExpiresAt"] == T + 960
    assert st.acquire_commit_lease(table, DB, ASSET, "B", T + 959) is False
    assert st.acquire_commit_lease(table, DB, ASSET, "B", T + 960) is False  # the expiry second is still held
    assert st.acquire_commit_lease(table, DB, ASSET, "A", T + 100) is True  # the owner renews
    assert _asset(table)["commitLeaseExpiresAt"] == T + 100 + 960
    assert st.acquire_commit_lease(table, DB, ASSET, "B", T + 100 + 961) is True
    assert _asset(table)["commitLeaseOwner"] == "B"


def test_commit_lease_needs_the_asset_record(table):
    assert st.acquire_commit_lease(table, DB, ASSET, "A", T) is False
    assert st.get_asset_record(table, DB, ASSET) is None  # the failed condition created no row


class _Interleaved:
    """A table whose first ``update_item`` first runs ``before`` (a competitor's write), then the real call.
    moto runs in one process without per-item atomicity across threads, so a race is staged at the point
    where it matters: the competitor's write lands between the caller's decision and its conditional write.
    These tests prove the caller handles a lost race at the conditional write (a failed condition is an answer
    and the first writer's values stay). They do not prove DynamoDB atomicity, which is the service's
    guarantee for one conditional ``UpdateItem``."""

    def __init__(self, table, before):
        self._table, self._before, self._done = table, before, False

    def __getattr__(self, name):
        return getattr(self._table, name)

    def update_item(self, **kwargs):
        if not self._done:
            self._done = True
            self._before()
        return self._table.update_item(**kwargs)


def test_commit_lease_race_loses_to_a_write_that_lands_first(table):
    """Lost-race handling at the conditional write, not DynamoDB atomicity."""
    _seed_asset(table)
    racing = _Interleaved(table, lambda: st.acquire_commit_lease(table, DB, ASSET, "A", T))
    assert st.acquire_commit_lease(racing, DB, ASSET, "B", T) is False
    assert _asset(table)["commitLeaseOwner"] == "A"


def test_release_removes_only_the_callers_lease(table):
    _seed_asset(table)
    st.acquire_commit_lease(table, DB, ASSET, "A", T)
    before = _asset(table)
    st.release_commit_lease(table, DB, ASSET, "B")
    assert _asset(table) == before
    st.release_commit_lease(table, DB, ASSET, "A")
    after = _asset(table)
    assert "commitLeaseOwner" not in after and "commitLeaseExpiresAt" not in after
    st.release_commit_lease(table, DB, ASSET, "A")  # nothing held: no error


def test_pending_run_is_recorded_once(table):
    _seed_asset(table)
    assert st.record_pending_whole_asset_run(table, DB, ASSET, "run-1", "reconcile", NOW_ISO) is True
    assert st.record_pending_whole_asset_run(table, DB, ASSET, "run-2", "coalesced", NOW_ISO) is False
    record = _asset(table)
    assert (record["pendingWholeAssetRunId"], record["pendingWholeAssetReason"], record["pendingSince"]) == (
        "run-1", "reconcile", NOW_ISO)


def test_pending_run_needs_the_asset_record(table):
    assert st.record_pending_whole_asset_run(table, DB, ASSET, "run-1", "reconcile", NOW_ISO) is False
    assert st.get_asset_record(table, DB, ASSET) is None


def test_pending_run_race_loses_to_a_write_that_lands_first(table):
    """Lost-race handling at the conditional write, not DynamoDB atomicity."""
    _seed_asset(table)
    racing = _Interleaved(
        table, lambda: st.record_pending_whole_asset_run(table, DB, ASSET, "run-A", "reconcile", NOW_ISO))
    assert st.record_pending_whole_asset_run(racing, DB, ASSET, "run-B", "coalesced", NOW_ISO) is False
    assert _asset(table)["pendingWholeAssetRunId"] == "run-A"


def test_send_whole_asset_run_retries_when_the_pending_run_commits_between_the_reads(table):
    _seed_asset(table, pendingWholeAssetRunId="run-0", pendingWholeAssetReason="reconcile", pendingSince=NOW_ISO,
                plannedAt="2026-12-11T10:01:00Z")

    class CommitsBetween:
        def __init__(self):
            self.reads = 0

        def __getattr__(self, name):
            return getattr(table, name)

        def get_item(self, **kwargs):
            self.reads += 1
            if self.reads == 1:  # the pending run's commit clears its attributes, then this read runs
                table.update_item(
                    Key=st.catalog_state_key(DB, ASSET, "ASSET"),
                    UpdateExpression="REMOVE pendingWholeAssetRunId, pendingWholeAssetReason, pendingSince, plannedAt")
            return table.get_item(**kwargs)

    sqs = _sqs()
    wrapper = CommitsBetween()
    assert st.send_whole_asset_run(wrapper, sqs, QUEUE_URL, DB, ASSET, "reconcile", NOW_ISO) == "sent"
    assert _asset(table)["pendingWholeAssetRunId"] == json.loads(sqs.send_message.call_args.kwargs["MessageBody"])["runId"]


def test_send_whole_asset_run_sends_unrecorded_when_the_pending_state_keeps_changing(monkeypatch):
    warnings = []
    monkeypatch.setattr(st.logger, "warning", lambda message, *a, **k: warnings.append(message))
    conflict = {"Error": {"Code": "ConditionalCheckFailedException", "Message": "x"}}
    from botocore.exceptions import ClientError
    table = MagicMock()
    table.update_item.side_effect = ClientError(conflict, "UpdateItem")
    table.get_item.return_value = {"Item": {"recordKey": "ASSET"}}  # nothing pending on any read
    sqs = _sqs()
    assert st.send_whole_asset_run(table, sqs, QUEUE_URL, DB, ASSET, "reconcile", NOW_ISO) == "sentUnrecorded"
    assert table.update_item.call_count == 3
    sqs.send_message.assert_called_once()
    assert len(warnings) == 1 and "unrecorded" in warnings[0]  # the fallback is logged


def test_reprocess_is_not_a_pending_reason(table):
    _seed_asset(table)
    with pytest.raises(ValueError):
        st.record_pending_whole_asset_run(table, DB, ASSET, "run-1", "reprocess", NOW_ISO)
    with pytest.raises(ValueError):
        st.send_whole_asset_run(table, _sqs(), QUEUE_URL, DB, ASSET, "reprocess", NOW_ISO)
    assert "pendingWholeAssetRunId" not in _asset(table)


def test_send_whole_asset_run_records_then_sends(table):
    _seed_asset(table)
    sqs = _sqs()
    assert st.send_whole_asset_run(table, sqs, QUEUE_URL, DB, ASSET, "capabilityEnabled", NOW_ISO) == "sent"
    sqs.send_message.assert_called_once()
    body = json.loads(sqs.send_message.call_args.kwargs["MessageBody"])
    assert _asset(table)["pendingWholeAssetRunId"] == body["runId"]
    assert sqs.send_message.call_args.kwargs["QueueUrl"] == QUEUE_URL


def test_send_whole_asset_run_absorbs_before_plannedAt(table):
    _seed_asset(table, pendingWholeAssetRunId="run-0", pendingWholeAssetReason="reconcile", pendingSince=NOW_ISO)
    for reason in st.WHOLE_ASSET_PENDING_REASONS:
        sqs = _sqs()
        assert st.send_whole_asset_run(table, sqs, QUEUE_URL, DB, ASSET, reason, NOW_ISO) == "absorbed"
        sqs.send_message.assert_not_called()
    assert _asset(table)["pendingWholeAssetRunId"] == "run-0"


def test_send_whole_asset_run_after_plannedAt_records_the_assets_next_run(table):
    _seed_asset(table, pendingWholeAssetRunId="run-0", pendingWholeAssetReason="reconcile", pendingSince=NOW_ISO,
                plannedAt="2026-12-11T09:59:00Z")
    sqs = _sqs()
    assert st.send_whole_asset_run(table, sqs, QUEUE_URL, DB, ASSET, "schemaChange", NOW_ISO) == "queuedNext"
    record = _asset(table)
    assert (record["pendingWholeAssetRunId"], record["plannedAt"]) == ("run-0", "2026-12-11T09:59:00Z")
    assert record["nextWholeAssetReason"] == "schemaChange" and record["nextSince"] == NOW_ISO
    assert record["nextLaunchSentAt"] == NOW_ISO
    sent = json.loads(sqs.send_message.call_args.kwargs["MessageBody"])
    assert (sent["runId"], sent["reason"], sent["relativeFileKey"]) == (record["nextWholeAssetRunId"],
                                                                        "schemaChange", "/")


def test_send_whole_asset_run_absorbs_other_reasons_after_plannedAt(table):
    _seed_asset(table, pendingWholeAssetRunId="run-0", pendingWholeAssetReason="reconcile", pendingSince=NOW_ISO,
                plannedAt="2026-12-11T10:01:00Z")
    for reason in ("capabilityEnabled", "reconcile", "coalesced"):
        sqs = _sqs()
        assert st.send_whole_asset_run(table, sqs, QUEUE_URL, DB, ASSET, reason, NOW_ISO) == "absorbed"
        sqs.send_message.assert_not_called()


def test_send_whole_asset_run_needs_the_asset_record(table):
    sqs = _sqs()
    with pytest.raises(st.CatalogRecordMissingError):
        st.send_whole_asset_run(table, sqs, QUEUE_URL, DB, ASSET, "reconcile", NOW_ISO)
    sqs.send_message.assert_not_called()
    assert st.get_asset_record(table, DB, ASSET) is None


def test_sent_message_is_a_valid_v1_whole_asset_launch(table):
    _seed_asset(table)
    sqs = _sqs()
    st.send_whole_asset_run(table, sqs, QUEUE_URL, DB, ASSET, "coalesced", NOW_ISO)
    message = cl.parse_launch_message(sqs.send_message.call_args.kwargs["MessageBody"])
    assert (message.relativeFileKey, message.versionId, message.chunk, message.deferCount) == ("/", "", 0, 0)
    assert message.reason == "coalesced"
    assert (message.databaseId, message.assetId, message.schemaVersion) == (DB, ASSET, 1)
    assert len(message.runId) == 32 and int(message.runId, 16) >= 0


def test_a_non_ascii_asset_id_is_recorded_and_launched(table):
    # Recorded for the owner decision on non-ASCII ids: nothing in this slice refuses one.
    asset = "资产-1"
    table.put_item(Item={**st.catalog_state_key(DB, asset, st.ASSET_RECORD_KEY), "state": st.STATE_ENABLED})
    sqs = _sqs()
    assert st.send_whole_asset_run(table, sqs, QUEUE_URL, DB, asset, "reconcile", NOW_ISO) == "sent"
    assert cl.parse_launch_message(sqs.send_message.call_args.kwargs["MessageBody"]).assetId == asset


def test_a_failed_send_leaves_the_pending_record(table):
    _seed_asset(table)
    sqs = _sqs()
    sqs.send_message.side_effect = RuntimeError("queue down")
    with pytest.raises(RuntimeError):
        st.send_whole_asset_run(table, sqs, QUEUE_URL, DB, ASSET, "reconcile", NOW_ISO)
    assert _asset(table)["pendingWholeAssetRunId"]


def test_query_partition_items_pages(table):
    _seed_asset(table)
    for index in range(30):
        table.put_item(Item={**st.catalog_state_key(DB, ASSET, f"FILE#{index:03d}"), "pad": "x" * 100_000})
    table.put_item(Item={**st.catalog_state_key(DB, "other", "ASSET")})
    items = st.query_partition_items(table, DB, ASSET)
    assert len(items) == 31
    assert {item["databaseId:assetId"] for item in items} == {"db1:a1"}


def test_delete_partition_removes_every_row(table):
    _seed_asset(table)
    for index in range(59):
        table.put_item(Item=st.catalog_state_key(DB, ASSET, f"FILE#{index:03d}"))
    table.put_item(Item=st.catalog_state_key(DB, "other", "ASSET"))
    assert st.delete_partition(table, DB, ASSET) == 60
    assert st.query_partition_items(table, DB, ASSET) == []
    assert len(st.query_partition_items(table, DB, "other")) == 1


def test_delete_partition_retries_unprocessed_items(table):
    _seed_asset(table)
    for index in range(4):
        table.put_item(Item=st.catalog_state_key(DB, ASSET, f"FILE#{index}"))
    real = table.meta.client
    calls = []

    class Flaky:
        def __getattr__(self, name):
            return getattr(real, name)

        def batch_write_item(self, RequestItems):
            calls.append(RequestItems)
            if len(calls) == 1:
                # Process nothing on the first call and hand every request back.
                return {"UnprocessedItems": RequestItems}
            return real.batch_write_item(RequestItems=RequestItems)

    table.meta.client = Flaky()
    try:
        assert st.delete_partition(table, DB, ASSET) == 5
    finally:
        table.meta.client = real
    assert len(calls) == 2
    assert st.query_partition_items(table, DB, ASSET) == []



def test_delete_partition_removes_the_pipeline_records_too(table):
    """Deregistration (asset delete, capability off) removes the pipeline's own records with the rest: failed-file
    markers, claims and reprocess markers (P10a round 3)."""
    _seed_asset(table)
    for record_key in ("FAILED#" + "a" * 40 + "#v1", "CLAIM#" + "b" * 40 + "#v1#" + "c" * 64,
                       "REPROCESS#" + "d" * 40, "FILE#" + "e" * 40 + "#v1"):
        table.put_item(Item={**st.catalog_state_key(DB, ASSET, record_key), "expiresAt": 1})
    assert st.delete_partition(table, DB, ASSET) == 5
    assert st.query_partition_items(table, DB, ASSET) == []
