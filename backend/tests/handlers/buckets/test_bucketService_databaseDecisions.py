# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The database decisions of register, revive (register of a removed location) and update (#1735).

- `autoCreateDatabases: true` makes bucket sync create a database for each new first-level folder, so
  setting it needs Tier 2 `database` POST on an object that stands for any new database (no id): a role
  that may create databases sets it, a role that may not (or only under a database constraint) is refused
  with one fixed 400 that names no database, and nothing is written.
- `defaultSyncDatabaseId` is one of three, by what bucket sync does with it (it uses the named database
  only when that database is on the registration, and otherwise creates
  `generated_fallback_database_id(...)` on it):
  1. a database the caller may read that is on this registration (update and revive): accepted with an
     asset create there, no database create needed;
  2. an id that names no database the caller may read (missing, or unreadable; one answer for both): the
     base of the new database, so it needs the database create; refused as a missing database;
  3. a database the caller may read that is on another bucket: refused with the rule and the name of the
     database bucket sync would create, the name bucket sync's own function gives.

Each case for register, revive and update, with a role that may create databases and one that may not.
"""

import hashlib

import pytest

from backend.backend.common import bucketRegistrations
from backend.backend.handlers.buckets import bucketService as service
from backend.tests.handlers.buckets._world import RuleEnforcer, allow_all, bucket_row, event, world

RUNTIME_ID = "55555555-5555-4555-8555-555555555555"
OTHER_BUCKET_ID = "66666666-6666-4666-8666-666666666666"
BUCKET, PREFIX = "team-data", "projects/"
REGISTER = {"bucketName": BUCKET, "baseAssetsPrefix": PREFIX, "bucketRegion": "us-east-1",
            "defaultSyncDatabaseId": "team-db"}
ANY_NEW_DATABASE = {"databaseId": "", "object__type": "database"}
# The name bucket sync creates for fallback id `team-db` on team-data/projects/, computed here as bucket
# sync's rule states it: <id>-<first 8 hex of md5("<bucket>:<prefix without trailing '/'>")>.
GENERATED = "team-db-" + hashlib.md5(b"team-data:projects", usedforsecurity=False).hexdigest()[:8]


def _creator():
    return RuleEnforcer(allow_all())


def _not_creator():
    """May do everything but create a database."""
    rules = allow_all()
    rules[("database", "POST")] = lambda obj: False
    return RuleEnforcer(rules)


def _constrained_creator():
    """May create databases only under a database id constraint (team-*): not any new database."""
    rules = allow_all()
    rules[("database", "POST")] = lambda obj: str(obj.get("databaseId", "")).startswith("team-")
    return RuleEnforcer(rules)


def _rows(doubles):
    return doubles["s3AssetBucketsStorage"].scan()["Items"]


def _seed_runtime(doubles, **attributes):
    fields = {"source": "runtime", "status": "pending", "bucketRegion": "us-east-1",
              "defaultSyncDatabaseId": "team-db", "assetLayout": "{databaseId}/{assetId}", **attributes}
    row = bucket_row(RUNTIME_ID, BUCKET, PREFIX, **fields)
    doubles["s3AssetBucketsStorage"].put_item(Item=row)
    return row


def _seed_removed(doubles):
    """A deleted run-time registration of the location, which register brings back (revive)."""
    return _seed_runtime(doubles, status="disabled", retired=True, activatedAt="2026-01-01T00:00:00+00:00")


def _seed_database(doubles, database_id, on_bucket_id):
    doubles["databaseStorage"].put_item(Item={"databaseId": database_id, "description": "db",
                                              "defaultBucketId": on_bucket_id})


def _register(call, **overrides):
    return call(event("POST", "/buckets/register", body={**REGISTER, **overrides}))


def _update(call, **body):
    return call(event("PUT", f"/buckets/{RUNTIME_ID}", RUNTIME_ID, body=body))


def _create_decisions(enforcer):
    return [call for call in enforcer.calls if call[:2] == ("database", "POST")]


# Each route as (name, seed the table, send the request with these body fields).
ROUTES = {
    "register": (lambda doubles: None, lambda call, **body: _register(call, **body)),
    "revive": (_seed_removed, lambda call, **body: _register(call, **body)),
    "update": (_seed_runtime, lambda call, **body: _update(call, **body)),
}
SUCCESS = {"register": 201, "revive": 200, "update": 200}


@pytest.mark.unit
class TestAutoCreateDatabasesNeedsTheRightToCreateDatabases:
    @pytest.mark.parametrize("route", sorted(ROUTES))
    def test_a_role_that_may_create_databases_turns_it_on(self, route):
        seed, send = ROUTES[route]
        enforcer = _creator()
        with world(service, enforcer) as (call, doubles, _audit):
            seed(doubles)
            status, body = send(call, autoCreateDatabases=True)
            rows = _rows(doubles)
        assert status == SUCCESS[route], body
        assert [row["autoCreateDatabases"] for row in rows] == [True]
        assert (ANY_NEW_DATABASE, True) in [(call[2], call[3]) for call in _create_decisions(enforcer)]

    @pytest.mark.parametrize("route", sorted(ROUTES))
    @pytest.mark.parametrize("enforcer_of", [_not_creator, _constrained_creator])
    def test_a_role_that_may_not_create_any_database_is_refused_and_nothing_changes(self, route, enforcer_of):
        seed, send = ROUTES[route]
        enforcer = enforcer_of()
        with world(service, enforcer) as (call, doubles, audit):
            seed(doubles)
            before = _rows(doubles)
            status, body = send(call, autoCreateDatabases=True)
            after = _rows(doubles)
        assert (status, body) == (400, {"message": service.MSG_AUTO_CREATE_DATABASES_DENIED})
        assert after == before and not audit.called
        # The decision is on any new database (no id), and the refusal names none.
        assert (ANY_NEW_DATABASE, False) in [(call[2], call[3]) for call in _create_decisions(enforcer)]
        assert "team-db" not in body["message"]

    def test_turning_it_off_or_leaving_it_on_needs_no_database_create(self):
        for current, sent in ((True, False), (True, True)):
            enforcer = _not_creator()
            with world(service, enforcer) as (call, doubles, _audit):
                _seed_runtime(doubles, autoCreateDatabases=current)
                status, body = _update(call, autoCreateDatabases=sent)
                stored = _rows(doubles)[0]
            assert status == 200, body
            assert stored["autoCreateDatabases"] is sent
            assert _create_decisions(enforcer) == []

    def test_the_layout_refusal_comes_first_and_stays_the_same(self):
        with world(service, _not_creator()) as (call, _doubles, _audit):
            status, body = _register(call, assetLayout="{assetId}", autoCreateDatabases=True)
        assert (status, body) == (400, {"message": service.MSG_AUTO_CREATE_DATABASES})


@pytest.mark.unit
class TestTheFallbackDatabaseIsOneOfThreeCases:
    # Case 2: an id that names no database the caller may read.
    @pytest.mark.parametrize("route", sorted(ROUTES))
    @pytest.mark.parametrize("exists", [False, True])
    def test_an_id_the_caller_may_not_read_is_a_new_database_name_and_needs_a_database_create(self, route, exists):
        seed, send = ROUTES[route]
        answers = {}
        for name, enforcer in (("creator", _creator()), ("not creator", _not_creator())):
            enforcer.rules[("database", "GET")] = lambda obj: obj["databaseId"] != "new-db"
            with world(service, enforcer) as (call, doubles, _audit):
                seed(doubles)
                if exists:
                    _seed_database(doubles, "new-db", OTHER_BUCKET_ID)
                status, body = send(call, defaultSyncDatabaseId="new-db")
                stored = [row.get("defaultSyncDatabaseId") for row in _rows(doubles)]
            answers[name] = (status, body if status >= 400 else None, stored)
            assert (ANY_NEW_DATABASE, name == "creator") in [
                (call[2], call[3]) for call in _create_decisions(enforcer)]
        assert answers["creator"][:2] == (SUCCESS[route], None)
        assert answers["creator"][2] == ["new-db"]
        assert answers["not creator"][:2] == (400, {"message": service.MSG_DATABASE})
        assert answers["not creator"][2] == ([] if route == "register" else ["team-db"])

    def test_an_unreadable_database_and_a_missing_one_answer_the_same(self):
        answers = []
        for exists in (False, True):
            for enforcer in (_creator(), _not_creator()):
                enforcer.rules[("database", "GET")] = lambda obj: obj["databaseId"] != "new-db"
                with world(service, enforcer) as (call, doubles, _audit):
                    if exists:
                        _seed_database(doubles, "new-db", OTHER_BUCKET_ID)
                    status, body = _register(call, defaultSyncDatabaseId="new-db")
                answers.append((exists, status, body.get("message")))
        assert [a[1:] for a in answers if a[0]] == [a[1:] for a in answers if not a[0]]

    @pytest.mark.parametrize("route", sorted(ROUTES))
    def test_a_new_database_name_leaves_room_for_the_suffix_bucket_sync_adds(self, route):
        """Bucket sync creates `<name>-<8 hex>`, a database id of at most 63 characters, so a new database name
        is at most 54; the answer is the same whether a database of that name exists unreadable or not."""
        seed, send = ROUTES[route]
        longest, too_long = "n" * 54, "n" * 55
        assert len(bucketRegistrations.generated_fallback_database_id(longest, BUCKET, PREFIX)) == 63
        answers = []
        for exists in (False, True):
            enforcer = _creator()
            enforcer.rules[("database", "GET")] = lambda obj: False
            with world(service, enforcer) as (call, doubles, _audit):
                seed(doubles)
                if exists:
                    _seed_database(doubles, too_long, OTHER_BUCKET_ID)
                answers.append(send(call, defaultSyncDatabaseId=too_long))
                assert send(call, defaultSyncDatabaseId=longest)[0] == SUCCESS[route]
        assert answers == [(400, {"message": service.MSG_FALLBACK_NEW_NAME_TOO_LONG})] * 2
        assert too_long not in service.MSG_FALLBACK_NEW_NAME_TOO_LONG

    def test_a_long_database_on_this_registration_is_used_as_it_is(self):
        with world(service, _creator()) as (call, doubles, _audit):
            _seed_runtime(doubles)
            _seed_database(doubles, "n" * 63, RUNTIME_ID)
            status, body = _update(call, defaultSyncDatabaseId="n" * 63)
        assert status == 200, body

    # Case 3: a database the caller may read that is on another bucket.
    @pytest.mark.parametrize("route", sorted(ROUTES))
    @pytest.mark.parametrize("enforcer_of", [_creator, _not_creator])
    def test_a_readable_database_on_another_bucket_is_refused_with_the_rule(self, route, enforcer_of):
        seed, send = ROUTES[route]
        with world(service, enforcer_of()) as (call, doubles, audit):
            seed(doubles)
            before = _rows(doubles)
            _seed_database(doubles, "other-team-db", OTHER_BUCKET_ID)
            status, body = send(call, defaultSyncDatabaseId="other-team-db")
            after = _rows(doubles)
        generated = "other-team-db-" + hashlib.md5(b"team-data:projects", usedforsecurity=False).hexdigest()[:8]
        assert (status, body) == (400, {"message": service.MSG_FALLBACK_OTHER_BUCKET.format(generated=generated)})
        assert after == before and not audit.called
        assert body["message"].startswith("A fallback database must use this bucket registration.")

    def test_a_new_registration_never_names_a_database_that_exists(self):
        """A new registration has no database on it, so any database the caller may read is on another bucket
        (a database with no bucket included)."""
        with world(service, _creator()) as (call, doubles, _audit):
            doubles["databaseStorage"].put_item(Item={"databaseId": "team-db", "description": "db"})
            status, body = _register(call)
        assert (status, body) == (400, {"message": service.MSG_FALLBACK_OTHER_BUCKET.format(generated=GENERATED)})

    # Case 1: a database the caller may read that is on this registration.
    @pytest.mark.parametrize("route", ["revive", "update"])
    @pytest.mark.parametrize("enforcer_of", [_creator, _not_creator])
    def test_a_database_on_this_registration_is_used_with_an_asset_create_and_no_database_create(
            self, route, enforcer_of):
        seed, send = ROUTES[route]
        enforcer = enforcer_of()
        with world(service, enforcer) as (call, doubles, _audit):
            seed(doubles)
            _seed_database(doubles, "on-this-db", RUNTIME_ID)
            status, body = send(call, defaultSyncDatabaseId="on-this-db")
            stored = _rows(doubles)[0]
        assert status == SUCCESS[route], body
        assert stored["defaultSyncDatabaseId"] == "on-this-db"
        assert _create_decisions(enforcer) == []
        assert [call[2]["databaseId"] for call in enforcer.calls if call[:2] == ("asset", "PUT")] == ["on-this-db"]

    def test_the_name_in_the_refusal_is_the_documented_rule(self):
        """The routes name the database with bucket sync's function (bucketRegistrations); bucket sync's own
        test (test_sqsBucketSync_fallback_registration_check.py) shows it creates exactly that name."""
        assert bucketRegistrations.generated_fallback_database_id(
            "team-db", BUCKET, bucketRegistrations.location_prefix(PREFIX)) == GENERATED
        assert bucketRegistrations.generated_fallback_database_id(
            "team-db", BUCKET, bucketRegistrations.location_prefix("/")) == (
            "team-db-" + hashlib.md5(b"team-data:", usedforsecurity=False).hexdigest()[:8])
