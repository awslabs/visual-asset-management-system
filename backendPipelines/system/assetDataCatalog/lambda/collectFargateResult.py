# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""CollectFargateResultTask (spec 7.3): the ``ItemResult`` the Fargate job wrote at ``resultS3Uri``.

A Batch ``.sync`` task returns the job description, not the container's output, so the job writes its result to
the run's auxiliary prefix and this step reads it. A missing object is a failed item with
``fargateResultMissing``; an object that is not an ``ItemResult`` for this item is ``mapResultUnreadable``.
"""

import json
import os
from typing import Any, Dict

from botocore.exceptions import ClientError

import catalogClients
import executionLogKeys
import manifestHelper
from catalogConstants import (ITEM_STATUSES, ITEM_STATUS_FAILED, REASON_FARGATE_RESULT_MISSING,
                              REASON_MAP_RESULT_UNREADABLE)
from customLogging.logger import safeLogger

logger = safeLogger(service="CollectFargateResult")

AUXILIARY_BUCKET_NAME = os.environ["ASSET_AUXILIARY_BUCKET_NAME"]
RESULT_BYTES_LIMIT = 4 * 1024 * 1024

s3 = catalogClients.client("s3")


def _failed(event: Dict[str, Any], reason: str) -> Dict[str, Any]:
    item = event.get("item") or {}
    return {"status": ITEM_STATUS_FAILED, "reason": reason, "relativeFileKey": item.get("relativeFileKey"),
            "versionId": item.get("versionId"), "mode": item.get("mode"), "fileRow": None, "fileIndexRow": None,
            "tables": []}


def lambda_handler(event, context=None):
    executionLogKeys.bind_execution_ids(logger, event)
    bucket, key = manifestHelper.parse_s3_uri(event.get("resultS3Uri") or "")
    if bucket != AUXILIARY_BUCKET_NAME or not key.startswith("pipelines/"):
        raise ValueError("the result object is not under the auxiliary bucket")
    try:
        response = s3.get_object(Bucket=bucket, Key=key, Range=f"bytes=0-{RESULT_BYTES_LIMIT}")
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") in ("NoSuchKey", "404", "NotFound"):
            return _failed(event, REASON_FARGATE_RESULT_MISSING)
        raise
    raw = response["Body"].read()
    try:
        result = json.loads(raw) if len(raw) <= RESULT_BYTES_LIMIT else None
    except ValueError:
        result = None
    item = event.get("item") or {}
    if (not isinstance(result, dict) or result.get("status") not in ITEM_STATUSES
            or result.get("relativeFileKey") != item.get("relativeFileKey")
            or result.get("versionId") != item.get("versionId")):
        return _failed(event, REASON_MAP_RESULT_UNREADABLE)
    return result
