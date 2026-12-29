# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Bucket registration identity (#1889, #1927, #1978): the behaviour of the asset buckets table populator,
run as deployed (`lambda_handler`) against the recording fakes of `_populatorHarness.py`.

- a registration is matched on its bucket name and its prefix with one trailing `/`, read from the stored
  row, so a prefix whose spelling changed keeps its bucketId and its stored key;
- the scan is paged to the end;
- a row whose registration left the configuration is retired (kept, `isDefault` cleared), never deleted,
  and only on Create and Update;
- two rows for one registration are both kept: the one assets reference (one Query per row on the asset
  table's bucketId index) answers lookups and carries `isDefault`, the other names it;
- a configured row is merged, never replaced; a run-time row of another location is never touched;
- a configured prefix that newly overlaps a stored registration the configuration does not include fails
  the deployment before any write, except on a rollback, which is read from the stack's status.

Moved from the infra tests that ran the populator's inline source (`populateS3AssetBucketsTableIdentity`).
"""

import pytest

from backend.tests.handlers.buckets._populatorHarness import (
    PARENT_ID, STACK_ID, bucket, non_scan_calls, puts, retires, row, row_of, run_case, writes)


def _default_a():
    return row("id-a", "b", "assets/", sort_prefix="assets", isDefault=True)


def _default_b():
    return row("id-b", "b", "assets/", isDefault=True)


@pytest.mark.unit
class TestRegistrationMatching:
    def test_a_prefix_whose_spelling_changed_keeps_its_bucket_id_and_its_stored_item(self):
        # Stored before the edit as 'assets' (sort key b:assets); the configuration now says 'assets/'.
        result = run_case([_default_a()], [bucket("b", "assets/", default=True)])
        assert result["ok"] is True
        assert len(result["rows"]) == 1
        assert result["rows"][0]["bucketId"] == "id-a"
        assert result["rows"][0]["sortKey"] == "b:assets"
        assert result["rows"][0]["baseAssetsPrefix"] == "assets/"
        assert result["rows"][0]["isDefault"] is True
        assert writes(result) == [{"op": "write", "bucketId": "id-a", "sortKey": "b:assets"}]

    def test_a_doubled_trailing_slash_is_the_same_registration_written_with_one_slash(self):
        result = run_case([row("id-a", "b", "assets//")], [bucket("b", "assets")])
        assert len(result["rows"]) == 1
        assert result["rows"][0]["bucketId"] == "id-a"
        assert result["rows"][0]["baseAssetsPrefix"] == "assets/"

    def test_the_scan_is_paged_to_the_end_so_a_row_on_a_later_page_keeps_its_bucket_id(self):
        result = run_case([row("id-1", "b", "one/"), row("id-2", "b", "two/"), row("id-3", "c", "/")],
                          [bucket("c", "/", default=True)], page_size=1)
        assert result["ok"] is True
        assert result["calls"], "the populator recorded no calls"
        assert len([call for call in result["calls"] if call["op"] == "scan"]) > 1
        row_of(result, "id-3")
        assert len(result["rows"]) == 3

    def test_a_new_registration_gets_a_new_bucket_id_and_a_sort_key_with_one_trailing_slash(self):
        result = run_case([], [bucket("b", "new", default=True)], request_type="Create")
        assert result["ok"] is True
        assert len(result["rows"]) == 1
        assert result["rows"][0]["sortKey"] == "b:new/"
        assert result["rows"][0]["baseAssetsPrefix"] == "new/"

    def test_two_configuration_entries_for_one_registration_fail_the_deployment(self):
        result = run_case([], [bucket("b", "assets"), bucket("b", "assets/")])
        assert result["ok"] is False
        assert "register bucket b under the prefix assets/" in result["error"]


@pytest.mark.unit
class TestRegistrationsThatLeftTheConfiguration:
    def test_are_retired_with_is_default_cleared_and_never_deleted(self):
        result = run_case([row("id-a", "b", "a/", isDefault=True), row("id-x", "c", "x/", isDefault=True)],
                          [bucket("b", "a/", default=True)])
        assert result["ok"] is True
        assert row_of(result, "id-x")["retired"] is True and row_of(result, "id-x")["isDefault"] is False
        assert row_of(result, "id-a")["retired"] is None and row_of(result, "id-a")["isDefault"] is True
        assert result["calls"], "the populator recorded no calls"
        assert not any(call["op"] == "delete" for call in result["calls"])
        assert result["data"]["RetiredRegistrations"] == "id-x"

    def test_a_retired_registration_configured_again_keeps_its_bucket_id_and_loses_the_flag(self):
        result = run_case([row("id-a", "b", "a/", retired=True, retiredAt="2026-01-01T00:00:00Z")],
                          [bucket("b", "a/", default=True)])
        assert len(result["rows"]) == 1
        assert result["rows"][0]["bucketId"] == "id-a"
        assert result["rows"][0]["retired"] is None and result["rows"][0]["isDefault"] is True
        # It also loses retiredAt and becomes a configuration row.
        assert result["rows"][0]["retiredAt"] is None and result["rows"][0]["source"] == "static"

    def test_the_removal_is_recorded_in_front_of_the_rows_history(self):
        older = [{"at": "2026-01-01T00:00:00+00:00", "from": "runtime:active", "to": "static:active",
                  "by": "deployment"}]
        result = run_case([row("id-a", "b", "a/", isDefault=True),
                           row("id-x", "c", "x/", source="static", transitions=older),
                           row("id-y", "c", "y/")],
                          [bucket("b", "a/", default=True)])
        assert result["ok"] is True
        for bucket_id, previous in (("id-x", older), ("id-y", [])):
            item = result["items"][bucket_id + "|c:" + bucket_id[-1] + "/"]
            assert item["transitions"] == [{"at": item["retiredAt"], "from": "static:active",
                                            "to": "static:disconnected", "by": "deployment"}] + previous
        # The row the configuration names records nothing.
        assert "transitions" not in result["items"]["id-a|b:a/"]

    def test_a_retired_row_configured_again_records_its_return(self):
        removal = [{"at": "2026-01-01T00:00:00Z", "from": "static:active", "to": "static:disconnected",
                    "by": "deployment"}]
        result = run_case([row("id-a", "b", "a/", retired=True, retiredAt="2026-01-01T00:00:00Z",
                               transitions=removal)],
                          [bucket("b", "a/", default=True)])
        item = result["items"]["id-a|b:a/"]
        assert item["transitions"][1:] == removal
        assert {key: item["transitions"][0][key] for key in ("from", "to", "by")} == {
            "from": "static:disconnected", "to": "static:active", "by": "deployment"}

    def test_a_row_already_retired_is_not_written_again(self):
        result = run_case([row("id-a", "b", "a/", isDefault=True), row("id-x", "c", "x/", retired=True)],
                          [bucket("b", "a/", default=True)])
        assert retires(result) == []
        assert row_of(result, "id-x")["retired"] is True

    @pytest.mark.parametrize("request_type,buckets", [
        ("Delete", [bucket("b", "a/", default=True)]),
        ("Update", []),
    ], ids=["delete", "emptyList"])
    def test_a_delete_event_and_an_empty_bucket_list_retire_nothing(self, request_type, buckets):
        stored = ([row("id-a", "b", "a/", isDefault=True), row("id-x", "c", "x/")] if request_type == "Delete"
                  else [row("id-x", "c", "x/")])
        result = run_case(stored, buckets, request_type=request_type)
        assert result["ok"] is True
        assert retires(result) == []
        assert row_of(result, "id-x")["retired"] is None


@pytest.mark.unit
class TestStackDelete:
    def test_a_delete_succeeds_when_the_versioning_setting_cannot_be_read_and_touches_no_row(self):
        result = run_case([row("id-a", "b", "a/", isDefault=True)], [bucket("b", "a/", default=True)],
                          request_type="Delete", versioning_error="AccessDenied")
        assert result["ok"] is True
        assert result["data"]["Message"] == "Delete: nothing to do"
        assert result["calls"] == []
        assert row_of(result, "id-a")["retired"] is None

    def test_the_same_unreadable_setting_still_fails_an_update(self):
        result = run_case([row("id-a", "b", "a/", isDefault=True)], [bucket("b", "a/", default=True)],
                          request_type="Update", versioning_error="AccessDenied")
        assert result["ok"] is False


@pytest.mark.unit
class TestTwoRowsForOneRegistration:
    def test_the_row_assets_reference_answers_lookups_and_is_the_only_default(self):
        result = run_case([_default_a(), _default_b()], [bucket("b", "assets/", default=True)],
                          referenced=["id-a"])
        assert result["ok"] is True
        assert row_of(result, "id-a")["isDefault"] is True
        assert row_of(result, "id-a")["duplicateOfBucketId"] is None
        assert row_of(result, "id-b")["isDefault"] is False
        assert row_of(result, "id-b")["duplicateOfBucketId"] == "id-a"
        assert row_of(result, "id-b")["retired"] is None
        assert "id-a answers lookups" in result["data"]["DuplicateRegistrations"]
        # One Query of one item per row on the bucketId index, and no scan of the asset table.
        assert len(result["assetCalls"]) == 2
        for call in result["assetCalls"]:
            assert (call["index"], call["key"], call["limit"]) == ("BucketIdGSI", "bucketId", 1)

    def test_a_primary_chosen_by_an_earlier_deployment_stays_the_primary(self):
        result = run_case([row("id-a", "b", "assets/", sort_prefix="assets", isDefault=True),
                           row("id-b", "b", "assets/", duplicateOfBucketId="id-a")],
                          [bucket("b", "assets/", default=True)], referenced=["id-b"])
        assert row_of(result, "id-a")["isDefault"] is True
        assert row_of(result, "id-a")["duplicateOfBucketId"] is None
        assert row_of(result, "id-b")["duplicateOfBucketId"] == "id-a"
        assert result["assetCalls"] == []

    @pytest.mark.parametrize("options", [
        {"referenced": ["id-a", "id-b"]},
        {},
        {"asset_fail": True},
        {"with_asset_table": False},
    ], ids=["bothReferenced", "noneReferenced", "referenceReadFails", "withoutAssetTable"])
    def test_both_rows_are_kept_and_the_row_the_configuration_spells_answers_lookups(self, options):
        result = run_case([_default_a(), _default_b()], [bucket("b", "assets/", default=True)], **options)
        assert result["ok"] is True
        assert len(result["rows"]) == 2
        assert row_of(result, "id-b")["isDefault"] is True
        assert row_of(result, "id-b")["duplicateOfBucketId"] is None
        assert row_of(result, "id-a")["isDefault"] is False
        assert row_of(result, "id-a")["duplicateOfBucketId"] == "id-b"
        assert row_of(result, "id-a")["sortKey"] == "b:assets"

    def test_rows_of_a_registration_that_left_the_configuration_are_retired_together(self):
        result = run_case([_default_a(), row("id-b", "b", "assets/", duplicateOfBucketId="id-a"),
                           row("id-c", "c", "/")], [bucket("c", "/", default=True)])
        for bucket_id in ("id-a", "id-b"):
            assert row_of(result, bucket_id)["retired"] is True
            assert row_of(result, bucket_id)["isDefault"] is False


@pytest.mark.unit
class TestRecordFieldsAndTheMergeWrite:
    def test_a_configured_row_is_merged_never_replaced(self):
        result = run_case(
            [row("id-a", "b", "assets/", isDefault=True, assetLayout="{assetId}", isAccelerated=True,
                 bucketKmsKeyArn="arn:aws:kms:us-east-1:111111111111:key/old")],
            [bucket("b", "assets/", default=True, defaultSyncDatabaseId="db1")])
        assert result["ok"] is True
        assert puts(result) == []
        assert writes(result) == [{"op": "write", "bucketId": "id-a", "sortKey": "b:assets/"}]
        item = result["items"]["id-a|b:assets/"]
        assert item["assetLayout"] == "{assetId}"
        assert item["source"] == "static" and item["defaultSyncDatabaseId"] == "db1"
        assert item["isDefault"] is True
        # Owned fields the configuration no longer gives are removed, as the whole-item write did.
        assert "isAccelerated" not in item and "bucketKmsKeyArn" not in item

    def test_an_existing_row_gains_source_the_fallback_database_and_the_key(self):
        result = run_case(
            [row("id-a", "b", "assets/", isDefault=True),
             row("id-r", "c", "/", retired=True, retiredAt="2026-01-01T00:00:00Z")],
            [bucket("b", "assets/", default=True, defaultSyncDatabaseId="db1",
                    bucketKmsKeyArn="arn:aws:kms:us-east-1:111111111111:key/k1")])
        assert result["ok"] is True
        added = row_of(result, "id-a")
        assert added["sortKey"] == "b:assets/" and added["source"] == "static"
        assert added["defaultSyncDatabaseId"] == "db1"
        assert added["bucketKmsKeyArn"] == "arn:aws:kms:us-east-1:111111111111:key/k1"
        assert added["retired"] is None
        assert row_of(result, "id-r")["retired"] is True
        assert row_of(result, "id-r")["retiredAt"] == "2026-01-01T00:00:00Z"
        assert retires(result) == []
        assert [entry["bucketId"] for entry in result["rows"]] == ["id-a", "id-r"]

    def test_tag_synced_objects_is_written_on_every_row_true_unless_the_entry_says_false(self):
        result = run_case([], [bucket("a", "/", default=True, tagSyncedObjects=True),
                               bucket("b", "data/", tagSyncedObjects=False),
                               {"bucketName": "c", "prefix": "/", "bucketRegion": "us-east-1"}],
                          request_type="Create")
        assert result["ok"] is True
        by_name = {entry["sortKey"].split(":")[0]: entry["tagSyncedObjects"] for entry in result["rows"]}
        assert by_name == {"a": True, "b": False, "c": True}

    def test_a_row_added_at_run_time_survives_a_deployment_unchanged(self):
        result = run_case(
            [row("id-a", "b", "a/", isDefault=True),
             row("id-rt", "r", "rt/", source="runtime", status="active", createdBy="admin",
                 defaultSyncDatabaseId="dbr")],
            [bucket("b", "a/", default=True, defaultSyncDatabaseId="db1")], runtime_registration_enabled="true")
        assert result["ok"] is True
        assert result["items"]["id-rt|r:rt/"] == {
            "bucketId": "id-rt", "bucketName:baseAssetsPrefix": "r:rt/", "bucketName": "r",
            "baseAssetsPrefix": "rt/", "isDefault": False, "source": "runtime", "status": "active",
            "createdBy": "admin", "defaultSyncDatabaseId": "dbr"}
        assert result["calls"], "the populator recorded no calls"
        assert [call for call in result["calls"] if call.get("bucketId") == "id-rt"] == []
        assert result["data"]["RetiredRegistrations"] == ""

    def test_a_configured_entry_adopts_the_runtime_row_of_the_same_bucket_and_prefix(self):
        # Before the deploy adopted run-time registrations (#1735) it failed here with the stored-overlap message.
        result = run_case([row("id-rt", "b", "a/", source="runtime", status="active")],
                          [bucket("b", "a/", default=True, defaultSyncDatabaseId="db1")])
        assert result["ok"] is True
        assert [entry["bucketId"] for entry in result["rows"]] == ["id-rt"]
        item = result["items"]["id-rt|b:a/"]
        assert item["source"] == "static" and "status" not in item and item["isDefault"] is True
        assert result["data"]["AdoptedRegistrations"].startswith("id-rt (b prefix a/, was runtime:active")


# A configured prefix that equals or nests with a stored row the configuration does not include fails the
# deployment before anything is written.
@pytest.mark.unit
class TestOverlapWithStoredRegistrations:
    def test_a_configured_prefix_nested_in_a_retired_registrations_prefix_fails_before_any_write(self):
        result = run_case([row("id-old", "b", "assets/", retired=True), row("id-c", "c", "/", isDefault=True)],
                          [bucket("c", "/", default=True, defaultSyncDatabaseId="db1"),
                           bucket("b", "assets/team1/", defaultSyncDatabaseId="db1")])
        assert result["ok"] is False
        assert ("bucket b cannot be registered under the prefix assets/team1/: it overlaps the prefix assets/ "
                "of the stored registration id-old (retired)") in result["error"]
        assert "Choose a prefix that does not overlap assets/" in result["error"]
        assert "Overlapping bucket registrations" in result["error"]
        assert non_scan_calls(result) == []
        assert [entry["bucketId"] for entry in result["rows"]] == ["id-c", "id-old"]

    @pytest.mark.parametrize("stored,configured,configured_prefix,stored_prefix,state", [
        ([row("id-old", "b", "assets/team1/", retired=True)], "assets/", "assets/", "assets/team1/", "retired"),
        ([row("id-old", "b", "/", retired=True)], "x/", "x/", "/", "retired"),
        ([row("id-old", "b", "old/", isDefault=True)], "old/new/", "old/new/", "old/", "no longer configured"),
        ([row("id-rt", "b", "rt/", source="runtime", status="pending")], "rt/sub/", "rt/sub/", "rt/",
         "added at run time"),
    ], ids=["retiredNestedInConfigured", "retiredRootOverlaps", "nestedInRowBeingRetired", "nestedInRuntimeRow"])
    def test_fails_naming_both_prefixes(self, stored, configured, configured_prefix, stored_prefix, state):
        result = run_case(stored, [bucket("b", configured, default=True, defaultSyncDatabaseId="db1")])
        assert result["ok"] is False
        assert f"under the prefix {configured_prefix}: it overlaps the prefix {stored_prefix} " in result["error"]
        assert f"({state})" in result["error"]
        assert non_scan_calls(result) == []

    def test_prefixes_that_only_share_leading_characters_and_other_buckets_do_not_overlap(self):
        result = run_case([row("id-old", "b", "assets/", retired=True),
                           row("id-o", "o", "assets/team1/", retired=True)],
                          [bucket("b", "assets2/", default=True, defaultSyncDatabaseId="db1")])
        assert result["ok"] is True
        assert len(writes(result)) == 1

    def test_a_delete_event_is_never_blocked_by_the_check(self):
        result = run_case([row("id-old", "b", "assets/", retired=True)],
                          [bucket("b", "assets/team1/", default=True, defaultSyncDatabaseId="db1")],
                          request_type="Delete")
        assert result["ok"] is True

    def test_a_configured_registration_that_already_has_a_row_is_not_refused_for_a_stored_overlap(self):
        # A release before the check kept b:assets/ active after its entry moved to b:assets/team1/. The
        # same input is the rollback of that upgrade, so refusing it would leave the stack unable to roll back.
        result = run_case([row("id-old", "b", "assets/", isDefault=True), row("id-t", "b", "assets/team1/")],
                          [bucket("b", "assets/team1/", default=True, defaultSyncDatabaseId="db1")])
        assert result["ok"] is True
        assert result["data"]["StoredOverlaps"] == \
            "b prefix assets/team1/ overlaps stored registration id-old (prefix assets/)"
        assert row_of(result, "id-old")["retired"] is True and row_of(result, "id-old")["isDefault"] is False
        assert row_of(result, "id-t")["retired"] is None and row_of(result, "id-t")["isDefault"] is True

    @pytest.mark.parametrize("stored,buckets,configured,stored_prefix,state,stored_id,options", [
        ([row("id-wide", "b", "assets/", retired=True), row("id-team", "b", "assets/team1/", isDefault=True)],
         [bucket("b", "assets/", default=True, defaultSyncDatabaseId="db1")],
         "assets/", "assets/team1/", "no longer configured", "id-team",
         {"timestamp": "2026-11-26T02:00:00.000Z", "old_timestamp": "2026-11-25T02:00:00.000Z"}),
        ([row("id-wide", "b", "assets/", retired=True), row("id-team", "b", "assets/team1/", retired=True),
          row("id-c", "c", "/", isDefault=True)],
         [bucket("c", "/", default=True, defaultSyncDatabaseId="db1"),
          bucket("b", "assets/", defaultSyncDatabaseId="db1")],
         "assets/", "assets/team1/", "retired", "id-team", {}),
        ([row("id-wide", "b", "assets/", retired=True), row("id-team", "b", "assets/team1/", retired=True),
          row("id-c", "c", "/", isDefault=True)],
         [bucket("c", "/", default=True, defaultSyncDatabaseId="db1"),
          bucket("b", "assets/team1/", defaultSyncDatabaseId="db1")],
         "assets/team1/", "assets/", "retired", "id-wide",
         {"timestamp": "2026-11-26T02:00:00.000Z", "old_timestamp": "2026-11-25T02:00:00.000Z"}),
    ], ids=["reactivateOverActive", "reactivateOverRetired", "forwardReactivatesOverlap"])
    def test_configuring_a_retired_registration_again_is_refused_when_it_overlaps(
            self, stored, buckets, configured, stored_prefix, state, stored_id, options):
        result = run_case(stored, buckets, **options)
        assert result["ok"] is False
        assert (f"cannot be registered under the prefix {configured}: it overlaps the prefix {stored_prefix} "
                f"of the stored registration {stored_id} ({state})") in result["error"]
        # Refused before any write: every row is as stored.
        assert non_scan_calls(result) == []

    @staticmethod
    def _rollback_rows():
        return [row("id-wide", "b", "assets/", retired=True), row("id-team", "b", "assets/team1/", retired=True),
                row("id-c", "c", "/", isDefault=True)]

    @staticmethod
    def _rollback_buckets():
        return [bucket("c", "/", default=True, defaultSyncDatabaseId="db1"),
                bucket("b", "assets/team1/", defaultSyncDatabaseId="db1")]

    @pytest.mark.parametrize("options,described", [
        ({"timestamp": "2026-11-25T02:00:00.000Z", "old_timestamp": "2026-11-26T02:00:00.000Z",
          "stack_status": "UPDATE_ROLLBACK_IN_PROGRESS"}, [STACK_ID]),
        ({"stack_status": "UPDATE_IN_PROGRESS", "parent_status": "UPDATE_ROLLBACK_IN_PROGRESS"},
         [STACK_ID, PARENT_ID]),
    ], ids=["rollbackReactivatesOverlap", "parentRollbackReactivatesOverlap"])
    def test_a_rollback_that_reactivates_an_overlapping_registration_is_reported_not_refused(
            self, options, described):
        result = run_case(self._rollback_rows(), self._rollback_buckets(), **options)
        assert result["ok"] is True
        assert row_of(result, "id-team")["retired"] is None
        assert row_of(result, "id-wide")["retired"] is True
        assert result["data"]["StoredOverlaps"] == \
            "b prefix assets/team1/ overlaps stored registration id-wide (prefix assets/)"
        # A rollback is read from the stack's status: its own, and its parent's when its own is not one.
        assert result["describeStacks"] == described
        assert result["cloudformationClients"] == [
            {"service": "cloudformation", "config": {"retries": {"mode": "standard", "max_attempts": 10}}}]

    def test_a_forward_update_reads_both_statuses_with_the_standard_retry_mode(self):
        result = run_case(self._rollback_rows(), self._rollback_buckets(),
                          timestamp="2026-11-26T02:00:00.000Z", old_timestamp="2026-11-25T02:00:00.000Z")
        assert result["describeStacks"] == [STACK_ID, PARENT_ID]
        assert result["cloudformationClients"] == [
            {"service": "cloudformation", "config": {"retries": {"mode": "standard", "max_attempts": 10}}}]

    def test_a_create_is_never_a_rollback_and_reads_no_stack(self):
        result = run_case([], [bucket("b", "new", default=True)], request_type="Create")
        assert result["describeStacks"] == []
        assert result["cloudformationClients"] == []

    @staticmethod
    def _r1_rows():
        return [row("id-old", "b", "/", retired=True), row("id-c", "c", "/", isDefault=True)]

    @staticmethod
    def _r1_buckets():
        return [bucket("c", "/", default=True, defaultSyncDatabaseId="db1"),
                bucket("b", "new1978/", defaultSyncDatabaseId="db1")]

    def test_a_rollback_status_is_a_rollback_whatever_the_synth_timestamps_say(self):
        result = run_case(self._r1_rows(), self._r1_buckets(), timestamp="2026-11-26T02:00:00.000Z",
                          old_timestamp="2026-11-25T02:00:00.000Z", stack_status="UPDATE_ROLLBACK_IN_PROGRESS")
        assert result["ok"] is True
        assert result["data"]["StoredOverlaps"] == "b prefix new1978/ overlaps stored registration id-old (prefix /)"

    @pytest.mark.parametrize("options,described", [
        # A forward deploy of an assembly synthesized before the stack's last deployment.
        ({"timestamp": "2026-11-26T05:49:00.000Z", "old_timestamp": "2026-11-26T05:50:00.000Z"}, None),
        # A stack status that cannot be read (fail closed).
        ({"timestamp": "2026-11-26T05:49:00.000Z", "old_timestamp": "2026-11-26T05:50:00.000Z",
          "stack_error": "AccessDenied"}, None),
        # An event that names no stack.
        ({"stack_status": "UPDATE_ROLLBACK_IN_PROGRESS", "with_stack_id": False}, []),
        # A forward update of a stack that is not nested: only its own status is read.
        ({"nested": False}, [STACK_ID]),
        # The cleanup after a rollback is not a rollback in progress (it sends Delete requests only).
        ({"stack_status": "UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS",
          "parent_status": "UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS"}, None),
    ], ids=["olderSynthForwardRefused", "stackStatusUnreadable", "eventWithoutStackId", "notNestedForward",
            "cleanupStatusIsNotRollback"])
    def test_runs_the_overlap_check_and_refuses_the_new_overlapping_prefix(self, options, described):
        result = run_case(self._r1_rows(), self._r1_buckets(), **options)
        assert result["ok"] is False
        assert ("cannot be registered under the prefix new1978/: it overlaps the prefix / of the stored "
                "registration id-old (retired)") in result["error"]
        assert non_scan_calls(result) == []
        if described is not None:
            assert result["describeStacks"] == described
        if options.get("stack_error"):
            assert result["cloudformationClients"] == [
                {"service": "cloudformation", "config": {"retries": {"mode": "standard", "max_attempts": 10}}}]

    def test_the_rollback_of_a_refused_addition_succeeds(self):
        # CloudFormation sends the previous properties to the updated function; they add nothing.
        result = run_case([row("id-old", "b", "assets/", retired=True), row("id-c", "c", "/", isDefault=True)],
                          [bucket("c", "/", default=True, defaultSyncDatabaseId="db1")])
        assert result["ok"] is True
        assert result["data"]["StoredOverlaps"] == ""
        assert row_of(result, "id-old")["retired"] is True
