#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""What the ingest of buckets registered at run time shares with the code around it.

* Which ingest path a bucket sync function is. A function deployed for one registration of the
  configuration (`ASSET_BUCKET_NAME` set) is the static path: it serves the `static` rows of its bucket
  and prefix, fed by the bucket's S3 notification (SNS, then SQS). A function deployed without it is the
  shared run-time path: it serves every `runtime` row that is `active`, fed by the deployment's
  EventBridge rules (`handlers/buckets/runtimeBucketRules.py`) through the run-time queues. Each path drops
  the records of the other source (a location is on one path at a time); the sync ledger row of a version
  names the path that wrote it (`INGEST_PATH_FIELD`), so a version that already arrived on the other path is
  not processed twice while a registration moves between the two (adoption, revive).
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
  validation function, resolved through `common.resourceNames.get_resource_name` (an environment variable
  overrides the published name), as the workflow output step resolves the large object copy engine; the
  deployment publishes their parameter keys beside the functions. The run-time created-events queue is not
  a resource name: its URL reaches its one caller, the createAsset API function, only as the environment
  variable ENV_RUNTIME_CREATED_QUEUE_URL.
* `request_rules_reconcile`: the asynchronous invoke of the rules reconcile function after a status change
  of a run-time registration. A failed invoke is logged and returned, never raised: the hourly run of the
  reconcile catches up.
* `request_validation`: the asynchronous invoke of the validation function for a requested run (the copy
  engine's and the reconcile's pattern: the name resolved through the resource names, an environment
  variable overriding it). A failed invoke is returned; the route marks the run failed.
* `vams_owned_bucket_names` / `is_vams_owned_bucket`: the buckets VAMS keeps other data in (auxiliary,
  artefacts, access logs, the web app's bucket and its access logs, the CDK bootstrap buckets), which the
  register route and the validation's `location` check refuse.
"""

import json
import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from common.assetLocations import normalize_base_prefix
from common.resourceNames import ResourceParamKey

# app.assetBuckets.runtimeRegistration.enabled, set by the deployment on the functions that act on it.
RUNTIME_REGISTRATION_ENV = "RUNTIME_BUCKET_REGISTRATION_ENABLED"


def runtime_registration_enabled() -> bool:
    """Whether app.assetBuckets.runtimeRegistration.enabled is true in this deployment."""
    return os.environ.get(RUNTIME_REGISTRATION_ENV, "").strip().lower() == "true"


# app.assetBuckets.runtimeRegistration.regions, comma-separated, set with the switch on the functions
# that act on it.
RUNTIME_REGIONS_ENV = "RUNTIME_BUCKET_REGIONS"


def runtime_bucket_regions() -> List[str]:
    """The Regions a run-time registration may name, as the bucket routes allow them: the deployment
    Region (the function's own) first, then app.assetBuckets.runtimeRegistration.regions, each once.
    Empty with the switch off. The routes still refuse any other Region."""
    if not runtime_registration_enabled():
        return []
    regions: List[str] = []
    for region in [os.environ.get("AWS_REGION", "")] + os.environ.get(RUNTIME_REGIONS_ENV, "").split(","):
        region = region.strip()
        if region and region not in regions:
            regions.append(region)
    return regions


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
# The states of a validation run (`validation.state` of the registration row), written by the bucket routes
# (a requested run) and the validation function (its outcome).
VALIDATION_RUNNING = "running"
VALIDATION_PASSED = "passed"
VALIDATION_FAILED = "failed"
# The result of one check of a run (`validation.checks[].result`); only CHECK_FAIL counts as failed.
CHECK_PASS = "pass"
CHECK_FAIL = "fail"
CHECK_WARN = "warn"
CHECK_NOT_RUN = "notRun"
VALIDATION_PROBE_FOLDER = ".vams-validation"
PROBE_CREATED_FIELD = "probeCreated"
PROBE_DELETED_FIELD = "probeDeleted"
# The run id is the uuid4 bucketService.validate_bucket gives a run.
RUN_ID_PATTERN = r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
_RUN_ID = re.compile(RUN_ID_PATTERN)

ENV_RULES_FUNCTION_NAME = "RUNTIME_BUCKET_RULES_FUNCTION_NAME"
RULES_FUNCTION_RESOURCE_KEY = ResourceParamKey("lambdaFunctions/runtimeBucketRules", (ENV_RULES_FUNCTION_NAME,))
# The run-time created-events queue's URL, set by the CDK on the createAsset API function only (the one
# caller that requests an existing-files import); no parameter is published for it.
ENV_RUNTIME_CREATED_QUEUE_URL = "RUNTIME_BUCKET_SYNC_CREATED_QUEUE_URL"

# The validation function (handlers/buckets/bucketValidation.py), invoked asynchronously by the bucket
# routes for each requested run (the payload names the registration and the run, nothing else).
ENV_VALIDATION_FUNCTION_NAME = "BUCKET_VALIDATION_FUNCTION_NAME"
VALIDATION_FUNCTION_RESOURCE_KEY = ResourceParamKey("lambdaFunctions/bucketValidation",
                                                    (ENV_VALIDATION_FUNCTION_NAME,))
# The name of the deployment's access-log bucket (storage stack), set on the functions that refuse it.
ENV_ACCESS_LOGS_BUCKET_NAME = "VAMS_ACCESS_LOGS_BUCKET_NAME"
# Bucket names that start with this are the CDK bootstrap buckets (assets and staging).
CDK_BUCKET_NAME_PREFIX = "cdk-"


def validation_probe_key(row: Optional[Dict[str, Any]], run_id: str) -> str:
    """The key a validation run writes its test object to: `{prefix}.vams-validation/{runId}`."""
    return normalize_base_prefix((row or {}).get("baseAssetsPrefix")) + VALIDATION_PROBE_FOLDER + "/" + run_id


def vams_owned_bucket_names(logger=None) -> Tuple[List[str], bool]:
    """The buckets this deployment keeps other data in, which can never be registered as asset buckets:
    the auxiliary and artefacts buckets (resource names), the access-log bucket (its name in the
    environment), and the web app's bucket and its access-log bucket (deploy-time values the web stack
    publishes with run-time registration on; a deployment with no web app has neither). Returns the names
    and whether every lookup answered: a lookup that failed for any reason but an unpublished web value
    leaves the list incomplete. Names only, never logged."""
    # Imported here, not at the top. There is no import cycle: this module is otherwise pure data and
    # helpers that bucket sync, asset creation and the table populator load at start (and the backend
    # test conftest registers as such), while only the bucket routes and the validation ask for these
    # names, so the Parameter Store lookups are loaded only by them.
    from common.deployTimeValues import DeployTimeKeys, resolve
    from common.resourceNames import ResourceKeys, get_resource_name

    names: List[str] = []
    complete = True
    for key in (ResourceKeys.ASSET_AUXILIARY_BUCKET, ResourceKeys.ARTEFACTS_BUCKET):
        try:
            names.append(str(get_resource_name(key) or ""))
        except Exception as error:
            complete = False
            if logger:
                logger.warning(f"A VAMS bucket name could not be resolved ({type(error).__name__})")
    access_logs = os.environ.get(ENV_ACCESS_LOGS_BUCKET_NAME, "").strip()
    if access_logs:
        names.append(access_logs)
    else:
        complete = False
        if logger:
            logger.warning(f"{ENV_ACCESS_LOGS_BUCKET_NAME} is not set")
    for key in (DeployTimeKeys.WEB_BUCKET_NAME, DeployTimeKeys.WEB_ACCESS_LOGS_BUCKET_NAME):
        try:
            names.append(str(resolve(key) or ""))
        except KeyError:
            continue
        except Exception as error:
            complete = False
            if logger:
                logger.warning(f"A VAMS web bucket name could not be resolved ({type(error).__name__})")
    return [name for name in names if name], complete


def is_vams_owned_bucket(bucket_name: str, owned_names: List[str]) -> bool:
    """Whether a bucket is one this deployment (or the CDK bootstrap) owns for other data."""
    name = str(bucket_name or "")
    return name.startswith(CDK_BUCKET_NAME_PREFIX) or name in owned_names


def request_validation(lambda_client, function_name: str, bucket_id: str, run_id: str, logger=None) -> bool:
    """Start a validation run (an asynchronous invoke of the validation function with the registration's
    bucketId and the run id). Returns whether Lambda accepted it; a missing name or a failed invoke is
    logged and answered False, never raised."""
    if not function_name:
        if logger:
            logger.warning("No validation function name; the run cannot start")
        return False
    try:
        lambda_client.invoke(FunctionName=function_name, InvocationType="Event",
                             Payload=json.dumps({"bucketId": str(bucket_id), "runId": str(run_id)}).encode("utf-8"))
        return True
    except Exception as error:
        if logger:
            logger.warning(f"The validation run could not be started ({type(error).__name__})")
        return False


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


# The field of a rebuild request that carries when it was requested (epoch milliseconds, taken after the
# caller's table write): the rules function skips a request older than the start of a rebuild it completed.
RULES_REQUESTED_AT_FIELD = "requestedAt"


def request_rules_reconcile(lambda_client, function_name: str, reason: str, logger=None) -> bool:
    """Ask the rules reconcile function to rebuild the event patterns (an asynchronous invoke), stamped with
    the request time (`RULES_REQUESTED_AT_FIELD`). Call it after the change it reports is written. Returns
    whether Lambda accepted the request. A missing function name or a failed invoke is logged and
    answered False; the hourly run catches up."""
    if not function_name:
        if logger:
            logger.warning("No rules reconcile function name; the hourly run updates the event patterns")
        return False
    try:
        payload = {"reason": str(reason)[:64], RULES_REQUESTED_AT_FIELD: int(time.time() * 1000)}
        lambda_client.invoke(FunctionName=function_name, InvocationType="Event",
                             Payload=json.dumps(payload).encode("utf-8"))
        return True
    except Exception as error:
        if logger:
            logger.warning(f"The rules reconcile could not be requested ({type(error).__name__}); the hourly "
                           "run updates the event patterns")
        return False
