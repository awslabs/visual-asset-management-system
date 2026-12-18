#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""ClaimAndRouteTask (spec 7.3): the first state of each Map child.

The input is the Map's ``ItemSelector`` object ``{item, run, databaseId, assetId, changeUserId,
workflowExecutionId, auxRunPrefix, schema}``; the output is that object plus ``route``:

* ``tooLarge``: an ``extract`` item above the Lambda size limit while the Fargate extractor is off, or an item the
  plan counted against the Lambda cap (``plannedRoute`` ``lambda``) that is above the limit. No claim is taken.
* ``fargate``: an ``extract`` item above the limit with the extractor on and ``plannedRoute`` ``fargate``. The
  whole input is written to ``{auxRunPrefix}catalog-fargate/{sourceKey}-{versionId}/item.json`` and the output
  carries ``itemS3Uri`` and ``resultS3Uri`` (``result.json`` beside it).
* ``lambda``: every other item.
* ``skippedClaimed``: an ``extract`` or ``reuse`` item whose claim a live run holds.

Only ``extract`` and ``reuse`` items take a claim. A ``lambda``-counted item is never sent to Fargate: the run's
item caps bound the machine time only when the routes match what the caps counted.
"""

import json
import os
import re
import time
from typing import Any, Dict

import catalogClaims
import catalogClients
import dataCatalogKeys
import executionLogKeys
import manifestHelper
from catalogConstants import (ROUTE_FARGATE, ROUTE_LAMBDA, ROUTE_SKIPPED_CLAIMED, ROUTE_TOO_LARGE)
from customLogging.logger import safeLogger

logger = safeLogger(service="ClaimAndRoute")

STATE_TABLE_NAME = os.environ["ASSET_DATA_CATALOG_STATE_STORAGE_TABLE_NAME"]
EXECUTIONS_TABLE_NAME = os.environ["WORKFLOW_EXECUTION_STORAGE_TABLE_V2_NAME"]
AUXILIARY_BUCKET_NAME = os.environ["ASSET_AUXILIARY_BUCKET_NAME"]
DEFAULT_LAMBDA_EXTRACT_MB = 2048

MODES_THAT_CLAIM = ("extract", "reuse")
FARGATE_FOLDER = "catalog-fargate/"
ITEM_NAME = "item.json"
RESULT_NAME = "result.json"
# An S3 version id (or "null") as it appears in an object key the run builds.
_VERSION_ID = re.compile(r"^[A-Za-z0-9._\-]{1,1024}$")

s3 = catalogClients.client("s3")
state_table = catalogClients.table(STATE_TABLE_NAME)
executions_table = catalogClients.table(EXECUTIONS_TABLE_NAME)


class AuxiliaryPrefixInvalid(Exception):
    """The run's auxiliary prefix does not name the deployment's auxiliary bucket."""


def lambda_size_limit_bytes() -> int:
    return int(os.environ.get("DATA_CATALOG_CATALOG_MAX_LAMBDA_EXTRACT_FILE_SIZE_MB")
               or DEFAULT_LAMBDA_EXTRACT_MB) * 1024 * 1024


def fargate_extractor_on() -> bool:
    return os.environ.get("DATA_CATALOG_CATALOG_USE_FARGATE_EXTRACTOR") == "true"


def decide_route(item: Dict[str, Any]) -> str:
    """The route before the claim: ``tooLarge``, ``fargate`` or ``lambda``."""
    if item.get("mode") != "extract" or int(item.get("size") or 0) <= lambda_size_limit_bytes():
        return ROUTE_LAMBDA
    if fargate_extractor_on() and item.get("plannedRoute") == ROUTE_FARGATE:
        return ROUTE_FARGATE
    return ROUTE_TOO_LARGE


def _fargate_folder(event: Dict[str, Any]) -> str:
    prefix = event["auxRunPrefix"] if event["auxRunPrefix"].endswith("/") else event["auxRunPrefix"] + "/"
    bucket, key = manifestHelper.parse_s3_uri(prefix)
    if not bucket or bucket != AUXILIARY_BUCKET_NAME or not key.startswith("pipelines/"):
        raise AuxiliaryPrefixInvalid("the run's auxiliary prefix is not under the auxiliary bucket")
    item = event["item"]
    version_id = item["versionId"]
    if not _VERSION_ID.fullmatch(version_id):
        raise ValueError("the item's version id cannot name an object")
    return f"{prefix}{FARGATE_FOLDER}{dataCatalogKeys.source_key(item['relativeFileKey'])}-{version_id}/"


def lambda_handler(event, context=None):
    executionLogKeys.bind_execution_ids(logger, event)
    item = event["item"]
    result = dict(event)
    route = decide_route(item)
    if route == ROUTE_TOO_LARGE:
        result["route"] = route
        return result
    if item.get("mode") in MODES_THAT_CLAIM:
        outcome = catalogClaims.take_claim(
            state_table, executions_table, event["databaseId"], event["assetId"], item["relativeFileKey"],
            item["versionId"], event["schema"]["schemaHash"], event["workflowExecutionId"], int(time.time()))
        if outcome != catalogClaims.CLAIMED:
            logger.info("The file is claimed by another run", mode=item.get("mode"))
            result["route"] = ROUTE_SKIPPED_CLAIMED
            return result
    if route == ROUTE_FARGATE:
        folder = _fargate_folder(event)
        bucket, key = manifestHelper.parse_s3_uri(folder + ITEM_NAME)
        # The object holds the input only (no route): the job reads the same fields the Lambda extractor does.
        s3.put_object(Bucket=bucket, Key=key, Body=json.dumps(event, separators=(",", ":")).encode("utf-8"),
                      ContentType="application/json")
        result["itemS3Uri"] = folder + ITEM_NAME
        result["resultS3Uri"] = folder + RESULT_NAME
    result["route"] = route
    return result
