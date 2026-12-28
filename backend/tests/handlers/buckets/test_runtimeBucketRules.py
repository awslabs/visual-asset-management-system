# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The rules reconcile of the run-time ingest (#1735, spec 8).

- Every pattern is rebuilt from the S3 asset buckets table: the buckets of run-time rows that are pending,
  active or disabled (a disabled bucket's events reach bucket sync, which drops and counts them as
  `disabled`); deleted, adopted and configuration rows are left out; a rule with no bucket lists a sentinel
  name no bucket can have.
- At most 25 names a rule, which the longest legal bucket names fit into under the 2,048-character pattern
  limit; buckets past the rules' capacity, and buckets of a Region no rule group serves, are reported.
- A rule is written only when its pattern changed, keeping its state, description and bus; a missing rule is
  reported, never created.
- The hourly run reports an active run-time row whose bucket no longer sends events to EventBridge, naming
  the bucket owner on the read; no write.
- The routes and the deploy request a rebuild asynchronously; a failed request is not fatal.

The buckets table, the rules and the buckets are moto resources (the table from the CDK definition).
"""

import json
import pathlib
import re
from unittest.mock import MagicMock, patch

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from backend.backend.handlers.buckets import runtimeBucketRules as rules
from backend.tests.handlers.compliance import _cdkTables
from common import runtimeBucketEvents as rbe

ACCOUNT = "123456789012"
HOME = "us-east-1"
OTHER = "us-west-2"
TABLE = "rules-buckets-table"
SORT = "bucketName:baseAssetsPrefix"
# The rules function's environment as the CDK writes it (runtimeBucketRulesEnvironment): the rule names are
# rebuilt from the base and the pair count. Option (a) of the platform inventory: the deployment Region's
# rules list every run-time bucket (the other Region's events are forwarded to its default bus); the other
# Region's rules list its own.
RULES_ENVIRONMENT = {"ruleNameBase": "rt", "pairs": 2, "regions": [HOME, OTHER]}
C0, C1 = "rt-rtBucketsCreated-0", "rt-rtBucketsCreated-1"
D0, D1 = "rt-rtBucketsDeleted-0", "rt-rtBucketsDeleted-1"
GROUPS = [
    {"region": HOME, "bucketRegions": [HOME, OTHER], "created": [C0, C1], "deleted": [D0, D1]},
    {"region": OTHER, "bucketRegions": [OTHER], "created": [C0, C1], "deleted": [D0, D1]},
]
_BUCKET_NAME = re.compile(r"^[a-z0-9][a-z0-9\-]{1,61}[a-z0-9]$")


def _row(bucket_id, bucket_name, region=HOME, prefix="/", **extra):
    return {"bucketId": bucket_id, SORT: f"{bucket_name}:{prefix}", "bucketName": bucket_name,
            "baseAssetsPrefix": prefix, "bucketRegion": region, **extra}


def _runtime(bucket_id, bucket_name, status, region=HOME, **extra):
    return _row(bucket_id, bucket_name, region, source="runtime", status=status, **extra)


class _Spy:
    """An EventBridge client that records the writes."""

    def __init__(self, client):
        self.client = client
        self.puts = []

    def describe_rule(self, **kwargs):
        return self.client.describe_rule(**kwargs)

    def put_rule(self, **kwargs):
        self.puts.append(kwargs)
        return self.client.put_rule(**kwargs)


@pytest.fixture
def aws(monkeypatch):
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name=HOME)
        resource.create_table(**_cdkTables.storage_tables()["dynamoTables/s3AssetBucketsStorage"]
                              .create_table_kwargs(TABLE))
        spies = {}
        for group in GROUPS:
            client = boto3.client("events", region_name=group["region"])
            for name in group["created"] + group["deleted"]:
                client.put_rule(Name=name, EventPattern=json.dumps({"source": ["aws.s3"]}), State="ENABLED",
                                Description="VAMS run-time bucket ingest")
            spies[group["region"]] = _Spy(client)
        monkeypatch.setenv("RUNTIME_BUCKET_RULES", json.dumps(RULES_ENVIRONMENT))
        monkeypatch.setenv("DEPLOYMENT_ACCOUNT_ID", ACCOUNT)
        monkeypatch.setenv("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", TABLE)
        with patch.object(rules, "dynamodb", resource), patch.object(rules, "_events_clients", spies), \
                patch.object(rules, "_s3_clients", {}), \
                patch.object(rules, "get_table_name", lambda key: TABLE):
            yield resource.Table(TABLE), spies


def _put(table, *rows):
    for row in rows:
        table.put_item(Item=row)


def _pattern(spies, region, name):
    return json.loads(spies[region].client.describe_rule(Name=name)["EventPattern"])


def _names(spies, region, name):
    return _pattern(spies, region, name)["detail"]["bucket"]["name"]


@pytest.mark.unit
class TestThePatternsComeFromTheTable:
    def test_pending_active_and_disabled_runtime_buckets_are_listed(self, aws):
        table, spies = aws
        _put(table,
             _runtime("p", "rt-pending", "pending"), _runtime("a", "rt-active", "active"),
             _runtime("w", "rt-west", "active", region=OTHER),
             _runtime("d", "rt-disabled", "disabled"),
             _runtime("x", "rt-deleted", "disabled", retired=True),
             _row("ad", "adopted-bucket", source="static", adoptedAt="2026-12-22T00:00:00Z"),
             _row("s", "static-bucket"), _row("r", "retired-static", retired=True))

        summary = rules.lambda_handler({"reason": "register"}, None)

        assert _names(spies, HOME, C0) == ["rt-active", "rt-disabled", "rt-pending", "rt-west"]
        assert _names(spies, HOME, D0) == ["rt-active", "rt-disabled", "rt-pending", "rt-west"]
        assert _pattern(spies, HOME, C0) == {
            "source": ["aws.s3"], "detail-type": ["Object Created"],
            "detail": {"bucket": {"name": ["rt-active", "rt-disabled", "rt-pending", "rt-west"]}}}
        assert _pattern(spies, HOME, D0)["detail-type"] == ["Object Deleted"]
        assert _names(spies, OTHER, C0) == ["rt-west"]
        # The second pair of the deployment Region holds no bucket.
        assert _names(spies, HOME, C1) == [rules.SENTINEL_BUCKET_NAME]
        assert summary["rules"] == 8 and summary["updated"] == 8

    def test_an_empty_table_leaves_the_sentinel_in_every_rule(self, aws):
        _, spies = aws
        rules.lambda_handler({}, None)
        for group in GROUPS:
            for name in group["created"] + group["deleted"]:
                assert _names(spies, group["region"], name) == [rules.SENTINEL_BUCKET_NAME]

    def test_the_sentinel_is_no_bucket_name(self):
        assert not _BUCKET_NAME.match(rules.SENTINEL_BUCKET_NAME)
        assert rules.SENTINEL_BUCKET_NAME != rules.SENTINEL_BUCKET_NAME.lower()

    def test_a_disabled_registration_stays_in_the_patterns_and_a_deleted_one_leaves(self, aws):
        table, spies = aws
        _put(table, _runtime("a", "rt-active", "active"))
        rules.lambda_handler({}, None)
        writes = sum(len(spy.puts) for spy in spies.values())
        _put(table, _runtime("a", "rt-active", "disabled"))
        rules.lambda_handler({}, None)
        # Disabling changes no pattern, so no rule is written.
        assert _names(spies, HOME, C0) == ["rt-active"]
        assert _names(spies, HOME, D0) == ["rt-active"]
        assert sum(len(spy.puts) for spy in spies.values()) == writes
        # [control] Deleted (retired) leaves the patterns.
        _put(table, _runtime("a", "rt-active", "disabled", retired=True))
        rules.lambda_handler({}, None)
        assert _names(spies, HOME, C0) == [rules.SENTINEL_BUCKET_NAME]

    def test_the_listed_states_are_the_ones_bucket_sync_drops_or_processes(self):
        from common.bucketRegistrations import STATE_ACTIVE, STATE_DISABLED, STATE_PENDING
        assert set(rules.LISTED_STATES) == {STATE_PENDING, STATE_ACTIVE, STATE_DISABLED}

    def test_the_payload_names_no_bucket_the_rebuild_reads(self, aws):
        _, spies = aws
        rules.lambda_handler({"reason": "register", "bucketName": "injected-bucket",
                              "detail": {"bucket": {"name": ["injected-bucket"]}}}, None)
        assert _names(spies, HOME, C0) == [rules.SENTINEL_BUCKET_NAME]


@pytest.mark.unit
class TestCapacity:
    def test_twenty_five_names_a_rule_then_the_next_pair(self, aws):
        table, spies = aws
        _put(table, *[_runtime(f"id-{i:02d}", f"bucket-{i:02d}", "active") for i in range(30)])
        rules.lambda_handler({}, None)
        first, second = _names(spies, HOME, C0), _names(spies, HOME, C1)
        assert len(first) == 25 and len(second) == 5
        assert sorted(first + second) == [f"bucket-{i:02d}" for i in range(30)]
        assert _names(spies, HOME, D1) == second

    def test_buckets_past_the_capacity_are_reported(self, aws, capsys):
        table, spies = aws
        _put(table, *[_runtime(f"id-{i:02d}", f"bucket-{i:02d}", "active") for i in range(53)])
        summary = rules.lambda_handler({}, None)
        assert summary[rules.REASON_OVER_CAPACITY] == 3
        assert '"Reason": "overCapacity"' in capsys.readouterr().out
        assert len(_names(spies, HOME, C1)) == 25

    def test_a_region_no_group_serves_is_reported(self, aws):
        table, _ = aws
        _put(table, _runtime("e", "rt-eu", "active", region="eu-west-1"))
        assert rules.lambda_handler({}, None)[rules.REASON_REGION_NOT_SERVED] == 1

    def test_disabled_buckets_take_rule_places_and_a_full_rule_keeps_its_size(self, aws):
        """A disabled registration still counts against maxBuckets (the register limit counts every
        location that is not deleted), so the rule pairs ceil(maxBuckets / 25) already hold it; the pattern
        of 25 names is the same text whatever the states of their registrations."""
        table, spies = aws
        _put(table, *[_runtime(f"id-{i:02d}", f"bucket-{i:02d}", "disabled" if i % 2 else "active")
                      for i in range(25)])
        summary = rules.lambda_handler({}, None)
        names = _names(spies, HOME, C0)
        assert names == [f"bucket-{i:02d}" for i in range(25)]
        assert summary.get(rules.REASON_OVER_CAPACITY, 0) == 0
        assert _names(spies, HOME, C1) == [rules.SENTINEL_BUCKET_NAME]
        same = rules.pattern_text(rules.event_pattern("Object Created", [f"bucket-{i:02d}" for i in range(25)]))
        assert json.loads(spies[HOME].client.describe_rule(Name=C0)["EventPattern"]) == json.loads(same)
        assert len(same) <= rules.EVENT_PATTERN_MAX_CHARS

    def test_the_longest_legal_names_fit_the_pattern_limit(self):
        names = [f"{i:02d}" + "a" * 59 + f"{i:02d}" for i in range(rules.RULE_BUCKET_LIMIT)]
        assert all(len(name) == 63 and _BUCKET_NAME.match(name) for name in names)
        for detail_type in rules.DETAIL_TYPES.values():
            text = rules.pattern_text(rules.event_pattern(detail_type, names))
            assert len(text) <= rules.EVENT_PATTERN_MAX_CHARS
        # The limit is enforced, not assumed.
        with pytest.raises(ValueError):
            rules.pattern_text(rules.event_pattern("Object Created", names * 2))


@pytest.mark.unit
class TestTheRulesAreWrittenOnlyWhenTheyChange:
    def test_a_second_run_writes_nothing(self, aws):
        table, spies = aws
        _put(table, _runtime("a", "rt-active", "active"))
        rules.lambda_handler({}, None)
        writes = sum(len(spy.puts) for spy in spies.values())
        summary = rules.lambda_handler({}, None)
        assert sum(len(spy.puts) for spy in spies.values()) == writes and summary["updated"] == 0

    def test_a_write_keeps_the_rules_state_description_and_bus(self, aws):
        table, spies = aws
        spies[HOME].client.disable_rule(Name=C0)
        _put(table, _runtime("a", "rt-active", "active"))
        rules.lambda_handler({}, None)
        [put] = [p for p in spies[HOME].puts if p["Name"] == C0]
        assert (put["State"], put["Description"], put["EventBusName"]) == (
            "DISABLED", "VAMS run-time bucket ingest", "default")
        assert spies[HOME].client.describe_rule(Name=C0)["State"] == "DISABLED"

    def test_a_missing_rule_is_reported_and_not_created(self, aws):
        table, spies = aws
        spies[OTHER].client.delete_rule(Name=D0)
        _put(table, _runtime("w", "rt-west", "active", region=OTHER))
        summary = rules.lambda_handler({}, None)
        assert summary["missing"] == 1
        assert [p["Name"] for p in spies[OTHER].puts] == [C0, C1, D1]
        with pytest.raises(ClientError):
            spies[OTHER].client.describe_rule(Name=D0)


@pytest.mark.unit
class TestTheHourlyRun:
    def test_an_active_bucket_without_eventbridge_is_reported(self, aws, capsys):
        # moto stores a bucket's EventBridgeConfiguration but does not return it, so the S3 answers are
        # given here as GetBucketNotificationConfiguration returns them.
        table, _ = aws
        answers = {"rt-on": {"EventBridgeConfiguration": {}, "QueueConfigurations": []},
                   "rt-off": {"QueueConfigurations": []}, "rt-pending-off": {}}
        s3 = MagicMock()
        s3.get_bucket_notification_configuration.side_effect = lambda Bucket, **_: answers[Bucket]
        _put(table, _runtime("on", "rt-on", "active"), _runtime("off", "rt-off", "active"),
             _runtime("off-2", "rt-off", "active", prefix="other/"),
             _runtime("pend", "rt-pending-off", "pending"))
        with patch.object(rules, "_s3_clients", {HOME: s3}):
            summary = rules.lambda_handler({"source": "aws.events", "detail-type": "Scheduled Event"}, None)
        assert sorted(summary["eventsOff"]) == ["off", "off-2"]
        # One read per bucket; the pending registration is not checked.
        assert sorted(c.kwargs["Bucket"] for c in s3.get_bucket_notification_configuration.call_args_list) == [
            "rt-off", "rt-on"]
        assert '"Reason": "eventBridgeOff"' in capsys.readouterr().out

    def test_every_read_names_the_bucket_owner(self, aws):
        table, _ = aws
        _put(table, _runtime("off", "rt-off", "active"))
        s3 = MagicMock()
        s3.get_bucket_notification_configuration.return_value = {}
        with patch.object(rules, "_s3_clients", {HOME: s3}):
            summary = rules.lambda_handler({"checkNotifications": True}, None)
        s3.get_bucket_notification_configuration.assert_called_once_with(Bucket="rt-off",
                                                                         ExpectedBucketOwner=ACCOUNT)
        assert summary["eventsOff"] == ["off"]

    def test_a_bucket_that_cannot_be_read_is_counted_not_reported_off(self, aws):
        table, _ = aws
        _put(table, _runtime("gone", "rt-gone", "active"))
        summary = rules.lambda_handler({"checkNotifications": True}, None)
        assert summary["eventsOff"] == [] and summary["notificationUnreadable"] == 1

    def test_a_read_the_bucket_policy_refuses_is_cannot_read_not_eventbridge_off(self, aws, capsys):
        # The function reaches a run-time bucket only through the bucket policy that admits the
        # deployment's read tag; a refusal says the policy is missing, not that EventBridge is off.
        table, _ = aws
        _put(table, _runtime("denied", "rt-denied", "active"), _runtime("off", "rt-off", "active"))
        s3 = MagicMock()

        def answer(Bucket, **_):
            if Bucket == "rt-denied":
                raise ClientError({"Error": {"Code": "AccessDenied", "Message": "Access Denied"}},
                                  "GetBucketNotificationConfiguration")
            return {}
        s3.get_bucket_notification_configuration.side_effect = answer
        with patch.object(rules, "_s3_clients", {HOME: s3}), \
                patch.object(rules.logger, "warning", wraps=rules.logger.warning) as warning:
            summary = rules.lambda_handler({"checkNotifications": True}, None)

        assert summary["eventsOff"] == ["off"] and summary["notificationUnreadable"] == 1
        output = capsys.readouterr().out + "\n".join(str(c.args[0]) for c in warning.call_args_list)
        metrics = {json.loads(line)["Reason"]: json.loads(line)[rules.METRIC]
                   for line in output.splitlines() if line.startswith("{") and f'"{rules.METRIC}"' in line}
        assert {k: v for k, v in metrics.items() if k != "ruleUpdated"} == {
            "eventBridgeOff": 1, "notificationUnreadable": 1}
        assert "registration denied" in output and "cannot be read: AccessDenied" in output
        assert "bucket policy does not let this deployment read them" in output
        # The refused bucket is not called off.
        assert "Run-time registration denied is active and its bucket no longer sends" not in output

    def test_a_status_change_does_not_read_the_buckets(self, aws):
        table, _ = aws
        _put(table, _runtime("off", "rt-off", "active"))
        s3 = MagicMock()
        with patch.object(rules, "_s3_clients", {HOME: s3}):
            summary = rules.lambda_handler({"reason": "update"}, None)
        s3.get_bucket_notification_configuration.assert_not_called()
        assert "eventsOff" not in summary


@pytest.mark.unit
class TestTheRuleConfiguration:
    @pytest.mark.parametrize("value", [
        "", "not json", "[]", "{}",
        # The shape before the variable carried the inputs of the names (a list of groups).
        json.dumps([{"region": "us-east-1", "bucketRegions": ["us-east-1"], "created": ["a"], "deleted": ["b"]}]),
        json.dumps({"ruleNameBase": "", "pairs": 1, "regions": ["us-east-1"]}),
        json.dumps({"ruleNameBase": "vams-x", "pairs": 0, "regions": ["us-east-1"]}),
        json.dumps({"ruleNameBase": "vams-x", "pairs": 11, "regions": ["us-east-1"]}),
        json.dumps({"ruleNameBase": "vams-x", "pairs": True, "regions": ["us-east-1"]}),
        json.dumps({"ruleNameBase": "vams-x", "pairs": "2", "regions": ["us-east-1"]}),
        json.dumps({"ruleNameBase": "vams-x", "pairs": 1, "regions": []}),
        json.dumps({"ruleNameBase": "vams-x", "pairs": 1, "regions": ["US-EAST-1"]}),
        json.dumps({"ruleNameBase": "vams-x", "pairs": 1, "regions": ["us-east-1", "us-east-1"]}),
        json.dumps({"ruleNameBase": "vams x", "pairs": 1, "regions": ["us-east-1"]}),
    ])
    def test_a_configuration_that_is_not_the_documented_shape_is_refused(self, value):
        with pytest.raises(rules.RulesConfigurationError):
            rules.rule_groups({"RUNTIME_BUCKET_RULES": value})

    @pytest.mark.parametrize("region", ["us-gov-west-1", "eusc-de-east-1", "ap-southeast-5"])
    def test_every_partitions_region_names_are_accepted(self, region):
        groups = rules.rule_groups({"RUNTIME_BUCKET_RULES": json.dumps(
            {"ruleNameBase": "vams-x", "pairs": 1, "regions": [region]})})
        assert groups[0]["region"] == region

    def test_the_groups_are_rebuilt_from_the_base_the_pair_count_and_the_regions(self):
        groups = rules.rule_groups({"RUNTIME_BUCKET_RULES": json.dumps(
            {"ruleNameBase": "vams-prod-us-east-1", "pairs": 2, "regions": ["us-east-1", "us-west-2", "eu-west-1"]})})
        created = ["vams-prod-us-east-1-rtBucketsCreated-0", "vams-prod-us-east-1-rtBucketsCreated-1"]
        deleted = ["vams-prod-us-east-1-rtBucketsDeleted-0", "vams-prod-us-east-1-rtBucketsDeleted-1"]
        assert groups == [
            {"region": "us-east-1", "bucketRegions": ["us-east-1", "us-west-2", "eu-west-1"],
             "created": created, "deleted": deleted},
            {"region": "us-west-2", "bucketRegions": ["us-west-2"], "created": created, "deleted": deleted},
            {"region": "eu-west-1", "bucketRegions": ["eu-west-1"], "created": created, "deleted": deleted},
        ]

    def test_the_rule_names_are_the_cdks(self):
        """One list of names pins this function and the CDK's runtimeBucketRuleNameFromBase (the infra test
        reads the same file), long names that keep a hash of the base included."""
        cases = json.loads((pathlib.Path(__file__).parent / "fixtures" / "runtime_bucket_rule_names.json")
                           .read_text())["names"]
        assert any(len(case["ruleNameBase"]) + 19 > rules.RULE_NAME_MAX for case in cases)
        for case in cases:
            name = rules.rule_name(case["ruleNameBase"], case["kind"], case["index"])
            assert name == case["name"]
            assert len(name) <= rules.RULE_NAME_MAX

    def test_the_largest_configuration_rebuilds_every_name_and_keeps_the_variable_small(self):
        """maxBuckets 250 (10 pairs) and a long base give 20 names in every Region, all within 64
        characters; the variable carries only the inputs."""
        value = json.dumps({"ruleNameBase": "vams-" + "p" * 60 + "-ap-southeast-2", "pairs": rules.MAX_RULE_PAIRS,
                            "regions": ["ap-southeast-2", "us-east-1", "us-west-2", "eu-west-1", "eu-central-1"]})
        groups = rules.rule_groups({"RUNTIME_BUCKET_RULES": value})
        assert len(value) < 300
        assert [len(g["created"]) for g in groups] == [10] * 5
        names = {name for g in groups for name in g["created"] + g["deleted"]}
        assert len(names) == 20 and all(len(name) <= 64 for name in names)


@pytest.mark.unit
class TestTheReconcileRequest:
    def test_an_asynchronous_invoke_of_the_named_function(self):
        client = MagicMock()
        assert rbe.request_rules_reconcile(client, "vams-rules", "register") is True
        client.invoke.assert_called_once()
        kwargs = client.invoke.call_args.kwargs
        assert (kwargs["FunctionName"], kwargs["InvocationType"]) == ("vams-rules", "Event")
        payload = json.loads(kwargs["Payload"])
        assert payload["reason"] == "register" and set(payload) == {"reason", rbe.RULES_REQUESTED_AT_FIELD}

    def test_a_failed_invoke_or_no_name_is_not_fatal(self):
        client = MagicMock()
        client.invoke.side_effect = ClientError({"Error": {"Code": "TooManyRequestsException"}}, "Invoke")
        assert rbe.request_rules_reconcile(client, "vams-rules", "delete") is False
        assert rbe.request_rules_reconcile(MagicMock(), "", "delete") is False

    def test_the_function_name_resolves_like_the_copy_engine(self):
        assert rbe.RULES_FUNCTION_RESOURCE_KEY.param_key == "lambdaFunctions/runtimeBucketRules"
        assert rbe.RULES_FUNCTION_RESOURCE_KEY.env_var_names == ("RUNTIME_BUCKET_RULES_FUNCTION_NAME",)
        from common.resourceNames import get_resource_name
        with patch.dict("os.environ", {"RUNTIME_BUCKET_RULES_FUNCTION_NAME": "vams-rules-fn"}):
            assert get_resource_name(rbe.RULES_FUNCTION_RESOURCE_KEY) == "vams-rules-fn"
