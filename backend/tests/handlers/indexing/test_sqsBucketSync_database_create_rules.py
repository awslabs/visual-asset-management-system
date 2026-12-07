# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Bucket sync's database folder rules and database creates on a `{databaseId}/{assetId}` registration (#1979).

- A first folder that database create would refuse (fewer than 4 characters, GLOBAL in any case, more than 63
  characters) names no database bucket sync may create: the record goes to the rejected-record queue
  (`invalidDatabaseId`), with or without `autoCreateDatabases`. Before, a 3-character folder passed the `ID` rule,
  the create was refused by the model, and the record was dropped with no rejected record and no alarm.
  The folder is checked before the database row is read, so a live database whose id the rules refuse (a
  3-character id from before they needed 4) is rejected the same way and no asset is created in it.
- A database create that fails for another reason (a database write that did not land) redrives the record
  instead of dropping it, on both layouts. A create refused because a concurrent write created the database a
  moment earlier reads the folder's rules again: that database is used, or the record is rejected.
"""

from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

from tests.handlers.indexing.test_sqsBucketSync_asset_id_in_use import (  # noqa: F401 - fixtures
    _handle, _rejections,
)
from tests.handlers.indexing.test_sqsBucketSync_layouts import REGISTRATION, _layout, _requests
from tests.handlers.indexing.test_sqsBucketSync_location_attribution import (  # noqa: F401 - fixtures
    _restore_module_attrs,
)
from tests.handlers.indexing.test_sqsBucketSync_recreation_guard import _load

AUTO_CREATE = {**REGISTRATION, "autoCreateDatabases": True}
BUCKET_UUID = "0f3b2c1a-1d2e-4f5a-8b6c-7d8e9f0a1b2c"


def _failures(response):
    return [failure["itemIdentifier"] for failure in response["batchItemFailures"]]


@pytest.mark.unit
class TestAFolderDatabaseCreateWouldRefuse:
    @pytest.mark.parametrize("folder", ["abc", "a-1", "global", "Global", "x" * 64])
    @pytest.mark.parametrize("registration", [REGISTRATION, AUTO_CREATE], ids=["fallback", "auto-create"])
    def test_is_rejected_and_nothing_is_created(self, folder, registration, monkeypatch,
                                                _restore_module_attrs):  # noqa: F811
        m = _load()
        _, create_asset = _layout(m, [], monkeypatch, _restore_module_attrs, registration=registration)
        response = _handle(m, f"{folder}/asset9/model.glb")
        [body] = _rejections(m)
        assert (body["reason"], body["key"]) == ("invalidDatabaseId", f"{folder}/asset9/model.glb")
        assert _requests(create_asset) == [] and _failures(response) == []
        m.create_new_database.assert_not_called()

    @pytest.mark.parametrize("folder", ["abcd", "team-1", "x" * 63])
    def test_control_a_folder_database_create_accepts_is_created(self, folder, monkeypatch,
                                                                 _restore_module_attrs):  # noqa: F811
        m = _load()
        _, create_asset = _layout(m, [], monkeypatch, _restore_module_attrs, registration=AUTO_CREATE)
        _handle(m, f"{folder}/asset9/model.glb")
        m.create_new_database.assert_called_once_with("bucket-1", folder)
        assert _requests(create_asset) == [(folder, "asset9", None)]
        assert _rejections(m) == []


@pytest.mark.unit
class TestALiveDatabaseTheCreateRulesWouldRefuse:
    @pytest.mark.parametrize("registration", [REGISTRATION, AUTO_CREATE], ids=["fallback", "auto-create"])
    def test_a_new_folder_is_rejected_and_no_asset_is_created(self, registration, monkeypatch,
                                                              _restore_module_attrs):  # noqa: F811
        # A database created when the rules allowed 3 characters, assigned to this registration: a new asset
        # folder in it goes to the rejected-record queue as `invalidDatabaseId`; no asset or database is created.
        m = _load()
        _, create_asset = _layout(m, [], monkeypatch, _restore_module_attrs, registration=registration)
        monkeypatch.setattr(m, "lookup_database_row", lambda database_id: (
            {"databaseId": "abc", "defaultBucketId": "bucket-1"} if database_id == "abc" else None, False),
            raising=False)
        m.create_new_asset = MagicMock(wraps=m.create_new_asset)
        response = _handle(m, "abc/asset9/model.glb")
        [body] = _rejections(m)
        assert (body["reason"], body["key"]) == ("invalidDatabaseId", "abc/asset9/model.glb")
        m.create_new_asset.assert_not_called()
        assert _requests(create_asset) == [] and _failures(response) == []
        m.create_new_database.assert_not_called()


@pytest.mark.unit
class TestDatabaseIdCreatable:
    @pytest.mark.parametrize("database_id,creatable", [
        ("abcd", True), ("team_1-x", True), ("x" * 63, True),
        ("abc", False), ("x" * 64, False), ("GLOBAL", False), ("global", False), ("bad.db", False),
        (" abcd", False), ("", False),
    ])
    def test_matches_the_create_model(self, database_id, creatable):
        m = _load()
        assert m.database_id_creatable(database_id) is creatable


def _real_database_create(m, monkeypatch, restored, create_database):
    """The real create_new_database with createDatabase's own create replaced by `create_database`."""
    m.create_new_database = restored["create_new_database"]
    monkeypatch.setattr(m, "create_database", create_database)
    m.database_cache.clear()


def _general_error(m, message):
    return m.VAMSGeneralErrorResponse(message)


@pytest.mark.unit
class TestADatabaseCreateThatFails:
    @pytest.mark.parametrize("error", ["general", "client", "unexpected"])
    def test_redrives_the_record_on_the_database_layout(self, error, monkeypatch,
                                                        _restore_module_attrs):  # noqa: F811
        m = _load()
        _, create_asset = _layout(m, [], monkeypatch, _restore_module_attrs,
                                  registration={**AUTO_CREATE, "bucketId": BUCKET_UUID})
        raised = {
            "general": _general_error(m, "Error creating database"),
            "client": ClientError({"Error": {"Code": "ProvisionedThroughputExceededException"}}, "PutItem"),
            "unexpected": RuntimeError("connection reset"),
        }[error]
        create_database = MagicMock(side_effect=raised)
        _real_database_create(m, monkeypatch, _restore_module_attrs, create_database)
        m.registration_row = MagicMock(return_value={**AUTO_CREATE, "bucketId": BUCKET_UUID})
        m.get_bucket_info_from_bucket_id = m.registration_row
        monkeypatch.setattr(m, "get_bucket_id", MagicMock(return_value=BUCKET_UUID), raising=False)
        response = _handle(m, "teamNew/asset9/model.glb")
        assert _failures(response) == ["msg-1"]
        assert _requests(create_asset) == [] and _rejections(m) == []
        # The database create itself was attempted and failed
        [call] = create_database.call_args_list
        assert (call.args[0].databaseId, call.args[0].defaultBucketId) == ("teamNew", BUCKET_UUID)

    def test_a_concurrent_create_on_another_registration_rejects_the_record(
            self, monkeypatch, _restore_module_attrs):  # noqa: F811
        m = _load()
        _, create_asset = _layout(m, [], monkeypatch, _restore_module_attrs, registration=AUTO_CREATE)
        lookups = iter([(None, False), ({"databaseId": "teamNew", "defaultBucketId": "bucket-2"}, False)])
        monkeypatch.setattr(m, "lookup_database_row", lambda database_id: next(lookups), raising=False)
        m.create_new_database = MagicMock(return_value=None)
        response = _handle(m, "teamNew/asset9/model.glb")
        [body] = _rejections(m)
        assert body["reason"] == "databaseOnOtherBucket"
        assert _requests(create_asset) == [] and _failures(response) == []

    def test_a_create_that_did_not_land_and_still_finds_no_database_redrives(
            self, monkeypatch, _restore_module_attrs):  # noqa: F811
        m = _load()
        _, create_asset = _layout(m, [], monkeypatch, _restore_module_attrs, registration=AUTO_CREATE)
        m.create_new_database = MagicMock(return_value=None)
        response = _handle(m, "teamNew/asset9/model.glb")
        assert _failures(response) == ["msg-1"]
        assert _requests(create_asset) == [] and _rejections(m) == []


@pytest.mark.unit
class TestCreateNewDatabase:
    def test_a_create_that_fails_raises_record_redrive(self, monkeypatch, _restore_module_attrs):  # noqa: F811
        m = _load()
        for raised in (_general_error(m, "Error creating database"), RuntimeError("timeout")):
            _real_database_create(m, monkeypatch, _restore_module_attrs, MagicMock(side_effect=raised))
            with pytest.raises(m.RecordRedrive):
                m.create_new_database(BUCKET_UUID, "teamNew")

    def test_an_existing_database_and_a_refused_request_answer_none(self, monkeypatch,
                                                                    _restore_module_attrs):  # noqa: F811
        m = _load()
        _real_database_create(m, monkeypatch, _restore_module_attrs,
                              MagicMock(side_effect=_general_error(m, "Database already exists")))
        assert m.create_new_database(BUCKET_UUID, "teamNew") is None
        # The create model refuses a bucket id that is not a UUID: no retry would change that
        create = MagicMock()
        _real_database_create(m, monkeypatch, _restore_module_attrs, create)
        assert m.create_new_database("not-a-uuid", "teamNew") is None
        create.assert_not_called()

    def test_the_fallback_database_create_of_an_assetid_registration_redrives_too(
            self, monkeypatch, _restore_module_attrs):  # noqa: F811
        m = _load()
        _real_database_create(m, monkeypatch, _restore_module_attrs,
                              MagicMock(side_effect=RuntimeError("timeout")))
        m.lookup_databases = MagicMock(return_value=[])
        m.lookup_archived_database = MagicMock(return_value=None)
        monkeypatch.setattr(m, "default_sync_database_id", MagicMock(return_value="fallback"))
        m.dynamodb = MagicMock()
        m.dynamodb.Table.return_value.get_item.return_value = {}
        with pytest.raises(m.RecordRedrive):
            m.get_or_create_database_for_bucket(BUCKET_UUID, "bucket", "")


def _fallback_create_race(m, monkeypatch, restored, rows):
    """An `{assetId}` registration with no database assigned, whose fallback database create answers "Database
    already exists" (#2211). `rows` maps a database table key to the row the reads after the first look find;
    the look before the create finds nothing. Returns (database create mock, fallback database id)."""
    create_database = MagicMock(side_effect=_general_error(m, "Database already exists"))
    _real_database_create(m, monkeypatch, restored, create_database)
    m.lookup_databases = MagicMock(return_value=[])
    m.lookup_archived_database = MagicMock(return_value=None)
    monkeypatch.setattr(m, "default_sync_database_id", MagicMock(return_value="fallback"))
    reads = []

    def get_item(Key, **kwargs):
        reads.append(Key["databaseId"])
        if len(reads) == 1:
            return {}
        row = rows.get(Key["databaseId"])
        return {"Item": row} if row else {}

    m.dynamodb = MagicMock()
    m.dynamodb.Table.return_value.get_item.side_effect = get_item
    return create_database


@pytest.mark.unit
class TestAFallbackDatabaseAConcurrentWorkerCreated:
    """#2211: on the `{assetId}` path, a fallback database create that finds the database already there (another
    sync worker created it a moment earlier) reads the database again and uses it, instead of dropping the
    record with "Could not get or create database"."""

    def test_is_read_again_and_used(self, monkeypatch, _restore_module_attrs):  # noqa: F811
        m = _load()
        rows = {}
        create_database = _fallback_create_race(m, monkeypatch, _restore_module_attrs, rows)

        def created_by_the_other_worker(request_model):
            rows[request_model.databaseId] = {"databaseId": request_model.databaseId,
                                              "defaultBucketId": BUCKET_UUID}
            raise _general_error(m, "Database already exists")

        create_database.side_effect = created_by_the_other_worker
        database_id = m.get_or_create_database_for_bucket(BUCKET_UUID, "bucket", "")
        [call] = create_database.call_args_list
        assert database_id == call.args[0].databaseId and database_id.startswith("fallback-")
        # The next record of the registration is served from the cache: no second create
        assert m.get_or_create_database_for_bucket(BUCKET_UUID, "bucket", "") == database_id
        assert create_database.call_count == 1

    def test_the_fallback_database_of_a_database_layout_is_read_again_too(self, monkeypatch,
                                                                          _restore_module_attrs):  # noqa: F811
        m = _load()
        rows = {}
        create_database = _fallback_create_race(m, monkeypatch, _restore_module_attrs, rows)

        def created_by_the_other_worker(request_model):
            rows[request_model.databaseId] = {"databaseId": request_model.databaseId,
                                              "defaultBucketId": BUCKET_UUID}
            raise _general_error(m, "Database already exists")

        create_database.side_effect = created_by_the_other_worker
        database_id = m.get_or_create_fallback_database(BUCKET_UUID, "bucket", "")
        assert database_id == create_database.call_args.args[0].databaseId

    def test_archived_in_the_meantime_is_not_used(self, monkeypatch, _restore_module_attrs):  # noqa: F811
        m = _load()
        rows = {}
        create_database = _fallback_create_race(m, monkeypatch, _restore_module_attrs, rows)

        def archived_by_then(request_model):
            rows[f"{request_model.databaseId}#deleted"] = {"databaseId": f"{request_model.databaseId}#deleted"}
            raise _general_error(m, "Database already exists")

        create_database.side_effect = archived_by_then
        assert m.get_or_create_database_for_bucket(BUCKET_UUID, "bucket", "") is None
        # Cached as archived: the next record does not try the create again
        assert m.get_or_create_database_for_bucket(BUCKET_UUID, "bucket", "") is None
        assert create_database.call_count == 1

    def test_a_create_the_rules_refuse_still_answers_none(self, monkeypatch, _restore_module_attrs):  # noqa: F811
        # No database row after a create that did not land (the create model refused the request): no database
        m = _load()
        _fallback_create_race(m, monkeypatch, _restore_module_attrs, {})
        assert m.get_or_create_database_for_bucket(BUCKET_UUID, "bucket", "") is None

    def test_a_second_read_that_fails_redrives_the_record(self, monkeypatch, _restore_module_attrs):  # noqa: F811
        m = _load()
        _fallback_create_race(m, monkeypatch, _restore_module_attrs, {})
        reads = []

        def get_item(Key, **kwargs):
            reads.append(Key)
            if len(reads) == 1:
                return {}
            raise RuntimeError("timeout")

        m.dynamodb.Table.return_value.get_item.side_effect = get_item
        with pytest.raises(m.RecordRedrive):
            m.get_or_create_database_for_bucket(BUCKET_UUID, "bucket", "")
