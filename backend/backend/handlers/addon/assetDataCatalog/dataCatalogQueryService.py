# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Asset Data Catalog query lifecycle: the backend of the ``addon.assetDataCatalog.query`` job kind of the core Jobs
framework (start, status and cancel, called by the core jobs service), the scheduled reaper, and the two reads of a
finished query: the results route (results, paged) and the resolve route (file identities). The pure parts of the
results and resolve routes are in ``dataCatalogQueryResults``.

A query is started, read and cancelled through the core ``/jobs`` routes (``dataCatalogQueryJobKind.py``). The core
jobs service sends ``{"jobKindCall": {"op": "launch"|"status"|"cancel", ...}}`` with no ``requestContext``; only
that service's role may invoke this function besides API Gateway (the two results routes) and the reaper's rule.
The query id is the job id. The call's payload does not decide who the caller is (only the jobs service role may invoke
this function): a launch reads the job's own row in the jobs table by its id,
takes the owner from that row (the call's job kind, database and asset must match the row, else the generic
refusal) and requires the payload's first token to be that owner. The roles used are the payload's roles
intersected with the owner's roles in the user roles table (an empty result stays empty: the enforcer grants the
configured default role to an owner with no assignments, as for a direct API call), so a forged payload adds no role
and an API-key session keeps its narrowed roles. The other session attributes in the payload
claims (MFA, auth method, API key id, external attributes) pass through as the authorizer set them: they are trusted
only because invoke is limited to the jobs service role (pinned by the infra test). The claims are used for that
call's Tier 2 checks, the database scope and the slot lease, and are never stored or logged. Answers are ``{"ok": <body>}`` or
``{"refusal": {"statusCode", "message", "code"?, "retryAfterSeconds"?}}``.

A query runs as the CALLER's scope, never the Lambda's: Athena reads the asset buckets with this function's role,
so the scope written into the SQL and the page filter of the results and resolve routes are the only fences. Everything that decides
who may see what is therefore taken from the API and the stored rows, never from the request:

- Tier 1 (the route check of the core enforcer) runs first and answers the generic 403.
- Tier 2 is the real enforcer on the stored asset row (asset query) or the database classification (database query); a missing and a
  denied asset answer alike until it has passed.
- The SQL comes only from ``dataCatalogQueryCompiler``; the stored record keeps its digest and never the request.
- A query record is observable and stoppable only for its creator (the framework binds the job to its owner and
  checks read access to the asset or database; the function checks the record's creator again), and every results
  and resolve call runs Tier 2 again on the stored scope.

Lifecycle (one conditional write decides each race, DynamoDB being the arbiter):

- Start (the job's launch): compile, check the hourly bytes budget, lease a user slot and a deployment slot, put
  ``QUERY#<jobId>`` as ``QUEUED``, start one Athena query per chunk, store the execution ids, answer. Nothing waits
  for Athena. A repeated launch of a job whose record exists answers that query and starts nothing.
- Observe (``refresh_status``, the job's reconcile): the first call that sees every chunk finished (or decides the query must end: a
  failed chunk, the bytes cutoff, a cancel, the runtime cap) writes the terminal state, the scanned bytes and the
  chunk row counts in ONE ``TransactWriteItems`` with the user's hourly counter, conditioned on the record not being
  terminal yet. The winner releases the slots; a loser reads the winner's record. Bytes are therefore counted exactly
  once, and a crash cannot lose them.
- Takeover and reaper: a slot whose lease expired is taken only after its previous owner was stopped and recorded
  ``CANCELLED``; the five-minute reaper observes every query that holds a deployment slot.

Raw Athena, Glue, S3 and DynamoDB text is never returned. Athena's failure reason is never logged either (it can
echo a literal of the query): only its error category and type are.
"""

import base64
import binascii
import concurrent.futures
import contextlib
import contextvars
import dataclasses
import hashlib
import json
import os
import random
import re
import time
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import boto3
from aws_lambda_powertools.utilities.parser import ValidationError
from aws_lambda_powertools.utilities.typing import LambdaContext
from boto3.dynamodb.conditions import Key
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError, ReadTimeoutError

from common.addonApiRoutes import (
    API_ADDON_DATA_CATALOG_QUERY_RESOLVE,
    API_ADDON_DATA_CATALOG_QUERY_RESULTS,
)
from common.auth.apiEvent import normalize_event
from common.catalogPaths import CatalogPathError, asset_root_key, catalog_key
from common.compliance.quarantineGuard import QuarantineBlockedResponse, quarantine_refusal
from common.downloadEligibility import MSG_ASSET_NOT_DISTRIBUTABLE
from common.dynamodb import batch_get_items, get_asset_record
from common.eventLogSummary import event_log_summary
from common.fileAttribution import nested_locations_of_asset
from common.jobs.store import JobStore, is_valid_job_id
from common.resourceNames import ResourceKeys, get_table_name
from common.s3 import s3_client_for_bucket
from common.validators import normalize_userid, validate
from customLogging.auditLogging import audited_handler, log_action
from customLogging.logger import safeLogger
from handlers.auth import request_to_claims
from handlers.authz import CasbinEnforcer
from models.addon.assetDataCatalog import (
    DATA_CATALOG_ERROR_MESSAGES,
    DATA_CATALOG_QUERY_FAILED_MESSAGE,
    DATA_CATALOG_RUNTIME_CAP_MESSAGE,
    ERROR_CODE_DATA_CATALOG_BYTES_BUDGET_EXCEEDED,
    ERROR_CODE_DATA_CATALOG_BYTES_SCANNED_LIMIT_EXCEEDED,
    ERROR_CODE_DATA_CATALOG_CONCURRENCY_LIMIT,
    ERROR_CODE_DATA_CATALOG_NOT_ENABLED_FOR_ASSET,
    ERROR_CODE_DATA_CATALOG_TABLES_NOT_REGISTERED,
    ERROR_CODE_DATA_CATALOG_QUERY_INVALID,
    ERROR_CODE_DATA_CATALOG_QUERY_NOT_FOUND,
    ERROR_CODE_DATA_CATALOG_SCOPE_TOO_LARGE,
    FILE_INDEX_TABLE,
    MAX_WARNINGS,
    NESTED_ASSET_LOCATION_MESSAGE,
    TABLE_NOT_JOINABLE_MESSAGE,
    TABLE_NOT_JOINABLE_REASON,
    DataCatalogQueryBodyError,
    DataCatalogQueryRequestModel,
    DataCatalogQueryResultsRequestModel,
    DataCatalogQueryResultsResponseModel,
    DataCatalogQueryScopeModel,
    DataCatalogQueryStatusResponseModel,
    DataCatalogResolveRequestModel,
    DataCatalogResolveResponseModel,
    DataCatalogSchemaError,
    decode_paging_token,
    format_validation_error,
    parse_catalog_schema_bytes,
    parse_query_body,
)
from models.common import (
    APIGatewayProxyResponseV2,
    BucketNotConnectedError,
    VAMSGeneralErrorResponse,
    authorization_error,
    bucket_not_connected_error,
    general_error,
    internal_error,
    service_unavailable,
    success,
    too_many_requests,
    validation_error,
    validation_error_message,
)

from . import dataCatalogQueryCredentials as creds
from . import dataCatalogQueryResults as results
from . import dataCatalogQuerySlots as slots
from .dataCatalogAuthzScope import (
    QUARANTINE_QUERY_BLOCK_MESSAGE,
    DataCatalogScopeForbidden,
    DataCatalogScopeUnavailable,
    ScopeResult,
    authorize_asset,
    authorize_page,
    build_asset_scope,
    build_database_scope,
    has_data_catalog_capability,
    is_distributable,
    quarantined_among,
    recheck_stored_scope,
    scope_digest,
)
from .dataCatalogKeys import asset_key, db_key
from .dataCatalogPreflight import SCHEMA_READ_LIMIT
from .dataCatalogQueryCompiler import (
    CompiledQuery,
    CompileScope,
    DataCatalogCompilerError,
    DataCatalogCompilerSelfCheckError,
    DataCatalogQueryInvalid,
    DataCatalogScopeTooLarge,
    DataCatalogUnionAggregateTooLarge,
    ResolvedTable,
    compile_query,
    resolve_table,
    start_query_execution_kwargs,
)
from .dataCatalogState import (
    STATUS_BUILDING,
    STATUS_DEREGISTERED,
    asset_bucket_details,
    catalog_state_key,
    catalog_state_table_name,
    derive_catalog_status,
    get_asset_record as get_catalog_asset_record,
    iso_at,
    partition_key,
    table_record_key,
)
from .dataCatalogUnionPlanner import REASON_SOURCE, UnionAsset, plan_union, time_range_bounds

logger = safeLogger(service_name="DataCatalogQueryService")

# The partition attribute of the catalog state table (the key ``catalog_state_key`` builds).
STATE_PARTITION_ATTRIBUTE = "databaseId:assetId"

# --------------------------------------------------------------------------------------------------------------
# Limits (set by the stack from app.addons.useAssetDataCatalog.query) and constants
# --------------------------------------------------------------------------------------------------------------


def _int_env(name: str) -> int:
    return int(os.environ[name])


MAX_CONCURRENT_QUERIES = _int_env("DATA_CATALOG_QUERY_MAX_CONCURRENT_QUERIES")
MAX_CONCURRENT_QUERIES_PER_USER = _int_env("DATA_CATALOG_QUERY_MAX_CONCURRENT_QUERIES_PER_USER")
MAX_QUERY_RUNTIME_SECONDS = _int_env("DATA_CATALOG_QUERY_MAX_QUERY_RUNTIME_SECONDS")
RESULT_REUSE_MAX_AGE_MINUTES = _int_env("DATA_CATALOG_QUERY_RESULT_REUSE_MAX_AGE_MINUTES")
RESULTS_RETENTION_DAYS = _int_env("DATA_CATALOG_QUERY_RESULTS_RETENTION_DAYS")
MAX_BYTES_SCANNED_PER_USER_PER_HOUR = _int_env("DATA_CATALOG_QUERY_MAX_BYTES_SCANNED_PER_USER_PER_HOUR")
MAX_ASSETS_PER_DATABASE_QUERY = _int_env("DATA_CATALOG_QUERY_MAX_ASSETS_PER_DATABASE_QUERY")
# The workgroup's bytes-scanned cutoff of one query: the most a single query can have scanned, and the figure charged
# to the hourly budget for a stopped chunk whose final statistics could not be read.
BYTES_SCANNED_CUTOFF_PER_QUERY = _int_env("DATA_CATALOG_QUERY_BYTES_SCANNED_CUTOFF_PER_QUERY")

ATHENA_TERMINAL_STATES = frozenset({"SUCCEEDED", "FAILED", "CANCELLED"})
ATHENA_LIVE_STATES = frozenset({"QUEUED", "RUNNING"})
STATUS_QUEUED = "QUEUED"
STATUS_RUNNING = "RUNNING"
STATUS_SUCCEEDED = "SUCCEEDED"
STATUS_FAILED = "FAILED"
STATUS_CANCELLED = "CANCELLED"

TRANSACTION_ATTEMPTS = 3

CANCEL_BY_USER = "user"
CANCEL_BY_RUNTIME = "runtime"

# Athena's reason for a query the workgroup's bytes-scanned cutoff cancelled.
_BYTES_CUTOFF_REASON = re.compile(r"(?i)bytes scanned limit")

UNKNOWN_TABLE_MESSAGE = "Unknown table"
SERVICE_UNAVAILABLE_BODY = {"message": "Service unavailable"}
QUERY_NOT_FOUND_BODY = {"message": DATA_CATALOG_ERROR_MESSAGES[ERROR_CODE_DATA_CATALOG_QUERY_NOT_FOUND],
                        "code": ERROR_CODE_DATA_CATALOG_QUERY_NOT_FOUND}
ASSET_NOT_FOUND_MESSAGE = "Asset not found"
CATALOG_BUILDING_WARNING = "catalog:building"
CONCURRENCY_RETRY_AFTER_SECONDS = 5
# TIMING MODEL. API Gateway answers 504 at 29 s and the function's own timeout is 29 s too (it cannot be raised: 29 s
# is the integration maximum), and the 29 s of the API include a cold start of the function. So the model keeps
# COLD_START_MARGIN_SECONDS of the 29 s in reserve and holds everything else under WORST_REQUEST_SECONDS.
#
# One invariant carries the model: EVERY call this handler makes to DynamoDB, Glue and Athena goes through a gated
# client (``gated``), which refuses to START a call once the current deadline has passed (UpstreamUnavailable, a
# 503). A request therefore runs in two phases:
#   main work     ends at REQUEST_BUDGET_SECONDS, plus the one call that was in flight when it ended;
#   cleanup       (``_abandon``, the release of slots that cannot wait) has its own CLEANUP_BUDGET_SECONDS, plus
#                 the one call in flight when that ended.
# A call is bounded by CALL_CAP_SECONDS, ENFORCED: the gated client runs each call in a worker thread and stops
# waiting for it at the cap (a ``ReadTimeoutError``, which every caller already treats as "the answer was lost").
# The cap exists because botocore tries EVERY address a name resolves to, each with the full connect timeout, so
# the per-attempt arithmetic (connect + read) is not a bound: Athena and Glue resolve to 8 addresses. The clients'
# own timeouts are chosen so that, up to MAX_ENDPOINT_ADDRESSES addresses, a blackholed connect ends as a
# ``ConnectTimeoutError`` (the request never left, NOT_SENT) BEFORE the cap; with more addresses the cap fires
# and the call is UNCERTAIN, which holds a slot and never leaks a query. DNS time is inside the call and so inside
# the cap. The schema.json read runs in a thread under its own limit (S3_CALL_SECONDS).
# WORST_REQUEST_SECONDS is the sum, with the audit flush (AUDIT_FLUSH_SECONDS) that runs at the end of a request. test_dataCatalogQueryService_timing.py does not trust this arithmetic: it makes
# every dependency call take its worst time on a fake clock and drives each path (start, status, cancel, takeover,
# a failed start, the reaper) through the real call sequence, so a call added without the gate, or a loop without a
# check, fails it. NOT covered, because other code owns the clients: Tier 1 and Tier 2 authorization, the database
# access manager and the quarantine read of the scope module; they run on the shared clients (Rule 6).
REQUEST_BUDGET_SECONDS = 6.0
CLEANUP_BUDGET_SECONDS = 4.0
# The reaper has no API caller but runs in the same 29 s function: its budget plus one call.
REAPER_BUDGET_SECONDS = 10.0
S3_CALL_SECONDS = 3.0
CALL_CAP_SECONDS = 6.0  # one dependency call, whatever the address count, DNS or retry
MAX_ENDPOINT_ADDRESSES = 8  # measured for the Athena and Glue endpoints; more makes the cap, not the connect, end a call
AUDIT_FLUSH_SECONDS = 1.5  # customLogging.auditLogging.AUDIT_FLUSH_DEADLINE_SECONDS (a test keeps them aligned)
CALL_POOL_WORKERS = 16
COLD_START_MARGIN_SECONDS = 5.0
ATHENA_CHUNK_START_ATTEMPTS = 2  # one repeat of a start that failed in transport, with the same client token
FINAL_STATISTICS_ROUNDS = 4  # re-reads of a stopped chunk's final statistics, 0.4 s apart at most
FINAL_STATISTICS_PAUSE_SECONDS = 0.4
RUNTIME_STATISTICS_ATTEMPTS = 3
LAMBDA_AND_API_LIMIT_SECONDS = 29.0
REAPER_SLOT_ROWS = 200  # the schema maximum of query.maxConcurrentQueries: rows above a lowered limit are still met

ABSENT_SOURCE = "extract"
EMPTY_SCOPE_PLACEHOLDER_KEY = "0" * 32

def _monotonic() -> float:
    return time.monotonic()


class _Deadline:
    def __init__(self, seconds: float, clock: Optional[Callable[[], float]] = None):
        self._clock = clock if clock is not None else (lambda: _monotonic())
        self._end = self._clock() + seconds

    def expired(self) -> bool:
        return self._clock() > self._end

    def remaining(self) -> float:
        return self._end - self._clock()

    def check(self) -> None:
        if self.expired():
            logger.warning("The request used its time budget")
            raise UpstreamUnavailable("deadline")


# The deadline the calls of the current invocation are held to, a context variable: each thread has its own, so two
# threads in the handler at once (the concurrency tests) cannot restore each other's deadline, and ``_capped_call``
# copies the caller's context into the worker. ``_deadline_scope`` sets it for a phase and resets it.
_current_deadline: contextvars.ContextVar = contextvars.ContextVar("dataCatalogDeadline", default=None)


def current_deadline() -> Optional[_Deadline]:
    return _current_deadline.get()


def _gate() -> None:
    deadline = _current_deadline.get()
    if deadline is not None:
        deadline.check()


@contextlib.contextmanager
def _deadline_scope(deadline: Optional[_Deadline]):
    token = _current_deadline.set(deadline)
    try:
        yield
    finally:
        _current_deadline.reset(token)


def _cleanup_scope():
    """The scope of the cleanup phase: its own budget, started now."""
    return _deadline_scope(_Deadline(CLEANUP_BUDGET_SECONDS))


_PLAIN_VALUES = (str, bytes, int, float, bool, type(None), dict, list, tuple, set, frozenset)


_call_pool = concurrent.futures.ThreadPoolExecutor(max_workers=CALL_POOL_WORKERS, thread_name_prefix="dc-call")


def _capped_call(function: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Run one dependency call and stop waiting for it at CALL_CAP_SECONDS (``ReadTimeoutError``: the call may have
    taken effect). The call's own exceptions, a ``TimeoutError`` among them, are re-raised unchanged.

    At the cap the handler stops WAITING; the worker keeps running the call until botocore ends it (a server that
    dribbles bytes can hold it for minutes), and a late write it makes is covered by lease expiry and the reaper. A
    call queued behind CALL_POOL_WORKERS busy workers also ends at the cap, uncertain although it was never sent
    (for a start: a held slot pair, never a leaked query). ``future.cancel()`` drops such a queued call.

    The DynamoDB ``Table`` resources are shared across the workers. That is safe as they are used: every action the
    handler calls (``get_item``, ``put_item``, ``update_item``, ``delete_item``, the service resource's
    ``batch_get_item``, ``meta.client.transact_write_items``) builds its parameters from the table's immutable
    ``Name`` identifier, never loads resource data, and runs on the thread-safe client; nothing calls ``load``,
    ``reload``, ``batch_writer`` or a lazily loaded attribute (test_dataCatalogQueryService_round5.py keeps it so)."""
    context = contextvars.copy_context()
    future = _call_pool.submit(context.run, function, *args, **kwargs)
    done, _ = concurrent.futures.wait([future], timeout=CALL_CAP_SECONDS)
    if not done:
        future.cancel()
        logger.warning("A dependency call reached the call cap")
        raise ReadTimeoutError(endpoint_url="call-cap")
    return future.result()


class _Gated:
    """A client, resource or table whose every call first checks the current deadline (``_gate``). Attributes that
    are objects are wrapped the same way (``table.meta.client.transact_write_items``); plain values pass through."""

    __slots__ = ("_target",)

    def __init__(self, target: Any):
        object.__setattr__(self, "_target", target)

    def __getattr__(self, name: str) -> Any:
        value = getattr(self._target, name)
        if callable(value):
            def gated_call(*args: Any, **kwargs: Any) -> Any:
                _gate()
                return _capped_call(value, *args, **kwargs)
            return gated_call
        return value if isinstance(value, _PLAIN_VALUES) else _Gated(value)


def gated(target: Any) -> Any:
    return target if isinstance(target, _Gated) else _Gated(target)


# Rule 6 (adaptive, five attempts, the SDK's 60 s timeouts) cannot hold the 29 s limit, so these clients are recorded
# departures (DELIBERATE_DEPARTURES in tests/common/test_shared_client_retry_config.py). The Athena clients make one
# attempt: an Athena TooManyRequestsException is the answer (429), a throttled read is a 503 the caller repeats (the
# poller backs off 1, 2, 4 s), and a start that failed in transport is repeated once by the handler under the same
# ClientRequestToken, which Athena answers with the same execution id.
_athena_read_config = Config(retries={"total_max_attempts": 1, "mode": "standard"}, connect_timeout=0.5, read_timeout=3)
_athena_start_config = Config(retries={"total_max_attempts": 1, "mode": "standard"}, connect_timeout=0.5, read_timeout=3)
_dependency_config = Config(retries={"total_max_attempts": 2, "mode": "standard"}, connect_timeout=0.5, read_timeout=1.5)

_dynamodb_resource = boto3.resource("dynamodb", config=_dependency_config)
dynamodb = gated(_dynamodb_resource)
glue_client = gated(boto3.client("glue", config=_dependency_config))
athena = gated(boto3.client("athena", config=_athena_read_config))
athena_start = gated(boto3.client("athena", config=_athena_start_config))
sts_client = gated(boto3.client("sts", config=_dependency_config))

# Session-scoped credentials for the query start (``app.addons.useAssetDataCatalog.query.scopedCredentials``). Any
# value but ``off`` enforces them, so a missing setting fails closed.
SCOPED_CREDENTIALS_ON = creds.mode_enforces(os.environ.get("DATA_CATALOG_QUERY_SCOPED_CREDENTIALS"))

_AWS_ERRORS = (ClientError, BotoCoreError)  # a timeout or a connection error is a BotoCoreError, not a ClientError
_SDK_BACKOFF_SECONDS = 1.0


def _connect_phase_seconds(config: Config) -> float:
    """The longest a blackholed connect can take on one attempt: every address, each with the connect timeout."""
    return MAX_ENDPOINT_ADDRESSES * config.connect_timeout


def _worst_call_seconds(config: Config) -> float:
    """One call, uncapped arithmetic, then held to the cap."""
    attempts = config.retries["total_max_attempts"]
    uncapped = (attempts * (_connect_phase_seconds(config) + config.read_timeout)
                + (attempts - 1) * _SDK_BACKOFF_SECONDS)
    return min(CALL_CAP_SECONDS, uncapped)


for _config in (_athena_read_config, _athena_start_config, _dependency_config):
    # A blackholed connect to every known address ends (NOT_SENT) before the cap does.
    assert _connect_phase_seconds(_config) < CALL_CAP_SECONDS, "the connect phase must end before the call cap"

WORST_CALL_SECONDS = max(_worst_call_seconds(_athena_read_config), _worst_call_seconds(_athena_start_config),
                         _worst_call_seconds(_dependency_config), S3_CALL_SECONDS)
WORST_REQUEST_SECONDS = (REQUEST_BUDGET_SECONDS + WORST_CALL_SECONDS + CLEANUP_BUDGET_SECONDS + WORST_CALL_SECONDS
                         + AUDIT_FLUSH_SECONDS)
assert WORST_REQUEST_SECONDS + COLD_START_MARGIN_SECONDS <= LAMBDA_AND_API_LIMIT_SECONDS, "the timing model"

try:
    asset_table = gated(_dynamodb_resource.Table(get_table_name(ResourceKeys.ASSET_STORAGE_TABLE)))
    buckets_table = gated(_dynamodb_resource.Table(get_table_name(ResourceKeys.S3_ASSET_BUCKETS_STORAGE_TABLE)))
    catalog_state_table = gated(_dynamodb_resource.Table(catalog_state_table_name()))
    query_table = gated(_dynamodb_resource.Table(get_table_name(ResourceKeys.ASSET_DATA_CATALOG_QUERY_STORAGE_TABLE)))
    jobs_table = gated(_dynamodb_resource.Table(get_table_name(ResourceKeys.JOBS_STORAGE_TABLE)))
    user_roles_table = gated(_dynamodb_resource.Table(get_table_name(ResourceKeys.USER_ROLES_STORAGE_TABLE)))
except Exception:
    logger.exception("Failed loading resource names")
    raise

_ASSET_TABLE_NAME = asset_table.name


UpstreamUnavailable = slots.UpstreamUnavailable  # a dependency could not answer within the request's budget: 503


class _TablesNotRegistered(Exception):
    """The asset keeps a record of the table the request names, but AWS Glue holds no such table: the catalog was
    deregistered for the asset (an unarchive without files re-enables it with nothing to register). Answered as
    400 ``DATA_CATALOG_TABLES_NOT_REGISTERED``, after Tier 2."""


class _TableNotJoinable(Exception):
    """A database query over one table across assets where every readable asset that holds the table holds it as a
    table that reads files in place (``inPlace`` or ``catalog``): only extract tables join. 400
    ``DATA_CATALOG_QUERY_INVALID`` with ``reason: tableNotJoinable``, so the answer says why instead of "Unknown
    table". The holders are among the caller's readable assets, so the answer reveals nothing the caller cannot
    read."""


class _NestedAssetLocation(Exception):
    """A table that reads files in place covers a folder that another asset's location lies in: the rows would
    include that asset's data, so the table is not queried (400 ``DATA_CATALOG_QUERY_INVALID``)."""


class _StartRefused(Exception):
    """Athena refused to start a chunk for lack of capacity (TooManyRequestsException): 429."""


class _StartFailed(Exception):
    """Athena failed to start a chunk for any other reason: 500, generic body."""


# WHAT A FAILED START TELLS US. ``StartQueryExecution`` is repeated once under the same ClientRequestToken, so the
# question is whether Athena may have ACCEPTED the call. A transport error before the request left the machine
# means nothing is running: the start is a definite failure, both slots are freed at once and the answer is 503.
# A transport error after the request left (a read timeout, a closed connection, a broken response, a TLS error
# raised after delivery, the call cap) means Athena
# may be running a query this handler cannot name: the record and slots are KEPT and the reaper ends it at the
# runtime cap. Every exception class botocore defines is listed here, and a test fails on a class that is not (and
# builds each one to check the outcome), so a class is never classified by accident. A class that is not listed is
# treated as uncertain, which costs a held slot and never a leaked query. Two cases that sent nothing are uncertain
# too, on the safe side: a TLS handshake that fails (an ``SSLError``, a certificate refused among them) and one
# slower than the 0.5 s connect timeout (urllib3 raises ``ReadTimeoutError`` for it); and so is a call that waited
# at the cap behind busy call workers (see ``_capped_call``).
NOT_SENT = "notSent"
UNCERTAIN = "uncertain"
_START_OUTCOMES: Dict[str, str] = {
    # The request never left: the connection or the endpoint could not be had, or the call was refused locally.
    **dict.fromkeys((
        "ConnectTimeoutError", "EndpointConnectionError", "ProxyConnectionError",
        "NoCredentialsError", "PartialCredentialsError", "CredentialRetrievalError", "NoAuthTokenError",
        "TokenRetrievalError", "MetadataRetrievalError", "UnknownCredentialError", "UnknownTokenProviderError",
        "InvalidIMDSEndpointError", "InvalidIMDSEndpointModeError", "RefreshWithMFAUnsupportedError",
        "LoginError", "LoginAuthorizationCodeError", "LoginInsufficientPermissions", "LoginRefreshRequired",
        "LoginTokenLoadError", "SSOError", "SSOTokenLoadError", "UnauthorizedSSOTokenError",
        "ParamValidationError", "MissingParametersError", "ValidationError", "AliasConflictParameterError",
        "InvalidRegionError", "RangeError", "UnknownKeyError", "UnknownParameterError", "InvalidExpressionError",
        "InvalidHostLabelError", "InvalidDNSNameError", "NoRegionError", "UnknownRegionError",
        "UnknownEndpointError", "UnknownFIPSEndpointError", "BaseEndpointResolverError", "EndpointVariantError",
        "EndpointProviderError", "EndpointResolutionError", "UnknownEndpointResolutionBuiltInName",
        "InvalidEndpointConfigurationError", "InvalidEndpointDiscoveryConfigurationError", "ServiceNotInRegionError",
        "UnknownServiceError", "UnknownServiceStyle", "DataNotFoundError", "ApiVersionNotFoundError",
        "UnknownSignatureVersionError", "UnsupportedSignatureVersionError", "InvalidConfigError",
        "InfiniteLoopConfigError", "InvalidChecksumConfigError", "InvalidDefaultsMode", "InvalidMaxRetryAttemptsError",
        "InvalidRetryConfigurationError", "InvalidRetryModeError", "InvalidProxiesConfigError",
        "InvalidS3AddressingStyleError", "InvalidS3UsEast1RegionalEndpointConfigError",
        "InvalidSTSRegionalEndpointsConfigError", "ConfigNotFound", "ConfigParseError", "ProfileNotFound",
        "MissingDependencyException", "MD5UnavailableError", "UnsupportedOutpostResourceError",
        "UnsupportedS3AccesspointConfigurationError", "UnsupportedS3ArnError", "UnsupportedS3ConfigurationError",
        "UnsupportedS3ControlArnError", "UnsupportedS3ControlConfigurationError", "UnsupportedServiceProtocolsError",
        "UnknownClientMethodError", "OperationNotPageableError", "PaginationError", "WaiterError",
        "WaiterConfigError", "CapacityNotAvailableError", "StubResponseError", "StubAssertionError",
        "UnStubbedResponseError",
        # boto3's own (boto3.exceptions): raised by the resource layer before any call is made.
        "ResourceNotExistsError", "UnknownAPIVersionError",
    ), NOT_SENT),
    # The request may have reached Athena: the answer was lost or unreadable.
    **dict.fromkeys((
        "ReadTimeoutError", "ConnectionClosedError", "ResponseStreamingError", "IncompleteReadError",
        "HTTPClientError", "ConnectionError", "SSLError", "ChecksumError", "FlexibleChecksumError", "AwsChunkedWrapperError",
        "UnseekableStreamError", "BotoCoreError",
    ), UNCERTAIN),
}


def start_error_outcome(error: BaseException) -> str:
    """``NOT_SENT`` or ``UNCERTAIN`` for a ``BotoCoreError`` raised by ``StartQueryExecution``. The first class of
    the error's MRO that is listed decides (``ConnectTimeoutError`` is a ``ConnectionError``, and the more specific
    entry wins); an error with no listed class is ``UNCERTAIN``."""
    for klass in type(error).__mro__:
        outcome = _START_OUTCOMES.get(klass.__name__)
        if outcome is not None:
            return outcome
    return UNCERTAIN


class _StartUncertain(Exception):
    """A start call timed out twice: Athena may have accepted the chunk and the handler holds no execution id for it.
    The record and the slots are KEPT (the query is observed, and ended by the runtime cap, like any other)."""


def _now_epoch() -> float:
    return time.time()


def _env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"{name} is not configured")
    return value


def _code(error: Exception) -> str:
    """The AWS error code of a ``ClientError``; a ``BotoCoreError`` has none, so its class name stands in (it names
    the failure, a timeout or a connection error, and carries no request text)."""
    if isinstance(error, ClientError):
        return error.response.get("Error", {}).get("Code", "")
    return type(error).__name__


def _number(value: Any, default: int = 0) -> int:
    return int(value) if isinstance(value, (int, Decimal)) and not isinstance(value, bool) else default


def _dedupe(warnings: List[str]) -> List[str]:
    return list(dict.fromkeys(warnings))[:MAX_WARNINGS]


# --------------------------------------------------------------------------------------------------------------
# Athena
# --------------------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class _Chunk:
    execution_id: str
    state: str
    reason: str
    scanned_bytes: int
    has_scanned: bool = False


def _read_chunk(athena_client: Any, execution_id: str) -> _Chunk:
    """One chunk's Athena state. An id Athena does not know is a failed chunk; any other error is a dependency
    outage (503). The state-change reason is kept only for the bytes-cutoff test and is never logged."""
    try:
        execution = athena_client.get_query_execution(QueryExecutionId=execution_id)["QueryExecution"]
    except _AWS_ERRORS as error:
        if _code(error) == "InvalidRequestException":
            return _Chunk(execution_id, STATUS_FAILED, "", 0, True)
        logger.warning("Athena could not be read", extra={"errorCode": _code(error)})
        raise UpstreamUnavailable("athena") from error
    status = execution.get("Status") or {}
    state = status.get("State") or STATUS_FAILED
    if state == STATUS_FAILED:
        athena_error = status.get("AthenaError") or {}
        logger.info("A query chunk failed", extra={"errorCategory": athena_error.get("ErrorCategory"),
                                                   "errorType": athena_error.get("ErrorType")})
    statistics = execution.get("Statistics") or {}
    scanned = _number(statistics.get("DataScannedInBytes"))
    return _Chunk(execution_id, state, str(status.get("StateChangeReason") or ""), scanned,
                  "DataScannedInBytes" in statistics)


def _stop_chunk(athena_client: Any, execution_id: str) -> None:
    """Stop a chunk. A query that already finished answers InvalidRequestException, which is the goal reached."""
    try:
        athena_client.stop_query_execution(QueryExecutionId=execution_id)
    except _AWS_ERRORS as error:
        if _code(error) == "InvalidRequestException":
            return
        logger.warning("Athena could not stop a query", extra={"errorCode": _code(error)})
        raise UpstreamUnavailable("athena") from error


def _output_rows(athena_client: Any, execution_id: str) -> Optional[int]:
    try:
        stats = athena_client.get_query_runtime_statistics(QueryExecutionId=execution_id)["QueryRuntimeStatistics"]
        rows = (stats.get("Rows") or {}).get("OutputRows")
        return int(rows) if isinstance(rows, (int, Decimal)) and not isinstance(rows, bool) else None
    except (*_AWS_ERRORS, KeyError, TypeError, ValueError) as error:
        logger.warning("Athena runtime statistics could not be read",
                       extra={"errorType": type(error).__name__})
        return None


def _output_rows_when_ready(athena_client: Any, execution_id: str, deadline: Optional["_Deadline"]) -> Optional[int]:
    """The row count of a finished chunk. Athena can answer a finished query's runtime statistics without ``Rows``
    for a moment, so an empty answer is read again a few times (0.3 s apart, inside the request's budget)."""
    for attempt in range(RUNTIME_STATISTICS_ATTEMPTS):
        if deadline is not None and deadline.expired():
            return None
        rows = _output_rows(athena_client, execution_id)
        if rows is not None:
            return rows
        if attempt + 1 < RUNTIME_STATISTICS_ATTEMPTS and (deadline is None or deadline.remaining() > 0.6):
            time.sleep(0.3)
    return None


def _settle_stopped_chunks(athena_client: Any, stopped: List[_Chunk], deadline: Optional["_Deadline"]
                           ) -> Tuple[Dict[str, int], int]:
    """The final bytes scanned of each chunk this call stopped, and how many are only an estimate.

    Athena fills ``DataScannedInBytes`` when a query reaches a terminal state, so the figure read before the stop
    says nothing about what the chunk scanned. After the stop has taken effect each chunk is read again (a few
    rounds, 0.4 s apart, inside the request's budget). A chunk that is terminal and reports a figure gives it; a
    chunk that was only queued scanned nothing. A chunk whose final figure cannot be had is charged the workgroup's
    per-query cutoff, the most one query can scan, so a start-then-cancel loop can never run free."""
    final: Dict[str, int] = {}
    pending = {chunk.execution_id: chunk for chunk in stopped}
    for round_index in range(FINAL_STATISTICS_ROUNDS):
        for execution_id in list(pending):
            if deadline is not None and deadline.expired():
                break
            try:
                read = _read_chunk(athena_client, execution_id)
            except UpstreamUnavailable:
                continue
            if read.state in ATHENA_TERMINAL_STATES and (read.has_scanned or pending[execution_id].state == STATUS_QUEUED):
                final[execution_id] = read.scanned_bytes
                del pending[execution_id]
        if not pending or (deadline is not None and deadline.remaining() <= FINAL_STATISTICS_PAUSE_SECONDS + 0.1):
            break
        if round_index + 1 < FINAL_STATISTICS_ROUNDS:
            time.sleep(FINAL_STATISTICS_PAUSE_SECONDS)
    for execution_id in pending:
        final[execution_id] = BYTES_SCANNED_CUTOFF_PER_QUERY
    if pending:
        logger.warning("The final bytes scanned of a stopped query chunk were not available; the per-query cutoff "
                       "is charged", extra={"estimatedChunks": len(pending)})
    return final, len(pending)


# --------------------------------------------------------------------------------------------------------------
# Query records
# --------------------------------------------------------------------------------------------------------------

def _get_query_record(query_id: str) -> Optional[Dict[str, Any]]:
    try:
        return query_table.get_item(Key={"queryKey": slots.query_key(query_id)}, ConsistentRead=True).get("Item")
    except _AWS_ERRORS as error:
        logger.warning("The query record could not be read", extra={"errorCode": _code(error)})
        raise slots.SlotsUnavailable("queryRead") from error


def _release_record_slots(table: Any, record: Dict[str, Any]) -> None:
    keys = [key for key in (record.get("slotKey"), record.get("userSlotKey")) if isinstance(key, str)]
    for key in keys:  # each on its own: a failed release of one never leaves the other held
        try:
            slots.release_slots(table, record["queryId"], [key])
        except (slots.SlotsUnavailable, UpstreamUnavailable):
            pass  # the lease expires on its own and the reaper meets the record again; the observation stands


def _terminal_transaction(table: Any, record: Dict[str, Any], terminal: Dict[str, Any], scanned: int) -> bool:
    """Write the terminal state and add the scanned bytes to the user's hour in one transaction, conditioned on the
    record not being terminal yet. ``True`` when this call won; ``False`` when another observer already did."""
    names = {"#s": "status"}
    values: Dict[str, Any] = {":q": STATUS_QUEUED, ":r": STATUS_RUNNING}
    assignments = []
    for index, (attribute, value) in enumerate(terminal.items()):
        alias = f":v{index}"
        if attribute == "status":
            assignments.append(f"#s = {alias}")
        else:
            assignments.append(f"{attribute} = {alias}")
        values[alias] = value
    items = [{
        "Update": {
            "TableName": table.name, "Key": {"queryKey": slots.query_key(record["queryId"])},
            "UpdateExpression": "SET " + ", ".join(assignments),
            "ConditionExpression": "attribute_exists(queryKey) AND #s IN (:q, :r)",
            "ExpressionAttributeNames": names, "ExpressionAttributeValues": values,
        }}]
    if scanned > 0:
        bucket = slots.hour_bucket(_number(record.get("createdAtEpoch")))
        items.append({"Update": slots.user_bytes_update(table.name, record["createdBy"], bucket, scanned)})
    for attempt in range(TRANSACTION_ATTEMPTS):
        try:
            table.meta.client.transact_write_items(TransactItems=items)
            return True
        except _AWS_ERRORS as error:
            reasons = (error.response.get("CancellationReasons") if isinstance(error, ClientError) else None) or []
            codes = [reason.get("Code") for reason in reasons]
            if _code(error) == "TransactionCanceledException" and codes and codes[0] == "ConditionalCheckFailed":
                return False
            # Two queries of one user that end together both add to the user's hour: DynamoDB cancels one of two
            # overlapping transactions on an item (TransactionConflict). The write is repeated a bounded number of
            # times after a short pause; nothing was written by the cancelled one.
            # A timeout (BotoCoreError) is repeated as well: if the first attempt landed, the repeat is a lost race and
            # the record read afterwards is the winner's.
            retryable = isinstance(error, BotoCoreError) or "TransactionConflict" in codes or _code(error) in (
                "TransactionInProgressException", "ThrottlingError")
            if retryable and attempt + 1 < TRANSACTION_ATTEMPTS:
                time.sleep(random.uniform(0.03, 0.12))
                continue
            logger.warning("The terminal state could not be written", extra={"errorCode": _code(error)})
            raise slots.SlotsUnavailable("terminalWrite") from error
    raise slots.SlotsUnavailable("terminalWrite")  # pragma: no cover - the loop returns or raises


def refresh_status(record: Dict[str, Any], *, athena: Any, table: Any, now: float,
                   cancel_reason: Optional[str] = None, deadline: Optional["_Deadline"] = None) -> Dict[str, Any]:
    """Observe a query in Athena and, when it must end, record its terminal state once.

    Returns the record as it now stands: terminal (``SUCCEEDED``, ``FAILED`` or ``CANCELLED``) or, while a chunk
    still runs, a copy whose ``status`` is ``RUNNING`` (never Athena's ``QUEUED``) and which is not written.

    ``cancel_reason`` ``"user"`` (the query cancel route) or ``"runtime"`` (a takeover) stops the live chunks and records
    ``CANCELLED``. A query whose chunks have all finished is recorded as it finished, so a stop that races a finish
    leaves the finished result. A failed chunk, the bytes cutoff and the runtime cap end the query too, and every
    other live chunk is stopped. A write that cannot be made raises (``SlotsUnavailable`` or ``UpstreamUnavailable``)
    and the next observation repeats it: nothing is half recorded."""
    if record.get("status") in ATHENA_TERMINAL_STATES:
        return record
    execution_ids = [str(item) for item in (record.get("athenaQueryExecutionIds") or [])]
    # A start that timed out leaves fewer execution ids than chunks: the missing chunk may be running unseen, so the
    # query is never recorded as finished; only a failure or the runtime cap ends it.
    incomplete = len(execution_ids) < _number(record.get("chunkCount"))
    over_runtime = now - _number(record.get("createdAtEpoch")) > MAX_QUERY_RUNTIME_SECONDS
    chunks = []
    for execution_id in execution_ids:
        if deadline is not None:
            deadline.check()
        chunks.append(_read_chunk(athena, execution_id))
    live = [chunk for chunk in chunks if chunk.state in ATHENA_LIVE_STATES]
    failed = [chunk for chunk in chunks if chunk.state == STATUS_FAILED]
    cut_off = any(chunk.state == STATUS_CANCELLED and _BYTES_CUTOFF_REASON.search(chunk.reason) for chunk in chunks)
    cancelled = any(chunk.state == STATUS_CANCELLED for chunk in chunks)

    status: str
    error_code: Optional[str] = None
    reason: Optional[str] = None
    if failed or cut_off:
        status = STATUS_FAILED
        error_code = ERROR_CODE_DATA_CATALOG_BYTES_SCANNED_LIMIT_EXCEEDED if cut_off else None
    elif incomplete and not over_runtime and cancel_reason is None:
        return {**record, "status": STATUS_RUNNING if chunks else STATUS_QUEUED}
    elif cancelled:
        status = STATUS_CANCELLED
        reason = cancel_reason or (CANCEL_BY_RUNTIME if over_runtime else None)
    elif live or not chunks or incomplete:
        if cancel_reason is not None or over_runtime:
            status = STATUS_CANCELLED
            reason = cancel_reason or CANCEL_BY_RUNTIME
        else:
            return {**record, "status": STATUS_RUNNING if chunks else STATUS_QUEUED}
    else:
        status = STATUS_SUCCEEDED

    for chunk in live:
        if deadline is not None:
            deadline.check()
        _stop_chunk(athena, chunk.execution_id)
    # What a chunk scanned before it was stopped is known only once it has ended: read the stopped ones again.
    final, estimated = _settle_stopped_chunks(athena, live, deadline) if live else ({}, 0)
    scanned = sum(final.get(chunk.execution_id, chunk.scanned_bytes) for chunk in chunks)
    completed = _now_epoch()
    terminal: Dict[str, Any] = {"status": status, "completedAt": iso_at(completed),
                                "completedAtEpoch": int(completed), "dataScannedInBytes": scanned}
    if estimated:
        terminal["dataScannedEstimated"] = True
    if error_code:
        terminal["errorCode"] = error_code
    if reason:
        terminal["cancelReason"] = reason
    if status == STATUS_SUCCEEDED and chunks:
        rows = [_output_rows_when_ready(athena, chunk.execution_id, deadline) for chunk in chunks]
        if all(value is not None for value in rows):
            terminal["chunkOutputRows"] = rows
        else:
            # Not an error: the terminal state is not held back for the counts, and the results route reads them again.
            unready_query_id = record["queryId"]
            logger.warning("The row counts of a finished query were not ready at the terminal write",
                           extra={"queryId": unready_query_id, "chunks": len(chunks)})
    if _terminal_transaction(table, record, terminal, scanned):
        _release_record_slots(table, record)
        query_id, sql_sha256 = record["queryId"], record.get("sqlSha256")
        logger.info("A query reached its end state", extra={
            "queryId": query_id, "status": status, "dataScannedInBytes": scanned, "sqlSha256": sql_sha256})
        return {**record, **terminal}
    try:
        current = table.get_item(Key={"queryKey": slots.query_key(record["queryId"])},
                                 ConsistentRead=True).get("Item")
    except _AWS_ERRORS as error:
        logger.warning("The query record could not be read", extra={"errorCode": _code(error)})
        raise slots.SlotsUnavailable("queryRead") from error
    if current is not None and current.get("status") in ATHENA_TERMINAL_STATES:
        _release_record_slots(table, current)  # the winner may have been cut off before it released (a repeat is free)
    return current if current is not None else {**record, **terminal}


def _observe(record: Dict[str, Any], cancel_reason: Optional[str] = None,
             deadline: Optional[_Deadline] = None) -> Dict[str, Any]:
    deadline = deadline if deadline is not None else _current_deadline.get()
    return refresh_status(record, athena=athena, table=query_table, now=_now_epoch(), cancel_reason=cancel_reason,
                          deadline=deadline)


def _takeover(previous_owner_query_id: str, deadline: Optional[_Deadline] = None) -> None:
    """Stop and record ``CANCELLED`` the query that held an expired slot, before the slot is reused."""
    record = _get_query_record(previous_owner_query_id)
    if record is None:
        return
    _observe(record, CANCEL_BY_RUNTIME, deadline)


def _reconcile_user_slots(user_id: str, now: float, deadline: _Deadline) -> int:
    """Free the slots of the user's queries that Athena has already finished, so a start is refused only when the
    user's queries really run. A query whose page was closed keeps its slot until someone reads its status or the
    reaper runs; this is that read, made for at most ``MAX_CONCURRENT_QUERIES_PER_USER`` queries of this one user,
    with the permissions the status read already holds. A query still running is left alone, and a start that has not
    yet stored its execution ids is never ended (``refresh_status`` returns it as running). Returns how many of the
    user's queries ended or had their slots released. Any failure to read ends the pass: the start is then refused
    as before."""
    freed = 0
    try:
        owners = slots.read_user_slot_owners(query_table, user_id, MAX_CONCURRENT_QUERIES_PER_USER)
        for owner in owners:
            deadline.check()
            record = _get_query_record(owner)
            if record is None or record.get("createdBy") != user_id:
                continue  # a start in progress writes its record after its slots; a row of another user is not ours
            observed = refresh_status(record, athena=athena, table=query_table, now=now, deadline=deadline)
            if observed.get("status") in ATHENA_TERMINAL_STATES:
                if record.get("status") in ATHENA_TERMINAL_STATES:
                    _release_record_slots(query_table, record)
                freed += 1
    except (*_AWS_ERRORS, slots.SlotsUnavailable, UpstreamUnavailable) as error:
        logger.warning("The user's query slots could not be reconciled", extra={"errorType": type(error).__name__})
    return freed


def _slot_index(key: Any) -> int:
    try:
        return int(str(key)[len(slots.SLOT_PREFIX):])
    except ValueError:
        return -1


def reap_queries(now: float, clock: Optional[Callable[[], float]] = None) -> Dict[str, int]:
    """The scheduled reaper: for every deployment slot, observe the query that holds it. A query over its runtime
    is stopped and recorded; one that finished (its caller stopped polling) is recorded and its slots and bytes
    are accounted; a slot whose query record is gone, or already terminal, is released."""
    deadline = _Deadline(REAPER_BUDGET_SECONDS, clock)
    with _deadline_scope(deadline):
        return _reap(now, deadline)


def _reap(now: float, deadline: _Deadline) -> Dict[str, int]:
    # Rows above a lowered limit are still read: a query that took SLOT#12 while the limit was 20 is observed, and
    # its slot freed, after the limit became 5.
    keys = [{"queryKey": slots.slot_key(index)} for index in range(max(MAX_CONCURRENT_QUERIES, REAPER_SLOT_ROWS))]
    try:
        rows, unresolved = batch_get_items(dynamodb, query_table.name, keys)
    except (*_AWS_ERRORS, UpstreamUnavailable) as error:
        logger.warning("The reaper could not read the slots", extra={"errorType": type(error).__name__})
        return {"slots": 0, "observed": 0, "ended": 0, "released": 0, "failed": 1, "unresolved": len(keys)}
    above = sum(1 for row in rows if _slot_index(row.get("queryKey")) >= MAX_CONCURRENT_QUERIES)
    counts = {"slots": len(rows), "aboveLimit": above, "observed": 0, "ended": 0, "released": 0, "failed": 0,
              "unresolved": len(unresolved)}
    for row in rows:
        if deadline.expired():
            counts["deferred"] = counts.get("deferred", 0) + 1
            continue
        owner = row.get("leaseOwnerQueryId")
        if not isinstance(owner, str) or not owner:
            continue
        try:
            record = _get_query_record(owner)
            if record is None:
                if _number(row.get("leaseExpiresAt")) < int(now):
                    slots.release_slots(query_table, owner, [row["queryKey"]])
                    counts["released"] += 1
                continue
            observed = refresh_status(record, athena=athena, table=query_table, now=now, deadline=deadline)
            counts["observed"] += 1
            if observed.get("status") in ATHENA_TERMINAL_STATES:
                if record.get("status") in ATHENA_TERMINAL_STATES:
                    _release_record_slots(query_table, record)  # an observer that crashed after its write
                    counts["released"] += 1
                else:
                    counts["ended"] += 1
        except Exception as error:  # one query that cannot be observed never stops the pass
            counts["failed"] += 1
            logger.warning("The reaper could not observe a query", extra={"errorType": type(error).__name__})
    logger.info("The query reaper finished", extra=counts)
    return counts


# --------------------------------------------------------------------------------------------------------------
# Start (asset and database queries)
# --------------------------------------------------------------------------------------------------------------

def _read_asset(event: Dict[str, Any], claims_and_roles: Dict[str, Any], database_id: str, asset_id: str,
                action: str) -> Tuple[Optional[Dict[str, Any]], Optional[APIGatewayProxyResponseV2]]:
    row = get_asset_record(asset_table, database_id, asset_id)
    if not authorize_asset(row, database_id, asset_id, action, claims_and_roles):
        return None, authorization_error(event=event)
    if not row or row.get("status") == "archived":
        return None, general_error(status_code=404, body={"message": ASSET_NOT_FOUND_MESSAGE}, event=event)
    return row, None


def _not_enabled(event: Dict[str, Any]) -> APIGatewayProxyResponseV2:
    return validation_error(body={"message": DATA_CATALOG_ERROR_MESSAGES[ERROR_CODE_DATA_CATALOG_NOT_ENABLED_FOR_ASSET],
                                  "code": ERROR_CODE_DATA_CATALOG_NOT_ENABLED_FOR_ASSET}, event=event)


def _unknown_table() -> DataCatalogQueryInvalid:
    return DataCatalogQueryInvalid(UNKNOWN_TABLE_MESSAGE)


def _bounded(call: Callable[[], Any], seconds: float) -> Any:
    """Run ``call`` and give up after ``seconds``: the core S3 client carries the SDK's own 60 s timeouts, which no
    request here may wait for. The abandoned call finishes on its own thread and its result is dropped."""
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    try:
        return executor.submit(call).result(timeout=seconds)
    except concurrent.futures.TimeoutError as error:
        logger.warning("A call did not answer in time", extra={"seconds": seconds})
        raise UpstreamUnavailable("timeout") from error
    finally:
        executor.shutdown(wait=False)


def _live_time_columns(row: Dict[str, Any], details: Dict[str, Any], logical_table: str) -> frozenset:
    """The ``timeColumn`` of the table in the asset's live ``.vams-catalog/schema.json``, which a ``timeRange`` predicate
    may use. A missing, oversize or invalid file gives none (the compiler then refuses ``timeRange``); any other
    S3 error is a dependency outage."""
    try:
        key = catalog_key(row, "schema.json", details, None)
    except CatalogPathError:
        return frozenset()

    def read() -> bytes:
        s3 = s3_client_for_bucket(details)
        response = s3.get_object(Bucket=details["bucketName"], Key=key, Range=f"bytes=0-{SCHEMA_READ_LIMIT - 1}")
        return response["Body"].read(SCHEMA_READ_LIMIT)

    try:
        schema = parse_catalog_schema_bytes(_bounded(read, S3_CALL_SECONDS))
    except _AWS_ERRORS as error:
        if _code(error) in ("NoSuchKey", "404", "NotFound", "InvalidRange"):
            return frozenset()
        logger.warning("schema.json could not be read", extra={"errorCode": _code(error)})
        raise UpstreamUnavailable("s3") from error
    except DataCatalogSchemaError:
        return frozenset()
    for table in schema.tables:
        if table.name == logical_table and table.timeColumn:
            return frozenset({table.timeColumn})
    return frozenset()


def _nested_locations_of(asset_row: Dict[str, Any], bucket_name: str):
    """The locations of other assets nested in the asset's location: the files they hold are theirs. The lookup the
    download route makes (``nested_locations_of_asset``: the location index, once it is ready), through the gated
    clients. A read that fails is a 503, never an empty answer."""
    try:
        return nested_locations_of_asset(asset_table, buckets_table, asset_row, bucket_name,
                                         asset_table_name=_ASSET_TABLE_NAME)
    except _AWS_ERRORS as error:
        logger.warning("The nested locations of an asset could not be read", extra={"errorCode": _code(error)})
        raise UpstreamUnavailable("nested") from error


def _asset_row_of(database_id: str, asset_id: str) -> Optional[Dict[str, Any]]:
    """The live asset row; a read that fails is a 503, not a 500."""
    try:
        return get_asset_record(asset_table, database_id, asset_id)
    except _AWS_ERRORS as error:
        logger.warning("The asset row could not be read", extra={"errorCode": _code(error)})
        raise UpstreamUnavailable("asset") from error


def _bucket_details_of(asset_row: Dict[str, Any]) -> Dict[str, Any]:
    """The asset's bucket registration (the core 409 for one that is not connected); a failed read is a 503."""
    try:
        return asset_bucket_details(asset_row, buckets_table=buckets_table)
    except _AWS_ERRORS as error:
        logger.warning("The bucket registration could not be read", extra={"errorCode": _code(error)})
        raise UpstreamUnavailable("bucket") from error


def _resolve_asset_table(database_id: str, asset_id: str, asset_key_text: str, logical_table: str,
                         row: Dict[str, Any], details: Dict[str, Any]) -> ResolvedTable:
    """The ``TABLE#`` row of the asset names the Glue table; a table with no row, or one Glue no longer holds, is
    unknown. The compiler checks the Glue name against the one it derives for the asset."""
    try:
        record = catalog_state_table.get_item(
            Key=catalog_state_key(database_id, asset_id, table_record_key(logical_table)),
            ConsistentRead=True).get("Item")
    except _AWS_ERRORS as error:
        logger.warning("The table record could not be read", extra={"errorCode": _code(error)})
        raise slots.SlotsUnavailable("tableRead") from error
    if not record or not isinstance(record.get("glueTableName"), str):
        raise _unknown_table()
    expected = FILE_INDEX_TABLE if logical_table == FILE_INDEX_TABLE else f"a_{asset_key_text}_{logical_table}"
    time_columns = (frozenset() if logical_table == FILE_INDEX_TABLE
                    else _live_time_columns(row, details, logical_table))
    try:
        return _resolve_glue(logical_table, record["glueTableName"], str(record.get("source") or ABSENT_SOURCE),
                             expected, time_columns)
    except DataCatalogQueryInvalid as error:
        if logical_table != FILE_INDEX_TABLE and str(error) == UNKNOWN_TABLE_MESSAGE:
            # The table has a record and Glue no longer holds it: not unknown, not registered.
            raise _TablesNotRegistered() from error
        raise


def _resolve_glue(logical_table: str, glue_table_name: str, source: str, expected: Optional[str],
                  time_columns: frozenset) -> ResolvedTable:
    try:
        return resolve_table(glue_client, _env("ASSET_DATA_CATALOG_GLUE_DATABASE"), logical_table, glue_table_name,
                             source, time_columns=time_columns, expected_glue_table=expected)
    except _AWS_ERRORS as error:
        if _code(error) == "EntityNotFoundException":
            raise _unknown_table() from error  # not registered yet, or deregistered since
        logger.warning("Glue could not be read", extra={"errorCode": _code(error)})
        raise UpstreamUnavailable("glue") from error


def _budget_refusal(now: float) -> APIGatewayProxyResponseV2:
    seconds = slots.seconds_to_next_hour(now)
    return too_many_requests(
        body={"message": DATA_CATALOG_ERROR_MESSAGES[ERROR_CODE_DATA_CATALOG_BYTES_BUDGET_EXCEEDED],
              "code": ERROR_CODE_DATA_CATALOG_BYTES_BUDGET_EXCEEDED, "retryAfterSeconds": seconds},
        retry_after_seconds=seconds)


def _concurrency_refusal() -> APIGatewayProxyResponseV2:
    return too_many_requests(
        body={"message": DATA_CATALOG_ERROR_MESSAGES[ERROR_CODE_DATA_CATALOG_CONCURRENCY_LIMIT],
              "code": ERROR_CODE_DATA_CATALOG_CONCURRENCY_LIMIT,
              "retryAfterSeconds": CONCURRENCY_RETRY_AFTER_SECONDS},
        retry_after_seconds=CONCURRENCY_RETRY_AFTER_SECONDS)


def _query_record(query_id: str, user_id: str, now: float, *, database_id: str, asset_id: Optional[str],
                  request: DataCatalogQueryRequestModel, compiled: CompiledQuery, scope_result: ScopeResult,
                  lease: Optional[slots.Lease], warnings: List[str], generation: Optional[int],
                  record_extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    record: Dict[str, Any] = {
        "queryKey": slots.query_key(query_id), "queryId": query_id, "createdBy": user_id, "databaseId": database_id,
        "assetCount": scope_result.asset_count, "scopeDigest": scope_result.scope_digest,
        "sqlSha256": compiled.sql_sha256, "mode": request.mode, "status": STATUS_QUEUED,
        "scopeClass": scope_result.scope_class, "chunkCount": len(compiled.chunks),
        "athenaQueryExecutionIds": [], "columns": [dict(column) for column in compiled.columns],
        "hidden": dict(compiled.hidden), "aliases": list(compiled.aliases), "limit": compiled.limit,
        "warnings": list(warnings), "createdAt": iso_at(now), "createdAtEpoch": int(now),
        "expiresAt": int(now) + RESULTS_RETENTION_DAYS * 86400,
    }
    if asset_id is not None:
        record["assetId"] = asset_id
    if lease is not None:
        record["slotKey"] = lease.slot_key
        record["userSlotKey"] = lease.user_slot_key
    if generation is not None:
        record["generationAtStart"] = generation
    if record_extra:
        record.update(record_extra)
    return record


def _abandon(query_id: str, lease: slots.Lease, started_ids: List[str]) -> None:
    """Undo a start that did not finish: delete the record, free both slots, then stop the chunks that began. The
    whole cleanup has ONE budget (CLEANUP_BUDGET_SECONDS), not one per chunk: each step runs only while it has
    time, the state steps first because a held slot is the harm and a chunk the workgroup's bytes cutoff bounds is
    the cost. Whatever it skips is ended by the lease expiry and the reaper."""
    cleanup = _Deadline(CLEANUP_BUDGET_SECONDS)
    steps: List[Callable[[], None]] = [
        lambda: query_table.delete_item(Key={"queryKey": slots.query_key(query_id)}),
        lambda: slots.release_slots(query_table, query_id, [lease.user_slot_key]),
        lambda: slots.release_slots(query_table, query_id, [lease.slot_key]),
    ]
    steps.extend((lambda execution_id=execution_id: _stop_chunk(athena, execution_id)) for execution_id in started_ids)
    skipped = 0
    with _deadline_scope(cleanup):  # every call of the steps is gated by the cleanup budget, not the spent request's
        for step in steps:
            if cleanup.expired():
                skipped += 1
                continue
            try:
                step()
            except (*_AWS_ERRORS, slots.SlotsUnavailable, UpstreamUnavailable) as error:
                logger.warning("A cleanup step failed", extra={"errorType": type(error).__name__})
    if skipped:
        logger.warning("The cleanup budget ran out", extra={"skippedSteps": skipped})


def _start_chunks(compiled: CompiledQuery, query_id: str, deadline: _Deadline, started: List[str],
                  client: Any = None) -> None:
    """Start one Athena query per chunk, appending each execution id to ``started`` (owned by the caller, so the
    chunks that did begin can be stopped when a later one fails). A start that failed in transport is repeated once
    with the same ``ClientRequestToken``: Athena answers a repeat of an accepted start with the execution it already
    made, so the repeat cannot start a second query. What the failure means is in ``_START_OUTCOMES``: if every
    failure was a ``NOT_SENT`` one nothing can be running and the start is a plain 503 (the caller frees the slots);
    if any attempt was ``UNCERTAIN``, or a repeat after an uncertain attempt was refused, ``_StartUncertain`` is raised
    and the slots are kept (Athena may be running a query this handler cannot name; the workgroup's bytes cutoff and
    the runtime cap bound it)."""
    for chunk in compiled.chunks:
        deadline.check()
        kwargs = start_query_execution_kwargs(
            compiled, chunk, query_id=query_id, workgroup=_env("ASSET_DATA_CATALOG_WORKGROUP"),
            glue_database=_env("ASSET_DATA_CATALOG_GLUE_DATABASE"), reuse_max_age_minutes=RESULT_REUSE_MAX_AGE_MINUTES)
        maybe_accepted = False
        for attempt in range(ATHENA_CHUNK_START_ATTEMPTS):
            try:
                started.append((client or athena_start).start_query_execution(**kwargs)["QueryExecutionId"])
                break
            except BotoCoreError as error:
                outcome = start_error_outcome(error)
                maybe_accepted = maybe_accepted or outcome == UNCERTAIN
                logger.warning("A query chunk start failed in transport", extra={
                    "queryId": query_id, "sqlSha256": compiled.sql_sha256, "errorType": type(error).__name__,
                    "outcome": outcome, "chunk": chunk.index, "attempt": attempt + 1})
                if attempt + 1 >= ATHENA_CHUNK_START_ATTEMPTS or deadline.expired():
                    if maybe_accepted:
                        raise _StartUncertain() from error
                    raise UpstreamUnavailable("startNotSent") from error
            except ClientError as error:
                logger.warning("A query chunk could not be started", extra={
                    "queryId": query_id, "sqlSha256": compiled.sql_sha256, "errorCode": _code(error),
                    "chunk": chunk.index, "startedChunks": len(started)})
                if maybe_accepted:
                    raise _StartUncertain() from error  # the first attempt may have been accepted
                if _code(error) == "TooManyRequestsException":
                    raise _StartRefused() from error
                raise _StartFailed() from error
            except UpstreamUnavailable:
                if maybe_accepted:
                    raise _StartUncertain() from None  # the budget ended before the repeat
                raise


def _keep_uncertain_start(query_id: str, started: List[str]) -> None:
    """A chunk's start was lost twice, so Athena may be running a query this handler cannot name. The record and the
    slots stay: the record says it expects more chunks than it holds ids for, so it is never recorded as finished,
    it is observed by the reaper, and the runtime cap ends it (a query still running is stopped by the ids it has; the
    unseen one is bounded by the workgroup's bytes cutoff). The ids known so far are stored (best effort)."""
    logger.warning("A query start is uncertain; its slots are kept until the runtime cap",
                   extra={"queryId": query_id, "knownChunks": len(started)})
    try:
        query_table.update_item(
            Key={"queryKey": slots.query_key(query_id)}, UpdateExpression="SET athenaQueryExecutionIds = :ids",
            ExpressionAttributeValues={":ids": list(started)})
    except (*_AWS_ERRORS, UpstreamUnavailable) as error:
        logger.warning("The known execution ids could not be stored", extra={"errorType": type(error).__name__})


@dataclasses.dataclass(frozen=True)
class _Grants:
    """What one query's statements read: the session policy's S3 prefixes and Glue tables, exact and coarse."""

    exact: Tuple[creds.S3Grant, ...]
    coarse: Tuple[creds.S3Grant, ...]
    exact_tables: Tuple[str, ...]
    coarse_tables: Tuple[str, ...]


def _asset_grants(row: Dict[str, Any], details: Dict[str, Any], table: ResolvedTable) -> Optional[_Grants]:
    """One asset: its ``.vams-catalog/`` folder (extract and catalog tables, ``file_index``) and, for a table that reads a
    folder in place, the folder the table's Glue Location names. ``None`` (fail closed) when the root is unknown."""
    if not SCOPED_CREDENTIALS_ON:
        return None
    root = asset_root_key(row, details)
    if not isinstance(root, str) or not root or any(c in root for c in creds.POLICY_SPECIAL_CHARACTERS):
        return None  # a root that would act as an IAM wildcard or variable is never granted
    root = root if root.endswith("/") else root + "/"
    grants = [creds.S3Grant(details["bucketName"], root + ".vams-catalog/")]
    if table.source not in (ABSENT_SOURCE, "catalog") and table.logical_name != FILE_INDEX_TABLE:
        folder = creds.s3_location(table.location)
        if folder is None or folder.bucket != details["bucketName"] or not folder.prefix.startswith(root):
            return None  # a Location outside the asset's own folder is never granted
        grants.append(folder)
    exact = tuple(grants)
    return _Grants(exact, exact, (table.glue_table,), (table.glue_table,))


def _exact_database_grants(database_id: str, asset_ids: Sequence[str],
                           table: Optional[str]) -> Tuple[creds.S3Grant, ...]:
    """The exact rung of a database query: each asset's own prefix (``<root>.vams-catalog/``, or
    ``<root>.vams-catalog/tables/<table>/`` for a union), read only for a scope of at most ``EXACT_DATABASE_ASSETS`` assets
    (one batch read of the asset rows, one registration read per bucket). Empty (the caller then uses a fallback
    rung) for a larger scope, or when an asset's row or root cannot give an exact prefix. A read that fails is a 503."""
    ids = list(dict.fromkeys(asset_ids))
    if not ids or len(ids) > creds.EXACT_DATABASE_ASSETS:
        return ()
    try:
        rows, unresolved = batch_get_items(dynamodb, _ASSET_TABLE_NAME,
                                           [{"databaseId": database_id, "assetId": asset_id} for asset_id in ids])
    except _AWS_ERRORS as error:
        logger.warning("The asset rows of the session scope could not be read", extra={"errorCode": _code(error)})
        raise UpstreamUnavailable("asset") from error
    if unresolved:
        raise UpstreamUnavailable("asset")
    by_id = {row.get("assetId"): row for row in rows if isinstance(row, dict)}
    details_of: Dict[str, Dict[str, Any]] = {}
    grants: List[creds.S3Grant] = []
    for asset_id in ids:
        row = by_id.get(asset_id)
        bucket_id = (row or {}).get("bucketId")
        if not isinstance(bucket_id, str) or not bucket_id:
            return ()
        if bucket_id not in details_of:
            try:
                details_of[bucket_id] = _bucket_details_of(row)
            except (VAMSGeneralErrorResponse, BucketNotConnectedError) as error:
                raise UpstreamUnavailable("bucket") from error  # as ``_bucket_names`` answers it
        details = details_of[bucket_id]
        try:
            grants.append(creds.asset_catalog_grant(details["bucketName"], asset_root_key(row, details), table))
        except (creds.ScopedCredentialsUnavailable, KeyError, TypeError):
            return ()  # a root that cannot be granted exactly is left to the per-bucket rung
    return tuple(grants)


def _bucket_names(bucket_ids: Sequence[str]) -> List[str]:
    """The bucket names of the scope's bucket registrations (one key query each; a handful per database). A read
    that fails, or a registration without a name, is a 503 (never a policy without the bucket)."""
    names = []
    for bucket_id in bucket_ids:
        try:
            names.append(asset_bucket_details({"bucketId": bucket_id}, buckets_table=buckets_table)["bucketName"])
        except _AWS_ERRORS as error:
            logger.warning("The bucket registration could not be read", extra={"errorCode": _code(error)})
            raise UpstreamUnavailable("bucket") from error
        except (VAMSGeneralErrorResponse, BucketNotConnectedError) as error:
            raise UpstreamUnavailable("bucket") from error
    return names


def _partition_region_account(role_arn: str) -> Tuple[str, str, str]:
    parts = role_arn.split(":")
    if len(parts) < 6 or parts[0] != "arn" or parts[2] != "iam":
        raise creds.ScopedCredentialsUnavailable("bad role ARN")
    return parts[1], os.environ.get("AWS_REGION", ""), parts[4]


def _scoped_athena(grants: Optional[_Grants], query_id: str, deadline: _Deadline) -> Any:
    """The Athena client the chunks start with: the function's own while ``scopedCredentials`` is ``off``, else a
    client over a session of its own role narrowed to ``grants``. Fails closed: any error is logged by its cause
    and answered as a 503, before a slot is taken or a record written; never the role's own credentials."""
    if not SCOPED_CREDENTIALS_ON:
        return athena_start
    try:
        if grants is None:
            raise creds.ScopedCredentialsUnavailable("no grants")
        role_arn = os.environ.get("DATA_CATALOG_QUERY_ROLE_ARN", "")
        partition, region, account = _partition_region_account(role_arn)
        results_location = creds.s3_location(os.environ.get("DATA_CATALOG_QUERY_RESULTS_LOCATION", ""))
        if results_location is None or not region:
            raise creds.ScopedCredentialsUnavailable("no results location")
        policies = creds.ladder_policies(
            exact=grants.exact, coarse=grants.coarse, exact_tables=grants.exact_tables,
            coarse_tables=grants.coarse_tables, partition=partition, region=region, account=account,
            workgroup=_env("ASSET_DATA_CATALOG_WORKGROUP"), glue_database=_env("ASSET_DATA_CATALOG_GLUE_DATABASE"),
            results=results_location, kms_key_arn=os.environ.get("DATA_CATALOG_QUERY_KMS_KEY_ARN") or None)
        started = time.perf_counter()
        session = None
        for index, (policy, rung) in enumerate(policies):
            deadline.check()
            try:
                session = creds.assume_scoped(sts_client, role_arn=role_arn, policy=policy, query_id=query_id,
                                              duration_seconds=creds.session_seconds(MAX_QUERY_RUNTIME_SECONDS))
                break
            except creds.SessionPolicyTooLarge:
                # Over the packed-size limit, which the text length cannot predict: the next rung is smaller.
                if index == len(policies) - 1:
                    raise
                logger.info("The session policy was over the packed size; trying the next rung",
                            extra={"queryId": query_id, "rung": rung})
        logger.info("A scoped query session was created", extra={
            "queryId": query_id, "rung": rung, "policyChars": len(policy),
            "assumeMs": round((time.perf_counter() - started) * 1000, 1)})
        return gated(boto3.client("athena", config=_athena_start_config, **session))
    except creds.ScopedCredentialsUnavailable as error:
        logger.warning("The scoped query session could not be created", extra={"queryId": query_id,
                                                                              "cause": str(error)[:64]})
        raise UpstreamUnavailable("scopedCredentials") from error


def _launch(claims_and_roles: Dict[str, Any], *, database_id: str, asset_id: Optional[str],
            request: DataCatalogQueryRequestModel, compiled: CompiledQuery, scope_result: ScopeResult,
            warnings: List[str], generation: Optional[int], catalog_status: Optional[str], deadline: _Deadline,
            query_id: str, record_extra: Optional[Dict[str, Any]] = None,
            response_extra: Optional[Dict[str, Any]] = None,
            grants: Optional[_Grants] = None) -> APIGatewayProxyResponseV2:
    user_id = claims_and_roles["tokens"][0]
    now = _now_epoch()
    if MAX_BYTES_SCANNED_PER_USER_PER_HOUR > 0:
        used = slots.read_user_bytes(query_table, user_id, slots.hour_bucket(now))
        if used >= MAX_BYTES_SCANNED_PER_USER_PER_HOUR:
            return _budget_refusal(now)
    try:
        deadline.check()
    except UpstreamUnavailable:
        # The plan used up the request's time before any slot was taken: nothing is held or started, so the
        # caller is told to try again (429 with Retry-After) instead of a generic 503.
        return _concurrency_refusal()
    # Before a slot is taken or a record written: a session that cannot be had leaves nothing behind.
    start_client = _scoped_athena(grants, query_id, deadline)

    def acquire() -> slots.Lease:
        return slots.acquire_slots(
            query_table, query_id, user_id, max_concurrent=MAX_CONCURRENT_QUERIES,
            max_per_user=MAX_CONCURRENT_QUERIES_PER_USER, max_runtime_seconds=MAX_QUERY_RUNTIME_SECONDS, now=now,
            on_expired=lambda owner: _takeover(owner, deadline), check=deadline.check,
            cleanup_guard=_cleanup_scope)

    try:
        try:
            lease = acquire()
        except slots.NoSlotAvailable:
            # Refuse only when the user's queries really run: free the ones Athena has finished, then try once more.
            if _reconcile_user_slots(user_id, now, deadline) == 0:
                raise
            lease = acquire()
    except slots.NoSlotAvailable:
        return _concurrency_refusal()
    except UpstreamUnavailable as error:
        if str(error) != "deadline":
            raise
        return _concurrency_refusal()   # the time ran out while taking a slot; no slot is held (acquire frees its own)
    started: List[str] = []
    try:
        # Everything after the slots are taken is inside this guard, the record's construction included: an
        # unexpected raise here frees what was taken (a killed Lambda cannot, and the lease expiry covers that).
        record = _query_record(query_id, user_id, now, database_id=database_id, asset_id=asset_id, request=request,
                               compiled=compiled, scope_result=scope_result, lease=lease, warnings=warnings,
                               generation=generation, record_extra=record_extra)
        try:
            query_table.put_item(Item=record, ConditionExpression="attribute_not_exists(queryKey)")
        except _AWS_ERRORS as error:
            logger.warning("The query record could not be written", extra={"errorCode": _code(error)})
            raise slots.SlotsUnavailable("queryPut") from error
        try:
            _start_chunks(compiled, query_id, deadline, started, start_client)
        except _StartUncertain:
            _keep_uncertain_start(query_id, started)
            raise UpstreamUnavailable("startUncertain")
        try:
            query_table.update_item(
                Key={"queryKey": slots.query_key(query_id)}, UpdateExpression="SET athenaQueryExecutionIds = :ids",
                ConditionExpression="attribute_exists(queryKey) AND #s = :q",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={":ids": started, ":q": STATUS_QUEUED})
        except _AWS_ERRORS as error:
            logger.warning("The execution ids could not be stored", extra={"errorCode": _code(error)})
            raise slots.SlotsUnavailable("idsStore") from error
    except UpstreamUnavailable as error:
        if str(error) != "startUncertain":
            _abandon(query_id, lease, started)
        raise
    except BaseException:
        # Whatever ended the start (a refusal, a fault, the time budget), nothing it took is left held.
        _abandon(query_id, lease, started)
        raise
    logger.info("A query was started", extra={
        "queryId": query_id, "sqlSha256": compiled.sql_sha256, "mode": request.mode,
        "scopeClass": scope_result.scope_class, "chunkCount": len(compiled.chunks),
        "assetCount": scope_result.asset_count})
    return success(body=_start_body(query_id, STATUS_QUEUED, catalog_status, warnings, response_extra))


def _start_body(query_id: str, status: str, catalog_status: Optional[str], warnings: List[str],
                extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    body: Dict[str, Any] = {"queryId": query_id, "status": status, "warnings": list(warnings)}
    if catalog_status is not None:
        body["catalogStatus"] = catalog_status
    body.update(extra or {})
    return body


# A logical-table union's refusal details (the reason a table does not join, the summary limit and the assets in
# scope). The function answers them beside message and code; the query kind passes them on as the job refusal's
# ``details`` (core Jobs contract item 37).
UNION_REFUSAL_FIELDS = ("reason", "maxAssetsPerSummary", "assetsInScope")

# The counts a logical-table union stores on its record and every status read returns (counts, never identities).
UNION_COUNT_FIELDS = ("assetsIncluded", "assetsReadable", "assetsExcluded")


def _union_counts(record: Dict[str, Any]) -> Dict[str, Any]:
    counts: Dict[str, Any] = {}
    for name in ("assetsIncluded", "assetsReadable"):
        if record.get(name) is not None:
            counts[name] = _number(record[name])
    excluded = record.get("assetsExcluded")
    if isinstance(excluded, dict):
        counts["assetsExcluded"] = {str(key): _number(value) for key, value in excluded.items()}
    return counts


def _start_asset_query(event: Dict[str, Any], claims_and_roles: Dict[str, Any], database_id: str, asset_id: str,
                       deadline: _Deadline, query_id: str) -> APIGatewayProxyResponseV2:
    request, warnings = parse_query_body(event.get("body"), bool(event.get("isBase64Encoded")))
    row, refusal = _read_asset(event, claims_and_roles, database_id, asset_id, "GET")
    if refusal:
        return refusal
    if not has_data_catalog_capability(row):
        return _not_enabled(event)
    # The download rule: a query returns file content, so it is refused for an asset the download routes refuse.
    if not is_distributable(row):
        raise VAMSGeneralErrorResponse(MSG_ASSET_NOT_DISTRIBUTABLE)
    if "#" in database_id or "#" in asset_id:
        # A legacy id that holds "#" cannot be keyed (the catalog's keys never carry one) and is never catalogued:
        # the pipeline gate refuses it the same way.
        return _not_enabled(event)
    now = _now_epoch()
    state_record = get_catalog_asset_record(catalog_state_table, database_id, asset_id)
    catalog_status, _reason = derive_catalog_status(state_record, True, now)
    if catalog_status == STATUS_DEREGISTERED:
        return _not_enabled(event)
    if catalog_status == STATUS_BUILDING:
        warnings = warnings + [CATALOG_BUILDING_WARNING]
    # OD-7 (a): the read of the quarantine state is the page filter's own, one batch read that fails closed (503),
    # and the refusal has its own text. A no-op while the block is off.
    if quarantined_among(database_id, [asset_id]):
        raise QuarantineBlockedResponse(database_id, asset_id, QUARANTINE_QUERY_BLOCK_MESSAGE)
    # After Tier 2 and the quarantine check, before a table is resolved, a query compiled or a slot taken: a
    # registration that is not connected answers the core 409 and leaves nothing behind.
    details = asset_bucket_details(row, buckets_table=buckets_table)
    scope_result = build_asset_scope(database_id, asset_id, generation=_generation(state_record))
    deadline.check()
    table = _resolve_asset_table(database_id, asset_id, scope_result.scope.asset_key, request.table, row, details)
    if table.source != ABSENT_SOURCE and _nested_locations_of(row, details["bucketName"]):
        # A table that reads a folder in place reads every object under it, those of an asset nested in this one
        # included, and the compiled scope has no way to leave a prefix out. Refused before a slot is taken.
        raise _NestedAssetLocation()
    compiled = compile_query(request, table, scope_result.scope, reuse_max_age_minutes=RESULT_REUSE_MAX_AGE_MINUTES)
    warnings = _dedupe(warnings + list(scope_result.warnings) + list(compiled.warnings))
    return _launch(
        claims_and_roles, database_id=database_id, asset_id=asset_id, request=request, compiled=compiled,
        scope_result=scope_result, warnings=warnings, generation=_generation(state_record),
        catalog_status=catalog_status, deadline=deadline, grants=_asset_grants(row, details, table),
        query_id=query_id)


def _generation(state_record: Optional[Dict[str, Any]]) -> Optional[int]:
    value = (state_record or {}).get("generation")
    return int(value) if isinstance(value, (int, Decimal)) and not isinstance(value, bool) else None


def _empty_query(claims_and_roles: Dict[str, Any], database_id: str, request: DataCatalogQueryRequestModel,
                 compiled: CompiledQuery, scope_result: ScopeResult, warnings: List[str],
                 query_id: str, record_extra: Optional[Dict[str, Any]] = None,
                 response_extra: Optional[Dict[str, Any]] = None) -> APIGatewayProxyResponseV2:
    """A database query whose caller may read no catalogued asset: answered as a finished query with no rows, so a
    client polls and reads it like any other. No slot, no Athena call and no scan are involved."""
    user_id = claims_and_roles["tokens"][0]
    now = _now_epoch()
    record = _query_record(query_id, user_id, now, database_id=database_id, asset_id=None, request=request,
                           compiled=compiled, scope_result=scope_result, lease=None, warnings=warnings,
                           generation=None, record_extra=record_extra)
    record.update({"status": STATUS_SUCCEEDED, "chunkCount": 0, "completedAt": iso_at(now),
                   "completedAtEpoch": int(now), "dataScannedInBytes": 0, "chunkOutputRows": []})
    try:
        query_table.put_item(Item=record, ConditionExpression="attribute_not_exists(queryKey)")
    except _AWS_ERRORS as error:
        logger.warning("The query record could not be written", extra={"errorCode": _code(error)})
        raise slots.SlotsUnavailable("queryPut") from error
    return success(body=_start_body(query_id, STATUS_SUCCEEDED, None, warnings, response_extra))


# --------------------------------------------------------------------------------------------------------------
# A database query over a logical table (one table name across every readable asset that holds it)
# --------------------------------------------------------------------------------------------------------------

# Optional attributes of a ``TABLE#`` row: the first and last time (ns) of the table's rows, which a logical-table
# union uses to leave out assets outside a ``timeRange``.
TABLE_TIME_FIRST_ATTRIBUTE = "timeFirstNs"
TABLE_TIME_LAST_ATTRIBUTE = "timeLastNs"
TABLE_TIME_COLUMN_ATTRIBUTE = "timeColumn"


def _table_rows_of(database_id: str, logical_table: str, asset_ids: Sequence[str]) -> Dict[str, Dict[str, Any]]:
    """The ``TABLE#`` row of the logical table for each asset id that has one, by asset id. One batch read of the
    catalog state table; a key the read left unresolved is a 503, never read as "no such table"."""
    by_partition = {partition_key(database_id, asset_id): asset_id for asset_id in asset_ids}
    keys = [catalog_state_key(database_id, asset_id, table_record_key(logical_table)) for asset_id in asset_ids]
    try:
        rows, unresolved = batch_get_items(dynamodb, catalog_state_table.name, keys)
    except _AWS_ERRORS as error:
        logger.warning("The table records could not be read", extra={"errorCode": _code(error)})
        raise slots.SlotsUnavailable("tableRead") from error
    if unresolved:
        logger.warning("Table records left unresolved", extra={"unresolvedCount": len(unresolved)})
        raise slots.SlotsUnavailable("tableRead")
    found: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        asset_id = by_partition.get(row.get(STATE_PARTITION_ATTRIBUTE))
        if asset_id is not None:
            found[asset_id] = row
    return found


def _time_span(row: Optional[Dict[str, Any]], column: Optional[str]) -> Optional[Tuple[int, int]]:
    """``[first, last]`` nanoseconds a ``TABLE#`` row records for its table's rows in ``column``, or ``None`` (older
    rows, a table without a time column, or a span over another column: such an asset is never pruned)."""
    if not row or column is None or row.get(TABLE_TIME_COLUMN_ATTRIBUTE) != column:
        return None
    first, last = row.get(TABLE_TIME_FIRST_ATTRIBUTE), row.get(TABLE_TIME_LAST_ATTRIBUTE)
    if any(isinstance(value, bool) or not isinstance(value, (int, Decimal)) for value in (first, last)):
        return None
    first, last = int(first), int(last)
    return (first, last) if first <= last else None


def _asset_names(database_id: str, asset_ids: Sequence[str]) -> Dict[str, str]:
    """The ``assetName`` of each asset id on a results page (one batch read; ids only of rows the page filter kept).
    A name that cannot be read is left out, and the row then carries ``null``."""
    keys = [{"databaseId": database_id, "assetId": asset_id} for asset_id in dict.fromkeys(asset_ids)]
    if not keys:
        return {}
    try:
        rows, _unresolved = batch_get_items(dynamodb, _ASSET_TABLE_NAME, keys)
    except _AWS_ERRORS as error:
        logger.warning("Asset names could not be read", extra={"errorCode": _code(error)})
        raise UpstreamUnavailable("asset") from error
    return {row["assetId"]: row["assetName"] for row in rows
            if isinstance(row, dict) and isinstance(row.get("assetId"), str) and isinstance(row.get("assetName"), str)}


def _union_schema_of(logical_table: str):
    def schema_of(asset: UnionAsset):
        try:
            resolved = _resolve_glue(logical_table, asset.glue_table, asset.source or ABSENT_SOURCE,
                                     f"a_{asset.asset_key}_{logical_table}", frozenset())
        except DataCatalogQueryInvalid as error:
            if str(error) == UNKNOWN_TABLE_MESSAGE:
                return None
            raise
        return resolved.columns

    return schema_of


def _empty_union_compiled(request: DataCatalogQueryRequestModel) -> CompiledQuery:
    """The compiled shape of a union query that has no asset to read: the column names the request asks for (the
    types are unknown without a table), no statement. Never run."""
    columns: List[Dict[str, str]] = []
    if request.mode == "files":
        columns = [{"name": name, "type": "string"} for name in
                   ("database_id", "asset_id", "relative_key", "version_id")]
    else:
        for item in request.select or []:
            name = getattr(item, "as_", None) or (item.ref.path() if getattr(item, "ref", None) is not None
                                                  else "count")
            columns.append({"name": name, "type": "string"})
        if request.mode == "rows" and all(column["name"] != "asset_id" for column in columns):
            columns.append({"name": "asset_id", "type": "string"})
    return CompiledQuery(chunks=(), columns=tuple(columns), hidden={}, aliases=(), warnings=(), reuse_eligible=False,
                         sql_sha256=hashlib.sha256(b"empty-union").hexdigest(), limit=request.limit,
                         mode=request.mode)


def union_aggregate_refusal_body(refusal: DataCatalogUnionAggregateTooLarge) -> Dict[str, Any]:
    """The 400 of a summary across assets above the one-statement limit: the usual code, a message that says how to
    narrow it, and the two numbers (the limit, and how many readable assets in the range hold the table)."""
    return {
        "message": (f"A summary across assets reads at most {refusal.max_assets} assets, and "
                    f"{refusal.assets_in_scope} readable assets hold this table in the query's range. Use a shorter "
                    "time range on log_time_ns or publish_time_ns, or filter on asset_id."),
        "code": ERROR_CODE_DATA_CATALOG_SCOPE_TOO_LARGE,
        "maxAssetsPerSummary": refusal.max_assets,
        "assetsInScope": refusal.assets_in_scope,
    }


def _start_union_query(event: Dict[str, Any], claims_and_roles: Dict[str, Any], database_id: str,
                       request: DataCatalogQueryRequestModel, warnings: List[str],
                       deadline: _Deadline, query_id: str) -> APIGatewayProxyResponseV2:
    """The database query over a logical table. The caller's readable assets come from the same scope builder as
    every database query (Tier 2 per asset, quarantine, archive, capability), then each asset's table is looked up
    and the compiler writes one branch per asset. Every results page still passes ``authorize_page``."""
    scope_result = build_database_scope(
        claims_and_roles, database_id, request.mode, max_assets=MAX_ASSETS_PER_DATABASE_QUERY,
        catalog_table=catalog_state_table, asset_table_name=_ASSET_TABLE_NAME, dynamodb=dynamodb,
        require_explicit=True)
    deadline.check()

    if scope_result.scope is None:
        compiled = _empty_union_compiled(request)
        extra = {"assetNameColumn": True, "union": True} if request.mode == "rows" else {"union": True}
        response = {"assetsIncluded": 0, "assetsReadable": 0, "assetsExcluded": {}}
        return _empty_query(claims_and_roles, database_id, request, compiled, scope_result,
                            _dedupe(warnings + list(scope_result.warnings)), query_id,
                            record_extra={**extra, **response}, response_extra=response)

    rows = _table_rows_of(database_id, request.table, scope_result.asset_ids)
    bounds = time_range_bounds(request)
    time_column = bounds[0] if bounds is not None else None
    assets = []
    for asset_id in scope_result.asset_ids:
        row = rows.get(asset_id)
        glue_table = row.get("glueTableName") if row else None
        assets.append(UnionAsset(
            asset_id=asset_id, asset_key=asset_key(database_id, asset_id),
            glue_table=glue_table if isinstance(glue_table, str) else None,
            source=str(row.get("source") or ABSENT_SOURCE) if row else None,
            columns_hash=row.get("columnsHash") if row and isinstance(row.get("columnsHash"), str) else None,
            time_span=_time_span(row, time_column)))
    plan = plan_union(request, assets, database_id=database_id, glue_database=_env("ASSET_DATA_CATALOG_GLUE_DATABASE"),
                      logical_name=request.table, schema_of=_union_schema_of(request.table))
    deadline.check()
    extra = {"assetNameColumn": True, "union": True} if request.mode == "rows" else {"union": True}
    counts = {"assetsIncluded": plan.included, "assetsReadable": plan.readable, "assetsExcluded": {key: int(value) for key, value in
                                                                  plan.excluded.items() if value}}
    if plan.table is None:
        if plan.readable and plan.excluded.get(REASON_SOURCE, 0) == plan.readable:
            # Readable assets hold the table, and every one of them reads its files in place: say so.
            raise _TableNotJoinable()
        # No readable asset holds a table of this name that the union can read: indistinguishable from an unknown
        # table, the same answer a per-asset query gives.
        raise _unknown_table()
    narrowed = CompileScope(kind="database", db_key=db_key(database_id), asset_keys=tuple(sorted(plan.included_keys)))
    compiled = compile_query(request, plan.table, narrowed, reuse_max_age_minutes=0)
    scope_result = dataclasses.replace(scope_result, scope=narrowed, asset_count=plan.included,
                                       scope_digest=scope_digest(narrowed))
    warnings = _dedupe(warnings + list(scope_result.warnings) + list(plan.warnings) + list(compiled.warnings))
    grants = None
    if SCOPED_CREDENTIALS_ON:
        branches = tuple(plan.table.union or ())
        coarse = tuple(creds.coarse_catalog_grants(_bucket_names(scope_result.bucket_ids), request.table))
        exact = _exact_database_grants(database_id, [branch.asset_id for branch in branches], request.table)
        branch_tables = tuple(branch.glue_table for branch in branches)
        grants = _Grants(exact, coarse, branch_tables, (f"a_*_{request.table}",))
    return _launch(claims_and_roles, database_id=database_id, asset_id=None, request=request, compiled=compiled,
                   scope_result=scope_result, warnings=warnings, generation=None, catalog_status=None,
                   deadline=deadline, query_id=query_id, record_extra={**extra, **counts},
                   response_extra=counts, grants=grants)


def _early_concurrency_refusal(claims_and_roles: Dict[str, Any], deadline: _Deadline
                               ) -> Optional[APIGatewayProxyResponseV2]:
    """The 429 for a user whose queries still hold every one of their slots, or ``None`` (the start goes on and
    its own slot check decides). Slots of queries Athena has finished are freed first, as the start does. A read
    that fails answers ``None``: this check never turns a working start into an error."""
    user_id = claims_and_roles["tokens"][0]
    try:
        owners = slots.read_user_slot_owners(query_table, user_id, MAX_CONCURRENT_QUERIES_PER_USER)
        if len(owners) < MAX_CONCURRENT_QUERIES_PER_USER:
            return None
        if _reconcile_user_slots(user_id, _now_epoch(), deadline) > 0:
            return None
        owners = slots.read_user_slot_owners(query_table, user_id, MAX_CONCURRENT_QUERIES_PER_USER)
    except (*_AWS_ERRORS, slots.SlotsUnavailable, UpstreamUnavailable):
        return None
    return _concurrency_refusal() if len(owners) >= MAX_CONCURRENT_QUERIES_PER_USER else None


def _start_database_query(event: Dict[str, Any], claims_and_roles: Dict[str, Any], database_id: str,
                          deadline: _Deadline, query_id: str) -> APIGatewayProxyResponseV2:
    request, warnings = parse_query_body(event.get("body"), bool(event.get("isBase64Encoded")))
    # A user already at the concurrency cap is refused here, before the scope of a large database is enumerated
    # or a union of many assets is planned (seconds for about a thousand assets). The same check as the start's own.
    early = _early_concurrency_refusal(claims_and_roles, deadline)
    if early is not None:
        return early
    if request.table != FILE_INDEX_TABLE:
        return _start_union_query(event, claims_and_roles, database_id, request, warnings, deadline, query_id)
    scope_result = build_database_scope(
        claims_and_roles, database_id, request.mode, max_assets=MAX_ASSETS_PER_DATABASE_QUERY,
        catalog_table=catalog_state_table, asset_table_name=_ASSET_TABLE_NAME, dynamodb=dynamodb)
    deadline.check()
    table = _resolve_glue(FILE_INDEX_TABLE, FILE_INDEX_TABLE, ABSENT_SOURCE, FILE_INDEX_TABLE, frozenset())
    if scope_result.scope is None:
        # Nothing is readable: the compiler validates the request against a placeholder key that is never run.
        placeholder = CompileScope(kind="database", db_key=db_key(database_id),
                                   asset_keys=(EMPTY_SCOPE_PLACEHOLDER_KEY,))
        compiled = compile_query(request, table, placeholder, reuse_max_age_minutes=0)
        warnings = _dedupe(warnings + list(scope_result.warnings) + list(compiled.warnings))
        return _empty_query(claims_and_roles, database_id, request, compiled, scope_result, warnings, query_id)
    compiled = compile_query(request, table, scope_result.scope, reuse_max_age_minutes=RESULT_REUSE_MAX_AGE_MINUTES)
    warnings = _dedupe(warnings + list(scope_result.warnings) + list(compiled.warnings))
    grants = None
    if SCOPED_CREDENTIALS_ON:
        coarse = tuple(creds.coarse_catalog_grants(_bucket_names(scope_result.bucket_ids)))
        exact = _exact_database_grants(database_id, scope_result.asset_ids, None)
        grants = _Grants(exact, coarse, (FILE_INDEX_TABLE,), (FILE_INDEX_TABLE,))
    return _launch(claims_and_roles, database_id=database_id, asset_id=None, request=request, compiled=compiled,
                   scope_result=scope_result, warnings=warnings, generation=None, catalog_status=None,
                   deadline=deadline, query_id=query_id, grants=grants)


# --------------------------------------------------------------------------------------------------------------
# Status and cancel (the job's reconcile and cancel) and the owned record of the results routes
# --------------------------------------------------------------------------------------------------------------

def _query_not_found(event: Dict[str, Any]) -> APIGatewayProxyResponseV2:
    return general_error(status_code=404, body=dict(QUERY_NOT_FOUND_BODY), event=event)


def _owned_record(event: Dict[str, Any], claims_and_roles: Dict[str, Any], query_id: str
                  ) -> Tuple[Optional[Dict[str, Any]], Optional[APIGatewayProxyResponseV2]]:
    """The caller's own, live query record after Tier 2 on its stored scope. An unknown, expired or foreign id
    answers one 404; a scope the caller may no longer read answers the generic 403."""
    if not is_valid_job_id(query_id):
        return None, _query_not_found(event)
    record = _get_query_record(query_id)
    if (record is None or record.get("createdBy") != claims_and_roles["tokens"][0]
            or _number(record.get("expiresAt")) <= _now_epoch()):
        return None, _query_not_found(event)
    if recheck_stored_scope(record, claims_and_roles, asset_table=asset_table) is None:
        return None, authorization_error(event=event)
    return record, None


def _status_message(record: Dict[str, Any]) -> Optional[str]:
    status = record.get("status")
    if status == STATUS_FAILED:
        return DATA_CATALOG_ERROR_MESSAGES.get(record.get("errorCode") or "", DATA_CATALOG_QUERY_FAILED_MESSAGE)
    if status == STATUS_CANCELLED and record.get("cancelReason") == CANCEL_BY_RUNTIME:
        return DATA_CATALOG_RUNTIME_CAP_MESSAGE
    return None


def _status_body(record: Dict[str, Any]) -> Dict[str, Any]:
    terminal = record.get("status") in ATHENA_TERMINAL_STATES
    body = DataCatalogQueryStatusResponseModel(
        queryId=record["queryId"], status=record["status"],
        scope=DataCatalogQueryScopeModel(databaseId=record["databaseId"], assetId=record.get("assetId"),
                                         assetCount=_number(record.get("assetCount"))),
        mode=record["mode"],
        dataScannedInBytes=_number(record.get("dataScannedInBytes")) if terminal else None,
        code=record.get("errorCode") if record.get("status") == STATUS_FAILED else None,
        message=_status_message(record), createdAt=record.get("createdAt"),
        completedAt=record.get("completedAt") if terminal else None)
    answer = body.dict()
    answer["warnings"] = [str(item) for item in (record.get("warnings") or [])]
    if record.get("status") == STATUS_CANCELLED and record.get("cancelReason"):
        answer["cancelReason"] = record["cancelReason"]
    answer.update(_union_counts(record))
    return answer


# The job kind's id (``dataCatalogQueryJobKind.KIND_ID``; a test keeps the two equal).
QUERY_JOB_KIND = "addon.assetDataCatalog.query"


def _job_row(call: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The job's own row for this call, or ``None`` when it is missing, is not a query job, or names another scope
    or owner than the call. The owner is always read from the row."""
    job_id = call.get("jobId")
    if not is_valid_job_id(job_id):
        return None
    row = JobStore(jobs_table).get(job_id, consistent=True)
    if (not row or row.get("kind") != QUERY_JOB_KIND or not isinstance(row.get("ownerUserId"), str)
            or not row["ownerUserId"] or row.get("databaseId") != call.get("databaseId")
            or row.get("assetId") != call.get("assetId") or call.get("ownerUserId") != row["ownerUserId"]):
        return None
    return row


def _job_record(event: Dict[str, Any], call: Dict[str, Any]
                ) -> Tuple[Optional[Dict[str, Any]], Optional[APIGatewayProxyResponseV2]]:
    """The query record of a status or cancel call: the job's own record, created by the job's owner and not expired.
    The framework decided the caller (the owner, with read access to the asset or database); anything else is the
    404 of an unknown query."""
    query_id = call.get("jobId")
    job = _job_row(call)
    if job is None:
        return None, _query_not_found(event)
    record = _get_query_record(query_id)
    if (record is None or record.get("createdBy") != job["ownerUserId"]
            or record.get("databaseId") != call.get("databaseId")
            or record.get("assetId") != call.get("assetId")
            or _number(record.get("expiresAt")) <= _now_epoch()):
        return None, _query_not_found(event)
    return record, None


def _status_call(event: Dict[str, Any], call: Dict[str, Any], deadline: _Deadline) -> APIGatewayProxyResponseV2:
    record, refusal = _job_record(event, call)
    if refusal:
        return refusal
    return success(body=_status_body(_observe(record, None, deadline)))


def _cancel_call(event: Dict[str, Any], call: Dict[str, Any], deadline: _Deadline) -> APIGatewayProxyResponseV2:
    record, refusal = _job_record(event, call)
    if refusal:
        return refusal
    observed = _observe(record, CANCEL_BY_USER, deadline)
    return success(body={"queryId": observed["queryId"], "status": observed["status"]})


def _owner_roles(owner: str) -> List[str]:
    """The role names assigned to ``owner`` in the user roles table (one partition Query, paged to the end), as the
    authorizer reads them. Those modules cannot be imported here (the authorizer's module needs its own layer)."""
    names: List[str] = []
    kwargs: Dict[str, Any] = {"KeyConditionExpression": Key("userId").eq(normalize_userid(owner))}
    while True:
        response = user_roles_table.query(**kwargs)
        names.extend(str(item["roleName"]) for item in response.get("Items", []) if item.get("roleName"))
        if "LastEvaluatedKey" not in response:
            return names
        kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]


def _launch_identity(call: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The claims of a launch: the payload's session claims, held to the job's own row and the roles table.
    ``None`` (the generic refusal) when the row does not vouch for the call (``_job_row``) or when the payload's
    first token is not the row's owner. The roles are the payload's INTERSECTED with the owner's roles in the user
    roles table, so a forged payload never adds a role the owner lacks and an API-key session keeps the narrower
    roles of its key. An empty result is passed on as an empty list, not refused: the enforcer reads the owner's
    roles from the table itself and grants the configured default role only to an owner with no assignments (and
    applies its MFA check), exactly as for a direct API call, so the payload's roles never grant anything. The other
    session attributes (MFA, auth method, API key id, external attributes) pass through as the authorizer set
    them."""
    row = _job_row(call)
    if row is None:
        return None
    owner = row["ownerUserId"]
    claims = call.get("claims")
    tokens = claims.get("tokens") if isinstance(claims, dict) else None
    if not isinstance(tokens, list) or not tokens or tokens[0] != owner:
        return None
    asked = claims.get("roles")
    held = set(_owner_roles(owner)) if isinstance(asked, list) and asked else set()
    roles = [name for name in (asked if isinstance(asked, list) else []) if isinstance(name, str) and name in held]
    return {**claims, "tokens": [owner], "roles": roles}


def _launch_call(event: Dict[str, Any], call: Dict[str, Any], deadline: _Deadline) -> APIGatewayProxyResponseV2:
    """The job's launch: the query start on the job's scope, as the job's owner. The owner comes from the job row and
    the roles are held to the user roles table (see ``_launch_identity``); Tier 1 was
    the core ``POST /jobs`` route. A record that exists (a repeated launch) answers that query and starts nothing;
    a record of another user is 409."""
    claims = _launch_identity(call)
    if claims is None:
        return authorization_error(event=event)
    owner = claims["tokens"][0]
    query_id = call.get("jobId")
    database_id, asset_id = call.get("databaseId"), call.get("assetId")
    checks = {"databaseId": {"value": database_id, "validator": "ID"}}
    if asset_id is not None:
        checks["assetId"] = {"value": asset_id, "validator": "ASSET_ID"}
    valid, message = validate(checks)
    if not valid:
        return validation_error(body={"message": message}, event=event)
    existing = _get_query_record(query_id)
    if existing is not None:
        if existing.get("createdBy") != owner:
            return general_error(status_code=409, body={"message": "The job id is in use"}, event=event)
        return success(body=_start_body(query_id, str(existing.get("status")), None,
                                        [str(w) for w in (existing.get("warnings") or [])]))
    if asset_id is not None:
        return _start_asset_query(event, claims, database_id, asset_id, deadline, query_id)
    return _start_database_query(event, claims, database_id, deadline, query_id)


JOB_KIND_CALL_KEY = "jobKindCall"
_JOB_KIND_OPS = {"launch": _launch_call, "status": _status_call, "cancel": _cancel_call}


def _is_job_kind_call(event: Any) -> bool:
    return (isinstance(event, dict) and "requestContext" not in event
            and isinstance(event.get(JOB_KIND_CALL_KEY), dict))


def _envelope(response: APIGatewayProxyResponseV2) -> Dict[str, Any]:
    """A route-shaped answer as the job kind reads it: the body of a success, or the refusal's status, message, code
    and retry hint. No AWS text ever reaches a body, so none reaches the refusal."""
    try:
        body = json.loads(response.get("body") or "{}")
    except ValueError:
        body = {}
    status = int(response.get("statusCode") or 500)
    if status == 200:
        return {"ok": body if isinstance(body, dict) else {}}
    refusal: Dict[str, Any] = {"statusCode": status,
                               "message": body.get("message") if isinstance(body.get("message"), str)
                               else "Internal Server Error"}
    for name in ("code", "retryAfterSeconds", *UNION_REFUSAL_FIELDS):
        if isinstance(body, dict) and body.get(name) is not None:
            refusal[name] = body[name]
    return {"refusal": refusal}


def _job_kind_call(call: Dict[str, Any], deadline: _Deadline) -> Dict[str, Any]:
    operation = _JOB_KIND_OPS.get(call.get("op"))
    if operation is None:
        return {"refusal": {"statusCode": 400, "message": "Unknown job kind call"}}
    # The parsers read a body: the query is the job's params, serialized as the start routes received it.
    event: Dict[str, Any] = {"body": json.dumps(call.get("query") or {})}
    return _envelope(_guarded(event, lambda: operation(event, call, deadline)))


# --------------------------------------------------------------------------------------------------------------
# Results and file resolution
# --------------------------------------------------------------------------------------------------------------

MAX_RESOLVE_BODY_BYTES = 8192


def _refuse_json_constant(constant: str) -> Any:
    raise ValueError(constant)


def _parse_results_request(event: Dict[str, Any]) -> DataCatalogQueryResultsRequestModel:
    try:
        return DataCatalogQueryResultsRequestModel.parse_obj(event.get("queryStringParameters") or {})
    except ValidationError as exc:
        raise DataCatalogQueryBodyError(format_validation_error(exc)) from None


def _parse_resolve_request(event: Dict[str, Any]) -> DataCatalogResolveRequestModel:
    body = event.get("body")
    body = body if body is not None else ""
    if event.get("isBase64Encoded"):
        try:
            body = base64.b64decode(body, validate=True).decode("utf-8")
        except (binascii.Error, ValueError):
            raise DataCatalogQueryBodyError("Request body is not valid base64") from None
    if not isinstance(body, str):
        raise DataCatalogQueryBodyError("Request body must be a JSON object")
    if len(body.encode("utf-8", errors="surrogatepass")) > MAX_RESOLVE_BODY_BYTES:
        raise DataCatalogQueryBodyError(f"Request body exceeds {MAX_RESOLVE_BODY_BYTES} bytes")
    if not body.strip():
        document: Any = {}
    else:
        try:
            document = json.loads(body, parse_constant=_refuse_json_constant)
        except (ValueError, RecursionError):
            raise DataCatalogQueryBodyError("Request body is not valid JSON") from None
    if not isinstance(document, dict):
        raise DataCatalogQueryBodyError("Request body must be a JSON object")
    try:
        return DataCatalogResolveRequestModel.parse_obj(document)
    except ValidationError as exc:
        raise DataCatalogQueryBodyError(format_validation_error(exc)) from None


def _with_row_counts(record: Dict[str, Any], deadline: _Deadline) -> Dict[str, Any]:
    """A finished query's ``chunkOutputRows``. The terminal write does not hold the observation back for them, so a
    record can lack them; the results route then reads them from Athena, inside its budget, and keeps them (a conditional write that
    only fills an absent attribute). Counts that cannot be had leave the record as it is and ``truncated`` is true."""
    if isinstance(record.get("chunkOutputRows"), list):
        return record
    ids = [str(item) for item in (record.get("athenaQueryExecutionIds") or [])]
    absent_query_id = record["queryId"]
    logger.warning("A query's row counts were absent when its results were read",
                   extra={"queryId": absent_query_id, "chunks": len(ids)})
    counts: List[Optional[int]] = []
    for execution_id in ids:
        if deadline.expired():
            break
        counts.append(_output_rows_when_ready(athena, execution_id, deadline))
    if len(counts) != len(ids) or any(count is None for count in counts):
        logger.warning("The row counts of a finished query could not be read", extra={"queryId": absent_query_id})
        return record
    try:
        query_table.update_item(
            Key={"queryKey": slots.query_key(record["queryId"])}, UpdateExpression="SET chunkOutputRows = :rows",
            ConditionExpression="attribute_exists(queryKey) AND attribute_not_exists(chunkOutputRows)",
            ExpressionAttributeValues={":rows": counts})
    except (*_AWS_ERRORS, UpstreamUnavailable) as error:
        logger.info("The row counts were not stored", extra={"errorType": type(error).__name__})
    return {**record, "chunkOutputRows": counts}


def _page_filter(record: Dict[str, Any], claims_and_roles: Dict[str, Any]) -> results.PostFilter:
    """The page filter of the results and resolve routes, on every page: ``authorize_page`` is the one entry point. It re-runs Tier 2 on
    the stored scope, takes the caller's CURRENT class, and for a database scope keeps a row only while its asset is
    live, not archived, capable, allowed and not quarantined. An aggregate over a database carries no asset column,
    so it is returned as computed (its scope was fixed at start)."""

    def run(rows: List[List[Any]]) -> Tuple[List[bool], bool, bool]:
        if record.get("assetId") is None and record.get("mode") == "aggregate":
            return [True] * len(rows), False, False
        candidates = []
        for index, row in enumerate(rows):
            database_id, asset_id = results.row_asset(record, row)
            candidates.append({"database_id": database_id, "asset_id": asset_id, "_i": index})
        page = authorize_page(record, candidates, claims_and_roles, asset_table=asset_table,
                              asset_table_name=_ASSET_TABLE_NAME, dynamodb=dynamodb, strip_hidden=False)
        kept = {row["_i"] for row in page.rows}
        mask = [index in kept for index in range(len(rows))]
        dropped = page.dropped
        if record.get("assetId") is not None and (record.get("hidden") or {}).get("path"):
            # An in-place files query: keep a row only when the asset can name its file, as the resolve route does.
            asset_row = _asset_row_of(record["databaseId"], record["assetId"])
            if not asset_row:
                return [False] * len(rows), True, page.quarantine_dropped
            try:
                registration = _bucket_details_of(asset_row)
            except BucketNotConnectedError:
                registration = None  # results are still served; the rows of such a query name no file
            nested = _nested_locations_of(asset_row, registration["bucketName"]) if registration else None
            by_path = results.in_place_path_mask(record, rows, asset_row, registration, nested)
            # No warning for these drops: a table over another asset's folder must answer exactly as an empty
            # table does, so the page says nothing about files the caller cannot name. Logged, ids and a count only.
            unnamed = sum(1 for keep, ok in zip(mask, by_path) if keep and not ok)
            if unnamed:
                unnamed_query_id = record["queryId"]
                logger.info("Rows of an in-place files query name files the asset cannot name",
                            extra={"queryId": unnamed_query_id, "rows": unnamed})
            mask = [keep and ok for keep, ok in zip(mask, by_path)]
        return mask, dropped, page.quarantine_dropped

    return run


def _aggregate_scope_unchanged(record: Dict[str, Any], claims_and_roles: Dict[str, Any]) -> bool:
    """Whether the caller's scope over the database now is the scope the stored aggregate was computed from."""
    stored = record.get("scopeDigest")
    if not isinstance(stored, str) or not stored:
        return False
    try:
        current = build_database_scope(
            claims_and_roles, record["databaseId"], "aggregate", max_assets=MAX_ASSETS_PER_DATABASE_QUERY,
            catalog_table=catalog_state_table, asset_table_name=_ASSET_TABLE_NAME, dynamodb=dynamodb)
    except (DataCatalogScopeForbidden, DataCatalogScopeTooLarge):
        return False
    return current.scope_digest == stored


def _finished_record(event: Dict[str, Any], claims_and_roles: Dict[str, Any], query_id: str, deadline: _Deadline,
                     *, resolve: bool) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]],
                                                Optional[Dict[str, Any]], Optional[APIGatewayProxyResponseV2]]:
    """The checks the results and resolve routes share, in this order: the caller's own live record, Tier 2 on its stored scope
    (``_owned_record``), the quarantine refusal of an asset scope, for the resolve route on an asset scope the asset's bucket
    registration (the core 409), then the observation of the query and the state checks. Returns the observed record,
    the asset row and the registration (the resolve route on an asset scope only), or a response."""
    record, refusal = _owned_record(event, claims_and_roles, query_id)
    if refusal:
        return None, None, None, refusal
    asset_row: Optional[Dict[str, Any]] = None
    registration: Optional[Dict[str, Any]] = None
    if record.get("assetId") is not None:
        if quarantined_among(record["databaseId"], [record["assetId"]]):
            raise QuarantineBlockedResponse(record["databaseId"], record["assetId"], QUARANTINE_QUERY_BLOCK_MESSAGE)
        if resolve:
            asset_row = _asset_row_of(record["databaseId"], record["assetId"])
            if not asset_row:
                return None, None, None, _query_not_found(event)
            registration = _bucket_details_of(asset_row)
    elif record.get("mode") == "aggregate" and not _aggregate_scope_unchanged(record, claims_and_roles):
        # An aggregate over a database carries no asset column, so no page filter can check the assets behind it.
        # Its scope is computed again for this caller on every read and must equal the one it was computed from;
        # an asset archived, quarantined or no longer readable since the start ends the read (generic 403), and
        # the caller runs the query again.
        return None, None, None, authorization_error(event=event)
    observed = _observe(record, None, deadline)
    if observed.get("status") != STATUS_SUCCEEDED:
        raise DataCatalogQueryBodyError(results.RESULTS_NOT_READY_MESSAGE)
    if resolve and observed.get("mode") != "files":
        raise DataCatalogQueryBodyError(results.RESOLVE_NOT_FILES_MESSAGE)
    return observed, asset_row, registration, None


def _read_page(record: Dict[str, Any], starting_token: Optional[str], page_size: int) -> results.ResultsPage:
    token = (decode_paging_token(starting_token, record["queryId"], _number(record.get("chunkCount")))
             if starting_token is not None else None)
    try:
        return results.read_results_page(athena, record, token, page_size)
    except _AWS_ERRORS as error:
        logger.warning("Athena results could not be read", extra={"errorCode": _code(error)})
        raise UpstreamUnavailable("athena") from error


# An in-place files query over a table registered over another asset's folder returns rows the caller cannot name, so
# its pages come back empty. A page with no rows that still carries a token would tell the caller how many objects
# the folder holds (the token chain is as long as the folder), so the handler keeps reading, inside the request's
# budget, until a page has rows or the chain ends, and answers as an empty table does. Past the bound (or the budget)
# the token is returned as it stands: the caller then learns only that the folder holds more than the bound.
MAX_EMPTY_PAGE_WALKS = 8
EMPTY_PAGE_WALK_MARGIN_SECONDS = 3.5


def _walk_has_room(record: Dict[str, Any], deadline: _Deadline) -> bool:
    """Whether to read one more page on behalf of an empty one: only for an in-place files query over one asset, and
    only while the request's budget leaves room for another Athena read."""
    return (record.get("assetId") is not None and bool((record.get("hidden") or {}).get("path"))
            and deadline.remaining() > EMPTY_PAGE_WALK_MARGIN_SECONDS)


def _results_query(event: Dict[str, Any], claims_and_roles: Dict[str, Any], query_id: str,
                   deadline: _Deadline) -> APIGatewayProxyResponseV2:
    request = _parse_results_request(event)
    record, _asset_row, _registration, refusal = _finished_record(event, claims_and_roles, query_id, deadline,
                                                                  resolve=False)
    if refusal:
        return refusal
    page = _read_page(record, request.startingToken, request.pageSize)
    counted = _with_row_counts(record, deadline)
    page_filter = _page_filter(counted, claims_and_roles)
    names = ((lambda ids: _asset_names(record["databaseId"], ids)) if counted.get("assetNameColumn") else None)
    body = results.results_response(counted, page, post_filter=page_filter, asset_names=names)
    for _ in range(MAX_EMPTY_PAGE_WALKS):
        if body["rows"] or not body["NextToken"] or not _walk_has_room(counted, deadline):
            break
        page = _read_page(counted, body["NextToken"], request.pageSize)
        body = results.results_response(counted, page, post_filter=page_filter, asset_names=names)
    log_action(event, "dataCatalogQueryResultsGet", entity_id=query_id, database_id=record["databaseId"],
               asset_id=record.get("assetId"),
               request_parameters={"queryId": query_id, "pageSize": request.pageSize,
                                   "continued": request.startingToken is not None},
               item_count=len(body["rows"]))
    return success(body=DataCatalogQueryResultsResponseModel(**body).dict())


def _resolve_query(event: Dict[str, Any], claims_and_roles: Dict[str, Any], query_id: str,
                   deadline: _Deadline) -> APIGatewayProxyResponseV2:
    request = _parse_resolve_request(event)
    record, asset_row, registration, refusal = _finished_record(event, claims_and_roles, query_id, deadline,
                                                                resolve=True)
    if refusal:
        return refusal
    page = _read_page(record, request.startingToken, request.pageSize)
    keep = _page_filter(record, claims_and_roles)(page.rows)[0] if page.rows else []
    identity = (record["databaseId"], record.get("assetId"))
    asset_rows = {identity: asset_row} if asset_row is not None else {}
    registrations = {identity: registration} if registration is not None else {}
    nested = _nested_locations_of(asset_row, registration["bucketName"]) if registration is not None else None
    resolved = results.resolve_rows(record, page, keep, asset_rows, registrations, nested)
    body = results.resolve_response(record, page, resolved)
    for _ in range(MAX_EMPTY_PAGE_WALKS):
        if body["files"] or not body["NextToken"] or not _walk_has_room(record, deadline):
            break
        page = _read_page(record, body["NextToken"], request.pageSize)
        keep = _page_filter(record, claims_and_roles)(page.rows)[0] if page.rows else []
        resolved = results.resolve_rows(record, page, keep, asset_rows, registrations, nested)
        body = results.resolve_response(record, page, resolved)
    log_action(event, "dataCatalogQueryResolve", entity_id=query_id, database_id=record["databaseId"],
               asset_id=record.get("assetId"),
               request_parameters={"queryId": query_id, "pageSize": request.pageSize,
                                   "continued": request.startingToken is not None},
               item_count=len(body["files"]))
    return success(body=DataCatalogResolveResponseModel(**body).dict())


# --------------------------------------------------------------------------------------------------------------
# Entrypoint
# --------------------------------------------------------------------------------------------------------------

def _is_reaper_event(event: Any) -> bool:
    return isinstance(event, dict) and "requestContext" not in event and event.get("operation") == "reapQueries"


@audited_handler
def lambda_handler(event: Dict[str, Any], context: LambdaContext) -> APIGatewayProxyResponseV2:
    # The scheduled rule invokes the function with {"operation": "reapQueries"} and no HTTP request: IAM
    # authorizes it, and an API event always carries a requestContext, so a caller cannot reach this branch.
    if _is_reaper_event(event):
        logger.info(event_log_summary(event))
        return reap_queries(_now_epoch())  # type: ignore[return-value]
    if _is_job_kind_call(event):
        # The core jobs service (dataCatalogQueryJobKind.py). Only the op and the job id are logged, never the claims.
        call = event[JOB_KIND_CALL_KEY]
        logger.info("Job kind call", extra={"op": call.get("op"), "jobId": call.get("jobId")})
        deadline = _Deadline(REQUEST_BUDGET_SECONDS)
        with _deadline_scope(deadline):
            return _job_kind_call(call, deadline)  # type: ignore[return-value]
    normalize_event(event)
    logger.info(event_log_summary(event))
    deadline = _Deadline(REQUEST_BUDGET_SECONDS)
    with _deadline_scope(deadline):
        return _handle(event, deadline)


def _handle(event: Dict[str, Any], deadline: _Deadline) -> APIGatewayProxyResponseV2:
    return _guarded(event, lambda: _route(event, deadline))


def _route(event: Dict[str, Any], deadline: _Deadline) -> APIGatewayProxyResponseV2:
    claims_and_roles = request_to_claims(event)
    method_allowed_on_api = False
    # Tier 1 first, as every API handler does: the generic 403 before any other answer, and the enforcer
    # audits the denial. CasbinEnforcer reads tokens[0], so empty tokens never reach it.
    if len(claims_and_roles.get("tokens", [])) > 0:
        if CasbinEnforcer(claims_and_roles).enforceAPI(event):
            method_allowed_on_api = True
    if not method_allowed_on_api:
        return authorization_error(event=event)

    http = event["requestContext"]["http"]
    path, method = http["path"], http["method"]
    path_parameters = event.get("pathParameters") or {}

    if API_ADDON_DATA_CATALOG_QUERY_RESULTS.matches(path) and method == "GET":
        return _results_query(event, claims_and_roles, path_parameters.get("queryId") or "", deadline)
    if API_ADDON_DATA_CATALOG_QUERY_RESOLVE.matches(path) and method == "POST":
        return _resolve_query(event, claims_and_roles, path_parameters.get("queryId") or "", deadline)
    return general_error(status_code=404, body={"message": "Not Found"}, event=event)


def _guarded(event: Dict[str, Any], run: Callable[[], APIGatewayProxyResponseV2]) -> APIGatewayProxyResponseV2:
    """Every answer of a route or a job kind call goes through here: each known refusal has its fixed status and
    caller-safe text; anything else is the generic 500."""
    try:
        return run()
    except ValidationError as error:
        return validation_error(body={"message": validation_error_message(error)}, event=event)
    except QuarantineBlockedResponse as refusal:
        return quarantine_refusal(refusal, event)
    except BucketNotConnectedError as error:
        return bucket_not_connected_error(error, event)
    except results.ResultsUnavailable:
        return _query_not_found(event)  # the results expired from the results bucket
    except DataCatalogQueryBodyError as error:
        return validation_error(body={"message": str(error), "code": ERROR_CODE_DATA_CATALOG_QUERY_INVALID},
                                event=event)
    except DataCatalogUnionAggregateTooLarge as refusal:
        return general_error(status_code=400, body=union_aggregate_refusal_body(refusal), event=event)
    except DataCatalogScopeTooLarge:
        return general_error(
            status_code=400,
            body={"message": DATA_CATALOG_ERROR_MESSAGES[ERROR_CODE_DATA_CATALOG_SCOPE_TOO_LARGE],
                  "code": ERROR_CODE_DATA_CATALOG_SCOPE_TOO_LARGE}, event=event)
    except DataCatalogScopeForbidden:
        return authorization_error(event=event)
    except _NestedAssetLocation:
        return validation_error(
            body={"message": NESTED_ASSET_LOCATION_MESSAGE, "code": ERROR_CODE_DATA_CATALOG_QUERY_INVALID},
            event=event)
    except _TableNotJoinable:
        return validation_error(
            body={"message": TABLE_NOT_JOINABLE_MESSAGE, "code": ERROR_CODE_DATA_CATALOG_QUERY_INVALID,
                  "reason": TABLE_NOT_JOINABLE_REASON}, event=event)
    except _TablesNotRegistered:
        return validation_error(
            body={"message": DATA_CATALOG_ERROR_MESSAGES[ERROR_CODE_DATA_CATALOG_TABLES_NOT_REGISTERED],
                  "code": ERROR_CODE_DATA_CATALOG_TABLES_NOT_REGISTERED}, event=event)
    except _StartRefused:
        return _concurrency_refusal()
    except _StartFailed:
        return internal_error(event=event)
    except (DataCatalogScopeUnavailable, slots.SlotsUnavailable, UpstreamUnavailable, BotoCoreError):
        return service_unavailable(body=dict(SERVICE_UNAVAILABLE_BODY), event=event)
    except DataCatalogCompilerSelfCheckError:
        logger.error("The compiled query did not pass its self-check")
        return internal_error(event=event)
    except DataCatalogCompilerError:
        logger.error("The query could not be compiled for a stored table")
        return internal_error(event=event)
    except VAMSGeneralErrorResponse as error:
        return general_error(status_code=error.status_code, body={"message": error.user_message}, event=event)
    except Exception as error:
        logger.error("Asset Data Catalog query request failed", extra={"errorType": type(error).__name__})
        return internal_error(event=event)
