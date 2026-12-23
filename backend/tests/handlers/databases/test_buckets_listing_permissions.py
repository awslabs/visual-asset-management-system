# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""GET /buckets answers, per row, the caller's allowed actions on the run-time routes and what a delete
would do (#1735), so the Bucket Management page shows only the controls the API would accept.

`permissions` is computed server-side by the routes' own Tier 2 `bucket` decisions (`update` and
`validate`: PUT, `delete`: DELETE), deny by default: all false for a configuration row and without the
run-time routes. Only the rows of the page are decided, two decisions per run-time row. `deleteAction` is
the route's rule: `remove` for a registration never active, `disconnect` for one that was."""

from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws

from backend.backend.handlers.databases import databaseService
from backend.tests.handlers.compliance import _cdkTables

READER = {"tokens": ["reader"]}
SWITCH = "RUNTIME_BUCKET_REGISTRATION_ENABLED"

STATIC = {"bucketId": "a0000000-0000-4000-8000-000000000001", "bucketName": "configured", "baseAssetsPrefix": "/"}
PENDING = {"bucketId": "a0000000-0000-4000-8000-000000000002", "bucketName": "team-data", "baseAssetsPrefix": "a/",
           "source": "runtime", "status": "pending"}
DISABLED = {"bucketId": "a0000000-0000-4000-8000-000000000003", "bucketName": "team-data", "baseAssetsPrefix": "b/",
            "source": "runtime", "status": "disabled", "activatedAt": "2026-02-02T00:00:00+00:00"}
REVIVED = {"bucketId": "a0000000-0000-4000-8000-000000000004", "bucketName": "old-data", "baseAssetsPrefix": "/",
           "source": "runtime", "status": "pending", "revivedFrom": "static:disconnected"}
DISCONNECTED = {"bucketId": "a0000000-0000-4000-8000-000000000005", "bucketName": "team-data",
                "baseAssetsPrefix": "c/", "source": "runtime", "status": "disabled", "retired": True,
                "retiredAt": "2026-03-01T00:00:00+00:00", "activatedAt": "2026-02-02T00:00:00+00:00"}
ROWS = [STATIC, PENDING, DISABLED, REVIVED, DISCONNECTED]


def _listing(rows=ROWS, decide=lambda obj, action: True, switch_on=True, query=None):
    """The rows of `GET /buckets?showInactive=true`, keyed by the last character of the bucketId, and every
    decision the enforcer was asked (object's bucketId, action)."""
    enforcer = MagicMock()
    asked = []

    def enforce(obj, action):
        asked.append((obj["bucketId"][-1], action))
        return decide(obj, action)

    enforcer.enforce.side_effect = enforce
    # The deployment sets the variable only with the switch on; empty reads as off.
    with mock_aws(), patch.dict("os.environ", {SWITCH: "true" if switch_on else ""}):
        client = boto3.client("dynamodb", region_name="us-east-1")
        resource = boto3.resource("dynamodb", region_name="us-east-1")
        table_name = databaseService.s3_asset_buckets_table
        cdk_table = _cdkTables.storage_tables()["dynamoTables/s3AssetBucketsStorage"]
        resource.create_table(**cdk_table.create_table_kwargs(table_name))
        table = resource.Table(table_name)
        for row in rows:
            table.put_item(Item={**row, "bucketName:baseAssetsPrefix": f"{row['bucketName']}:{row['baseAssetsPrefix']}"})
        with patch.object(databaseService, "dbClient", client), \
                patch.object(databaseService, "CasbinEnforcer", return_value=enforcer):
            result = databaseService.get_buckets(query or {"showInactive": "true"}, READER)
    return {item.bucketId[-1]: item for item in result.Items}, asked


NONE_ALLOWED = {"update": False, "validate": False, "accessPolicy": False, "delete": False}
ALL_ALLOWED = {"update": True, "validate": True, "accessPolicy": True, "delete": True}


@pytest.mark.unit
class TestPerRowPermissions:
    def test_a_run_time_row_answers_the_routes_decisions_and_a_configuration_row_none(self):
        items, _ = _listing()
        assert items["1"].permissions == NONE_ALLOWED
        for key in ("2", "3", "4", "5"):
            assert items[key].permissions == ALL_ALLOWED, key

    def test_a_restricted_role_gets_each_action_only_where_its_constraint_allows_it(self):
        # PUT only on the pending row, DELETE only on the disabled one; every row readable.
        allowed = {("2", "PUT"), ("3", "DELETE")}
        items, _ = _listing(decide=lambda obj, action: action == "GET" or (obj["bucketId"][-1], action) in allowed)
        assert items["2"].permissions == {"update": True, "validate": True, "accessPolicy": True, "delete": False}
        assert items["3"].permissions == {"update": False, "validate": False, "accessPolicy": False, "delete": True}
        assert items["4"].permissions == NONE_ALLOWED

    def test_a_read_only_role_sees_the_rows_and_no_action(self):
        items, _ = _listing(decide=lambda obj, action: action == "GET")
        assert sorted(items) == ["1", "2", "3", "4", "5"]
        assert all(item.permissions == NONE_ALLOWED for item in items.values())

    def test_without_the_run_time_routes_no_action_is_allowed_and_none_is_decided(self):
        items, asked = _listing(switch_on=False)
        assert all(item.permissions == NONE_ALLOWED for item in items.values())
        assert {action for _key, action in asked} == {"GET"}

    def test_only_the_rows_of_the_page_are_decided_two_actions_per_run_time_row(self):
        _, asked = _listing()
        assert sorted(asked) == sorted(
            [(key, "GET") for key in "12345"] + [(key, action) for key in "2345" for action in ("PUT", "DELETE")])

    def test_a_row_the_role_may_not_read_is_neither_listed_nor_decided(self):
        items, asked = _listing(decide=lambda obj, action: obj["bucketId"][-1] != "3")
        assert "3" not in items
        assert ("3", "PUT") not in asked and ("3", "DELETE") not in asked


@pytest.mark.unit
class TestDeleteAction:
    def test_each_row_says_what_a_delete_would_do(self):
        items, _ = _listing()
        assert items["2"].deleteAction == "remove"
        assert items["3"].deleteAction == "disconnect"
        # A revived configuration registration with no activation of its own is disconnected: its
        # databases and assets name it.
        assert items["4"].deleteAction == "disconnect"
        assert items["1"].deleteAction is None and items["5"].deleteAction is None

    def test_the_default_listing_answers_the_fields_too(self):
        active = {"bucketId": "a0000000-0000-4000-8000-000000000006", "bucketName": "live",
                  "baseAssetsPrefix": "/", "source": "runtime", "status": "active",
                  "activatedAt": "2026-02-02T00:00:00+00:00"}
        items, _ = _listing(rows=[STATIC, active], query={})
        assert items["6"].deleteAction == "disconnect" and items["6"].permissions == ALL_ALLOWED
        assert items["1"].permissions == NONE_ALLOWED


@pytest.mark.unit
class TestDecisionsAreAuditedInOneBatch:
    """The page's decisions (Tier 2 GET per row, the advisory PUT and DELETE per run-time row) are recorded
    inside one deferred_authorization_audit() block, so their refusals are one batched audit write, not a
    synchronous CloudWatch call each."""

    def test_every_decision_of_the_page_is_made_inside_one_deferred_block(self):
        import contextlib
        state = {"open": 0, "blocks": 0, "inside": 0, "outside": 0}

        @contextlib.contextmanager
        def deferring():
            state["blocks"] += 1
            state["open"] += 1
            try:
                yield
            finally:
                state["open"] -= 1

        def decide(obj, action):
            state["inside" if state["open"] else "outside"] += 1
            return action == "GET"

        with patch.object(databaseService, "deferred_authorization_audit", deferring, create=True):
            rows, asked = _listing(decide=decide)
        assert state["blocks"] == 1 and state["outside"] == 0
        assert state["inside"] == len(asked) > len(ROWS)
        assert all(rows[key].permissions == NONE_ALLOWED for key in rows)
