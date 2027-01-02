# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""ExtractFileTask: extract one Map item in Lambda and return its ``ItemResult``.

The input is the Map child's object (``{item, run, databaseId, assetId, changeUserId, workflowExecutionId,
auxRunPrefix, schema}`` plus ``route``). The table declarations are the run's planning document at
``schema.documentS3Key``, read once per invocation. The item's own deadline (``catalogExtract.LAMBDA_ITEM_SECONDS``)
ends it with ``extractTimeout`` before the function's 900 s limit; this handler never catches the function's
timeout itself, which the state's Catch records as ``extractTimeout`` too. A transient read error raises, so the
state's retrier and then its Catch (``extractError``) take it.
"""

import gc
import json
import os
import shutil
import tempfile
from typing import Any, Dict

import pyarrow

import catalogClients
import catalogExtract
import catalogRosDb3
import executionLogKeys
import manifestHelper
from catalogSchema import parse_catalog_schema
from catalogWrites import catalog_stamp
from customLogging.logger import safeLogger

logger = safeLogger(service="ExtractFile")

AUXILIARY_BUCKET_NAME = os.environ["ASSET_AUXILIARY_BUCKET_NAME"]
WORK_PREFIX = "catalog-extract-"
WORK_ROOT = os.environ.get("CATALOG_WORK_ROOT") or tempfile.gettempdir()

s3 = catalogClients.client("s3")
# True for the first item a Lambda container runs (a cold start): a resource failure there is not the leftover of an
# earlier item (catalogFailures, the fresh-retry rule).
_FRESH = True


class AuxiliaryKeyInvalid(Exception):
    """An object the run reads is not under the deployment's auxiliary bucket run prefixes."""


def read_planning_document(client: Any, document_uri: str) -> Dict[str, Any]:
    """The run's planning document from the auxiliary bucket, validated as a ``schema.json`` v1."""
    bucket, key = manifestHelper.parse_s3_uri(document_uri)
    if bucket != AUXILIARY_BUCKET_NAME or not key.startswith("pipelines/"):
        raise AuxiliaryKeyInvalid("the planning document is not under the auxiliary bucket")
    raw = client.get_object(Bucket=bucket, Key=key)["Body"].read()
    return parse_catalog_schema(raw)


def run_item(client: Any, event: Dict[str, Any], limits: catalogExtract.Limits) -> Dict[str, Any]:
    """Extract the event's item with ``limits`` (Lambda or Fargate) and return its ``ItemResult``."""
    document = read_planning_document(client, event["schema"]["documentS3Key"])
    stamp = catalog_stamp(event["databaseId"], event["assetId"], event.get("changeUserId"),
                          event["workflowExecutionId"])
    context = {"databaseId": event["databaseId"], "assetId": event["assetId"],
               "schemaHash": event["schema"]["schemaHash"]}
    # An earlier invocation stopped at its time limit leaves its work directory (a downloaded or decompressed bag) in
    # the /tmp of a warm environment; one invocation runs at a time there, so any such directory is stale.
    catalogRosDb3.remove_stale_directories(WORK_ROOT, WORK_PREFIX)
    workdir = tempfile.mkdtemp(prefix=catalogRosDb3.work_directory_prefix(WORK_PREFIX), dir=WORK_ROOT)
    try:
        return catalogExtract.extract_item(client, event["item"], event["run"], stamp, workdir, limits,
                                           document=document, context=context)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
        # A warm container keeps what one item freed in Python's and Arrow's pools; return it, so the next item's
        # resident-memory ceiling measures that item .
        gc.collect()
        pyarrow.default_memory_pool().release_unused()


def lambda_handler(event, context=None):
    global _FRESH
    executionLogKeys.bind_execution_ids(logger, event)
    fresh, _FRESH = _FRESH, False
    result = run_item(s3, event, catalogExtract.LAMBDA_LIMITS)
    result["freshInvocation"] = fresh
    logger.info("Extracted one file", status=result["status"], reason=result.get("reason", ""),
                mode=result.get("mode", ""), tables=len(result.get("tables") or []))
    return json.loads(json.dumps(result, default=str))
