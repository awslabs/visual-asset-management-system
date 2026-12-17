#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The asset's commit lease (spec 7.5, AD-13): one conditional ``UpdateItem`` on the ``ASSET`` record.

The commit, the prune function and the reconciler's re-registration take it; a held lease raises
``CommitLeaseHeld`` at once, which the state machine's retrier on CommitTask retries (12 attempts, the machine's time
budget counts their waits and a single commit attempt). The commit must call ``acquire_commit_lease`` before it does
any other work (carry-forward assumption (c) of the P9a item cap). The condition string equals the backend's
``dataCatalogState.acquire_commit_lease`` (a parity test reads it).
"""

from typing import Any

from botocore.exceptions import ClientError

import catalogState
from catalogConstants import COMMIT_LEASE_SECONDS

COMMIT_LEASE_MAX_RETRY_COUNT = 12
LEASE_CONDITION = ("attribute_exists(recordKey) AND (attribute_not_exists(commitLeaseOwner) "
                   "OR commitLeaseExpiresAt < :now OR commitLeaseOwner = :me)")


class CommitLeaseHeld(Exception):
    """Another commit holds the asset's unexpired lease. The state machine retries the step on this name."""


def _condition_failed(error: ClientError) -> bool:
    return error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException"


def acquire_commit_lease(state_table: Any, database_id: str, asset_id: str, owner: str, now: int) -> None:
    """Hold the lease as ``owner`` until ``now + COMMIT_LEASE_SECONDS``. Raises ``CommitLeaseHeld`` when another
    owner holds an unexpired lease, ``catalogState.AssetRecordMissing`` when the ``ASSET`` record is gone."""
    if not owner:
        raise ValueError("a lease names its owner")
    try:
        state_table.update_item(
            Key=catalogState.asset_record_key(database_id, asset_id),
            UpdateExpression="SET commitLeaseOwner = :me, commitLeaseExpiresAt = :exp",
            ConditionExpression=LEASE_CONDITION,
            ExpressionAttributeValues={":me": owner, ":exp": int(now) + COMMIT_LEASE_SECONDS, ":now": int(now)})
    except ClientError as error:
        if not _condition_failed(error):
            raise
        if catalogState.get_asset_record(state_table, database_id, asset_id) is None:
            raise catalogState.AssetRecordMissing(catalogState.partition_key(database_id, asset_id)) from None
        raise CommitLeaseHeld(catalogState.partition_key(database_id, asset_id)) from None


def release_commit_lease(state_table: Any, database_id: str, asset_id: str, owner: str) -> None:
    """Remove the lease when ``owner`` holds it; any other state is left as it is."""
    try:
        state_table.update_item(
            Key=catalogState.asset_record_key(database_id, asset_id),
            UpdateExpression="REMOVE commitLeaseOwner, commitLeaseExpiresAt",
            ConditionExpression="commitLeaseOwner = :me",
            ExpressionAttributeValues={":me": owner})
    except ClientError as error:
        if not _condition_failed(error):
            raise
