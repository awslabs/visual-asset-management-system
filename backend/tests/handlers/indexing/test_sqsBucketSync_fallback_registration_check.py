# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The fallback database of a bucket registration is used only when it is assigned to that registration."""

from unittest.mock import MagicMock

import pytest

from tests.handlers.indexing.test_sqsBucketSync_recreation_guard import _load


def _module(monkeypatch, existing_row):
    m = _load()
    monkeypatch.setattr(m, "default_sync_database_id", lambda bucket_id: "fallback")
    monkeypatch.setattr(m, "database_cache", MagicMock())
    m.database_cache.get.return_value = None
    monkeypatch.setattr(m, "registration_row", lambda bucket_id: {"bucketId": bucket_id})
    table = MagicMock()
    table.get_item.return_value = {"Item": existing_row} if existing_row else {}
    monkeypatch.setattr(m, "dynamodb", MagicMock())
    m.dynamodb.Table.return_value = table
    monkeypatch.setattr(m, "create_new_database", MagicMock(return_value=None))
    monkeypatch.setattr(m, "lookup_archived_database", MagicMock(return_value=None))
    monkeypatch.setattr(m, "lookup_database_row", MagicMock(return_value=(None, False)))
    return m


def _unique_id(m, bucket_name, prefix):
    import hashlib
    h = hashlib.md5(f"{bucket_name}:{prefix.rstrip('/') if prefix else 'root'}".encode(),
                    usedforsecurity=False).hexdigest()[:8]
    return f"fallback-{h}"


@pytest.mark.unit
class TestFallbackDatabaseRegistrationCheck:
    def test_database_of_another_registration_is_not_used(self, monkeypatch):
        m = _module(monkeypatch, None)
        uid = _unique_id(m, "bkt", "p/")
        m.dynamodb.Table.return_value.get_item.return_value = {
            "Item": {"databaseId": uid, "defaultBucketId": "other-registration"}}
        assert m._fallback_database("reg-1", "bkt", "p/", "k", []) is None

    def test_database_assigned_to_this_registration_is_used(self, monkeypatch):
        m = _module(monkeypatch, None)
        uid = _unique_id(m, "bkt", "p/")
        m.dynamodb.Table.return_value.get_item.return_value = {
            "Item": {"databaseId": uid, "defaultBucketId": "reg-1"}}
        assert m._fallback_database("reg-1", "bkt", "p/", "k", []) == uid

    def test_cached_database_of_another_registration_is_not_used(self, monkeypatch):
        m = _module(monkeypatch, None)
        uid = _unique_id(m, "bkt", "p/")
        m.database_cache.get.side_effect = lambda key: (
            {"databaseId": uid, "defaultBucketId": "other-registration"} if key == f"database:{uid}" else None)
        assert m._fallback_database("reg-1", "bkt", "p/", "k", []) is None

    def test_concurrently_created_database_of_another_registration_is_not_used(self, monkeypatch):
        m = _module(monkeypatch, None)
        uid = _unique_id(m, "bkt", "p/")
        monkeypatch.setattr(m, "lookup_database_row", MagicMock(
            return_value=({"databaseId": uid, "defaultBucketId": "other-registration"}, False)))
        assert m._fallback_database("reg-1", "bkt", "p/", "k", []) is None

    def test_the_database_it_creates_is_the_name_the_registration_routes_give(self, monkeypatch):
        """The bucket registration routes refuse a fallback database on another bucket naming the database
        bucket sync creates instead; both take the name from common.bucketRegistrations."""
        from common.bucketRegistrations import generated_fallback_database_id, location_prefix
        m = _module(monkeypatch, None)
        m.create_new_database.side_effect = lambda bucket_id, database_id: database_id
        for prefix in ("p/", "/"):
            expected = generated_fallback_database_id("fallback", "bkt", location_prefix(prefix))
            assert m._fallback_database("reg-1", "bkt", location_prefix(prefix), "k", []) == expected
            assert m.create_new_database.call_args.args == ("reg-1", expected)
        assert expected == _unique_id(m, "bkt", "/")
