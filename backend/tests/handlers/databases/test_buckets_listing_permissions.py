# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""GET /buckets answers, per row, the caller's allowed actions on the run-time routes and what a delete
would do (#1735), so the Bucket Management page shows only the controls the API would accept.

`permissions` is computed server-side by the routes' own Tier 2 `bucket` decisions (`update` and
`validate`: PUT, `delete`: DELETE), deny by default: all false for a configuration row and without the
run-time routes. Only the rows of the page are decided, two decisions per run-time row. `deleteAction` is
the route's rule: `remove` for a registration never active, `disconnect` for one that was.

The advisory decisions are made without the enforcer's own audit write (`service_object`, through the
probe-marked batch of handlers/auth/routes.py): a refusal the caller never attempted is written once per
page as a `[probe: GET /buckets]` denial, never as an ordinary one; an allowed check writes nothing."""

from unittest.mock import MagicMock, patch

import boto3
import pytest
from moto import mock_aws

from backend.backend.handlers.databases import databaseService
from backend.backend.common.bucketRegistrations import ADVISORY_SUMMARY_MAX_IDS, BUCKET_ROUTE_PROBE_PATH
from backend.tests.handlers.buckets._world import probe_denial_writes, probe_summary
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


def _listing(rows=ROWS, decide=lambda obj, action: True, switch_on=True, query=None, ordinary=None,
             routes=lambda method: True, probes=None):
    """The rows of `GET /buckets?showInactive=true`, keyed by the last character of the bucketId, and every
    row decision the enforcer was asked (object's bucketId, action). `ordinary`, when given, collects the
    decisions made through `enforce` (the production enforcer writes their denials as ordinary records);
    the others went through `service_object.enforce`, which writes none. `routes` answers the Tier 1 probes
    of `/buckets/{bucketId}` (by method), which `probes`, when given, collects (route path, method)."""
    enforcer = MagicMock()
    asked = []

    def enforce(obj, action):
        asked.append((obj["bucketId"][-1], action))
        if ordinary is not None:
            ordinary.append((obj["bucketId"][-1], action))
        return decide(obj, action)

    def unaudited(obj, action):
        if obj.get("object__type") == "api":
            if probes is not None:
                probes.append((obj["route__path"], action))
            return routes(action)
        if obj.get("object__type") == "database":
            asked.append(("database:" + obj["databaseId"], action))
            return decide(obj, action)
        asked.append((obj["bucketId"][-1], action))
        return decide(obj, action)

    enforcer.enforce.side_effect = enforce
    enforcer.service_object.enforce.side_effect = unaudited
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
    """The page's row reads (Tier 2 GET per row) are recorded inside one deferred_authorization_audit()
    block, so their refusals are one batched audit write, not a synchronous CloudWatch call each."""

    def test_every_row_read_of_the_page_is_made_inside_one_deferred_block(self):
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

        ordinary = []
        with patch.object(databaseService, "deferred_authorization_audit", deferring, create=True):
            rows, asked = _listing(decide=decide, ordinary=ordinary)
        assert state["blocks"] == 1 and state["outside"] == 0
        assert state["inside"] == len(asked) > len(ROWS)
        assert sorted(ordinary) == sorted((key, "GET") for key in "12345")
        assert all(rows[key].permissions == NONE_ALLOWED for key in rows)


@pytest.mark.unit
class TestAdvisoryRefusalsAreProbeDenials:
    """A page writes at most one probe-marked record for its refused advisory decisions: a summary naming each
    refused check (`<object type> <action>`), how many were refused and up to ADVISORY_SUMMARY_MAX_IDS ids, and
    the methods of `/buckets/{bucketId}` Tier 1 refused (no row is decided for those)."""

    def test_a_read_only_role_writes_one_summary_for_the_page(self):
        ordinary = []
        with probe_denial_writes() as writes:
            items, _ = _listing(decide=lambda obj, action: action == "GET", ordinary=ordinary)
        assert all(item.permissions == NONE_ALLOWED for item in items.values())
        # No ordinary refusal: the role reads every row, and the advisory checks are not ordinary.
        assert sorted(ordinary) == sorted((key, "GET") for key in "12345")
        endpoint, summary = probe_summary(writes)
        assert endpoint == "GET /buckets"
        assert summary["routesRefused"] == []
        assert summary["refused"] == {
            "bucket DELETE": {"count": 4, "ids": [row["bucketId"] for row in (PENDING, DISABLED, REVIVED, DISCONNECTED)]},
            "bucket PUT": {"count": 4, "ids": [row["bucketId"] for row in (PENDING, DISABLED, REVIVED, DISCONNECTED)]},
        }

    def test_an_allowed_check_writes_nothing(self):
        with probe_denial_writes() as writes:
            items, _ = _listing()
        assert items["2"].permissions == ALL_ALLOWED
        assert writes == []


def _runtime_rows(count):
    return [{"bucketId": f"b0000000-0000-4000-8000-{index:012d}", "bucketName": "team-data",
             "baseAssetsPrefix": f"p{index}/", "source": "runtime", "status": "pending",
             "defaultSyncDatabaseId": f"team-{index % 3}"} for index in range(count)]


@pytest.mark.unit
class TestTheProbeRecordsOfAPageAreBounded:
    """The record count of one page, per kind of role, and the summary's size whatever the row count."""

    def test_an_administrator_writes_no_probe_record(self):
        probes = []
        with probe_denial_writes() as writes:
            items, _ = _listing(rows=_runtime_rows(40), probes=probes)
        assert all(item.permissions == ALL_ALLOWED for item in items.values())
        assert writes == []
        # Tier 1 is asked once per method for the page, not once per row.
        assert sorted(probes) == [(BUCKET_ROUTE_PROBE_PATH, "DELETE"), (BUCKET_ROUTE_PROBE_PATH, "PUT")]

    def test_a_database_admin_template_role_decides_no_row_change_however_many_rows(self):
        # The database-admin template (test_permission_templates_bucket_routes): Tier 1 allows GET only on the
        # /buckets routes, so PUT and DELETE /buckets/{bucketId} are refused once for the page and no row is
        # decided for them; Tier 2 reads every registration; the role reads the team-0 database only. The page
        # writes one summary naming the two refused routes and the fallback database reads, with no per-row
        # entry, so its record is the same for 5 rows and for 60.
        def decide(obj, action):
            if obj.get("object__type") == "database":
                return obj["databaseId"] == "team-0"
            return obj.get("object__type") == "bucket" and action == "GET"

        summaries = []
        for count in (5, 60):
            probes = []
            with probe_denial_writes() as writes:
                items, asked = _listing(rows=_runtime_rows(count), decide=decide, routes=lambda method: False,
                                        probes=probes)
            assert items and all(item.permissions == NONE_ALLOWED for item in items.values())
            assert {action for key, action in asked if not key.startswith("database:")} == {"GET"}
            assert sorted(probes) == [(BUCKET_ROUTE_PROBE_PATH, "DELETE"), (BUCKET_ROUTE_PROBE_PATH, "PUT")]
            _endpoint, summary = probe_summary(writes)
            assert summary["routesRefused"] == ["DELETE /buckets/{bucketId}", "PUT /buckets/{bucketId}"]
            assert summary["refused"] == {"database GET": {"count": 2, "ids": ["team-1", "team-2"]}}
            summaries.append(summary)
        assert summaries[0] == summaries[1]

    def test_a_role_whose_routes_allow_every_change_writes_one_summary_however_many_rows(self):
        # A role whose Tier 1 allows every /buckets route (a custom role, or one imported from a Database Admin
        # template that granted every method on /buckets) while Tier 2 reads every registration and changes
        # none; it reads the team-0 database only. Each row is decided for PUT and DELETE, and the refusals are
        # counted in one summary with bounded id lists.
        def decide(obj, action):
            if obj.get("object__type") == "database":
                return obj["databaseId"] == "team-0"
            return action == "GET"

        records = []
        for count in (5, 60):
            with probe_denial_writes() as writes:
                items, _ = _listing(rows=_runtime_rows(count), decide=decide)
            # (`items` is keyed by the id's last character, so it holds at most 10 of the rows.)
            assert all(item.permissions == NONE_ALLOWED for item in items.values())
            _endpoint, summary = probe_summary(writes)
            assert summary["refused"]["bucket PUT"]["count"] == count
            assert summary["refused"]["bucket DELETE"]["count"] == count
            assert len(summary["refused"]["bucket PUT"]["ids"]) == min(count, ADVISORY_SUMMARY_MAX_IDS)
            # The fallback database reads of the page are in the same record: one decision per distinct id.
            assert summary["refused"]["database GET"] == {"count": 2, "ids": ["team-1", "team-2"]}
            records.append(writes[0][0])
        # The record of 60 rows is no longer than the record of 5 rows plus the bounded id lists.
        assert len(records[1]) - len(records[0]) < 3 * ADVISORY_SUMMARY_MAX_IDS * 40

    def test_a_role_whose_routes_refuse_the_changes_decides_no_row_for_them(self):
        # A bucket-prefix role: Tier 1 allows GET /buckets only; Tier 2 reads 3 of the rows.
        visible = {f"b0000000-0000-4000-8000-{index:012d}" for index in (0, 1, 2)}
        probes = []
        with probe_denial_writes() as writes:
            items, asked = _listing(rows=_runtime_rows(20), routes=lambda method: False, probes=probes,
                                    decide=lambda obj, action: obj.get("object__type") == "bucket"
                                    and action == "GET" and obj["bucketId"] in visible)
        assert len(items) == 3 and all(item.permissions == NONE_ALLOWED for item in items.values())
        assert {action for key, action in asked if not key.startswith("database:")} == {"GET"}
        assert sorted(probes) == [(BUCKET_ROUTE_PROBE_PATH, "DELETE"), (BUCKET_ROUTE_PROBE_PATH, "PUT")]
        _endpoint, summary = probe_summary(writes)
        assert summary["routesRefused"] == ["DELETE /buckets/{bucketId}", "PUT /buckets/{bucketId}"]
        assert set(summary["refused"]) == {"database GET"}

    def test_a_tier_one_refusal_of_one_method_leaves_the_other_decided_per_row(self):
        with probe_denial_writes() as writes:
            items, asked = _listing(routes=lambda method: method == "PUT")
        assert items["2"].permissions == {"update": True, "validate": True, "accessPolicy": True, "delete": False}
        assert ("2", "PUT") in asked and ("2", "DELETE") not in asked
        _endpoint, summary = probe_summary(writes)
        assert summary == {"object__type": "bucketAnswer", "routesRefused": ["DELETE /buckets/{bucketId}"],
                           "refused": {}}

    def test_a_page_without_a_run_time_row_asks_no_route(self):
        probes = []
        with probe_denial_writes() as writes:
            _listing(rows=[STATIC], probes=probes, routes=lambda method: False)
        assert probes == [] and writes == []


@pytest.mark.unit
def test_the_route_probe_is_the_one_the_route_listing_makes():
    from common.apiRoutes import API_BUCKET_BY_ID
    from backend.backend.common.bucketRegistrations import BUCKET_ROUTE_TEMPLATE
    # The real routes.py, through the entry tests/conftest.py registers for it (`handlers.auth` is a stand-in, so
    # an import of the package by another name depends on the order the suite ran in).
    import sys
    routes_module = sys.modules["handlers.auth.routes"]
    assert API_BUCKET_BY_ID.path == BUCKET_ROUTE_TEMPLATE
    assert routes_module._route_probe_path(BUCKET_ROUTE_TEMPLATE) == BUCKET_ROUTE_PROBE_PATH
