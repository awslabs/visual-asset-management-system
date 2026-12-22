# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The folder layout of a registration row and the non-empty prefix check (#1979), run as deployed
(`lambda_handler`) against the recording fakes of `_populatorHarness.py`.

- a new row takes the configured layout (the default `{databaseId}/{assetId}` when the entry sets none) and
  records whether it was set; a stored row keeps its own, and one from an earlier version is stamped
  `{assetId}`; an explicit layout that differs from the stored one is reported, not written;
- a new default-layout registration on a prefix that holds any object version or delete marker, or that
  cannot be listed, fails the deployment before any row is written, naming the setting to change (the
  created bucket's app.assetBuckets, or the external entry); a rollback and a Delete are never checked.

Moved from the infra test that ran the populator's inline source (`populateS3AssetBucketsTableLayout`).
"""

import pytest

from backend.tests.handlers.buckets._populatorHarness import bucket, row, run_case, writes

DATA = {"versions": ["team1/x/a.glb"]}


def _entry(name="b", prefix="team1/", **extra):
    options = {"default": True, "defaultSyncDatabaseId": "db1", "assetLayout": "{databaseId}/{assetId}",
               "layoutExplicit": False}
    options.update(extra)
    return bucket(name, prefix, **options)


def _row_of(result, bucket_id):
    return next(entry for entry in result["rows"] if entry["bucketId"] == bucket_id)


@pytest.mark.unit
class TestLayoutOfARegistrationRow:
    def test_a_new_row_on_an_empty_prefix_takes_the_default_layout_recorded_as_not_explicit(self):
        result = run_case([], [_entry()], request_type="Create", listing={"b": {"versions": ["other/x.glb"]}})
        assert result["ok"] is True
        assert len(result["rows"]) == 1
        stored = result["rows"][0]
        assert (stored["assetLayout"], stored["layoutExplicit"]) == ("{databaseId}/{assetId}", False)
        assert (stored["autoCreateAssets"], stored["autoCreateDatabases"]) == (True, False)
        assert result["listCalls"] == [
            {"Bucket": "b", "MaxKeys": 1, "Prefix": "team1/", "ExpectedBucketOwner": "111111111111"}]

    @pytest.mark.parametrize("layout", ["{assetId}", "{databaseId}/{assetId}"])
    def test_an_explicit_layout_is_written_as_set_and_skips_the_check(self, layout):
        result = run_case([], [_entry(assetLayout=layout, layoutExplicit=True)], request_type="Create",
                          listing={"b": DATA})
        assert result["ok"] is True
        assert (result["rows"][0]["assetLayout"], result["rows"][0]["layoutExplicit"]) == (layout, True)
        assert result["listCalls"] == []

    def test_rows_from_an_earlier_version_are_stamped_asset_id_with_no_list_call_and_no_warning(self):
        result = run_case([row("id-a", "b", "team1/", isDefault=True), row("id-c", "c", "/")],
                          [_entry(), _entry("c", "/", default=False)],
                          listing={"b": DATA, "c": {"versions": ["x/y.glb"]}})
        assert result["ok"] is True
        assert _row_of(result, "id-a")["assetLayout"] == "{assetId}"
        assert _row_of(result, "id-c")["assetLayout"] == "{assetId}"
        assert _row_of(result, "id-a")["layoutExplicit"] is None
        assert result["listCalls"] == []
        assert result["data"]["LayoutWarnings"] == "none"

    def test_a_new_entry_on_an_empty_prefix_of_an_upgraded_deployment_gets_the_default(self):
        result = run_case([row("id-a", "b", "team1/", isDefault=True)],
                          [_entry(), _entry("b", "team2/", default=False, defaultSyncDatabaseId="db2")],
                          listing={"b": DATA})
        assert result["ok"] is True
        assert _row_of(result, "id-a")["assetLayout"] == "{assetId}"
        added = next(entry for entry in result["rows"] if entry["sortKey"] == "b:team2/")
        assert (added["assetLayout"], added["layoutExplicit"]) == ("{databaseId}/{assetId}", False)
        assert result["listCalls"] == [
            {"Bucket": "b", "MaxKeys": 1, "Prefix": "team2/", "ExpectedBucketOwner": "111111111111"}]

    def test_a_returning_retired_registration_keeps_its_stored_layout_and_is_not_listed(self):
        result = run_case([row("id-r", "b", "team1/", retired=True, retiredAt="2026-01-01T00:00:00Z"),
                           row("id-c", "c", "/", isDefault=True, assetLayout="{assetId}")],
                          [_entry("c", "/"), _entry("b", "team1/", default=False)], listing={"b": DATA})
        assert result["ok"] is True
        assert _row_of(result, "id-r")["assetLayout"] == "{assetId}"
        assert result["listCalls"] == []

    def test_an_explicit_layout_that_differs_from_the_stored_one_is_kept_out_and_reported(self):
        result = run_case([row("id-a", "b", "team1/", isDefault=True, assetLayout="{assetId}")],
                          [_entry(layoutExplicit=True)])
        assert result["ok"] is True
        assert _row_of(result, "id-a")["assetLayout"] == "{assetId}"
        assert result["data"]["LayoutWarnings"] == \
            "b prefix team1/: stored layout {assetId} kept, configured {databaseId}/{assetId}"
        same = run_case([row("id-a", "b", "team1/", isDefault=True)],
                        [_entry(assetLayout="{assetId}", layoutExplicit=True)])
        assert same["data"]["LayoutWarnings"] == "none"

    def test_the_direct_write_settings_follow_the_configuration_on_each_deployment(self):
        result = run_case([row("id-a", "b", "team1/", isDefault=True, assetLayout="{databaseId}/{assetId}",
                               autoCreateAssets=True, autoCreateDatabases=False)],
                          [_entry(layoutExplicit=True, autoCreateAssets=False, autoCreateDatabases=True)])
        assert result["ok"] is True
        stored = _row_of(result, "id-a")
        assert stored["assetLayout"] == "{databaseId}/{assetId}"
        assert (stored["autoCreateAssets"], stored["autoCreateDatabases"]) == (False, True)


@pytest.mark.unit
class TestNonEmptyPrefixCheck:
    def test_a_new_default_layout_row_on_a_prefix_that_holds_objects_fails_naming_every_one(self):
        result = run_case([], [_entry(), _entry("c", "/", default=False)], request_type="Create",
                          listing={"b": DATA, "c": {"versions": ["x/y.glb"]}})
        assert result["ok"] is False
        assert ("Asset bucket registration b prefix team1/ already holds objects, and no assetLayout is set "
                "for it.") in result["error"]
        assert "Asset bucket registration c prefix / already holds objects" in result["error"]
        # The setting is the external entry's, in app.assetBuckets.externalAssetBuckets (D5).
        assert ('Set assetLayout to "{assetId}" or "{databaseId}/{assetId}" on this bucket\'s entry in '
                'app.assetBuckets.externalAssetBuckets and deploy again.') in result["error"]
        assert "app.assetBuckets.assetLayout" not in result["error"]
        assert writes(result) == []
        assert result["rows"] == []
        # A root registration lists the whole bucket.
        assert {"Bucket": "c", "MaxKeys": 1, "ExpectedBucketOwner": "111111111111"} in result["listCalls"]

    def test_a_prefix_that_holds_only_delete_markers_or_noncurrent_versions_is_not_empty(self):
        result = run_case([], [_entry()], request_type="Create", listing={"b": {"deleteMarkers": ["team1/x/a.glb"]}})
        assert result["ok"] is False
        assert "already holds objects" in result["error"]
        assert result["rows"] == []

    def test_an_update_that_adds_a_non_empty_entry_is_refused_before_any_row_is_written(self):
        result = run_case([row("id-a", "b", "team1/", isDefault=True, assetLayout="{assetId}")],
                          [_entry(), _entry("b", "team2/", default=False, defaultSyncDatabaseId="db2")],
                          listing={"b": {"versions": ["team2/old/f.glb"]}})
        assert result["ok"] is False
        assert "b prefix team2/ already holds objects" in result["error"]
        assert writes(result) == []
        assert len(result["rows"]) == 1
        assert _row_of(result, "id-a")["assetLayout"] == "{assetId}"

    def test_the_rollback_after_a_refusal_is_not_checked(self):
        result = run_case([row("id-a", "b", "team1/", isDefault=True, assetLayout="{assetId}")], [_entry()],
                          listing={"b": {"versions": ["team2/old/f.glb"]}},
                          stack_status="UPDATE_ROLLBACK_IN_PROGRESS")
        assert result["ok"] is True
        assert result["listCalls"] == []

    def test_a_prefix_that_cannot_be_listed_fails_closed_naming_s3_list_bucket_versions(self):
        result = run_case([], [_entry()], request_type="Create", list_errors={"b": "AccessDenied"})
        assert result["ok"] is False
        assert "Could not list asset bucket b prefix team1/ (AccessDenied)" in result["error"]
        assert "Allow s3:ListBucketVersions on the bucket" in result["error"]
        assert ("or set assetLayout on this bucket's entry in app.assetBuckets.externalAssetBuckets, and deploy "
                "again.") in result["error"]
        assert result["rows"] == []

    def test_the_bucket_the_deployment_creates_names_app_asset_buckets_asset_layout(self):
        refused = run_case([], [_entry("vams-created", "/", createdBucket=True)], request_type="Create",
                           listing={"vams-created": DATA})
        assert refused["ok"] is False
        assert ("Asset bucket registration vams-created prefix / already holds objects, and no assetLayout is "
                "set for it.") in refused["error"]
        assert 'Set app.assetBuckets.assetLayout to "{assetId}" or "{databaseId}/{assetId}" and deploy again.' \
            in refused["error"]
        assert "externalAssetBuckets" not in refused["error"]
        unreadable = run_case([], [_entry("vams-created", "/", createdBucket=True)], request_type="Create",
                              list_errors={"vams-created": "AccessDenied"})
        assert unreadable["ok"] is False
        assert "Could not list asset bucket vams-created prefix / (AccessDenied)" in unreadable["error"]
        assert "or set app.assetBuckets.assetLayout, and deploy again." in unreadable["error"]
        assert "externalAssetBuckets" not in unreadable["error"]
        assert "bucketAccountId" not in unreadable["error"]

    def test_a_bucket_in_another_account_is_listed_with_that_account_as_the_expected_owner(self):
        result = run_case([], [_entry(bucketAccountId="222222222222")], request_type="Create")
        assert result["ok"] is True
        assert result["listCalls"] == [
            {"Bucket": "b", "MaxKeys": 1, "Prefix": "team1/", "ExpectedBucketOwner": "222222222222"}]

    def test_a_delete_never_lists(self):
        result = run_case([], [_entry()], request_type="Delete", listing={"b": DATA})
        assert result["listCalls"] == []
