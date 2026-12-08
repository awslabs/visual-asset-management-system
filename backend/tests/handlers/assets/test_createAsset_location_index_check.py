# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""createAsset: the ownership check reads the location index once it is ready, and a
bucketExistingKey may name a folder that has objects but no folder-marker object."""

import json
import sys
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

from tests.common.fileAttributionFakes import AttributionAssetTable
from tests.handlers.assets.test_createAsset_conditional_put import _load as _load_create_asset

al = sys.modules['common.assetLocations']

IN_USE = "The specified bucketExistingKey is already in use by another asset"
MISSING = "The specified bucketExistingKey does not exist in the asset's database default S3 bucket"
FILE_KEY = ("The specified bucketExistingKey names a file. It must name a folder (a key ending in /) that "
            "holds the asset's files.")


def _entry(database_id="other-db", asset_id="owner-1", location="projects/alpha/"):
    return al.LocationEntry(database_id=database_id, asset_id=asset_id, bucket_id="b1", location=location)


def _wire_check(m, ready, conflicts=None, conflict_error=None):
    m.index_ready = MagicMock(return_value=ready)
    m.find_conflicts = MagicMock(return_value=list(conflicts or []), side_effect=conflict_error)
    m.asset_table = MagicMock()
    m.asset_table.query.return_value = {"Items": []}


@pytest.mark.unit
class TestOwnershipCheckUsesTheIndexOnlyWhenReady:
    def test_ready_index_is_read_and_the_bucket_walk_is_not(self):
        m = _load_create_asset(fresh=True)
        _wire_check(m, ready=True)
        m.assert_existing_key_not_owned(["b1", "b2"], "projects/alpha/", "vams-assets")
        m.find_conflicts.assert_called_once_with(m.asset_table, "vams-assets", "projects/alpha/")
        m.asset_table.query.assert_not_called()

    def test_ready_index_conflict_gives_the_same_refusal_as_the_walk(self):
        m = _load_create_asset(fresh=True)
        _wire_check(m, ready=True, conflicts=[_entry()])
        with pytest.raises(m.VAMSGeneralErrorResponse) as raised:
            m.assert_existing_key_not_owned(["b1"], "/projects/alpha/sub/", "vams-assets")
        assert IN_USE in str(raised.value)
        m.find_conflicts.assert_called_once_with(m.asset_table, "vams-assets", "projects/alpha/sub/")

    def test_index_not_ready_keeps_the_bucket_walk(self):
        m = _load_create_asset(fresh=True)
        _wire_check(m, ready=False)
        m.asset_table.query.return_value = {"Items": [{
            "databaseId": "other-db", "assetId": "owner-1", "assetLocation": {"Key": "projects/alpha/"}}]}
        with pytest.raises(m.VAMSGeneralErrorResponse) as raised:
            m.assert_existing_key_not_owned(["b1"], "projects/alpha/", "vams-assets")
        assert IN_USE in str(raised.value)
        m.find_conflicts.assert_not_called()
        assert m.asset_table.query.call_args.kwargs["IndexName"] == "BucketIdGSI"

        # A ready index with no bucket name to look it up by also keeps the walk.
        _wire_check(m, ready=True)
        m.assert_existing_key_not_owned(["b1"], "projects/alpha/")
        m.find_conflicts.assert_not_called()
        m.asset_table.query.assert_called_once()

    def test_an_unreadable_index_refuses_with_the_generic_error(self):
        m = _load_create_asset(fresh=True)
        throttled = ClientError({"Error": {"Code": "ProvisionedThroughputExceededException"}}, "Query")
        _wire_check(m, ready=True, conflict_error=throttled)
        with pytest.raises(m.VAMSGeneralErrorResponse) as raised:
            m.assert_existing_key_not_owned(["b1"], "projects/alpha/", "vams-assets")
        assert "Error validating S3 location" in str(raised.value)
        m.asset_table.query.assert_not_called()

    UNANSWERED = [al.LocationTooDeepError("Location has 70 candidate locations, more than 64"),
                  RuntimeError("Location index query did not finish within 5 pages")]

    @pytest.mark.parametrize("error", UNANSWERED)
    def test_a_location_the_index_cannot_answer_for_is_checked_by_the_bucket_walk(self, error):
        m = _load_create_asset(fresh=True)
        _wire_check(m, ready=True, conflict_error=error)
        m.asset_table.query.return_value = {"Items": [{
            "databaseId": "other-db", "assetId": "owner-1", "assetLocation": {"Key": "projects/alpha/"}}]}
        with pytest.raises(m.VAMSGeneralErrorResponse) as raised:
            m.assert_existing_key_not_owned(["b1"], "projects/alpha/sub/", "vams-assets")
        assert IN_USE in str(raised.value)
        assert m.asset_table.query.call_args.kwargs["IndexName"] == "BucketIdGSI"

    @pytest.mark.parametrize("error", UNANSWERED)
    def test_a_free_location_the_index_cannot_answer_for_passes_the_bucket_walk(self, error):
        m = _load_create_asset(fresh=True)
        _wire_check(m, ready=True, conflict_error=error)
        m.assert_existing_key_not_owned(["b1"], "projects/alpha/", "vams-assets")
        m.asset_table.query.assert_called_once()


@pytest.mark.unit
class TestExistingKeyFolderWithoutMarker:
    def _wire(self, m, head_hits, folder_has_objects):
        m.asset_table = MagicMock()
        m.asset_table.get_item.return_value = {}
        m.database_table = MagicMock()
        m.database_table.get_item.return_value = {"Item": {"databaseId": "testdb1"}}
        m.get_default_bucket_details = MagicMock(return_value={
            "bucketId": "b1", "bucketName": "vams-assets", "baseAssetsPrefix": ""})
        m.assert_existing_key_not_owned = MagicMock()
        m.resolve_colocated_bucket_ids = MagicMock(return_value=["b1"])
        m.check_s3_key_exists = MagicMock(return_value=head_hits)
        m.check_s3_folder_has_objects = MagicMock(return_value=folder_has_objects)
        m.create_initial_version_record = MagicMock(return_value="0")
        m.update_asset_count = MagicMock()
        m.write_asset_history_record = MagicMock()
        m.validate_tags_exist = MagicMock(return_value=True)
        m.verify_all_required_tags_satisfied = MagicMock(return_value=True)

    @staticmethod
    def _create(m, key):
        request = m.CreateAssetRequestModel(databaseId="testdb1", assetId="asset-1", assetName="asset-1",
                                            description="folder import", isDistributable=True, tags=[],
                                            bucketExistingKey=key)
        m.create_asset(request, {"tokens": ["user1"]})
        return m.asset_table.put_item.call_args.kwargs["Item"]

    @pytest.mark.parametrize("key", ["projects/synced", "projects/synced/"])
    def test_a_folder_with_objects_and_no_marker_is_imported_as_a_folder(self, key):
        m = _load_create_asset(fresh=True)
        self._wire(m, head_hits=False, folder_has_objects=True)
        row = self._create(m, key)
        assert row["assetLocation"] == {"Key": "projects/synced/"}
        assert row["locationKey"] == "projects/synced/"
        m.check_s3_folder_has_objects.assert_called_once_with("vams-assets", "projects/synced/")
        m.assert_existing_key_not_owned.assert_called_once_with(["b1"], "projects/synced/", "vams-assets")

    def test_a_key_that_names_an_object_is_refused_even_with_objects_under_it(self):
        # An asset is created on a folder: objects under `{key}/` do not make a file key a folder.
        m = _load_create_asset(fresh=True)
        self._wire(m, head_hits=True, folder_has_objects=True)
        with pytest.raises(m.VAMSGeneralErrorResponse) as raised:
            self._create(m, "projects/model.glb")
        assert str(raised.value).endswith(FILE_KEY)
        m.asset_table.put_item.assert_not_called()
        m.check_s3_folder_has_objects.assert_not_called()
        m.assert_existing_key_not_owned.assert_not_called()

    def test_the_folder_probe_reads_one_entry_under_the_folder(self):
        m = _load_create_asset(fresh=True)
        m.s3_client = MagicMock()
        m.s3_client.list_objects_v2.return_value = {"Contents": [{"Key": "projects/synced/a.glb"}], "KeyCount": 1}
        assert m.check_s3_folder_has_objects("vams-assets", "projects/synced/") is True
        m.s3_client.list_objects_v2.assert_called_once_with(
            Bucket="vams-assets", Prefix="projects/synced/", MaxKeys=1)
        m.s3_client.list_objects_v2.return_value = {"KeyCount": 0}
        assert m.check_s3_folder_has_objects("vams-assets", "projects/synced/") is False

    def test_nothing_at_the_key_or_under_it_is_still_refused(self):
        m = _load_create_asset(fresh=True)
        self._wire(m, head_hits=False, folder_has_objects=False)
        with pytest.raises(m.VAMSGeneralErrorResponse) as raised:
            self._create(m, "projects/missing")
        assert MISSING in str(raised.value)
        m.asset_table.put_item.assert_not_called()
        # The folder form was probed before refusing.
        m.check_s3_folder_has_objects.assert_called_once_with("vams-assets", "projects/missing/")


@pytest.mark.unit
class TestAuxiliaryBaseOverlapInAnotherBucketOfTheDatabase:
    """The auxiliary bucket keys an asset's preview and viewer data `{databaseId}/{file key}/`, with no
    bucket in the key, so one database cannot hold overlapping auxiliary bases in two buckets (#2355)."""

    def _wire(self, m, monkeypatch, ready=True, conflicts_by_bucket=None, buckets=("vams-assets", "other-bucket")):
        """The check over the real index reads: each entry of `conflicts_by_bucket` becomes an asset row in that
        bucket's location index. Returns the fake asset table, whose `reads` record every index query."""
        aux = sys.modules['common.auxBaseCollisions']
        monkeypatch.setattr(aux, 'index_ready', MagicMock(return_value=ready))
        m.buckets_table = MagicMock()
        m.buckets_table.scan.return_value = {"Items": [{"bucketName": name} for name in buckets]}
        rows = [{"databaseId": e.database_id, "assetId": e.asset_id, "bucketId": e.bucket_id,
                 "assetLocation": {"Key": e.location}, **al.location_attributes(bucket, e.location)}
                for bucket, entries in (conflicts_by_bucket or {}).items() for e in entries]
        m.asset_table = AttributionAssetTable(rows)
        return m.asset_table

    @staticmethod
    def _buckets_read(table):
        return {kwargs["ExpressionAttributeValues"][":b"] for kind, _, kwargs in table.reads if kind == "index"}

    def test_same_database_holder_in_another_bucket_is_refused(self, monkeypatch):
        m = _load_create_asset(fresh=True)
        table = self._wire(m, monkeypatch, conflicts_by_bucket={
            "other-bucket": [_entry(database_id="db1", location="shared/x/")]})
        with pytest.raises(m.VAMSGeneralErrorResponse) as raised:
            m.assert_location_unique_in_database("db1", "vams-assets", "shared/x/", m.AUX_OVERLAP_EXISTING_KEY_MESSAGE)
        assert IN_USE in str(raised.value)
        assert "in a different bucket" in str(raised.value)
        assert "owner-1" not in str(raised.value) and "other-bucket" not in str(raised.value)
        assert self._buckets_read(table) == {"other-bucket"}

    @pytest.mark.parametrize("first", [
        _entry(database_id="db2", asset_id="other-db", location="shared/a/"),
        _entry(database_id="db2", asset_id="other-db", location="shared/"),
    ], ids=["another-database-nested-first", "another-database-at-the-location"])
    def test_a_row_of_another_database_that_sorts_first_does_not_hide_a_holder(self, monkeypatch, first):
        m = _load_create_asset(fresh=True)
        self._wire(m, monkeypatch, conflicts_by_bucket={
            "other-bucket": [first, _entry(database_id="db1", location="shared/b/")]})
        with pytest.raises(m.AssetLocationInUseError) as raised:
            m.assert_location_unique_in_database("db1", "vams-assets", "shared/", m.AUX_OVERLAP_EXISTING_KEY_MESSAGE)
        assert raised.value.owner.startswith("db1:owner-1 at shared/b/")

    @pytest.mark.parametrize("holder, new", [
        ("shared/", "shared/x/"),          # a folder holding a nested folder
        ("shared/x/", "shared/"),          # the nested folder against the folder above it
        ("a/", "a/b.glb"),                 # a folder holding a single file
        ("x.glb", "x.glb/"),               # a single file against a folder of its own name
        ("x.glb/", "x.glb"),
        ("shared/x/", "shared/x/y.glb"),
    ])
    def test_overlapping_bases_are_refused_not_only_equal_keys(self, monkeypatch, holder, new):
        m = _load_create_asset(fresh=True)
        self._wire(m, monkeypatch, conflicts_by_bucket={"other-bucket": [_entry(database_id="db1", location=holder)]})
        with pytest.raises(m.AssetLocationInUseError) as raised:
            m.assert_location_unique_in_database("db1", "vams-assets", new)
        assert raised.value.reason == "sharedAuxiliaryData"
        assert raised.value.status_code == 400

    def test_a_key_sharing_pair_with_separate_auxiliary_bases_is_not_refused(self, monkeypatch):
        # `x.previewFile` and `x` share a preview key but their auxiliary bases `x.previewFile/` and `x/` are apart
        m = _load_create_asset(fresh=True)
        self._wire(m, monkeypatch, conflicts_by_bucket={
            "other-bucket": [_entry(database_id="db1", location="a/x.previewFile")]})
        m.assert_location_unique_in_database("db1", "vams-assets", "a/x")

    def test_an_archived_holder_of_the_same_database_counts(self, monkeypatch):
        m = _load_create_asset(fresh=True)
        self._wire(m, monkeypatch, conflicts_by_bucket={
            "other-bucket": [_entry(database_id="db1#deleted", location="shared/x/")]})
        with pytest.raises(m.VAMSGeneralErrorResponse):
            m.assert_location_unique_in_database("db1", "vams-assets", "shared/x/")

    def test_another_databases_holder_is_not_a_conflict(self, monkeypatch):
        m = _load_create_asset(fresh=True)
        self._wire(m, monkeypatch, conflicts_by_bucket={"other-bucket": [_entry(database_id="db2")]})
        m.assert_location_unique_in_database("db1", "vams-assets", "shared/x/")

    def test_the_new_buckets_own_holders_are_left_to_the_ownership_check(self, monkeypatch):
        m = _load_create_asset(fresh=True)
        table = self._wire(m, monkeypatch, conflicts_by_bucket={"vams-assets": [_entry(database_id="db1")]})
        m.assert_location_unique_in_database("db1", "vams-assets", "shared/x/")
        assert self._buckets_read(table) == {"other-bucket"}

    def test_index_not_ready_skips_the_check(self, monkeypatch):
        m = _load_create_asset(fresh=True)
        table = self._wire(m, monkeypatch, ready=False)
        m.assert_location_unique_in_database("db1", "vams-assets", "shared/x/")
        assert table.reads == []

    def test_a_location_one_bucket_cannot_settle_is_refused_with_the_unchecked_text(self, monkeypatch):
        """More rows of other databases under the location than the walk reads, then an exact holder in the next
        bucket: the bucketExistingKey create is refused with the unchecked text, not the in-use text."""
        aux = sys.modules['common.auxBaseCollisions']
        monkeypatch.setattr(al, "AUX_OVERLAP_PAGE_SIZE", 2, raising=False)
        m = _load_create_asset(fresh=True)
        self._wire(m, monkeypatch, buckets=("vams-assets", "a-other", "other-bucket"), conflicts_by_bucket={
            "a-other": [_entry(database_id="db2", asset_id=f"o-{i}", location=f"shared/{i}/") for i in range(10, 22)],
            "other-bucket": [_entry(database_id="db1", location="shared/")]})
        with pytest.raises(m.AssetLocationInUseError) as raised:
            m.assert_location_unique_in_database("db1", "vams-assets", "shared/", m.AUX_OVERLAP_EXISTING_KEY_MESSAGE)
        assert raised.value.user_message == aux.AUX_OVERLAP_UNCHECKED_MESSAGE
        assert raised.value.status_code == 400 and raised.value.reason == "sharedAuxiliaryData"


@pytest.mark.unit
class TestBothCreateBranchesRunTheAuxiliaryBaseCheck:
    def _wire(self, m, refuse):
        m.asset_table = MagicMock()
        m.asset_table.get_item.return_value = {}
        m.database_table = MagicMock()
        m.database_table.get_item.return_value = {"Item": {"databaseId": "testdb1"}}
        m.get_default_bucket_details = MagicMock(return_value={
            "bucketId": "b1", "bucketName": "vams-assets", "baseAssetsPrefix": "assets/"})
        m.assert_existing_key_not_owned = MagicMock()
        m.assert_derived_asset_key_not_owned = MagicMock()
        m.resolve_colocated_bucket_ids = MagicMock(return_value=["b1"])
        m.check_s3_key_exists = MagicMock(return_value=False)
        m.check_s3_folder_has_objects = MagicMock(return_value=True)
        m.check_s3_prefix_exists = MagicMock(return_value=False)
        m.create_prefix_folder = MagicMock(return_value="v1")
        m.create_initial_version_record = MagicMock(return_value="0")
        m.update_asset_count = MagicMock()
        m.write_asset_history_record = MagicMock()
        m.validate_tags_exist = MagicMock(return_value=True)
        m.verify_all_required_tags_satisfied = MagicMock(return_value=True)
        m.assert_location_unique_in_database = MagicMock(
            side_effect=m.AssetLocationInUseError("refused", owner="db1:other") if refuse else None)

    @staticmethod
    def _create(m, existing_key=None):
        extra = {"bucketExistingKey": existing_key} if existing_key else {}
        request = m.CreateAssetRequestModel(databaseId="testdb1", assetId="asset-1", assetName="asset-1",
                                            description="derived create", isDistributable=True, tags=[], **extra)
        return m.create_asset(request, {"tokens": ["user1"]})

    def test_the_derived_branch_checks_its_folder_before_writing_the_marker(self):
        m = _load_create_asset(fresh=True)
        self._wire(m, refuse=False)
        self._create(m)
        m.assert_location_unique_in_database.assert_called_once_with("testdb1", "vams-assets", "assets/asset-1/")

    def test_the_derived_branch_refusal_writes_nothing(self):
        m = _load_create_asset(fresh=True)
        self._wire(m, refuse=True)
        with pytest.raises(m.AssetLocationInUseError):
            self._create(m)
        m.create_prefix_folder.assert_not_called()
        m.asset_table.put_item.assert_not_called()

    def test_the_existing_key_branch_checks_with_the_existing_key_message(self):
        m = _load_create_asset(fresh=True)
        self._wire(m, refuse=False)
        self._create(m, "projects/synced/")
        m.assert_location_unique_in_database.assert_called_once_with(
            "testdb1", "vams-assets", "assets/projects/synced/", m.AUX_OVERLAP_EXISTING_KEY_MESSAGE)

    def test_an_unchecked_location_is_a_400_through_post_assets_and_writes_nothing(self, monkeypatch):
        aux = sys.modules['common.auxBaseCollisions']
        m = _load_create_asset(fresh=True)
        real_check = m.assert_location_unique_in_database
        self._wire(m, refuse=False)
        m.assert_location_unique_in_database = real_check
        m.buckets_table = MagicMock()
        m.buckets_table.scan.return_value = {"Items": [{"bucketName": "vams-assets"}, {"bucketName": "other-bucket"}]}
        monkeypatch.setattr(aux, "index_ready", MagicMock(return_value=True))
        monkeypatch.setattr(aux, "first_aux_overlap", MagicMock(side_effect=RuntimeError("page limit")))
        enforcer = MagicMock()
        enforcer.enforceAPI.return_value = True
        enforcer.enforce.return_value = True
        m.CasbinEnforcer = MagicMock(return_value=enforcer)
        m.request_to_claims = lambda event: {"tokens": ["user1"], "roles": []}
        body = {"databaseId": "testdb1", "assetId": "asset-1", "assetName": "asset-1",
                "description": "derived create", "isDistributable": True, "tags": []}
        event = {"requestContext": {"http": {"method": "POST", "path": "/assets"}}, "body": json.dumps(body)}

        response = m.lambda_handler(event, None)

        assert response["statusCode"] == 400, response["body"]
        assert json.loads(response["body"])["message"].endswith(aux.AUX_OVERLAP_UNCHECKED_MESSAGE)
        m.create_prefix_folder.assert_not_called()
        m.asset_table.put_item.assert_not_called()
