#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The commit lease (spec 7.5, AD-13; moto DynamoDB)."""

import os
import re

import pytest
from moto import mock_aws

from sysdata_catalog_aws import aws_environment, create_state_table
from sysdata_catalog_harness import REPO_ROOT, load_local

pytestmark = pytest.mark.unit

T = 1_000_000


@pytest.fixture()
def table(monkeypatch):
    aws_environment(monkeypatch)
    with mock_aws():
        states = create_state_table()
        states.put_item(Item={"databaseId:assetId": "db1:a1", "recordKey": "ASSET", "state": "enabled"})
        yield states


def lease():
    return load_local("commitLease")


def asset(table):
    return table.get_item(Key={"databaseId:assetId": "db1:a1", "recordKey": "ASSET"}, ConsistentRead=True)["Item"]


def test_a_held_lease_raises_until_it_expires(table):
    module = lease()
    module.acquire_commit_lease(table, "db1", "a1", "A", T)
    assert asset(table)["commitLeaseExpiresAt"] == T + 960
    with pytest.raises(module.CommitLeaseHeld):
        module.acquire_commit_lease(table, "db1", "a1", "B", T + 959)
    with pytest.raises(module.CommitLeaseHeld):
        module.acquire_commit_lease(table, "db1", "a1", "B", T + 960)
    module.acquire_commit_lease(table, "db1", "a1", "B", T + 961)
    assert asset(table)["commitLeaseOwner"] == "B"


def test_the_owner_re_acquires_its_own_lease(table):
    module = lease()
    module.acquire_commit_lease(table, "db1", "a1", "A", T)
    module.acquire_commit_lease(table, "db1", "a1", "A", T + 10)
    assert asset(table)["commitLeaseExpiresAt"] == T + 970


def test_a_release_by_a_non_owner_leaves_the_row(table):
    module = lease()
    module.acquire_commit_lease(table, "db1", "a1", "A", T)
    module.release_commit_lease(table, "db1", "a1", "B")
    assert asset(table)["commitLeaseOwner"] == "A"
    module.release_commit_lease(table, "db1", "a1", "A")
    assert "commitLeaseOwner" not in asset(table) and "commitLeaseExpiresAt" not in asset(table)


def test_a_missing_asset_record_is_not_a_held_lease(table):
    module = lease()
    with pytest.raises(Exception) as raised:
        module.acquire_commit_lease(table, "db1", "zz", "A", T)
    assert type(raised.value).__name__ == "AssetRecordMissing"


def test_the_lease_constants():
    module = lease()
    assert module.COMMIT_LEASE_MAX_RETRY_COUNT == 12
    assert load_local("catalogConstants").COMMIT_LEASE_SECONDS == 960


def test_condition_matches_the_backend_module():
    text = open(os.path.join(REPO_ROOT, "backend", "backend", "handlers", "addon", "assetDataCatalog",
                             "dataCatalogState.py"), encoding="utf-8").read()
    body = text.split("def acquire_commit_lease")[1].split("def ")[0]
    match = re.search(r'ConditionExpression=\(\s*"([^"]+)"\s*"([^"]+)"\s*\)', body)
    assert match, "the backend condition was not found"
    assert match.group(1) + match.group(2) == lease().LEASE_CONDITION


def test_the_state_machine_retries_the_lease_twelve_times():
    text = open(os.path.join(REPO_ROOT, "infra", "lib", "nestedStacks", "addon", "assetDataCatalog",
                             "catalogPipeline", "assetDataCatalog-construct.ts"), encoding="utf-8").read()
    block = text.split('errors: ["CommitLeaseHeld"]')[1].split("});")[0]
    assert "maxAttempts: 12" in block
