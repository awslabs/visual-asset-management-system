# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The description of a database bucket sync creates names no bucket registration id (#2116).

Every user who can read the database sees its description, and the registration id (a UUID) tells them
nothing they can act on. The description is a fixed text, and the registration id stays available to
administrators through `GET /buckets`.
"""

from unittest.mock import MagicMock

import pytest

from backend.tests.handlers.indexing.test_sqsBucketSync_deleted_database import _load

BUCKET_ID = "6f1c2a9e-1b7d-4c55-9d0e-3a8b5c7d9e10"


@pytest.fixture
def m(monkeypatch):
    module = _load()
    monkeypatch.setattr(module, "database_cache", MagicMock())
    return module


@pytest.mark.unit
class TestTheAutoCreatedDatabaseDescription:
    def test_the_request_description_does_not_carry_the_registration_id(self, m, monkeypatch):
        create = MagicMock(return_value=MagicMock(databaseId="site-db-1234abcd"))
        monkeypatch.setattr(m, "create_database", create)
        assert m.create_new_database(BUCKET_ID, "site-db-1234abcd") == "site-db-1234abcd"
        request = create.call_args.args[0]
        assert request.description == "Created by bucket sync"
        assert BUCKET_ID not in request.description
        assert request.defaultBucketId == BUCKET_ID

    def test_the_cached_database_carries_the_same_description(self, m, monkeypatch):
        monkeypatch.setattr(m, "create_database", MagicMock(return_value=MagicMock(databaseId="site-db-1234abcd")))
        m.create_new_database(BUCKET_ID, "site-db-1234abcd")
        cached = m.database_cache.set.call_args.args[1]
        assert cached["description"] == "Created by bucket sync"
        assert BUCKET_ID not in cached["description"]
