# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The asset topic separation utility gives each asset with a colliding topic name its own topic (moto, no real AWS)."""

import importlib.util
import json
import pathlib
import sys

import boto3
import pytest
from moto import mock_aws

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
TOOLS_DIR = REPO_ROOT / "infra" / "deploymentDataMigration" / "tools"
BACKEND_PATH = REPO_ROOT / "backend" / "backend"
MARKER = "/vams-core-us-east-1/resourceNames"
REGION = "us-east-1"


def _load_tool():
    sys.path.insert(0, str(TOOLS_DIR))
    previous, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec = importlib.util.spec_from_file_location("asset_topic_separation_utility_under_test",
                                                      TOOLS_DIR / "asset_topic_separation_utility.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.dont_write_bytecode = previous
        sys.path.remove(str(TOOLS_DIR))


tool = _load_tool()


def _topic_names_module():
    spec = importlib.util.spec_from_file_location("topic_names_under_test", BACKEND_PATH / "common" / "snsTopicNames.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


topic_names = _topic_names_module()


class World:
    """An asset table, a subscription table, a user table and SNS, with two assets on one earlier-format topic."""

    def __init__(self):
        ddb = boto3.resource("dynamodb", region_name=REGION)
        self.assets = ddb.create_table(
            TableName="assets", BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "databaseId", "KeyType": "HASH"}, {"AttributeName": "assetId", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "databaseId", "AttributeType": "S"},
                                  {"AttributeName": "assetId", "AttributeType": "S"}])
        self.subs = ddb.create_table(
            TableName="subs", BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "eventName", "KeyType": "HASH"},
                       {"AttributeName": "entityName:databaseId:entityId", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "eventName", "AttributeType": "S"},
                                  {"AttributeName": "entityName:databaseId:entityId", "AttributeType": "S"}])
        self.users = ddb.create_table(
            TableName="users", BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "userId", "AttributeType": "S"}])
        self.sns = boto3.client("sns", region_name=REGION)
        self.legacy = self.sns.create_topic(Name="AssetTopicabc-d-x")["TopicArn"]
        for user, email in (("ann", "ann@example.com"), ("bob", "bob@example.com"), ("cy", "cy@example.com")):
            self.users.put_item(Item={"userId": user, "email": email})
        for email in ("ann@example.com", "bob@example.com", "cy@example.com"):
            self.sns.subscribe(TopicArn=self.legacy, Protocol="email", Endpoint=email)
        # (abc, d-x) is subscribed by ann and cy; (abc-d, x) by bob and cy. Both hold the earlier-format topic.
        self.add_asset("abc", "d-x", ["ann", "cy"])
        self.add_asset("abc-d", "x", ["bob", "cy"])

    def add_asset(self, database_id, asset_id, subscribers, topic=None, archived_twin=False):
        topic = topic or self.legacy
        self.assets.put_item(Item={"databaseId": database_id, "assetId": asset_id, "snsTopic": topic})
        if archived_twin:
            self.assets.put_item(Item={"databaseId": f"{database_id}#deleted", "assetId": asset_id, "snsTopic": topic})
        self.subs.put_item(Item={"eventName": "Asset Version Change",
                                 "entityName:databaseId:entityId": f"Asset:{database_id}:{asset_id}",
                                 "subscribers": subscribers})

    def run(self, execute, **kwargs):
        records = []
        counts = tool.run(asset_table=self.assets, subscription_table=self.subs, sns=self.sns,
                          resolve_email=tool.make_email_resolver(self.users), topic_names=topic_names,
                          marker=MARKER, execute=execute, report=records.append, **kwargs)
        return counts, records

    def topic_of(self, database_id, asset_id):
        return self.assets.get_item(Key={"databaseId": database_id, "assetId": asset_id})["Item"]["snsTopic"]

    def endpoints(self, topic_arn):
        return sorted(s["Endpoint"] for s in self.sns.list_subscriptions_by_topic(TopicArn=topic_arn)["Subscriptions"])

    def all_topics(self):
        return sorted(t["TopicArn"] for t in self.sns.list_topics()["Topics"])


@pytest.fixture
def world():
    with mock_aws():
        yield World()


@pytest.mark.unit
class TestDryRun:
    def test_reports_each_pair_and_writes_nothing(self, world):
        topics_before = world.all_topics()
        counts, records = world.run(execute=False)

        assert counts == {"wouldSeparate": 2}
        assert {(r["databaseId"], r["assetId"]) for r in records} == {("abc", "d-x"), ("abc-d", "x")}
        assert world.topic_of("abc", "d-x") == world.legacy
        assert world.topic_of("abc-d", "x") == world.legacy
        assert world.all_topics() == topics_before


@pytest.mark.unit
class TestExecute:
    def test_each_pair_gets_its_own_topic_with_only_its_own_subscribers(self, world):
        counts, records = world.run(execute=True)

        assert counts == {"separated": 2}
        first, second = world.topic_of("abc", "d-x"), world.topic_of("abc-d", "x")
        assert len({first, second, world.legacy}) == 3
        assert first.endswith(topic_names.asset_sns_topic_name("abc", "d-x", MARKER))
        assert second.endswith(topic_names.asset_sns_topic_name("abc-d", "x", MARKER))
        assert world.endpoints(first) == ["ann@example.com", "cy@example.com"]
        assert world.endpoints(second) == ["bob@example.com", "cy@example.com"]

    def test_the_old_topic_and_its_subscriptions_are_left_in_place(self, world):
        before = world.endpoints(world.legacy)
        world.run(execute=True)

        assert world.legacy in world.all_topics()
        assert world.endpoints(world.legacy) == before

    def test_only_the_addresses_of_the_assets_own_row_are_subscribed(self, world):
        world.run(execute=True)

        assert "bob@example.com" not in world.endpoints(world.topic_of("abc", "d-x"))
        assert "ann@example.com" not in world.endpoints(world.topic_of("abc-d", "x"))

    def test_a_pending_confirmation_counts_as_a_subscription(self):
        class Paginator:
            def paginate(self, **kwargs):
                return [{"Subscriptions": [
                    {"Protocol": "email", "Endpoint": "Ann@Example.com", "SubscriptionArn": "PendingConfirmation"},
                    {"Protocol": "sqs", "Endpoint": "arn:queue", "SubscriptionArn": "arn:sub"},
                ]}]

        class Sns:
            def get_paginator(self, name):
                assert name == "list_subscriptions_by_topic"
                return Paginator()

        assert tool._legacy_subscription_endpoints(Sns(), "arn:topic") == {"ann@example.com": "PendingConfirmation"}

    def test_a_subscriber_of_the_old_topic_is_carried_over(self, world):
        world.run(execute=True)

        assert "ann@example.com" in world.endpoints(world.topic_of("abc", "d-x"))

    def test_an_address_not_subscribed_on_the_old_topic_is_not_added(self, world):
        world.users.put_item(Item={"userId": "dee", "email": "dee@example.com"})
        world.subs.put_item(Item={"eventName": "Asset Version Change", "entityName:databaseId:entityId": "Asset:abc:d-x",
                                  "subscribers": ["ann", "dee"]})

        world.run(execute=True)

        assert world.endpoints(world.topic_of("abc", "d-x")) == ["ann@example.com"]

    def test_a_subscriber_with_no_email_is_counted_and_not_subscribed(self, world):
        world.subs.put_item(Item={"eventName": "Asset Version Change", "entityName:databaseId:entityId": "Asset:abc:d-x",
                                  "subscribers": ["ann", "ghost"]})

        _, records = world.run(execute=True)

        record = next(r for r in records if r["assetId"] == "d-x")
        assert record["subscribersUnresolved"] == 1
        assert record["subscribersCarried"] == 1

    def test_a_pair_with_no_subscription_row_is_left_on_its_topic_and_reported(self, world):
        world.subs.delete_item(Key={"eventName": "Asset Version Change", "entityName:databaseId:entityId": "Asset:abc:d-x"})
        topics_before = world.all_topics()

        counts, records = world.run(execute=True)

        assert counts == {"separated": 1, "skipped-no-subscription-row": 1}
        assert world.topic_of("abc", "d-x") == world.legacy
        assert world.topic_of("abc-d", "x") != world.legacy
        assert len(world.all_topics()) == len(topics_before) + 1
        assert sorted(r["outcome"] for r in records) == ["separated", "skipped-no-subscription-row"]

    def test_a_pair_whose_row_names_no_subscribers_still_gets_its_own_topic(self, world):
        world.subs.put_item(Item={"eventName": "Asset Version Change", "entityName:databaseId:entityId": "Asset:abc:d-x",
                                  "subscribers": []})

        counts, _ = world.run(execute=True)

        assert counts == {"separated": 2}
        assert world.endpoints(world.topic_of("abc", "d-x")) == []

    def test_the_archived_row_of_an_asset_is_scanned_and_written(self, world):
        world.assets.delete_item(Key={"databaseId": "abc", "assetId": "d-x"})
        world.add_asset("abc", "d-x", ["ann", "cy"], archived_twin=True)

        counts, records = world.run(execute=True)

        assert counts == {"separated": 2}  # the live row and its archived twin are one pair
        assert sorted((r["assetId"], r["rows"]) for r in records) == [("d-x", 2), ("x", 1)]
        new = world.topic_of("abc", "d-x")
        assert world.topic_of("abc#deleted", "d-x") == new

    def test_an_archived_row_on_the_topic_of_a_live_asset_is_listed(self, world):
        world.assets.delete_item(Key={"databaseId": "abc", "assetId": "d-x"})
        world.assets.put_item(Item={"databaseId": "abc#deleted", "assetId": "d-x", "snsTopic": world.legacy})

        counts, _ = world.run(execute=True)

        assert counts == {"separated": 2}
        assert world.topic_of("abc#deleted", "d-x") != world.legacy

    def test_a_row_that_changed_since_the_scan_is_skipped_as_stale(self, world):
        real_sns = world.sns

        class ChangingSns:
            """Rewrites one asset's row after its topic is created, as a concurrent request could."""
            def __getattr__(self, name):
                return getattr(real_sns, name)

            def create_topic(self, **kwargs):
                world.assets.update_item(Key={"databaseId": "abc", "assetId": "d-x"},
                                         UpdateExpression="SET snsTopic = :t",
                                         ExpressionAttributeValues={":t": "arn:aws:sns:us-east-1:123456789012:other"})
                return real_sns.create_topic(**kwargs)

        world.sns = ChangingSns()
        counts, records = world.run(execute=True, limit=1)

        assert counts == {"skipped-stale": 1}
        assert world.topic_of("abc", "d-x") == "arn:aws:sns:us-east-1:123456789012:other"

    def test_a_second_run_changes_nothing(self, world):
        world.run(execute=True)
        topics = world.all_topics()
        rows = {k: world.topic_of(*k) for k in (("abc", "d-x"), ("abc-d", "x"))}

        counts, records = world.run(execute=True)

        assert counts == {} and records == []
        assert world.all_topics() == topics
        assert {k: world.topic_of(*k) for k in rows} == rows

    def test_assets_on_their_own_topics_are_not_listed(self, world):
        own = world.sns.create_topic(Name="AssetTopicother-a-0123")["TopicArn"]
        world.add_asset("other", "a", ["ann"], topic=own)

        _, records = world.run(execute=False)

        assert sorted(r["databaseId"] for r in records) == ["abc", "abc-d"]

    def test_limit_stops_after_that_many_pairs(self, world):
        counts, _ = world.run(execute=True, limit=1)

        assert counts == {"separated": 1}

    def test_a_failure_on_one_pair_is_reported_and_the_rest_continue(self, world):
        real_sns = world.sns
        calls = {"n": 0}

        class FailingFirst:
            def __getattr__(self, name):
                return getattr(real_sns, name)

            def create_topic(self, **kwargs):
                calls["n"] += 1
                if calls["n"] == 1:
                    raise RuntimeError("boom")
                return real_sns.create_topic(**kwargs)

        world.sns = FailingFirst()
        counts, records = world.run(execute=True)

        assert counts == {"error": 1, "separated": 1}
        failed = next(r for r in records if r["outcome"] == "error")
        assert "boom" in failed["error"]
        assert world.topic_of(failed["databaseId"], failed["assetId"]) == world.legacy


@pytest.mark.unit
class TestRerun:
    def test_a_run_after_a_limited_run_finishes_the_rest(self, world):
        first, _ = world.run(execute=True, limit=1)
        second, records = world.run(execute=True)

        assert first == {"separated": 1}
        assert second == {"separated": 1}
        assert len(records) == 1
        assert len({world.topic_of("abc", "d-x"), world.topic_of("abc-d", "x"), world.legacy}) == 3
        third, _ = world.run(execute=True)
        assert third == {}

    def test_a_run_after_an_error_finishes_the_pair_that_failed(self, world):
        real_sns = world.sns
        calls = {"n": 0}

        class FailingFirst:
            def __getattr__(self, name):
                return getattr(real_sns, name)

            def create_topic(self, **kwargs):
                calls["n"] += 1
                if calls["n"] == 1:
                    raise RuntimeError("boom")
                return real_sns.create_topic(**kwargs)

        world.sns = FailingFirst()
        first, _ = world.run(execute=True)
        world.sns = real_sns
        second, records = world.run(execute=True)

        assert first == {"error": 1, "separated": 1}
        assert second == {"separated": 1}
        assert len(records) == 1
        assert world.topic_of("abc", "d-x") != world.legacy and world.topic_of("abc-d", "x") != world.legacy

    def test_limit_counts_only_assets_attempted_not_assets_left_as_they_are(self, world):
        world.add_asset("abc", "a-first", ["ann"], topic=world.legacy)
        world.subs.delete_item(Key={"eventName": "Asset Version Change", "entityName:databaseId:entityId": "Asset:abc:a-first"})

        outcomes = []
        for _ in range(3):
            counts, _ = world.run(execute=True, limit=1)
            outcomes.append(counts)

        assert outcomes[0] == {"skipped-no-subscription-row": 1, "separated": 1}
        assert outcomes[1] == {"skipped-no-subscription-row": 1, "separated": 1}
        assert outcomes[2] == {"skipped-no-subscription-row": 1}
        assert world.topic_of("abc", "d-x") != world.legacy and world.topic_of("abc-d", "x") != world.legacy
        assert world.topic_of("abc", "a-first") == world.legacy

    def test_a_row_already_on_its_new_topic_is_untouched(self, world):
        world.run(execute=True)
        before = world.all_topics()

        counts, records = world.run(execute=True)

        assert (counts, records) == ({}, [])
        assert world.all_topics() == before

    def test_the_old_topic_is_never_deleted(self, world):
        world.run(execute=True, limit=1)
        world.run(execute=True)

        assert world.legacy in world.all_topics()

    def test_two_assets_that_were_given_one_hashed_name_are_both_moved(self, world):
        asset_id = "d-" * 140
        hashed = next(n for n in tool.earlier_format_names("abc", asset_id) if n in tool.earlier_format_names("abc-d", asset_id))
        topic = world.sns.create_topic(Name=hashed)["TopicArn"]
        world.add_asset("abc", asset_id, ["ann"], topic=topic)
        world.add_asset("abc-d", asset_id, ["bob"], topic=topic)

        first, _ = world.run(execute=True, limit=3)
        second, _ = world.run(execute=True)

        assert first == {"separated": 3}
        assert second == {"separated": 1}
        assert world.topic_of("abc", asset_id) != topic and world.topic_of("abc-d", asset_id) != topic


@pytest.mark.unit
class TestSubscriptionMigrationCheck:
    def test_empty_current_table_with_earlier_rows_is_refused(self, world):
        ddb = boto3.resource("dynamodb", region_name=REGION)
        earlier = ddb.create_table(
            TableName="subsV1", BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "eventName", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "eventName", "AttributeType": "S"}])
        earlier.put_item(Item={"eventName": "Asset Version Change"})
        empty = ddb.create_table(
            TableName="subsV2", BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "eventName", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "eventName", "AttributeType": "S"}])

        assert tool.subscriptions_migrated(empty, earlier) is False
        assert tool.subscriptions_migrated(world.subs, earlier) is True
        earlier.delete_item(Key={"eventName": "Asset Version Change"})
        assert tool.subscriptions_migrated(empty, earlier) is True


@pytest.mark.unit
class TestMain:
    def _patch(self, monkeypatch, world, counts_error):
        class Lookup:
            def __init__(self, *a, **k):
                pass

            def resolve(self, key):
                return {"dynamoTables/assetStorage": "assets", "dynamoTables/subscriptionsStorage": "subs",
                        "dynamoTables/userStorage": "users"}[key]

        monkeypatch.setattr(tool, "SsmResourceLookup", Lookup)

    def test_exit_status_is_non_zero_when_a_pair_errors(self, world, monkeypatch, tmp_path):
        self._patch(monkeypatch, world, True)
        monkeypatch.setattr(tool, "run", lambda **kw: {"error": 1})
        assert tool.main(["--resource-param-prefix", MARKER, "--region", REGION,
                          "--backend-path", str(BACKEND_PATH)]) == 1

    def test_dry_run_exits_zero_and_writes_the_report_file(self, world, monkeypatch, tmp_path):
        self._patch(monkeypatch, world, False)
        report = tmp_path / "report.jsonl"

        status = tool.main(["--resource-param-prefix", MARKER + "/", "--backend-path", str(BACKEND_PATH),
                            "--region", REGION, "--report", str(report)])

        assert status == 0
        lines = [json.loads(line) for line in report.read_text().splitlines()]
        assert {line["outcome"] for line in lines} == {"wouldSeparate"}
        assert world.topic_of("abc", "d-x") == world.legacy

    def test_a_missing_marker_is_refused(self, monkeypatch):
        with pytest.raises(ValueError):
            tool.main(["--resource-param-prefix", "/", "--backend-path", str(BACKEND_PATH)])
