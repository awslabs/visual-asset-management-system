# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""`includeMetrics` on the database listing (#3103): no extra read unless asked, one batched read for
the page, zero for a database with no row, and the last actor only for a caller who may edit it."""

from unittest.mock import MagicMock

import pytest
from boto3.dynamodb.types import TypeSerializer

from backend.backend.handlers.databases import databaseService as svc

AUTHENTICATED = {"tokens": ["some-user"], "roles": ["admin"], "mfaEnabled": False}


def _row(database_id):
    return {"databaseId": database_id, "description": "a database", "dateCreated": "2026-01-01"}


def _serialize(row):
    serializer = TypeSerializer()
    return {k: serializer.serialize(v) for k, v in row.items()}


class _Enforcer:
    can_put = {"db-edit"}

    def __init__(self, claims_and_roles):
        pass

    def enforce(self, obj, act):
        return act == "GET" or (act == "PUT" and obj.get("databaseId") in self.can_put)


@pytest.fixture
def listing(monkeypatch):
    monkeypatch.setattr(svc, "CasbinEnforcer", _Enforcer)
    client = MagicMock()
    client.scan.return_value = {"Items": [_serialize(_row("db-edit")), _serialize(_row("db-read"))]}
    monkeypatch.setattr(svc, "dbClient", client)
    reader = MagicMock(side_effect=lambda ids, actors: {
        db: {"dl": {"count": 3, "lastAt": "t", **({"lastBy": "alice"} if actors.get(db) else {})}}
        for db in ids})
    monkeypatch.setattr(svc, "database_metrics_for", reader)
    return reader


@pytest.mark.unit
class TestIncludeMetrics:
    def test_without_the_flag_nothing_is_read(self, listing):
        result = svc.get_databases({}, claims_and_roles=AUTHENTICATED)
        listing.assert_not_called()
        assert all(item.metrics is None for item in result.Items)

    def test_with_the_flag_the_page_is_read_once(self, listing):
        result = svc.get_databases({"includeMetrics": "true"}, claims_and_roles=AUTHENTICATED)
        listing.assert_called_once()
        assert sorted(listing.call_args.args[0]) == ["db-edit", "db-read"]
        assert all(item.metrics["dl"]["count"] == 3 for item in result.Items)

    def test_the_actor_is_decided_per_database_by_the_edit_check(self, listing):
        result = svc.get_databases({"includeMetrics": "true"}, claims_and_roles=AUTHENTICATED)
        by_id = {item.databaseId: item for item in result.Items}
        assert by_id["db-edit"].metrics["dl"]["lastBy"] == "alice"
        assert "lastBy" not in by_id["db-read"].metrics["dl"]

    def test_a_failed_read_leaves_metrics_out_and_never_reports_zeros(self, listing, monkeypatch):
        error = svc.UsageMetricsReadError("down")
        monkeypatch.setattr(svc, "database_metrics_for", MagicMock(side_effect=error))
        result = svc.get_databases({"includeMetrics": "true"}, claims_and_roles=AUTHENTICATED)
        assert len(result.Items) == 2
        assert all(item.metrics is None for item in result.Items)

    def test_a_false_flag_reads_nothing(self, listing):
        svc.get_databases({"includeMetrics": "false"}, claims_and_roles=AUTHENTICATED)
        listing.assert_not_called()


@pytest.mark.unit
class TestMetricsKeyInTheAnswer:
    """The `metrics` key is on a database item only when the list asked for it."""

    @staticmethod
    def _items(monkeypatch, query):
        monkeypatch.setattr(svc, "log_action", MagicMock())
        response = svc.get_databases_handler({}, query, AUTHENTICATED)
        assert response["statusCode"] == 200
        import json
        return json.loads(response["body"])["Items"]

    def test_without_the_flag_no_item_has_a_metrics_key(self, listing, monkeypatch):
        items = self._items(monkeypatch, {})
        assert len(items) == 2
        assert all("metrics" not in item for item in items)

    def test_a_false_flag_has_no_metrics_key_either(self, listing, monkeypatch):
        assert all("metrics" not in item for item in self._items(monkeypatch, {"includeMetrics": "false"}))

    def test_with_the_flag_the_key_is_there(self, listing, monkeypatch):
        items = self._items(monkeypatch, {"includeMetrics": "true"})
        assert all(item["metrics"]["dl"]["count"] == 3 for item in items)

    def test_a_failed_read_keeps_the_key_as_null(self, listing, monkeypatch):
        monkeypatch.setattr(svc, "database_metrics_for", MagicMock(side_effect=svc.UsageMetricsReadError("down")))
        items = self._items(monkeypatch, {"includeMetrics": "true"})
        assert len(items) == 2
        assert all("metrics" in item and item["metrics"] is None for item in items)
