#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Extraction claims (spec 7.3, ``ClaimAndRouteTask``): one ``CLAIM#`` row per ``(file, version, schemaHash)`` in
the asset's catalog-state partition, so two runs never extract the same file version at once.

Every write is one conditional ``PutItem`` or ``DeleteItem``; DynamoDB evaluates the condition and the write as
one step, so of two concurrent takers exactly one wins (moto does not model that race; the tests exercise the
conditions one call at a time). A claim names the VAMS workflow execution that holds it (``executionId``) and
expires after ``CLAIM_TTL_SECONDS``.

``release_run_claims`` removes every claim one run holds. ``pipelineEnd`` (Task 40, on ``$.error``) and the
reconcile sweep (Task 44b, for runs that ended ``TIMED_OUT`` or ``ABORTED`` and so skipped every Catch) call it.
"""

from typing import Any, Dict, Optional

from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import ClientError

import catalogState
import dataCatalogKeys
from catalogConstants import CATALOG_EXECUTION_SORT_VALUE, CLAIM_TTL_SECONDS, TERMINAL_EXECUTION_STATUSES

CLAIM_PREFIX = "CLAIM#"
EXECUTION_PARTITION_ATTRIBUTE = "workflowExecutionId"
EXECUTION_SORT_ATTRIBUTE = "workflowDatabaseId:workflowId"
EXECUTION_STATUS_ATTRIBUTE = "executionStatus"
# A run holds at most the items of one plan; this bounds the pages a release reads (1 MB each).
RELEASE_PAGES_MAX = 1000

CLAIMED = "claimed"
HELD = "held"


def _condition_failed(error: ClientError) -> bool:
    return error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException"


def claim_key(database_id: str, asset_id: str, relative_file_key: str, version_id: str,
              schema_hash: str) -> Dict[str, str]:
    return {catalogState.PARTITION_ATTRIBUTE: catalogState.partition_key(database_id, asset_id),
            catalogState.SORT_ATTRIBUTE: dataCatalogKeys.claim_record_key(relative_file_key, version_id,
                                                                          schema_hash)}


def _claim_item(key: Dict[str, str], execution_id: str, relative_file_key: str, version_id: str,
                now: int) -> Dict[str, Any]:
    item = dict(key)
    item.update({"executionId": execution_id, "expiresAt": int(now) + CLAIM_TTL_SECONDS, "claimedAt": int(now),
                 "relativeFileKey": relative_file_key, "versionId": version_id})
    return item


def holder_is_terminal(executions_table: Any, holder: Optional[str]) -> bool:
    """True when the holder's VAMS workflow execution has ended. An absent record is not terminal: the holder may
    be a run whose record is not written yet, so its claim stands until it expires or the sweep releases it."""
    if not holder:
        return False
    record = executions_table.get_item(
        Key={EXECUTION_PARTITION_ATTRIBUTE: holder, EXECUTION_SORT_ATTRIBUTE: CATALOG_EXECUTION_SORT_VALUE},
        ConsistentRead=True).get("Item")
    return bool(record) and record.get(EXECUTION_STATUS_ATTRIBUTE) in TERMINAL_EXECUTION_STATUSES


def take_claim(state_table: Any, executions_table: Any, database_id: str, asset_id: str, relative_file_key: str,
               version_id: str, schema_hash: str, execution_id: str, now: int) -> str:
    """``CLAIMED`` when ``execution_id`` holds the claim after this call, ``HELD`` when another live run does.

    The first write succeeds when no claim exists, the claim expired, or this run already holds it (a retried
    step). Otherwise the holder is read; a holder whose execution is terminal is replaced under ``executionId =
    :holder``, so of two runs taking over the same dead claim only one wins."""
    if not execution_id:
        raise ValueError("a claim names its workflow execution")
    key = claim_key(database_id, asset_id, relative_file_key, version_id, schema_hash)
    item = _claim_item(key, execution_id, relative_file_key, version_id, now)
    try:
        state_table.put_item(
            Item=item,
            ConditionExpression="attribute_not_exists(#r) OR expiresAt < :now OR executionId = :me",
            ExpressionAttributeNames={"#r": catalogState.SORT_ATTRIBUTE},
            ExpressionAttributeValues={":now": int(now), ":me": execution_id})
        return CLAIMED
    except ClientError as error:
        if not _condition_failed(error):
            raise
    current = state_table.get_item(Key=key, ConsistentRead=True).get("Item")
    if current is None:
        # Released between the two calls: take it as a fresh claim, once.
        try:
            state_table.put_item(Item=item, ConditionExpression="attribute_not_exists(#r)",
                                 ExpressionAttributeNames={"#r": catalogState.SORT_ATTRIBUTE})
            return CLAIMED
        except ClientError as error:
            if _condition_failed(error):
                return HELD
            raise
    holder = current.get("executionId")
    if not holder_is_terminal(executions_table, holder):
        return HELD
    try:
        state_table.put_item(Item=item, ConditionExpression="executionId = :holder",
                             ExpressionAttributeValues={":holder": holder})
        return CLAIMED
    except ClientError as error:
        if _condition_failed(error):
            return HELD
        raise


def release_run_claims(state_table: Any, database_id: str, asset_id: str, execution_id: str) -> int:
    """Delete every claim of the asset that ``execution_id`` holds and return how many were deleted. Each delete is
    conditional on the holder, so a claim another run took over since the read is left alone."""
    if not execution_id:
        raise ValueError("a release names its workflow execution")
    arguments: Dict[str, Any] = {
        "KeyConditionExpression": Key(catalogState.PARTITION_ATTRIBUTE).eq(
            catalogState.partition_key(database_id, asset_id)) & Key(catalogState.SORT_ATTRIBUTE).begins_with(
            CLAIM_PREFIX),
        "FilterExpression": Attr("executionId").eq(execution_id),
        "ProjectionExpression": "#p, #r",
        "ExpressionAttributeNames": {"#p": catalogState.PARTITION_ATTRIBUTE, "#r": catalogState.SORT_ATTRIBUTE},
        "ConsistentRead": True,
    }
    released = 0
    for _ in range(RELEASE_PAGES_MAX):
        page = state_table.query(**arguments)
        for row in page.get("Items") or []:
            try:
                state_table.delete_item(Key={catalogState.PARTITION_ATTRIBUTE: row[catalogState.PARTITION_ATTRIBUTE],
                                             catalogState.SORT_ATTRIBUTE: row[catalogState.SORT_ATTRIBUTE]},
                                        ConditionExpression="executionId = :me",
                                        ExpressionAttributeValues={":me": execution_id})
                released += 1
            except ClientError as error:
                if not _condition_failed(error):
                    raise
        if not page.get("LastEvaluatedKey"):
            return released
        arguments["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    raise RuntimeError("claim release read more pages than a run can hold")
