# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""createAsset: on a `{databaseId}/{assetId}` registration, a bucketExistingKey names a folder inside the
caller's database folder (#1979).

The registration keeps every asset of database D in `{prefix}D/`. A create in database `db-one` with a
bucketExistingKey is accepted only for a folder strictly inside `{prefix}db-one/`. A key in another database's
folder, another database's folder itself, `{prefix}db-one/` itself and every other key under the prefix answer
one 400 message, before any Amazon S3 read and before the ownership check. An `{assetId}` registration keeps its
rules. Bucket sync's own create
(`s3ExternalGenerated`), which places an asset of the fallback database at a folder that names a database that
does not exist, is not checked.
"""

import json
from unittest.mock import MagicMock

import pytest

from tests.handlers.assets.test_createAsset_conditional_put import _load

MESSAGE = ("The specified bucketExistingKey must name a folder inside this database's own folder (the folder "
           "named after the database ID) in the database default S3 bucket location.")

DATABASE_LAYOUT = "{databaseId}/{assetId}"
ASSET_ID_LAYOUT = "{assetId}"


class _ReachedOwnershipCheck(Exception):
    pass


def _create(existing_key, layout=DATABASE_LAYOUT, base_prefix="assets/", s3_external=False,
            key_exists=None, folder_has_objects=True, database_id="db-one"):
    """Run create_asset for `existing_key` in `database_id`. Returns (module, error message or None).

    The ownership check is the last check on the bucketExistingKey branch; reaching it ends the call with
    no error, so None means the key passed every location check before it."""
    m = _load(fresh=True)
    m.asset_table = MagicMock()
    m.asset_table.get_item.return_value = {}
    m.database_table = MagicMock()
    m.database_table.get_item.return_value = {"Item": {"databaseId": database_id}}
    m.validate_tags_exist = MagicMock()
    m.verify_all_required_tags_satisfied = MagicMock()
    details = {"bucketId": "b1", "bucketName": "asset-bucket", "baseAssetsPrefix": base_prefix}
    if layout is not None:
        details["assetLayout"] = layout
    m.get_default_bucket_details = MagicMock(return_value=details)
    m.resolve_colocated_bucket_ids = MagicMock(return_value=["b1"])
    m.check_s3_key_exists = MagicMock(
        return_value=(existing_key or "").endswith("/") if key_exists is None else key_exists)
    m.check_s3_folder_has_objects = MagicMock(return_value=folder_has_objects)
    m.assert_existing_key_not_owned = MagicMock(side_effect=_ReachedOwnershipCheck)
    m.assert_location_not_owned_by_index = MagicMock(side_effect=_ReachedOwnershipCheck)
    request = m.CreateAssetRequestModel(
        databaseId=database_id, assetName="asset-a", description="a description", isDistributable=True,
        tags=[], **({} if s3_external else {"bucketExistingKey": existing_key}))
    if s3_external:
        # As bucket sync sets it: a stored key's own folder, not held to the field's pattern (#3064)
        request = request.copy(update={"bucketExistingKey": existing_key})
    try:
        m.create_asset(request, {"tokens": ["tester"], "roles": []}, s3_external)
    except _ReachedOwnershipCheck:
        return m, None
    except m.VAMSGeneralErrorResponse as e:
        return m, str(e)
    return m, None


def _refused(error):
    return error is not None and error.endswith(MESSAGE)


def _assert_no_location_read(m):
    m.check_s3_key_exists.assert_not_called()
    m.check_s3_folder_has_objects.assert_not_called()
    m.assert_existing_key_not_owned.assert_not_called()


@pytest.mark.unit
class TestDatabaseFolderExistingKey:
    @pytest.mark.parametrize("existing_key", [
        # A folder in another database's folder, with and without the base prefix and a trailing '/'
        "db-two/x/",
        "db-two/x",
        "assets/db-two/x/",
        "/db-two/x/",
        "db-two/x/deeper/",
        # Another database's own folder
        "db-two/",
        "db-two",
        "assets/db-two/",
    ])
    def test_a_key_in_another_database_folder_is_refused_before_any_read(self, existing_key):
        m, error = _create(existing_key)
        assert _refused(error), error
        _assert_no_location_read(m)

    @pytest.mark.parametrize("existing_key", ["db-one/", "db-one", "assets/db-one/", "/db-one/", "db-one//"])
    def test_the_database_folder_itself_is_refused(self, existing_key):
        m, error = _create(existing_key)
        assert _refused(error), error
        _assert_no_location_read(m)

    @pytest.mark.parametrize("existing_key", [
        "db-one/x/",
        "db-one/x",
        "assets/db-one/x/",
        "/db-one/x/",
        "/assets/db-one/x/",
        "db-one/x/deeper/",
        "db-one//x/",
    ])
    def test_a_folder_inside_the_database_folder_reaches_the_s3_and_ownership_checks(self, existing_key):
        m, error = _create(existing_key)
        assert error is None, error
        m.check_s3_key_exists.assert_called_once()
        m.assert_existing_key_not_owned.assert_called_once()

    @pytest.mark.parametrize("existing_key", [
        # Shares the database id's characters, but is another folder
        "db-onex/y/",
        "db-one-old/y/",
        "xdb-one/y/",
        # S3 keys are case-sensitive: another folder
        "DB-ONE/y/",
        # A first segment that is empty is no database's folder
        "assets//db-one/y/",
        # A key directly in the prefix, outside any database folder
        "readme.txt",
    ])
    def test_a_key_that_only_resembles_the_database_folder_is_refused(self, existing_key):
        m, error = _create(existing_key)
        assert _refused(error), error
        _assert_no_location_read(m)

    @pytest.mark.parametrize("existing_key,refused", [
        ("db-two/x/", True),
        ("db-two/", True),
        ("db-one/", True),
        ("db-one/x/", False),
        ("//db-two/x/", True),
    ])
    def test_the_rule_holds_at_the_bucket_root(self, existing_key, refused):
        m, error = _create(existing_key, base_prefix="")
        assert _refused(error) is refused, error
        if not refused:
            assert error is None, error

    @pytest.mark.parametrize("key_exists,folder_has_objects", [(True, True), (False, True), (False, False)])
    def test_the_refusal_comes_before_the_s3_checks(self, key_exists, folder_has_objects):
        for existing_key in ("db-two/x/", "db-two/"):
            m, error = _create(existing_key, key_exists=key_exists, folder_has_objects=folder_has_objects)
            assert _refused(error), (existing_key, error)
            _assert_no_location_read(m)

    def test_the_refusal_comes_before_the_ownership_checks(self):
        m, error = _create("db-two/x/")
        assert _refused(error), error
        m.assert_existing_key_not_owned.assert_not_called()
        m.assert_location_not_owned_by_index.assert_not_called()

    @pytest.mark.parametrize("layout", [ASSET_ID_LAYOUT, None, "unknown"])
    @pytest.mark.parametrize("existing_key", ["db-two/x/", "db-two/", "projects/site-7/"])
    def test_an_assetid_registration_keeps_its_rules(self, layout, existing_key):
        # A row without a layout, or with one this release does not write, is `{assetId}`.
        m, error = _create(existing_key, layout=layout)
        assert error is None, error
        m.assert_existing_key_not_owned.assert_called_once()

    @pytest.mark.parametrize("existing_key", ["db-two/x/", "missing-db/folder-a/", "missing-db/folder a/",
                                              "missing-db/Pi\u00e8ce 1/"])
    def test_bucket_sync_fallback_create_is_not_checked(self, existing_key):
        # Bucket sync places an asset of the registration's fallback database at a folder that names a
        # database that does not exist; its create passes s3ExternalGenerated.
        m, error = _create(existing_key, s3_external=True)
        assert error is None, error
        m.assert_existing_key_not_owned.assert_called_once()
        assert m.assert_existing_key_not_owned.call_args.args[1] == f"assets/{existing_key}"


@pytest.mark.unit
class TestExistingKeyInDatabaseFolder:
    @pytest.mark.parametrize("key,prefix,database_id,inside", [
        ("assets/db-one/x/", "assets/", "db-one", True),
        ("assets/db-one/x", "assets", "db-one", True),
        ("/assets/db-one/x/", "/assets/", "db-one", True),
        ("assets/db-one/", "assets/", "db-one", False),
        ("assets/db-one", "assets/", "db-one", False),
        ("assets/db-one//", "assets/", "db-one", False),
        ("assets/db-two/x/", "assets/", "db-one", False),
        ("assets/db-onex/x/", "assets/", "db-one", False),
        ("db-one/x/", "", "db-one", True),
        ("db-one/x/", "/", "db-one", True),
        ("db-one/", "", "db-one", False),
        ("other/db-one/x/", "", "db-one", False),
    ])
    def test_inside_strictly(self, key, prefix, database_id, inside):
        m = _load(fresh=True)
        assert m.existing_key_in_database_folder(key, prefix, database_id) is inside


@pytest.mark.unit
def test_the_refusal_is_a_400_through_post_assets():
    m, _ = _create("db-one/x/")  # wired module; its create_asset is real
    enforcer = MagicMock()
    enforcer.enforceAPI.return_value = True
    enforcer.enforce.return_value = True
    m.CasbinEnforcer = MagicMock(return_value=enforcer)
    m.request_to_claims = lambda event: {"tokens": ["tester"], "roles": []}
    body = {"databaseId": "db-one", "assetName": "asset-a", "description": "a description",
            "isDistributable": True, "tags": [], "bucketExistingKey": "db-two/x/"}
    event = {"requestContext": {"http": {"method": "POST", "path": "/assets"}}, "body": json.dumps(body)}
    m.check_s3_key_exists.reset_mock()

    response = m.lambda_handler(event, None)

    assert response["statusCode"] == 400, response["body"]
    assert json.loads(response["body"])["message"].endswith(MESSAGE)
    m.check_s3_key_exists.assert_not_called()
