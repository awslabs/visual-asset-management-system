# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Bucket sync on a `{databaseId}/{assetId}` registration (#1979, requirements 5 and 7).

The location index stays the authority on which asset owns a key. Only a key no stored location holds is read
with the registration's layout: the first folder names the database and the second the asset.

- The fast path reads the asset by its key (database id, asset id), never the first row of the asset id in the
  registration (`BucketIdGSI`), where two databases may each hold an asset with one id.
- A database assigned to the registration gets the new asset at the folder the key names.
- A database assigned to another registration, an invalid or reserved id, or an archived database: nothing is
  attributed, and the record goes to the rejected-record queue with the reason.
- A database that does not exist: created on the registration when it has `autoCreateDatabases` (with an audit
  record), otherwise the asset goes in the registration's fallback database and keeps the real folder.
- `autoCreateAssets: false`: a write outside every asset's location is counted and nothing is created, while
  writes into existing assets are attributed as before.
"""

import hashlib
from unittest.mock import MagicMock

import pytest

from tests.common.fileAttributionFakes import asset_row
from tests.handlers.indexing.test_sqsBucketSync_asset_id_in_use import (  # noqa: F401 - fixtures
    _created, _fresh, _handle, _real_create, _rejections, _wire_rows,
)
from tests.handlers.indexing.test_sqsBucketSync_location_attribution import (  # noqa: F401 - fixtures
    BUCKET, _deleted, _history_rows, _restore_module_attrs, _sns_records, _sqs,
)
from tests.handlers.indexing.test_sqsBucketSync_recreation_guard import _load

REGISTRATION = {"bucketId": "bucket-1", "bucketName": BUCKET, "baseAssetsPrefix": "/",
                "assetLayout": "{databaseId}/{assetId}", "defaultSyncDatabaseId": "fallback"}
OTHER_REGISTRATION = {"bucketId": "bucket-2", "bucketName": "other-bucket", "baseAssetsPrefix": "/"}
DATABASES = {
    "teamA": {"databaseId": "teamA", "defaultBucketId": "bucket-1"},
    "teamB": {"databaseId": "teamB", "defaultBucketId": "bucket-1"},
    "teamOther": {"databaseId": "teamOther", "defaultBucketId": "bucket-2"},
}
ARCHIVED_DATABASES = {"teamGone"}


def _layout(m, rows, monkeypatch, restored, registration=None, ready=True):
    """Bucket sync over in-memory asset rows on the `{databaseId}/{assetId}` registration, with the real
    create_new_asset (createAsset's own create mocked). Returns createAsset's mock."""
    table = _wire_rows(m, rows, ready=ready, target_database="fallback")
    registrations = {"bucket-1": dict(registration or REGISTRATION), "bucket-2": OTHER_REGISTRATION}
    m.registration_row = MagicMock(side_effect=lambda bucket_id: registrations.get(bucket_id))
    m.get_bucket_info_from_bucket_id = MagicMock(side_effect=lambda bucket_id: registrations.get(bucket_id))
    # raising=False: the tests also run against a bucket sync without the layout code, and fail there on what
    # it does rather than on the missing name.
    monkeypatch.setattr(m, "lookup_database_row", lambda database_id: (
        DATABASES.get(database_id), database_id in ARCHIVED_DATABASES), raising=False)
    m.create_new_database = MagicMock(side_effect=lambda bucket_id, database_id: database_id)
    monkeypatch.setattr(m, "_log_sync", MagicMock())
    create_asset = _real_create(m, monkeypatch, restored)
    return table, create_asset


def _real_fallback(m, restored, assigned):
    """The real database resolution of bucket sync over the databases `assigned` to bucket-1 (no stored database
    rows, none archived); `create_new_database` stays the mock `_layout` installed."""
    m.get_or_create_database_for_bucket = restored["get_or_create_database_for_bucket"]
    m.lookup_databases = MagicMock(return_value=[{"databaseId": d, "defaultBucketId": "bucket-1"} for d in assigned])
    m.lookup_archived_database = MagicMock(return_value=None)
    # The databases table holds no row for the auto-generated id; every other table stays the asset rows.
    assets_table = m.dynamodb.Table.return_value
    databases_table = MagicMock(get_item=MagicMock(return_value={}))
    m.dynamodb.Table = MagicMock(side_effect=lambda name: databases_table if name == m.db_table_name else assets_table)


def _requests(create_asset):
    return [(c.args[0].databaseId, c.args[0].assetId, c.args[0].bucketExistingKey)
            for c in create_asset.call_args_list]


def _bindings(m):
    return [(r["vamsBinding"]["databaseId"], r["vamsBinding"]["assetId"]) for r in _sns_records(m)]


@pytest.mark.unit
class TestTheFastPath:
    def test_two_databases_with_one_asset_id_keep_their_files_apart(self, monkeypatch,
                                                                    _restore_module_attrs):  # noqa: F811
        m = _load()
        rows = [asset_row("teamA", "asset9", "bucket-1", "teamA/asset9/", BUCKET),
                asset_row("teamB", "asset9", "bucket-1", "teamB/asset9/", BUCKET)]
        _, create_asset = _layout(m, rows, monkeypatch, _restore_module_attrs)
        _handle(m, "teamB/asset9/model.glb")
        _handle(m, "teamA/asset9/model.glb")
        assert _bindings(m) == [("teamB", "asset9"), ("teamA", "asset9")]
        assert _requests(create_asset) == []
        # The asset is read by its key, never as the first row of its id in the registration
        m.lookup_asset.assert_not_called()

    @pytest.mark.parametrize("ready", [True, False], ids=["index-ready", "before-readiness"])
    def test_the_fast_path_needs_this_registration_and_the_stored_location(
            self, ready, monkeypatch, _restore_module_attrs):  # noqa: F811
        m = _load()
        # The asset of teamA with id x lives in another registration: the key is not its file.
        rows = [asset_row("teamA", "asset9", "bucket-2", "teamA/asset9/", "other-bucket")]
        _, create_asset = _layout(m, rows, monkeypatch, _restore_module_attrs, ready=ready)
        _handle(m, "teamA/asset9/model.glb")
        assert ("teamA", "asset9") not in _bindings(m)


@pytest.mark.unit
class TestTheDatabaseRules:
    def test_a_database_assigned_here_gets_the_asset_at_the_folder_the_key_names(
            self, monkeypatch, _restore_module_attrs):  # noqa: F811
        m = _load()
        _, create_asset = _layout(m, [], monkeypatch, _restore_module_attrs)
        response = _handle(m, "teamA/asset9/model.glb")
        assert response["batchItemFailures"] == []
        assert _requests(create_asset) == [("teamA", "asset9", None)]
        assert _rejections(m) == []

    def test_a_database_of_another_registration_is_rejected(self, monkeypatch, _restore_module_attrs):  # noqa: F811
        m = _load()
        _, create_asset = _layout(m, [], monkeypatch, _restore_module_attrs)
        _handle(m, "teamOther/asset9/model.glb")
        [body] = _rejections(m)
        assert (body["reason"], body["key"]) == ("databaseOnOtherBucket", "teamOther/asset9/model.glb")
        assert _requests(create_asset) == [] and _history_rows(m) == [] and _sns_records(m) == []

    @pytest.mark.parametrize("folder", ["previews", "pipelines", "temp-uploads", "workspace"])
    def test_a_reserved_folder_name_in_lowercase_is_vams_data_and_skipped(
            self, folder, monkeypatch, _restore_module_attrs):  # noqa: F811
        # VAMS writes there itself (asset previews at previews/{databaseId}/{assetId}/, pipeline outputs), so
        # the folder is never read as a database and nothing goes to the rejected-record queue.
        m = _load()
        _, create_asset = _layout(m, [], monkeypatch, _restore_module_attrs)
        m.RESERVED_S3_PREFIX_FOLDERS = _restore_module_attrs["RESERVED_S3_PREFIX_FOLDERS"]
        _handle(m, f"{folder}/teamA/asset9/model.glb")
        assert _rejections(m) == [] and _requests(create_asset) == []
        m.create_new_database.assert_not_called()

    @pytest.mark.parametrize("folder, reason", [
        ("ab", "invalidDatabaseId"),
        ("bad.db", "invalidDatabaseId"),
        ("Previews", "reservedDatabaseId"),
        ("GLOBAL", "invalidDatabaseId"),
        ("teamGone", "archivedDatabase"),
    ])
    def test_an_invalid_reserved_or_archived_database_is_rejected(self, folder, reason, monkeypatch,
                                                                  _restore_module_attrs):  # noqa: F811
        m = _load()
        _, create_asset = _layout(m, [], monkeypatch, _restore_module_attrs)
        _handle(m, f"{folder}/asset9/model.glb")
        [body] = _rejections(m)
        assert body["reason"] == reason
        assert _requests(create_asset) == []
        m.create_new_database.assert_not_called()

    def test_a_missing_database_is_created_with_auto_create_databases(
            self, monkeypatch, _restore_module_attrs):  # noqa: F811
        m = _load()
        _, create_asset = _layout(m, [], monkeypatch, _restore_module_attrs,
                                  registration={**REGISTRATION, "autoCreateDatabases": True})
        _handle(m, "teamNew/asset9/model.glb")
        m.create_new_database.assert_called_once_with("bucket-1", "teamNew")
        m._log_sync.assert_any_call("databaseSync", "create", database_id="teamNew")
        assert _requests(create_asset) == [("teamNew", "asset9", None)]
        m.get_or_create_database_for_bucket.assert_not_called()

    def test_a_missing_database_without_auto_create_puts_the_asset_in_the_fallback_at_its_folder(
            self, monkeypatch, _restore_module_attrs):  # noqa: F811
        # The real database resolution: the configured fallback database is assigned here beside teamA and teamB.
        m = _load()
        _, create_asset = _layout(m, [], monkeypatch, _restore_module_attrs)
        _real_fallback(m, _restore_module_attrs, assigned=["teamA", "teamB", "fallback"])
        _handle(m, "teamNew/asset9/model.glb")
        m.create_new_database.assert_not_called()
        assert _requests(create_asset) == [("fallback", "asset9", "teamNew/asset9/")]

    @pytest.mark.parametrize("assigned", [["teamA"], ["teamA", "teamB"]], ids=["one-assigned", "two-assigned"])
    def test_a_missing_database_never_goes_to_a_database_assigned_here(
            self, assigned, monkeypatch, _restore_module_attrs):  # noqa: F811
        # The configured fallback database is not assigned here, so the registration's auto-generated fallback
        # database is created and used; with one database assigned the {assetId} rule would have picked it (D1).
        m = _load()
        _, create_asset = _layout(m, [], monkeypatch, _restore_module_attrs)
        _real_fallback(m, _restore_module_attrs, assigned=assigned)
        _handle(m, "teamNew/asset9/model.glb")
        generated = "fallback-" + hashlib.md5((BUCKET + ":root").encode(), usedforsecurity=False).hexdigest()[:8]
        m.create_new_database.assert_called_once_with("bucket-1", generated)
        assert _requests(create_asset) == [(generated, "asset9", "teamNew/asset9/")]

    @pytest.mark.parametrize("assigned", [["teamA", "teamB"], ["teamA", "teamB", "fallback"]],
                             ids=["auto-generated-fallback", "configured-fallback"])
    def test_a_create_event_for_a_deleted_object_creates_no_fallback_database(
            self, assigned, monkeypatch, _restore_module_attrs):  # noqa: F811
        # A late ObjectCreated event for an object deleted since (#2709): the existence check runs before the
        # database is resolved, so neither the asset nor the registration's auto-generated database is created.
        m = _load()
        _, create_asset = _layout(m, [], monkeypatch, _restore_module_attrs)
        _real_fallback(m, _restore_module_attrs, assigned=assigned)
        m.get_or_create_fallback_database = MagicMock(wraps=m.get_or_create_fallback_database)
        m.object_still_exists = MagicMock(return_value=False)
        response = _handle(m, "teamNew/asset9/model.glb")
        assert response["batchItemFailures"] == []
        m.get_or_create_fallback_database.assert_not_called()
        m.create_new_database.assert_not_called()
        assert _requests(create_asset) == []

    def test_a_create_event_for_a_deleted_object_creates_no_folder_database(
            self, monkeypatch, _restore_module_attrs):  # noqa: F811
        # The same check covers a folder database the registration would create (autoCreateDatabases).
        m = _load()
        _, create_asset = _layout(m, [], monkeypatch, _restore_module_attrs,
                                  registration=dict(REGISTRATION, autoCreateDatabases=True))
        m.object_still_exists = MagicMock(return_value=False)
        response = _handle(m, "teamNew/asset9/model.glb")
        assert response["batchItemFailures"] == []
        m.create_new_database.assert_not_called()
        assert _requests(create_asset) == []

    @pytest.mark.parametrize("folder", ["asset one", "Pi\u00e8ce 1", "it's, v2"])
    def test_a_folder_name_the_asset_id_rule_admits_is_created_in_the_fallback(
            self, folder, monkeypatch, _restore_module_attrs):  # noqa: F811
        # #3064: the request model's bucketExistingKey pattern (ASCII letters, digits, `._-/`) refused these.
        m = _load()
        _, create_asset = _layout(m, [], monkeypatch, _restore_module_attrs)
        _real_fallback(m, _restore_module_attrs, assigned=["fallback"])
        _handle(m, f"teamNew/{folder}/model.glb")
        assert _requests(create_asset) == [("fallback", folder, f"teamNew/{folder}/")]
        assert _bindings(m) == [("fallback", folder)] and _rejections(m) == []

    @pytest.mark.parametrize("folder", ["tab\there", "a%2Bb"])
    def test_a_folder_that_cannot_be_an_asset_id_creates_no_fallback_database(
            self, folder, monkeypatch, _restore_module_attrs):  # noqa: F811
        m = _load()
        _, create_asset = _layout(m, [], monkeypatch, _restore_module_attrs)
        _real_fallback(m, _restore_module_attrs, assigned=["teamA"])
        _handle(m, f"teamNew/{folder}/model.glb")
        m.create_new_database.assert_not_called()
        assert _requests(create_asset) == []

    @pytest.mark.parametrize("key", ["teamNew/asset9/model.glb", "teamA/asset9/model.glb"])
    def test_a_create_that_fails_is_rejected_with_a_reason(self, key, monkeypatch,
                                                           _restore_module_attrs):  # noqa: F811
        m = _load()
        _, create_asset = _layout(m, [], monkeypatch, _restore_module_attrs)
        _real_fallback(m, _restore_module_attrs, assigned=["fallback"])
        create_asset.side_effect = RuntimeError("create failed")
        response = _handle(m, key)
        assert response["batchItemFailures"] == []
        assert [(r["reason"], r["key"]) for r in _rejections(m)] == [("assetCreateFailed", key)]

    def test_a_create_lost_to_a_concurrent_record_is_redriven_not_rejected(
            self, monkeypatch, _restore_module_attrs):  # noqa: F811
        m = _load()
        _, create_asset = _layout(m, [], monkeypatch, _restore_module_attrs)
        stored = iter([[], [asset_row("teamA", "asset9", "bucket-1", "teamA/asset9/", BUCKET)]])
        monkeypatch.setattr(m, "database_asset_id_rows", lambda database_id, asset_id: next(stored))
        create_asset.side_effect = RuntimeError("Asset already exists")
        response = _handle(m, "teamA/asset9/model.glb")
        assert response["batchItemFailures"] == [{"itemIdentifier": "msg-1"}]
        assert _rejections(m) == []

    def test_the_fallback_is_cached_apart_from_the_asset_id_rule(
            self, monkeypatch, _restore_module_attrs):  # noqa: F811
        # A {assetId} lookup for the same registration (one database assigned) cached first does not answer it.
        m = _load()
        _layout(m, [], monkeypatch, _restore_module_attrs)
        _real_fallback(m, _restore_module_attrs, assigned=["teamA"])
        assert m.get_or_create_database_for_bucket("bucket-1", BUCKET, "") == "teamA"
        generated = "fallback-" + hashlib.md5((BUCKET + ":root").encode(), usedforsecurity=False).hexdigest()[:8]
        assert m.get_or_create_fallback_database("bucket-1", BUCKET, "") == generated

    def test_a_database_another_write_created_a_moment_earlier_is_used(
            self, monkeypatch, _restore_module_attrs):  # noqa: F811
        m = _load()
        _, create_asset = _layout(m, [], monkeypatch, _restore_module_attrs,
                                  registration={**REGISTRATION, "autoCreateDatabases": True})
        lookups = iter([(None, False), ({"databaseId": "teamNew", "defaultBucketId": "bucket-1"}, False)])
        monkeypatch.setattr(m, "lookup_database_row", lambda database_id: next(lookups), raising=False)
        m.create_new_database = MagicMock(return_value=None)
        _handle(m, "teamNew/asset9/model.glb")
        assert _requests(create_asset) == [("teamNew", "asset9", None)]
        # The asset's own audit record is written; the database the other write created gets none here.
        actions = [c.args[0] for c in m._log_sync.call_args_list]
        assert "assetSync" in actions and "databaseSync" not in actions

    def test_a_key_directly_in_a_database_folder_names_no_asset(
            self, monkeypatch, _restore_module_attrs):  # noqa: F811
        m = _load()
        _, create_asset = _layout(m, [], monkeypatch, _restore_module_attrs)
        _handle(m, "teamA/loose.glb")
        assert _requests(create_asset) == [] and _rejections(m) == []


@pytest.mark.unit
class TestAutoCreateAssetsOff:
    @pytest.mark.parametrize("layout", ["{databaseId}/{assetId}", "{assetId}"])
    def test_a_write_outside_every_asset_is_counted_and_nothing_is_created(
            self, layout, monkeypatch, _restore_module_attrs):  # noqa: F811
        m = _load()
        counts = []
        monkeypatch.setattr(m, "emit_bucket_sync_count", lambda metric, reason: counts.append((metric, reason)))
        _, create_asset = _layout(m, [], monkeypatch, _restore_module_attrs,
                                  registration={**REGISTRATION, "assetLayout": layout, "autoCreateAssets": False})
        _handle(m, "teamA/asset9/model.glb")
        assert _requests(create_asset) == [] and _history_rows(m) == []
        assert counts == [("Unattributed", "autoCreateAssetsOff")]
        m.create_new_database.assert_not_called()

    def test_a_write_into_an_existing_asset_is_attributed(self, monkeypatch, _restore_module_attrs):  # noqa: F811
        m = _load()
        rows = [asset_row("teamA", "asset9", "bucket-1", "teamA/asset9/", BUCKET)]
        _, create_asset = _layout(m, rows, monkeypatch, _restore_module_attrs,
                                  registration={**REGISTRATION, "autoCreateAssets": False})
        _handle(m, "teamA/asset9/model.glb")
        assert _bindings(m) == [("teamA", "asset9")]
        assert _requests(create_asset) == []


def _failing_registration_read(m, restored):
    """The real registration read over a buckets table whose query fails; the asset rows stay `_layout`'s."""
    m.registration_row = restored["registration_row"]
    m.get_bucket_info_from_bucket_id = restored["get_bucket_info_from_bucket_id"]
    assets_table = m.dynamodb.Table.return_value
    buckets_table = MagicMock()
    buckets_table.query.side_effect = RuntimeError("throttled")
    m.dynamodb.Table = MagicMock(
        side_effect=lambda name: buckets_table if name == m.s3_asset_buckets_table else assets_table)
    return buckets_table


@pytest.mark.unit
class TestARegistrationReadThatFails:
    """The registration row carries the layout: a record whose registration cannot be read is received again, never
    attributed with the {assetId} layout (which takes a database folder for an asset id)."""

    def test_a_created_record_is_redriven_and_nothing_is_created(
            self, monkeypatch, _restore_module_attrs):  # noqa: F811
        m = _load()
        _, create_asset = _layout(m, [], monkeypatch, _restore_module_attrs)
        _failing_registration_read(m, _restore_module_attrs)
        logger = MagicMock()
        monkeypatch.setattr(m, "logger", logger)
        response = _handle(m, "teamNew/asset9/model.glb")
        assert response["batchItemFailures"] == [{"itemIdentifier": "msg-1"}]
        assert _requests(create_asset) == [] and _sns_records(m) == [] and _rejections(m) == []
        # Logged once, by the registration read.
        assert logger.error.call_count == 1
        logger.exception.assert_not_called()

    def test_a_deleted_record_is_redriven_and_not_forwarded(
            self, monkeypatch, _restore_module_attrs):  # noqa: F811
        m = _load()
        _layout(m, [], monkeypatch, _restore_module_attrs)
        _failing_registration_read(m, _restore_module_attrs)
        m.is_object_permanently_deleted = MagicMock(return_value=True)
        m.delete_file_metadata_on_s3_delete = MagicMock()
        logger = MagicMock()
        monkeypatch.setattr(m, "logger", logger)
        response = m.lambda_handler_deleted({"Records": [_sqs("msg-1", _deleted("teamA/asset9/model.glb"))]},
                                            MagicMock())
        assert response["batchItemFailures"] == [{"itemIdentifier": "msg-1"}]
        assert _sns_records(m) == []
        m.delete_file_metadata_on_s3_delete.assert_not_called()
        m.update_asset_type.assert_not_called()
        # Logged once, by the registration read.
        assert logger.error.call_count == 1

    def test_the_readers_that_go_on_without_the_row_still_get_none(self, monkeypatch,
                                                                   _restore_module_attrs):  # noqa: F811
        m = _load()
        _layout(m, [], monkeypatch, _restore_module_attrs)
        _failing_registration_read(m, _restore_module_attrs)
        assert m.get_bucket_info_from_bucket_id("bucket-1") is None

    def test_a_cached_row_answers_without_a_read(self, monkeypatch, _restore_module_attrs):  # noqa: F811
        m = _load()
        _, create_asset = _layout(m, [], monkeypatch, _restore_module_attrs)
        buckets_table = _failing_registration_read(m, _restore_module_attrs)
        m.s3_buckets_cache.set("bucket_info:bucket-1", dict(REGISTRATION))
        response = _handle(m, "teamA/asset9/model.glb")
        assert response["batchItemFailures"] == []
        buckets_table.query.assert_not_called()
        assert _requests(create_asset) == [("teamA", "asset9", None)]
