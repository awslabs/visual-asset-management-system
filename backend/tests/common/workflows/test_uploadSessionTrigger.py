# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The uploadSession trigger's matching, launch plan and launch claims (#2933)."""

import os

import boto3
import pytest
from moto import mock_aws

from backend.backend.common import uploadSessions as us
from backend.backend.common.workflows import uploadSessionTrigger as ust
from backend.backend.common.workflows import workflowRecords as wr

REGION = os.environ.get("AWS_DEFAULT_REGION", "us-east-1")
SESSION = "11111111-2222-3333-4444-555555555555"


def _row(database="db", workflow="wf", sort_key="uploadSession", **config):
    return {"workflowDatabaseId": database, "workflowId": workflow, "triggerType": sort_key, "enabled": True,
            "triggerConfig": config}


def _files(*items):
    return [{"relativeKey": key, "sizeBytes": size, "finalVersionId": f"v-{index}"}
            for index, (key, size) in enumerate(items)]


@pytest.mark.unit
class TestPrefilter:
    def test_a_completed_session_with_landed_files_fires(self):
        assert ust.session_prefilter(_row(), "db", us.SESSION_COMPLETED, {"DONE": 3})

    @pytest.mark.parametrize("status", [us.SESSION_COMPLETED_WITH_ERRORS, us.SESSION_FAILED, us.SESSION_CANCELLED,
                                        us.SESSION_EXPIRED, us.SESSION_OPEN, ""])
    def test_only_completed_fires(self, status):
        assert not ust.session_prefilter(_row(), "db", status, {"DONE": 3})

    def test_no_landed_file_does_not_fire(self):
        assert not ust.session_prefilter(_row(), "db", us.SESSION_COMPLETED, {"DONE": 0, "SKIPPED": 4})

    def test_a_disabled_row_does_not_fire(self):
        row = _row()
        row["enabled"] = False
        assert not ust.session_prefilter(row, "db", us.SESSION_COMPLETED, {"DONE": 1})

    def test_database_scope(self):
        assert not ust.session_prefilter(_row(database="other"), "db", us.SESSION_COMPLETED, {"DONE": 1})
        assert ust.session_prefilter(_row(database="GLOBAL"), "db", us.SESSION_COMPLETED, {"DONE": 1})

    def test_outcome_completed_refuses_a_session_with_skips(self):
        row = _row(outcome="completed")
        assert ust.session_prefilter(row, "db", us.SESSION_COMPLETED, {"DONE": 2})
        assert not ust.session_prefilter(row, "db", us.SESSION_COMPLETED, {"DONE": 2, "SKIPPED": 1})

    def test_outcome_completed_with_skips_needs_a_skip(self):
        row = _row(outcome="completedWithSkips")
        assert not ust.session_prefilter(row, "db", us.SESSION_COMPLETED, {"DONE": 2})
        assert ust.session_prefilter(row, "db", us.SESSION_COMPLETED, {"DONE": 2, "SKIPPED": 1})

    def test_file_count_limits_bound_the_landed_files(self):
        row = _row(minFiles=2, maxFiles=4)
        assert not ust.session_prefilter(row, "db", us.SESSION_COMPLETED, {"DONE": 1})
        assert ust.session_prefilter(row, "db", us.SESSION_COMPLETED, {"DONE": 4})
        assert not ust.session_prefilter(row, "db", us.SESSION_COMPLETED, {"DONE": 5})

    def test_a_count_of_zero_is_a_limit_not_an_absent_one(self):
        assert not ust.session_prefilter(_row(maxFiles=0), "db", us.SESSION_COMPLETED, {"DONE": 1})


@pytest.mark.unit
class TestAssetName:
    def test_no_pattern_matches_every_asset(self):
        assert ust.asset_name_matches(_row(), "anything")

    def test_wildcards_are_case_insensitive(self):
        row = _row(assetNamePattern="Chair-*")
        assert ust.asset_name_matches(row, "chair-001")
        assert not ust.asset_name_matches(row, "table-001")


@pytest.mark.unit
class TestSelectFiles:
    def test_any_mode_launches_with_the_files_that_pass(self):
        row = _row(inputFileFilters={"allow": ["*.glb"], "exclude": []})
        selected = ust.select_files(row, _files(("/a.glb", 1), ("/b.txt", 1), ("/c.glb", 1)))
        assert [item["relativeKey"] for item in selected] == ["/a.glb", "/c.glb"]

    def test_any_mode_with_no_passing_file_does_not_fire(self):
        row = _row(inputFileFilters={"allow": ["*.glb"], "exclude": []})
        assert ust.select_files(row, _files(("/b.txt", 1))) is None

    def test_all_mode_needs_every_file_to_pass(self):
        row = _row(fileMatchMode="all", inputFileFilters={"allow": ["*.glb"], "exclude": []})
        assert ust.select_files(row, _files(("/a.glb", 1), ("/b.txt", 1))) is None
        assert len(ust.select_files(row, _files(("/a.glb", 1), ("/b.glb", 1)))) == 2

    def test_no_filter_admits_every_file(self):
        assert len(ust.select_files(_row(), _files(("/a.glb", 1), ("/b.txt", 1)))) == 2

    def test_exclude_wins(self):
        row = _row(inputFileFilters={"allow": [], "exclude": ["*.tmp"]})
        assert [item["relativeKey"] for item in ust.select_files(row, _files(("/a.glb", 1), ("/b.tmp", 1)))] == ["/a.glb"]

    def test_byte_limits_bound_the_total(self):
        files = _files(("/a", 600), ("/b", 600))
        assert ust.select_files(_row(maxTotalBytes=1000), files) is None
        assert ust.select_files(_row(minTotalBytes=2000), files) is None
        assert len(ust.select_files(_row(minTotalBytes=1200, maxTotalBytes=1200), files)) == 2


@pytest.mark.unit
class TestPlan:
    def test_arity_none_launches_once_with_no_files(self):
        chunks, overflow = ust.plan_launches(_files(("/a", 1), ("/b", 1)), "none")
        assert chunks == [[]] and overflow == 0

    def test_arity_one_launches_per_file(self):
        chunks, overflow = ust.plan_launches(_files(("/a", 1), ("/b", 1), ("/c", 1)), "one")
        assert [len(chunk) for chunk in chunks] == [1, 1, 1] and overflow == 0

    def test_an_unreadable_arity_is_treated_as_one(self):
        chunks, _ = ust.plan_launches(_files(("/a", 1), ("/b", 1)), "")
        assert [len(chunk) for chunk in chunks] == [1, 1]

    def test_multi_chunks_above_one_thousand_files(self):
        files = _files(*[(f"/f{index}", 1) for index in range(2500)])
        chunks, overflow = ust.plan_launches(files, "multi")
        assert [len(chunk) for chunk in chunks] == [1000, 1000, 500] and overflow == 0
        flat = [item["relativeKey"] for chunk in chunks for item in chunk]
        assert flat == [item["relativeKey"] for item in files]

    def test_a_thousand_files_are_one_launch(self):
        chunks, _ = ust.plan_launches(_files(*[(f"/f{index}", 1) for index in range(1000)]), "multi")
        assert len(chunks) == 1

    def test_launches_are_bounded_and_the_rest_counted(self):
        files = _files(*[(f"/f{index}", 1) for index in range(ust.MAX_LAUNCHES_PER_SESSION_TRIGGER + 7)])
        chunks, overflow = ust.plan_launches(files, "one")
        assert len(chunks) == ust.MAX_LAUNCHES_PER_SESSION_TRIGGER and overflow == 7

    def test_the_body_carries_the_landed_versions_and_the_session_group(self):
        body = ust.build_execute_body(
            _row(), "db", "asset1", _files(("/a.glb", 1)), SESSION)
        assert body["inputFiles"] == [{"databaseId": "db", "assetId": "asset1", "relativeFileKey": "/a.glb",
                                       "versionId": "v-0"}]
        assert body["outputAssetId"] == "asset1" and body["outputDatabaseId"] == "db"
        assert body["triggerType"] == "uploadSession" and body["executionGroupId"] == f"us-{SESSION}-{ust.claim_key(_row(), 0)}"
        assert len(body["executionGroupId"]) <= 64

    def test_the_body_takes_the_triggers_default_templates(self):
        row = _row(defaultTemplateIds={"db:pipe": "tpl"})
        assert ust.build_execute_body(row, "db", "a", [], SESSION)["pipelineExecutionParameters"] == {
            "pipe": {"templateId": "tpl"}}

    def test_claim_keys_differ_per_trigger_and_chunk(self):
        first, second = _row(sort_key="uploadSession"), _row(sort_key="uploadSession#b")
        keys = {ust.claim_key(first, 0), ust.claim_key(first, 1), ust.claim_key(second, 0), ust.overflow_key(first)}
        assert len(keys) == 4


@pytest.mark.unit
class TestCanonicalKey:
    def test_a_slashed_key_is_kept(self):
        assert ust.canonical_relative_key({"relativeKey": "/a/b.glb", "finalKey": "x/a/b.glb"}, "x/") == "/a/b.glb"

    def test_an_unslashed_key_gets_the_path_the_file_landed_at(self):
        assert ust.canonical_relative_key({"relativeKey": "a/b.glb", "finalKey": "x/a/b.glb"}, "x/") == "/a/b.glb"

    def test_a_full_key_registered_without_a_slash_gives_its_path_in_the_asset(self):
        assert ust.canonical_relative_key({"relativeKey": "x/a/b.glb", "finalKey": "x/a/b.glb"}, "x/") == "/a/b.glb"

    def test_without_a_known_location_the_slash_is_added(self):
        assert ust.canonical_relative_key({"relativeKey": "a/b.glb", "finalKey": "x/a/b.glb"}) == "/a/b.glb"

    def test_a_key_outside_the_location_falls_back_to_the_slash(self):
        assert ust.canonical_relative_key({"relativeKey": "a.glb", "finalKey": "y/a.glb"}, "x/") == "/a.glb"

    def test_the_items_are_not_changed(self):
        items = [{"relativeKey": "a.glb", "finalKey": "x/a.glb"}]
        assert ust.canonical_files(items, "x/")[0]["relativeKey"] == "/a.glb"
        assert items[0]["relativeKey"] == "a.glb"


@pytest.mark.unit
class TestRecords:
    def test_the_trigger_config_carries_the_session_fields(self):
        config = wr.build_upload_session_trigger_config(
            {"allow": ["*.glb"], "exclude": []}, {}, None, "all", "completed", "Chair*", 1, 9, None, 100)
        assert config["fileMatchMode"] == "all" and config["outcome"] == "completed"
        assert config["assetNamePattern"] == "Chair*"
        assert (config["minFiles"], config["maxFiles"], config["maxTotalBytes"]) == (1, 9, 100)
        assert "minTotalBytes" not in config

    def test_the_trigger_kinds_name_both_types(self):
        assert wr.TRIGGER_TYPES == ("fileUpload", "uploadSession")


@pytest.mark.unit
class TestExecutionLookup:
    def test_a_group_with_an_execution_is_found_and_another_is_not(self):
        from unittest.mock import MagicMock
        table = MagicMock()
        table.query.return_value = {"Items": [{"executionGroupId": "g1"}]}
        assert ust.execution_in_group(table, "g1") is True
        kwargs = table.query.call_args.kwargs
        assert kwargs["IndexName"] == "WorkflowExecutionsByGroupGSI" and kwargs["Limit"] == 1
        table.query.return_value = {"Items": []}
        assert ust.execution_in_group(table, "g2") is False


@pytest.fixture
def uploads():
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name=REGION)
        table = resource.create_table(
            TableName="uploads",
            KeySchema=[{"AttributeName": "uploadId", "KeyType": "HASH"},
                       {"AttributeName": "assetId", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "uploadId", "AttributeType": "S"},
                                  {"AttributeName": "assetId", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST")
        table.put_item(Item={"uploadId": SESSION, "assetId": "a1", "resumable": True, "status": "COMPLETED"})
        yield table


def _claims(table):
    return table.get_item(Key={"uploadId": SESSION, "assetId": "a1"})["Item"].get(ust.CLAIMS_ATTRIBUTE)


@pytest.mark.unit
class TestClaims:
    def test_a_missing_head_cannot_be_claimed(self, uploads):
        assert ust.ensure_claim_map(uploads, "99999999-2222-3333-4444-555555555555", "a1") is False
        assert uploads.scan()["Count"] == 1

    def test_the_first_claim_wins_and_a_repeat_loses(self, uploads):
        assert ust.ensure_claim_map(uploads, SESSION, "a1")
        assert ust.claim_launch(uploads, SESSION, "a1", "k-0", now=1000) is True
        assert ust.claim_launch(uploads, SESSION, "a1", "k-0", now=1001) is False
        assert ust.claim_launch(uploads, SESSION, "a1", "k-1", now=1001) is True

    def test_ensure_keeps_the_claims_already_made(self, uploads):
        ust.ensure_claim_map(uploads, SESSION, "a1")
        ust.claim_launch(uploads, SESSION, "a1", "k-0", now=1000)
        assert ust.ensure_claim_map(uploads, SESSION, "a1")
        assert "k-0" in _claims(uploads)

    def test_a_claim_cannot_be_taken_before_the_map_exists(self, uploads):
        assert ust.claim_launch(uploads, SESSION, "a1", "k-0", now=1000) is False

    def test_a_confirmed_claim_is_never_taken_over(self, uploads):
        ust.ensure_claim_map(uploads, SESSION, "a1")
        ust.claim_launch(uploads, SESSION, "a1", "k-0", now=1000)
        ust.confirm_launch(uploads, SESSION, "a1", "k-0")
        assert ust.claim_launch(uploads, SESSION, "a1", "k-0", now=1000 + 10 * ust.CLAIM_STALE_SECONDS) is False

    def test_an_unconfirmed_claim_goes_stale_and_is_taken_over(self, uploads):
        ust.ensure_claim_map(uploads, SESSION, "a1")
        ust.claim_launch(uploads, SESSION, "a1", "k-0", now=1000)
        assert ust.claim_launch(uploads, SESSION, "a1", "k-0", now=1000 + ust.CLAIM_STALE_SECONDS - 1) is False
        assert ust.claim_launch(uploads, SESSION, "a1", "k-0", now=1000 + ust.CLAIM_STALE_SECONDS + 1) is True

    def test_a_released_claim_can_be_claimed_again(self, uploads):
        ust.ensure_claim_map(uploads, SESSION, "a1")
        ust.claim_launch(uploads, SESSION, "a1", "k-0", now=1000)
        ust.release_launch(uploads, SESSION, "a1", "k-0")
        assert ust.claim_launch(uploads, SESSION, "a1", "k-0", now=1001) is True

    def test_the_overflow_is_recorded_once(self, uploads):
        ust.ensure_claim_map(uploads, SESSION, "a1")
        ust.record_overflow(uploads, SESSION, "a1", "k-overflow", 7)
        ust.record_overflow(uploads, SESSION, "a1", "k-overflow", 9)
        assert _claims(uploads)["k-overflow"]["filesNotLaunched"] == 7

    def test_a_claim_leaves_the_rest_of_the_head_alone(self, uploads):
        ust.ensure_claim_map(uploads, SESSION, "a1")
        ust.claim_launch(uploads, SESSION, "a1", "k-0", now=1000)
        item = uploads.get_item(Key={"uploadId": SESSION, "assetId": "a1"})["Item"]
        assert item["status"] == "COMPLETED" and item["resumable"] is True
