#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""What the ingest of buckets registered at run time shares with the code around it.

* Which ingest path a bucket sync function is. A function deployed for one registration of the
  configuration (`ASSET_BUCKET_NAME` set) is the static path: it serves the `static` rows of its bucket
  and prefix, fed by the bucket's S3 notification (SNS, then SQS). A function deployed without it is the
  shared run-time path: it serves every `runtime` row that is `active`, fed by the deployment's
  EventBridge rules (`handlers/buckets/runtimeBucketRules.py`) through the run-time queues. Each path
  drops the records of the other source (spec 3.6); the sync ledger row of a version names the path
  that wrote it (`INGEST_PATH_FIELD`), so a version that already arrived on the other path is not
  processed twice while a registration moves between the two (adoption, revive).
* The why-dropped reasons of the run-time path, the dimension of its `RecordsDropped` count.
* The validation probe key `{prefix}.vams-validation/{runId}`. The validation run
  (`bucketService.request_validation_run`, then the validation function) writes it; the run-time path
  records the probe's events on the registration row under `validation` and never forwards them.
  `probe_update` is the one write: an `UpdateItem` whose update and condition expressions name only the
  `validation` attribute (plus the table key), so its IAM grant can be limited with
  `dynamodb:Attributes`. Shape written: `validation.probeCreated` / `validation.probeDeleted` =
  `{"at": <ISO time the event was read>, "eventName": ..., "eventTime": ..., "versionId": ...,
  "sequencer": ...}` (fields the event carries), conditional on `validation.runId` = the key's run id.
* The resource names of the run-time ingest the API functions need: the rules reconcile function and the
  run-time created-events queue, resolved through `common.resourceNames.get_resource_name` (an
  environment variable overrides the published name), as the workflow output step resolves the large
  object copy engine. The parameter keys are published by the deployment together with the functions
  and queues they name.
* `request_rules_reconcile`: the asynchronous invoke of the rules reconcile function after a status change
  of a run-time registration. A failed invoke is logged and returned, never raised: the hourly run of the
  reconcile catches up.
"""

import json
import os
import re
from typing import Any, Dict, Optional

from common.assetLocations import normalize_base_prefix
from common.resourceNames import ResourceParamKey

# app.assetBuckets.runtimeRegistration.enabled, set by the deployment on the functions that act on it.
RUNTIME_REGISTRATION_ENV = "RUNTIME_BUCKET_REGISTRATION_ENABLED"


def runtime_registration_enabled() -> bool:
    """Whether app.assetBuckets.runtimeRegistration.enabled is true in this deployment."""
    return os.environ.get(RUNTIME_REGISTRATION_ENV, "").strip().lower() == "true"


INGEST_PATH_FIELD = "ingestPath"
INGEST_PATH_STATIC = "static"
INGEST_PATH_RUNTIME = "runtime"

# Why the run-time path (or the static path) drops a record without processing or forwarding it.
DROPPED_METRIC = "RecordsDropped"
DROP_NO_REGISTRATION = "noRegistration"
DROP_PENDING = "pending"
DROP_DISABLED = "disabled"
DROP_DELETED = "deleted"
DROP_RETIRED = "retired"
DROP_STATIC_REGISTRATION = "staticRegistration"
DROP_RUNTIME_REGISTRATION = "runtimeRegistration"
DROP_OTHER_PATH = "otherIngestPath"
DROP_VALIDATION_PROBE = "validationProbe"

VALIDATION_FIELD = "validation"
VALIDATION_PROBE_FOLDER = ".vams-validation"
PROBE_CREATED_FIELD = "probeCreated"
PROBE_DELETED_FIELD = "probeDeleted"
# The run id is the uuid4 bucketService.validate_bucket gives a run.
_RUN_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")

ENV_RULES_FUNCTION_NAME = "RUNTIME_BUCKET_RULES_FUNCTION_NAME"
RULES_FUNCTION_RESOURCE_KEY = ResourceParamKey("lambdaFunctions/runtimeBucketRules", (ENV_RULES_FUNCTION_NAME,))
ENV_RUNTIME_CREATED_QUEUE_URL = "RUNTIME_BUCKET_SYNC_CREATED_QUEUE_URL"
RUNTIME_CREATED_QUEUE_RESOURCE_KEY = ResourceParamKey("sqsQueues/runtimeBucketSyncCreated",
                                                      (ENV_RUNTIME_CREATED_QUEUE_URL,))


def validation_probe_run_id(row: Optional[Dict[str, Any]], object_key: str) -> Optional[str]:
    """For a key in the validation probe folder of a registration (`{prefix}.vams-validation/`): the run id
    it names, or '' when the rest of the key is not a run id. None for any other key."""
    folder = normalize_base_prefix((row or {}).get("baseAssetsPrefix")) + VALIDATION_PROBE_FOLDER + "/"
    key = str(object_key or "")
    if not key.startswith(folder):
        return None
    run_id = key[len(folder):]
    return run_id if _RUN_ID.match(run_id) else ""


def probe_entry(record: Dict[str, Any], at: str) -> Dict[str, Any]:
    """What is recorded of a probe event: the time it was read and the event's name, time, version and
    sequencer, each only when the record carries it as text."""
    s3_object = ((record or {}).get("s3") or {}).get("object") or {}
    entry: Dict[str, Any] = {"at": at}
    for field, value in (("eventName", (record or {}).get("eventName")),
                         ("eventTime", (record or {}).get("eventTime")),
                         ("versionId", s3_object.get("versionId")),
                         ("sequencer", s3_object.get("sequencer"))):
        if isinstance(value, str) and value:
            entry[field] = value[:256]
    return entry


def probe_update(row: Dict[str, Any], sort_key_name: str, run_id: str, field: str,
                 entry: Dict[str, Any]) -> Dict[str, Any]:
    """The `UpdateItem` arguments that record a probe event on a registration row: `validation.<field>` set,
    on the condition that the row's current run is the probe's. Only `validation` and the key are named."""
    return {
        "Key": {"bucketId": row["bucketId"], sort_key_name: row[sort_key_name]},
        "UpdateExpression": "SET #validation.#probe = :probe",
        "ConditionExpression": "#validation.#runId = :runId",
        "ExpressionAttributeNames": {"#validation": VALIDATION_FIELD, "#probe": field, "#runId": "runId"},
        "ExpressionAttributeValues": {":probe": entry, ":runId": run_id},
    }


def request_rules_reconcile(lambda_client, function_name: str, reason: str, logger=None) -> bool:
    """Ask the rules reconcile function to rebuild the event patterns (an asynchronous invoke). Returns
    whether Lambda accepted the request. A missing function name or a failed invoke is logged and
    answered False; the hourly run catches up."""
    if not function_name:
        if logger:
            logger.warning("No rules reconcile function name; the hourly run updates the event patterns")
        return False
    try:
        lambda_client.invoke(FunctionName=function_name, InvocationType="Event",
                             Payload=json.dumps({"reason": str(reason)[:64]}).encode("utf-8"))
        return True
    except Exception as error:
        if logger:
            logger.warning(f"The rules reconcile could not be requested ({type(error).__name__}); the hourly "
                           "run updates the event patterns")
        return False
