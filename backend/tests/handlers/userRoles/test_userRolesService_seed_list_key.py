# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A seeded user is listed once, with every role, whatever the seed and the API did to its rows.

The deploy-time seed writes the `admin` role of SYSTEM_USER and of `app.adminUserId` with a conditional
PutItem (dynamodb-authdefaults-admin-construct.ts): it keeps a row that already carries a listing key and
otherwise writes `<SEED_USER_LIST_KEY_TIME>#<userId>`, without reading the user's other rows. When those
carry another key the user has two, and a listing that grouped by key would show the user twice; an Edit
of one entry (the form sends the whole role set) would then remove the other entry's roles.

These cases run the real handler and the seed's write against a moto table with the listing index, over
sequences of seed runs (with and without a bump of AUTH_DEFAULTS_SEED_TIMESTAMP, which sets createdOn),
`app.adminUserId` moves, role edits through the API and writes made outside VAMS. After each, every user
with roles is listed once, with all its roles, and saving that entry's roles back keeps them.
"""

import json

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws
from unittest.mock import MagicMock, patch

from backend.backend.handlers.userRoles import userRolesService

TABLE = "seed-key-user-roles"
LAGGING = "seed-key-user-roles-lagging"
ROLES = "seed-key-roles"
INDEX = "UserRolesByCreatedOnGSI"
SEED_TIME = userRolesService.SEED_USER_LIST_KEY_TIME
SEED1 = "2026-12-03T00:00:00.000Z"
SEED2 = "2027-03-01T00:00:00.000Z"
ROLE_NAMES = ["aaa", "admin", "db1-editor", "db2-viewer", "editor", "viewer", "zz"]


class _Enforcer:
    """The route is allowed; a row is readable unless its role is in `hidden_roles`."""

    hidden_roles = frozenset()

    def __init__(self, claims_and_roles=None):
        pass

    def enforceAPI(self, event, *args, **kwargs):
        return True

    def enforce(self, obj, action=None, *args, **kwargs):
        if action == "GET":
            return obj.get("roleName") not in type(self).hidden_roles
        return True


def _event(method, max_items=None, token=None, body=None):
    params = None
    if method == "GET":
        params = {"maxItems": str(max_items), "pageSize": "1000"}
        if token is not None:
            params["startingToken"] = token
    return {
        "requestContext": {"http": {"method": method, "path": "/user-roles"},
                           "authorizer": {"lambda": {"vams:tokens": json.dumps(["tester"])}},
                           "requestId": "req"},
        "pathParameters": {},
        "queryStringParameters": params,
        "headers": {},
        "body": json.dumps(body) if body is not None else None,
    }


def _claims_of(event):
    return {"tokens": json.loads(event["requestContext"]["authorizer"]["lambda"]["vams:tokens"]),
            "roles": [], "externalAttributes": [], "mfaEnabled": True}


def _call(method, **kwargs):
    with patch.object(userRolesService, "request_to_claims", _claims_of), \
            patch.object(userRolesService, "CasbinEnforcer", _Enforcer):
        response = userRolesService.lambda_handler(_event(method, **kwargs), MagicMock())
    return response["statusCode"], json.loads(response["body"])


def _create_table(client, name):
    client.create_table(
        TableName=name,
        KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"},
                   {"AttributeName": "roleName", "KeyType": "RANGE"}],
        AttributeDefinitions=[{"AttributeName": n, "AttributeType": "S"}
                              for n in ("userId", "roleName", "allListPartition", "userListKey")],
        BillingMode="PAY_PER_REQUEST",
        GlobalSecondaryIndexes=[{
            "IndexName": INDEX,
            "KeySchema": [{"AttributeName": "allListPartition", "KeyType": "HASH"},
                          {"AttributeName": "userListKey", "KeyType": "RANGE"}],
            "Projection": {"ProjectionType": "ALL"}}])


@pytest.fixture
def ddb():
    with mock_aws():
        client = boto3.client("dynamodb", region_name="us-east-1")
        _create_table(client, TABLE)
        _create_table(client, LAGGING)
        client.create_table(TableName=ROLES, KeySchema=[{"AttributeName": "roleName", "KeyType": "HASH"}],
                            AttributeDefinitions=[{"AttributeName": "roleName", "AttributeType": "S"}],
                            BillingMode="PAY_PER_REQUEST")
        for role in ROLE_NAMES:
            client.put_item(TableName=ROLES, Item={"roleName": {"S": role}})
        resource = boto3.resource("dynamodb", region_name="us-east-1")
        patches = [patch.object(userRolesService, "dynamodb_client", client),
                   patch.object(userRolesService, "dynamodb", resource),
                   patch.object(userRolesService, "user_roles_table_name", TABLE),
                   patch.object(userRolesService, "roles_table_name", ROLES),
                   patch.object(userRolesService, "user_roles_table", resource.Table(TABLE)),
                   patch.object(userRolesService, "roles_table", resource.Table(ROLES))]
        for p in patches:
            p.start()
        userRolesService._index_check.update(verified_at=None, scan_position=None)
        _Enforcer.hidden_roles = frozenset()
        try:
            yield client
        finally:
            for p in patches:
                p.stop()
            userRolesService._index_check.update(verified_at=None, scan_position=None)
            _Enforcer.hidden_roles = frozenset()


def _seed(client, user, created_on):
    """The deploy-time seed's write of `user`'s admin role, as the seed custom resource makes it."""
    try:
        client.put_item(TableName=TABLE, Item={
            "userId": {"S": user}, "roleName": {"S": "admin"}, "createdOn": {"S": created_on},
            "object__type": {"S": "userRole"}, "allListPartition": {"S": "userRole"},
            "userListKey": {"S": f"{SEED_TIME}#{user}"}},
            ConditionExpression="attribute_not_exists(userListKey)")
        return "written"
    except ClientError as e:
        if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        return "kept"


def _outside_put(client, user, role, created_on, key=None, table=TABLE):
    """A row written outside VAMS (a table copy, a hand edit), with or without a listing key."""
    item = {"userId": {"S": user}, "roleName": {"S": role}, "createdOn": {"S": created_on}}
    if key is not None:
        item["allListPartition"] = {"S": "userRole"}
        item["userListKey"] = {"S": key}
    client.put_item(TableName=table, Item=item)


def _post(user, *roles):
    status, body = _call("POST", body={"userId": user, "roleName": list(roles)})
    assert status == 200, body


def _put(user, *roles):
    status, body = _call("PUT", body={"userId": user, "roleName": list(roles)})
    assert status == 200, body


def _listing(max_items=2):
    """Every entry of a walk through the listing (small pages, so users sit on page boundaries)."""
    entries, token = [], None
    for _ in range(1000):
        status, body = _call("GET", max_items=max_items, token=token)
        assert status == 200, body
        entries += body["message"]["Items"]
        token = body["message"].get("NextToken")
        if not token:
            return entries
    raise AssertionError("the listing did not end")


def _roles_held(client, user):
    rows = client.query(TableName=TABLE, KeyConditionExpression="userId = :u",
                        ExpressionAttributeValues={":u": {"S": user}})["Items"]
    return sorted(row["roleName"]["S"] for row in rows)


def _assert_listed_once_with_every_role(client):
    """Every user with roles is listed once, with all its roles; saving an entry back keeps them."""
    entries = _listing()
    user_ids = [entry["userId"] for entry in entries]
    assert len(user_ids) == len(set(user_ids)), f"a user is listed more than once: {entries}"
    held = {}
    for item in client.scan(TableName=TABLE)["Items"]:
        held.setdefault(item["userId"]["S"], []).append(item["roleName"]["S"])
    assert sorted(user_ids) == sorted(held), entries
    for entry in entries:
        assert entry["roleName"] == sorted(held[entry["userId"]]), entry
    # The Edit form sends the entry's whole role set back (SYSTEM_USER cannot be edited).
    for entry in entries:
        if entry["userId"] == "SYSTEM_USER":
            continue
        _put(entry["userId"], *entry["roleName"])
        assert _roles_held(client, entry["userId"]) == entry["roleName"]
    return {entry["userId"]: entry for entry in entries}


def _keys(client, user):
    rows = client.query(TableName=TABLE, KeyConditionExpression="userId = :u",
                        ExpressionAttributeValues={":u": {"S": user}}, ConsistentRead=True)["Items"]
    return {row["userListKey"]["S"] for row in rows if "userListKey" in row}


def test_seed_after_the_admin_role_was_removed_and_a_bump(ddb):
    """The bootstrap admin's admin role is removed while another role is kept; the seed then runs
    again after a bump of AUTH_DEFAULTS_SEED_TIMESTAMP and writes the admin row again."""
    _seed(ddb, "adm", SEED1)
    _post("adm", "zz")
    _put("adm", "zz")
    assert _roles_held(ddb, "adm") == ["zz"]
    _listing()
    assert _seed(ddb, "adm", SEED2) == "written"
    entries = _assert_listed_once_with_every_role(ddb)
    assert entries["adm"]["roleName"] == ["admin", "zz"]
    assert _keys(ddb, "adm") == {f"{SEED_TIME}#adm"}


def test_an_edit_after_the_seed_reran_with_a_bump_keeps_the_admin_role(ddb):
    """The same sequence, then the entry is edited to add a role: the admin role stays."""
    _seed(ddb, "adm", SEED1)
    _post("adm", "zz")
    _put("adm", "zz")
    _seed(ddb, "adm", SEED2)
    [entry] = [e for e in _listing() if e["userId"] == "adm"]
    _put("adm", *entry["roleName"], "viewer")
    assert _roles_held(ddb, "adm") == ["admin", "viewer", "zz"]
    _assert_listed_once_with_every_role(ddb)


def test_admin_user_id_moved_to_a_user_who_holds_roles(ddb):
    _seed(ddb, "adm", SEED1)
    _post("ops", "viewer")
    _listing()
    assert _seed(ddb, "ops", SEED1) == "written"
    entries = _assert_listed_once_with_every_role(ddb)
    assert entries["ops"]["roleName"] == ["admin", "viewer"]
    assert len(_keys(ddb, "ops")) == 1


def test_an_edit_of_the_moved_admin_keeps_the_admin_role(ddb):
    _post("ops", "viewer")
    _seed(ddb, "ops", SEED1)
    [entry] = [e for e in _listing() if e["userId"] == "ops"]
    _put("ops", *entry["roleName"], "zz")
    assert _roles_held(ddb, "ops") == ["admin", "viewer", "zz"]


def test_admin_user_id_moved_twice(ddb):
    _seed(ddb, "adm", SEED1)
    _post("ops", "viewer")
    _post("lead", "editor")
    _seed(ddb, "ops", SEED1)
    _assert_listed_once_with_every_role(ddb)
    _seed(ddb, "lead", SEED2)
    entries = _assert_listed_once_with_every_role(ddb)
    assert entries["ops"]["roleName"] == ["admin", "viewer"]
    assert entries["lead"]["roleName"] == ["admin", "editor"]
    assert entries["adm"]["roleName"] == ["admin"]


def test_admin_user_id_moved_to_a_user_with_roles_in_several_databases(ddb):
    _post("multi", "db1-editor", "db2-viewer")
    _post("multi", "aaa")
    _seed(ddb, "multi", SEED1)
    entries = _assert_listed_once_with_every_role(ddb)
    assert entries["multi"]["roleName"] == ["aaa", "admin", "db1-editor", "db2-viewer"]


def test_admin_row_without_a_key_next_to_keyed_rows(ddb):
    """A write outside VAMS left the admin row without a key while the user's other row carries one;
    the seed then runs again."""
    _outside_put(ddb, "adm", "zz", "2026-01-01T00:00:00.000Z", key="2026-01-01T00:00:00.000Z#adm")
    _outside_put(ddb, "adm", "admin", "2026-01-01T00:00:00.000Z")
    assert _seed(ddb, "adm", SEED1) == "written"
    entries = _assert_listed_once_with_every_role(ddb)
    assert entries["adm"]["roleName"] == ["admin", "zz"]


def test_rows_already_split_by_an_earlier_release_are_joined(ddb):
    """A deployment upgraded with a seeded user's rows already on two keys."""
    _outside_put(ddb, "adm", "admin", SEED1, key=f"{SEED_TIME}#adm")
    _outside_put(ddb, "adm", "zz", SEED2, key=f"{SEED2}#adm")
    _outside_put(ddb, "SYSTEM_USER", "admin", SEED1, key=f"{SEED_TIME}#SYSTEM_USER")
    assert _seed(ddb, "adm", SEED2) == "kept"
    entries = _assert_listed_once_with_every_role(ddb)
    assert entries["adm"]["roleName"] == ["admin", "zz"]
    assert _keys(ddb, "adm") == {f"{SEED_TIME}#adm"}


def test_the_bootstrap_admin_with_no_other_role(ddb):
    _seed(ddb, "adm", SEED1)
    _seed(ddb, "SYSTEM_USER", SEED1)
    _assert_listed_once_with_every_role(ddb)
    assert _seed(ddb, "adm", SEED2) == "kept"
    entries = _assert_listed_once_with_every_role(ddb)
    assert entries["adm"] == {"userId": "adm", "roleName": ["admin"], "createdOn": SEED1}


def test_users_around_the_seeded_ones_keep_their_place(ddb):
    """[control] users that were never seeded list as before, in key order, around a seeded user."""
    _outside_put(ddb, "early", "viewer", "2025-01-01T00:00:00+00:00", key="2025-01-01T00:00:00+00:00#early")
    _outside_put(ddb, "late", "viewer", "2027-06-01T00:00:00+00:00", key="2027-06-01T00:00:00+00:00#late")
    _post("ops", "viewer")
    _seed(ddb, "ops", SEED1)
    entries = _listing(max_items=1)
    assert [e["userId"] for e in entries].count("ops") == 1
    order = [e["userId"] for e in entries]
    assert order.index("early") < order.index("late")


def test_a_seeded_user_moved_while_the_index_lags(ddb):
    """The index shows a moved row a moment after the write. A listing in that moment still lists the
    seeded user once, with every role, from the rows it read from the table."""
    _post("ops", "viewer")
    _seed(ddb, "ops", SEED1)
    # The lagging index still holds the rows as the seed left them: two keys for ops.
    for item in ddb.scan(TableName=TABLE)["Items"]:
        ddb.put_item(TableName=LAGGING, Item=item)
    real_query = ddb.query

    def lagging_index(**kwargs):
        if kwargs.get("IndexName") and ":s" not in kwargs["ExpressionAttributeValues"]:
            kwargs = dict(kwargs, TableName=LAGGING)
        return real_query(**kwargs)

    with patch.object(ddb, "query", side_effect=lagging_index):
        entries = _listing()
    assert [e["userId"] for e in entries] == ["ops"]
    assert entries[0]["roleName"] == ["admin", "viewer"]


def test_created_on_is_that_of_the_first_role_listed(ddb):
    """A user's createdOn in the answer is the createdOn of the first role its entry lists."""
    _seed(ddb, "adm", SEED1)
    _outside_put(ddb, "adm", "zz", "2027-01-05T00:00:00+00:00", key=f"{SEED_TIME}#adm")
    _outside_put(ddb, "ops", "editor", "2026-05-01T00:00:00+00:00", key="2026-05-01T00:00:00+00:00#ops")
    _outside_put(ddb, "ops", "viewer", "2026-06-01T00:00:00+00:00", key="2026-05-01T00:00:00+00:00#ops")
    for list_by_scan in (False, True):
        userRolesService._index_check.update(verified_at=None, scan_position=None)
        _Enforcer.hidden_roles = frozenset()
        with patch.object(userRolesService, "_check_index_coverage",
                          return_value="healed" if list_by_scan else "complete"):
            full = {e["userId"]: e for e in _listing()}
            _Enforcer.hidden_roles = frozenset({"admin", "editor"})
            restricted = {e["userId"]: e for e in _listing()}
        assert full["adm"]["createdOn"] == SEED1
        assert full["ops"]["createdOn"] == "2026-05-01T00:00:00+00:00"
        assert restricted["adm"] == {"userId": "adm", "roleName": ["zz"], "createdOn": "2027-01-05T00:00:00+00:00"}
        assert restricted["ops"] == {"userId": "ops", "roleName": ["viewer"],
                                     "createdOn": "2026-06-01T00:00:00+00:00"}
        # The order follows the users' keys for every caller.
        assert list(full) == list(restricted) == ["ops", "adm"]


def test_the_heal_leaves_a_key_written_since_its_read(ddb):
    """The heal reads a user's rows, then gives each row without a key the user's key. A writer that
    set the row's key between the two keeps it: the heal's write is conditional on the key being absent."""
    _outside_put(ddb, "racer", "viewer", "2026-02-01T00:00:00+00:00", key="2026-01-01T00:00:00+00:00#racer")
    stale = [{"userId": {"S": "racer"}, "roleName": {"S": "viewer"},
              "createdOn": {"S": "2026-02-01T00:00:00+00:00"}}]
    with patch.object(userRolesService, "get_all_roles_for_user", return_value=stale):
        userRolesService._heal_user("racer")
    assert _keys(ddb, "racer") == {"2026-01-01T00:00:00+00:00#racer"}


def test_the_heal_joins_a_user_on_two_keys(ddb):
    _outside_put(ddb, "two", "viewer", "2026-02-01T00:00:00+00:00", key="2026-02-01T00:00:00+00:00#two")
    _outside_put(ddb, "two", "zz", "2026-03-01T00:00:00+00:00", key="2026-03-01T00:00:00+00:00#two")
    _outside_put(ddb, "two", "editor", "2026-04-01T00:00:00+00:00")
    userRolesService._heal_user("two")
    assert _keys(ddb, "two") == {"2026-02-01T00:00:00+00:00#two"}
    assert _roles_held(ddb, "two") == ["editor", "viewer", "zz"]


def test_a_user_split_by_a_write_outside_vams_is_joined_by_the_check(ddb):
    """A user who was never seeded, whose rows a write outside VAMS left on two keys."""
    _outside_put(ddb, "two", "viewer", "2026-02-01T00:00:00+00:00", key="2026-02-01T00:00:00+00:00#two")
    _outside_put(ddb, "two", "zz", "2026-03-01T00:00:00+00:00", key="2026-03-01T00:00:00+00:00#two")
    _outside_put(ddb, "one", "viewer", "2026-02-15T00:00:00+00:00", key="2026-02-15T00:00:00+00:00#one")
    entries = _assert_listed_once_with_every_role(ddb)
    assert entries["two"]["roleName"] == ["viewer", "zz"]
    assert _keys(ddb, "two") == {"2026-02-01T00:00:00+00:00#two"}


def test_the_check_joins_a_user_whose_rows_sit_on_two_scan_pages(ddb):
    _outside_put(ddb, "aaa", "viewer", "2026-01-01T00:00:00+00:00", key="2026-01-01T00:00:00+00:00#aaa")
    _outside_put(ddb, "two", "viewer", "2026-02-01T00:00:00+00:00", key="2026-02-01T00:00:00+00:00#two")
    _outside_put(ddb, "two", "zz", "2026-03-01T00:00:00+00:00", key="2026-03-01T00:00:00+00:00#two")
    _outside_put(ddb, "zzz", "viewer", "2026-04-01T00:00:00+00:00", key="2026-04-01T00:00:00+00:00#zzz")
    with patch.object(userRolesService, "USER_LIST_VERIFY_PAGE_ROWS", 1):
        _assert_listed_once_with_every_role(ddb)
    assert _keys(ddb, "two") == {"2026-02-01T00:00:00+00:00#two"}


@pytest.mark.parametrize("partition", [None, "UserRole"])
def test_a_row_with_a_key_but_not_the_index_partition_is_listed(ddb, partition):
    """A write outside VAMS gave a row the user's key but no (or another) index partition value, so the
    index does not hold it; the check gives it the partition value."""
    _post("ops", "viewer")
    [key] = _keys(ddb, "ops")
    item = {"userId": {"S": "ops"}, "roleName": {"S": "editor"}, "createdOn": {"S": "2026-06-01T00:00:00+00:00"},
            "userListKey": {"S": key}}
    if partition is not None:
        item["allListPartition"] = {"S": partition}
    ddb.put_item(TableName=TABLE, Item=item)
    _outside_put(ddb, "ghost", "viewer", "2026-06-01T00:00:00+00:00")
    ddb.update_item(TableName=TABLE, Key={"userId": {"S": "ghost"}, "roleName": {"S": "viewer"}},
                    UpdateExpression="SET userListKey = :k", ExpressionAttributeValues={
                        ":k": {"S": "2026-06-01T00:00:00+00:00#ghost"}})
    entries = _assert_listed_once_with_every_role(ddb)
    assert entries["ops"]["roleName"] == ["editor", "viewer"]
    assert entries["ghost"]["roleName"] == ["viewer"]


def test_a_converge_that_fails_during_the_check_lists_by_scan(ddb):
    """A user the check must join, whose rows cannot be read: the request lists by scan (one entry per
    user) rather than trust the index."""
    _outside_put(ddb, "two", "viewer", "2026-02-01T00:00:00+00:00", key="2026-02-01T00:00:00+00:00#two")
    _outside_put(ddb, "two", "zz", "2026-03-01T00:00:00+00:00", key="2026-03-01T00:00:00+00:00#two")
    with patch.object(userRolesService, "_converge_list_key", return_value=(None, None)):
        status, body = _call("GET", max_items=100)
    assert status == 200, body
    assert [e["userId"] for e in body["message"]["Items"]] == ["two"]
    assert userRolesService._index_check["verified_at"] is None


def test_the_check_trusts_a_table_without_splits(ddb):
    """[control] a table whose users each carry one key is verified without a write."""
    _outside_put(ddb, "aaa", "viewer", "2026-01-01T00:00:00+00:00", key="2026-01-01T00:00:00+00:00#aaa")
    _outside_put(ddb, "aaa", "zz", "2026-01-02T00:00:00+00:00", key="2026-01-01T00:00:00+00:00#aaa")
    with patch.object(userRolesService, "USER_LIST_VERIFY_PAGE_ROWS", 1):
        assert userRolesService._check_index_coverage() == userRolesService.INDEX_COMPLETE


def test_a_put_that_only_removes_roles_joins_the_user(ddb):
    _outside_put(ddb, "two", "viewer", "2026-02-01T00:00:00+00:00", key="2026-02-01T00:00:00+00:00#two")
    _outside_put(ddb, "two", "zz", "2026-03-01T00:00:00+00:00", key="2026-03-01T00:00:00+00:00#two")
    _outside_put(ddb, "two", "editor", "2026-02-01T00:00:00+00:00", key="2026-02-01T00:00:00+00:00#two")
    _put("two", "viewer", "zz")
    assert _keys(ddb, "two") == {"2026-02-01T00:00:00+00:00#two"}
