# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Asset Data Catalog query as a job kind of the core Jobs framework: ``addon.assetDataCatalog.query``.

A catalog query is a job on one asset (scope ``(databaseId, assetId)``) or on a whole database (scope
``(databaseId, None)``, a database-level job: the framework checks database GET and lists it under
``GET /jobs?databaseId=``). ``common/addonJobKinds.py`` lists the kind; the registry offers it while the add-on's
switch (``ASSET_DATA_CATALOG_ADDON``) is listed in ``ADDON_FEATURES_ENABLED``.

The core jobs service runs the hooks and holds no catalog, Athena or asset-bucket permission: ``launch``,
``reconcile`` and ``cancel`` call the add-on's query function (``dataCatalogQueryService.py``) synchronously with
``{"jobKindCall": {"op": launch|status|cancel, ...}}``. The add-on lane (``infra/common/addonJobKinds.ts``) grants the
jobs service invoke on that one function and passes its name in ``ADDON_DATA_CATALOG_QUERY_FUNCTION_NAME``.

* ``launch(job, caller)`` is the query start. The scope is computed in the function from the caller's claims
  (``caller.claims_dict()``, forwarded in the call and never stored: the function uses them for this call's Tier 2
  checks, the database scope and the slot lease, and writes only what it decided, the compiled scope digest, onto
  its own query record). The query id is the job id, so a repeated launch answers the query that exists. The user
  and deployment slots, the hourly bytes budget and the cheap refusal of a user at the cap stay in the function;
  their refusals come back as ``JobLaunchRejected`` 429 with the codes ``DATA_CATALOG_CONCURRENCY_LIMIT`` and
  ``DATA_CATALOG_BYTES_BUDGET_EXCEEDED``.
* ``reconcile`` observes the query (Athena state, the terminal write, the slot release) and answers the framework
  state: ``QUEUED``, ``RUNNING``, ``SUCCEEDED``, ``FAILED`` (``stateReason`` the catalog error code) or ``CANCELLED``
  (``stateReason`` ``runtimeCap`` when the runtime cap ended it). ``progress`` carries the mode, the asset count,
  the scanned bytes once ended and the start warnings.
* ``cancel`` stops the query's Athena executions.

Results and file resolution stay on the add-on routes, ``/addon/data-catalog/queries/{jobId}/results`` and
``.../resolve``, which check the caller and the stored scope again on every page. The kind has no ``outputs``.

``authorize`` checks the add-on query route the kind replaces (``api_route_check``): ``POST`` on
``/addon/data-catalog/database/{databaseId}/assets/{assetId}/queries`` for an asset query, ``POST`` on
``/addon/data-catalog/database/{databaseId}/queries`` for a database query, with the real ids. A role an
administrator denied the query route cannot start the same query through ``POST /jobs``. The framework adds asset
GET or database GET, and the function checks the asset (capability, distribution, quarantine) or builds the
caller's database scope again at launch.

The kind is creator-bound as the add-on's queries were (``shared_view=False``): another user never lists a query
job in ``GET /jobs/all-users`` and never reads, cancels or links one, whatever their grants. ``authorize_read``
therefore adds nothing (``NO_EXTRA_CHECKS``); it runs only for the owner's own reads. The params may be as large as the old start body (``max_params_bytes``
64 KB). The stored params keep the scope, the query's table, mode and limit, and the literal texts the caller typed
under ``searchText`` (``redact_params``, bounded to fit the job record; the log redaction writes that key as
``<redacted>``), never the filters themselves. ``audit_detail`` puts those texts in the ``jobCreate`` and
``jobCancel`` records the way the add-on's start record held them (``search_text_parameters``), so the audit
"contains text" search finds a query by a literal. A slot or budget refusal carries its retry hint
(``retryAfterSeconds`` and ``Retry-After``: 5 s for the slots, the seconds to the next hour for the budget).

A query starts on the kind's two create routes (``common/addonJobKinds.py`` ``ADDON_JOB_CREATE_ROUTES``):
``POST /addon/data-catalog/database/{databaseId}/assets/{assetId}/queries`` and
``POST /addon/data-catalog/database/{databaseId}/queries``, served by the core jobs service exactly like ``POST
/jobs`` (same checks, same row, same ``jobCreate`` audit) with the query as the body. They keep the query literals
under the one path the add-on exempts from the web ACL's SQL injection body rules. ``POST /jobs`` with this kind
works as well.

This module imports nothing that reads the add-on's tables at import, so the core service can load it.
"""

import json
import os
from typing import Any, Dict, List, Optional, Tuple

from aws_lambda_powertools.utilities.parser import BaseModel
from pydantic import Field, StrictStr, validator

from common.addonApiRoutes import API_ADDON_DATA_CATALOG_ASSET_QUERIES, API_ADDON_DATA_CATALOG_DATABASE_QUERIES
from common.addonFeatures import ADDON_FEATURE_ASSET_DATA_CATALOG
from common.jobs import states
from common.jobs.kinds import (
    CANCEL_ACCEPTED, CANCEL_CANCELLED, CANCEL_NOT_CANCELLABLE, NO_EXTRA_CHECKS, JobKind, JobLaunchRejected,
    LaunchContext, api_route_check,
)

FUNCTION_NAME_ENV = "ADDON_DATA_CATALOG_QUERY_FUNCTION_NAME"
KIND_ID = "addon.assetDataCatalog.query"
# The query body may be as large as before the move (the framework's ceiling).
MAX_PARAMS_BYTES = 65536
# The literal texts the job record keeps for the audit search: the record's params hold at most 4 KB of JSON
# (common/jobs/store.py), so the texts are cut to this many characters and this many entries, and flagged.
MAX_STORED_LITERAL_CHARS = 2048
MAX_STORED_LITERALS = 64
# The stored params' own budget, under the store's 4 KB cap.
MAX_STORED_PARAMS_JSON_BYTES = 3584
# A finished query's job row is kept as long as its results are by default (query.resultsRetentionDays, 7).
RETENTION_DAYS = 7
# The framework's per-user cap is its ceiling: the function's user slots (query.maxConcurrentQueriesPerUser, at most
# query.maxConcurrentQueries) decide, with the catalog's own 429 and code.
MAX_OPEN_PER_USER = 50
# One synchronous call of the function: an observation (Athena reads, the terminal write) under its own 6 s budget.
RECONCILE_TIMEOUT_SECONDS = 9.0
REFUSAL_STATUSES = (400, 404, 409, 429, 503)
# The refusal fields the query function answers beside message and code (dataCatalogQueryService
# UNION_REFUSAL_FIELDS), passed on as the job refusal's details.
REFUSAL_DETAIL_FIELDS = ("reason", "maxAssetsPerSummary", "assetsInScope")
# What the function answers as a query status, in framework states.
_STATES = {"QUEUED": states.QUEUED, "RUNNING": states.RUNNING, "SUCCEEDED": states.SUCCEEDED,
           "FAILED": states.FAILED, "CANCELLED": states.CANCELLED}
_MAX_PROGRESS_WARNINGS = 8

# A launch is sent once (no SDK retry): a retry after a read timeout could race the first start of the same query id.
# The read timeout is above the query function's API timeout (29 s less its budget), so the answer is not cut short.
launch_invoke_config = None
_launch_client = None
_client = None


def _lambda(for_launch: bool):
    """The Lambda client. A launch is sent once (no SDK retry): a retry after a read timeout could race the first
    start of the same query id; the function answers a repeat of a finished start with the query it made. The other
    calls are idempotent and retry."""
    global _launch_client, _client
    import boto3
    from botocore.config import Config

    if for_launch:
        if _launch_client is None:
            _launch_client = boto3.client("lambda", config=_launch_config())
        return _launch_client
    if _client is None:
        _client = boto3.client("lambda", config=Config(retries={"max_attempts": 5, "mode": "adaptive"},
                                                       read_timeout=12))
    return _client


def _launch_config():
    global launch_invoke_config
    if launch_invoke_config is None:
        from botocore.config import Config

        launch_invoke_config = Config(retries={"total_max_attempts": 1}, read_timeout=28)
    return launch_invoke_config


def _call(op: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    name = os.environ.get(FUNCTION_NAME_ENV)
    if not name:
        raise RuntimeError(f"{FUNCTION_NAME_ENV} is not configured")
    response = _lambda(op == "launch").invoke(
        FunctionName=name, InvocationType="RequestResponse",
        Payload=json.dumps({"jobKindCall": {"op": op, **payload}}).encode("utf-8"))
    if response.get("FunctionError"):
        raise RuntimeError("The job kind function failed")
    answer = json.loads(response["Payload"].read() or b"{}")
    if not isinstance(answer, dict):
        raise RuntimeError("The job kind function answered with no object")
    return answer


class DataCatalogQueryJobParamsModel(BaseModel, extra="forbid"):
    """The params of a catalog query job: its scope and the query, as the old start routes took it in the body."""

    databaseId: StrictStr = Field(min_length=1, max_length=256)
    assetId: Optional[StrictStr] = Field(None, min_length=1, max_length=256)
    query: Dict[str, Any]

    @validator("query")
    def _query_is_a_valid_request(cls, value):
        # The same parser and limits as the function's; a refusal is the framework's 400 before any row is written.
        from models.addon.assetDataCatalog import DataCatalogQueryBodyError, parse_query_body

        try:
            parse_query_body(json.dumps(value))
        except DataCatalogQueryBodyError as error:
            raise ValueError(str(error)) from None
        return value


def asset_query_params(path_parameters: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
    """The params of a create on ``POST /addon/data-catalog/database/{databaseId}/assets/{assetId}/queries``: the
    scope from the path, the body is the query (as the start route took it before the move)."""
    return {"databaseId": path_parameters.get("databaseId"), "assetId": path_parameters.get("assetId"), "query": body}


def database_query_params(path_parameters: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
    """The params of a create on ``POST /addon/data-catalog/database/{databaseId}/queries`` (a database-level job)."""
    return {"databaseId": path_parameters.get("databaseId"), "query": body}


def _scope(params: DataCatalogQueryJobParamsModel) -> Tuple[Optional[str], Optional[str]]:
    return params.databaseId, params.assetId


def query_route(database_id: str, asset_id: Optional[str]) -> str:
    """The concrete add-on query route a start of this scope needs (the route the kind replaces)."""
    if asset_id:
        return API_ADDON_DATA_CATALOG_ASSET_QUERIES.path.format(databaseId=database_id, assetId=asset_id)
    return API_ADDON_DATA_CATALOG_DATABASE_QUERIES.path.format(databaseId=database_id)


def _authorize(ctx: Any, params: DataCatalogQueryJobParamsModel) -> List:
    """The Tier 1 check of the add-on query route, with the real ids (wave 2 S-1)."""
    return [api_route_check("POST", query_route(params.databaseId, params.assetId))]


def _literal_texts(query: Dict[str, Any]) -> List[str]:
    from models.addon.assetDataCatalog import parse_query_body, request_literal_texts

    request, _ = parse_query_body(json.dumps(query))
    return [text for text in request_literal_texts(request) if isinstance(text, str) and text]


def _redact(params: Dict[str, Any]) -> Dict[str, Any]:
    query = params.get("query") or {}
    kept = {name: query[name] for name in ("table", "mode", "limit") if name in query}
    stored: Dict[str, Any] = {"databaseId": params.get("databaseId"),
                              **({"assetId": params["assetId"]} if params.get("assetId") else {}), "query": kept}
    literals, used, truncated = [], 0, False
    for text in _literal_texts(query):
        if len(literals) >= MAX_STORED_LITERALS or used >= MAX_STORED_LITERAL_CHARS:
            truncated = True
            break
        piece = text[:MAX_STORED_LITERAL_CHARS - used]
        truncated = truncated or len(piece) < len(text)
        literals.append(piece)
        used += len(piece)
    # The record's params are capped as JSON bytes (an escaped character takes up to six), so the texts are cut
    # again until the stored copy fits with room to spare.
    while literals and len(json.dumps({**stored, "searchText": {"literals": literals},
                                       "searchTextTruncated": True})) > MAX_STORED_PARAMS_JSON_BYTES:
        truncated = True
        last = literals.pop()
        if len(last) > 1:
            literals.append(last[:len(last) // 2])
    if literals:
        stored["searchText"] = {"literals": literals}
        if truncated:
            stored["searchTextTruncated"] = True
    return stored


def _audit_detail(job: Dict[str, Any], params: Dict[str, Any]) -> Dict[str, Any]:
    """The ``jobCreate`` / ``jobCancel`` detail: the table and mode and the typed literals under ``searchText``, as
    the add-on's start record held them. ``params`` is the stored copy, so nothing ``_redact`` dropped is here."""
    from common.auditSearchText import search_text_parameters

    query = params.get("query") if isinstance(params.get("query"), dict) else {}
    shape = {name: query[name] for name in ("table", "mode") if name in query}
    if params.get("searchTextTruncated"):
        shape["searchTextTruncated"] = True
    search = params.get("searchText") if isinstance(params.get("searchText"), dict) else {}
    return search_text_parameters(shape, {"literals": search.get("literals")})


def _refused(answer: Dict[str, Any]) -> JobLaunchRejected:
    refusal = answer.get("refusal") if isinstance(answer.get("refusal"), dict) else {}
    status, message = refusal.get("statusCode"), refusal.get("message")
    code = refusal.get("code") if isinstance(refusal.get("code"), str) else None
    if status == 403:
        # The framework already decided read access; a Tier 2 refusal in the function (the caller lost access in
        # between, or a database scope the caller may not build) names nothing.
        return JobLaunchRejected("Not found", 404)
    if status in REFUSAL_STATUSES and isinstance(message, str) and message:
        retry = refusal.get("retryAfterSeconds")
        retry = retry if isinstance(retry, (int, float)) and not isinstance(retry, bool) else None
        # A logical-table union's refusal says why (reason tableNotJoinable) or how far over the summary limit it
        # is (maxAssetsPerSummary, assetsInScope): the framework answers them as the refusal's details.
        details = {name: refusal[name] for name in REFUSAL_DETAIL_FIELDS if refusal.get(name) is not None}
        return JobLaunchRejected(message, status, code, retry_after_seconds=retry, details=details or None)
    raise RuntimeError("The query function refused the launch without a reason")


def _launch(job: Dict[str, Any], caller: LaunchContext) -> Dict[str, Any]:
    params = job.get("params") or {}
    answer = _call("launch", {"jobId": job.get("idempotencyToken") or job["jobId"], "ownerUserId": job["ownerUserId"],
                              "databaseId": params.get("databaseId"), "assetId": params.get("assetId"),
                              "query": params.get("query") or {}, "claims": caller.claims_dict()})
    ok = answer.get("ok") if isinstance(answer.get("ok"), dict) else None
    if ok and isinstance(ok.get("queryId"), str):
        return {"backendRef": {"type": "athenaQuery", "id": ok["queryId"]}}
    raise _refused(answer)


def _ref(job: Dict[str, Any]) -> Dict[str, Any]:
    return {"jobId": job["jobId"], "ownerUserId": job.get("ownerUserId"), "databaseId": job.get("databaseId"),
            "assetId": job.get("assetId")}


def _progress(body: Dict[str, Any]) -> Dict[str, Any]:
    scope = body.get("scope") if isinstance(body.get("scope"), dict) else {}
    progress: Dict[str, Any] = {"mode": body.get("mode"), "assetCount": scope.get("assetCount")}
    if isinstance(body.get("dataScannedInBytes"), int):
        progress["dataScannedInBytes"] = body["dataScannedInBytes"]
    warnings = [w for w in (body.get("warnings") or []) if isinstance(w, str) and len(w) <= 64]
    if warnings:
        progress["warnings"] = warnings[:_MAX_PROGRESS_WARNINGS]
    # A database query over a logical table: how many readable assets hold the table, how many the statement reads
    # and how many it leaves out by reason (counts, never asset ids).
    for name in ("assetsIncluded", "assetsReadable"):
        value = body.get(name)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            progress[name] = value
    excluded = body.get("assetsExcluded")
    if isinstance(excluded, dict):
        progress["assetsExcluded"] = {
            str(reason)[:64]: count for reason, count in list(excluded.items())[:_MAX_PROGRESS_WARNINGS]
            if isinstance(count, int) and not isinstance(count, bool) and count >= 0}
    return {k: v for k, v in progress.items() if v is not None}


def _reconcile(job: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    answer = _call("status", _ref(job))
    body = answer.get("ok") if isinstance(answer.get("ok"), dict) else None
    if body is None:
        # The query record is gone (expired, or never written): the job cannot be followed.
        return {"state": states.FAILED, "stateReason": "queryRecordGone"}
    update: Dict[str, Any] = {"progress": _progress(body)}
    state = _STATES.get(body.get("status"))
    if state and state != job.get("state"):
        update["state"] = state
    if state == states.FAILED and isinstance(body.get("code"), str):
        update["stateReason"] = body["code"]
    elif state == states.CANCELLED and body.get("cancelReason") == "runtime":
        update["stateReason"] = "runtimeCap"
    return update


def _cancel(job: Dict[str, Any]) -> str:
    answer = _call("cancel", _ref(job))
    body = answer.get("ok") if isinstance(answer.get("ok"), dict) else {}
    status = body.get("status")
    if status == "CANCELLED":
        return CANCEL_CANCELLED
    if status in ("QUEUED", "RUNNING"):
        return CANCEL_ACCEPTED
    return CANCEL_NOT_CANCELLABLE


ASSET_DATA_CATALOG_QUERY_JOB_KIND = JobKind(
    id=KIND_ID,
    version=1,
    display_name_key="jobs.kinds.assetDataCatalog.query",
    params_model=DataCatalogQueryJobParamsModel,
    launch=_launch,
    authorize=_authorize,
    authorize_read=NO_EXTRA_CHECKS,
    shared_view=False,
    redact_params=_redact,
    audit_detail=_audit_detail,
    max_params_bytes=MAX_PARAMS_BYTES,
    reconcile=_reconcile,
    cancel=_cancel,
    scope=_scope,
    reconcile_timeout_seconds=RECONCILE_TIMEOUT_SECONDS,
    retention_days=RETENTION_DAYS,
    max_open_per_user=MAX_OPEN_PER_USER,
    feature=ADDON_FEATURE_ASSET_DATA_CATALOG,
)
