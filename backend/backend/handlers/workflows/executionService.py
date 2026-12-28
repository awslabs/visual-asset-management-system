#  Copyright 2022 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

import base64
import json
import os
import time
import boto3
import botocore
from botocore.config import Config
from datetime import datetime, timedelta, timezone
from weakref import WeakKeyDictionary
from boto3.dynamodb.conditions import Key, Attr
from aws_lambda_powertools.utilities.typing import LambdaContext
from aws_lambda_powertools.utilities.parser import parse, ValidationError
from common.validators import validate, normalize_iso8601_utc
from common.resourceNames import get_table_name, ResourceKeys
from common.auth.apiEvent import normalize_event
from handlers.auth import request_to_claims
from handlers.authz import CasbinEnforcer
from customLogging.logger import safeLogger
from common.eventLogSummary import event_log_summary
from customLogging.auditLogging import audited_handler, log_action, log_actions
from common.auditSearchText import search_text_parameters
from common.dynamodb import validate_pagination_info, batch_get_items, asset_authorization_object
from common.pagingToken import bind_request, issue_token, read_token
from common.logRedaction import redact_log_text, redact_log_events
from common.workflows import executionRecords as er
from common.workflows import executionOutputs as eo
from common.workflows import executionLocks as el
from common.workflows import executionQueue as eqm
from common.workflows import subExecutionStages as ses
from common.workflows import availableLogs as al
from common.workflows import executionAccess as ea
from common.workflows import executionLogCapture as elc
from common.workflows import executionValidation as validation_rules
from common.workflows import systemPipelines as sp
from common import largeObjectCopy as loc
from common.assetLocations import normalize_location, relative_path_in
from common.apiRoutes import (
    API_WORKFLOW_EXECUTION_DETAILS,
    API_WORKFLOW_EXECUTION_DETAILS_METADATA,
    API_WORKFLOW_EXECUTION_DETAILS_FILES,
    API_WORKFLOW_EXECUTION_DETAILS_RESULTS,
    API_WORKFLOW_EXECUTION_LOGS,
    API_WORKFLOW_EXECUTION_RERUN,
    API_WORKFLOW_EXECUTION_PERMANENT,
    API_WORKFLOW_EXECUTIONS_GLOBAL, API_WORKFLOW_EXECUTIONS_QUEUE,
)
from models.common import (
    APIGatewayProxyResponseV2,
    commonHeaders,
    internal_error,
    success,
    validation_error,
    authorization_error,
    service_unavailable,
    general_error,
    VAMSGeneralErrorResponse,
    _json_default
)
from models.executions import (
    ExecutionSkipDetailsModel,
    parse_list_status_filter,
    DetailMetadataPageRequestModel,
    DetailFilesPageRequestModel,
    ExecutionResultsPageRequestModel,
    DETAIL_FILE_COLLECTION_INPUT,
    DETAIL_FILE_COLLECTION_OUTPUT,
    ListExecutionsRequestModel,
    RerunExecutionRequestModel,
    PermanentDeleteRequestModel,
    TRIGGER_TYPE_TO_STORED,
)
from common.constants import SYSTEM_USER_ID

logger = safeLogger(service="ExecutionService")

# This module is deployed as four functions, each on a role holding only the calls its routes make:
# the execution service (the asset and global lists, abort, abort by group and re-run), the details
# function (the details view and its paged metadata, files and results), the logs function (the logs
# view) and the permanent-delete function, the only one granted to delete execution rows.
# EXECUTION_SERVICE_ROUTES names the set a function serves; a route outside it answers 404 before any
# read. Unset serves every route (unit tests, local runs); any other value serves none.
EXECUTION_SERVICE_ROUTES_ENV = "EXECUTION_SERVICE_ROUTES"
ROUTE_SET_SERVICE = "service"
ROUTE_SET_DETAILS = "details"
ROUTE_SET_LOGS = "logs"
ROUTE_SET_PERMANENT_DELETE = "permanentDelete"
ROUTE_SETS = (ROUTE_SET_SERVICE, ROUTE_SET_DETAILS, ROUTE_SET_LOGS, ROUTE_SET_PERMANENT_DELETE)

# Claims/roles for the current request (set per-invocation in lambda_handler).
claims_and_roles = {}


def _stored_trigger_type(value) -> str:
    """The triggerType filter in its stored spelling: 'manual' and 'fileUpload' map to 'Manual'
    and 'File-Upload'; any other value (a system trigger value included, whose request and stored
    spellings are the same) is compared as given."""
    value = (value or "").strip()
    return TRIGGER_TYPE_TO_STORED.get(value, value)

# Partition-key suffix an archived asset's row is moved under (assetService.archive_asset). Archiving
# is reversible, so an archived asset is still authorized on its own row rather than on its database.
ARCHIVED_DATABASE_SUFFIX = ea.ARCHIVED_DATABASE_SUFFIX

# Per-request memo of asset rows keyed by (databaseId, assetId), reset at each invocation. The global
# execution list authorizes every row against its input/output assets; many executions reference the
# same few assets, so caching collapses the repeated get_asset_details reads within one list request.
_asset_details_cache = {}

# Per-request memo of DescribeStateMachine results keyed by state machine ARN, reset at each
# invocation like the asset memo. The details and logs views ask each registered sub-state-machine for
# its log destination and its definition, and a multi-step workflow registers the same machine several
# times; a machine that cannot be described is asked about once per request, not once per step.
_state_machine_describe_cache = {}

# Per-request memo of DescribeJobs results keyed by Batch job id, reset with the memo above. The
# pipeline state machines discard the SubmitJob result, so a Batch stage's container log stream is
# resolved through DescribeJobs on the job id its TaskSubmitted event recorded; one step's details and
# logs views may ask about the same job several times within a request.
_batch_job_describe_cache = {}

# Per-request memos of Deadline Cloud GetJob and ListSessions results keyed by (farmId, queueId,
# jobId), reset with the memos above. The details view summarises a registered farm job from GetJob;
# the logs view reads its session log streams, named by ListSessions; a job registered twice or read
# under two views is asked about once per request.
_deadline_job_cache = {}
_deadline_sessions_cache = {}

# Per-request memo of SageMaker DescribeTrainingJob / DescribePipelineExecution results keyed by the
# registered ARN, reset with the memos above. Only the summary fields are kept.
_sagemaker_describe_cache = {}

# Memo of Casbin decisions, held per ENFORCER rather than in one module-level dict. A list request
# evaluates the same rule over the same few entities once per ROW, so the memo collapses that to one
# evaluation per distinct entity.
#
# Scoping it to the enforcer is what makes the memo structurally incapable of crossing identities. An
# enforcer is constructed per request — one per page on the list paths, one per call on the
# single-execution paths — and carries the caller's policy snapshot, so a decision can only ever be
# reused by the very enforcer that computed it. A plain module-level dict is instead only as safe as
# every present and future caller remembering to clear it: one missed clear answers one caller's
# request with another caller's decisions, which on an authorization path is a fail-open.
#
# Weak keys let an entry go when its enforcer is collected. Keying on id(enforcer) would NOT be
# equivalent: CPython reuses id() values once an object is freed, so a new enforcer with different
# permissions could inherit a freed one's cached allows — an invisible fail-open rather than a
# test-visible one.
_authz_decision_cache = WeakKeyDictionary()

# Memo of workflow definition rows read for authorization, keyed by (databaseId, workflowId) and held
# per ENFORCER for the same reason the decision memo is: the row supplies the ABAC-visible workflow
# attributes, and an enforcer is built per request, so a row cannot decide a later request's check.
_workflow_definition_cache = WeakKeyDictionary()


def _claims_identity_key(claims):
    """The caller identity a Casbin decision depends on, as a hashable value.

    CasbinEnforcer resolves policy from the user id (`tokens[0]`) and `mfaEnabled` — MFA-gated roles are
    only active for an MFA session — and reads the roles themselves from DynamoDB. Both inputs are part
    of the key so an entry can never be shared across users or across MFA states, independently of the
    per-enforcer scoping above. `tokens` is sorted so an equal identity always yields an equal key."""
    claims = claims or {}
    return (tuple(sorted(claims.get("tokens", []) or [])), bool(claims.get("mfaEnabled", False)))


def _get_asset_details_cached(database_id, asset_id):
    """get_asset_details with per-request memoization (asset rows are stable within one request)."""
    key = (database_id, asset_id)
    if key not in _asset_details_cache:
        _asset_details_cache[key] = get_asset_details(database_id, asset_id)
    return _asset_details_cache[key]


def _enforce_cached(casbin_enforcer, obj, action):
    """`casbin_enforcer.enforce(obj, action)` behind this enforcer's decision memo.

    The caller identity leads the key, then the entity: workflowId sits alongside assetId because a
    workflow object carries no assetId, so a key without it would give two workflows in the same
    database one shared decision. Everything an ABAC rule can read about an entity is either one of
    these ids or an attribute of the single row the entity resolves to within this request (an asset
    resolves once through _asset_details_cache; a workflow or database object is built from its ids
    alone), so two objects sharing a key are the same object and the memo answers with the decision the
    enforcer would have computed — the rule enforced per row is unchanged."""
    memo = _authz_decision_cache.get(casbin_enforcer)
    if memo is None:
        memo = {}
        _authz_decision_cache[casbin_enforcer] = memo
    key = (_claims_identity_key(claims_and_roles),
           obj.get("object__type", ""), obj.get("databaseId", ""),
           obj.get("assetId", ""), obj.get("workflowId", ""), action)
    if key not in memo:
        memo[key] = casbin_enforcer.enforce(obj, action)
    return memo[key]


def _clean_validation_message(v):
    """Extract the human-readable message a request model's @root_validator raised,
    so client-facing validation errors stay identical to the prior handler text."""
    try:
        errors = v.errors()
        if errors and errors[0].get('msg'):
            return errors[0]['msg']
    except Exception:
        pass
    return str(v)

retry_config = Config(retries={'max_attempts': 5, 'mode': 'adaptive'})
sfn = boto3.client('stepfunctions', config=retry_config)
logs_client = boto3.client('logs', config=retry_config)
# Used only to terminate a registered Batch job on abort (_terminate_batch_job_reporting).
batch_client = boto3.client('batch', config=retry_config)
dynamodb = boto3.resource('dynamodb', config=retry_config)
# Used to cancel a registered Deadline Cloud farm job on abort (_cancel_deadline_job_reporting) and
# to describe a registered job and list its sessions for the details and logs views. Built inside
# try/except and left None on failure: the execution type is accepted only in the commercial
# partition, so a partition where the service does not resolve must not lose the whole execution API
# to a client it never calls. A None client reports the job as left running, or its status and logs
# as unavailable, rather than silently doing nothing.
try:
    deadline_client = boto3.client('deadline', config=retry_config)
except Exception as e:
    logger.info(f"Deadline Cloud client unavailable in this partition: {e}")
    deadline_client = None
# Used to stop a registered SageMaker training job or pipeline execution on abort and to describe
# either for the details view. Built the same way for the same reason; a None client reports the job
# as left running, or its status as unavailable, rather than silently doing nothing.
try:
    sagemaker_client = boto3.client('sagemaker', config=retry_config)
except Exception as e:
    logger.info(f"SageMaker client unavailable in this partition: {e}")
    sagemaker_client = None

try:
    asset_storage_table_name = get_table_name(ResourceKeys.ASSET_STORAGE_TABLE)
    workflow_execution_database_v2 = get_table_name(ResourceKeys.WORKFLOW_EXECUTIONS_STORAGE_TABLE_V2)
    workflow_execution_inputs_table = get_table_name(ResourceKeys.WORKFLOW_EXECUTION_INPUTS_STORAGE_TABLE)
    pipeline_executions_table = get_table_name(ResourceKeys.PIPELINE_EXECUTIONS_STORAGE_TABLE)
    # Detail-assembly tables (read-only): per-pipeline input/output records, logs, and the
    # workflow/pipeline definition tables used to cross-fetch human-readable names/descriptions.
    workflow_execution_configuration_table = get_table_name(ResourceKeys.WORKFLOW_EXECUTION_CONFIGURATION_STORAGE_TABLE)
    pipeline_execution_input_files_table = get_table_name(ResourceKeys.PIPELINE_EXECUTION_INPUT_FILES_STORAGE_TABLE)
    pipeline_execution_input_metadata_table = get_table_name(ResourceKeys.PIPELINE_EXECUTION_INPUT_METADATA_STORAGE_TABLE)
    pipeline_execution_input_configuration_table = get_table_name(ResourceKeys.PIPELINE_EXECUTION_INPUT_CONFIGURATION_STORAGE_TABLE)
    pipeline_execution_output_files_table = get_table_name(ResourceKeys.PIPELINE_EXECUTION_OUTPUT_FILES_STORAGE_TABLE)
    pipeline_execution_output_metadata_table = get_table_name(ResourceKeys.PIPELINE_EXECUTION_OUTPUT_METADATA_STORAGE_TABLE)
    pipeline_execution_output_results_table = get_table_name(ResourceKeys.PIPELINE_EXECUTION_OUTPUT_RESULTS_STORAGE_TABLE)
    pipeline_execution_logs_table = get_table_name(ResourceKeys.PIPELINE_EXECUTION_LOGS_STORAGE_TABLE)
    workflow_database = get_table_name(ResourceKeys.WORKFLOW_STORAGE_TABLE_V2)
    pipeline_database = get_table_name(ResourceKeys.PIPELINE_STORAGE_TABLE_V2)
    workflow_execution_locks_table = get_table_name(ResourceKeys.WORKFLOW_EXECUTION_LOCKS_STORAGE_TABLE)
    # Index of 'executions that wrote to this asset', written at launch; removed here alongside the
    # execution's other rows on permanent delete.
    # Re-run delegates to the asset-less V2 execute handler (invoked as a lambda cross-call so the
    # caller's identity + a reconstructed execute body drive a fresh execution).
    execute_workflow_v2_function = os.environ.get("EXECUTE_WORKFLOW_V2_LAMBDA_FUNCTION_NAME", "")
    # Asset file version-history table, used to enrich asset-output files with the
    # authoritative S3 version each execution produced. Best-effort: unresolvable ->
    # the enrichment is skipped and outputs surface the relative path only.
    try:
        asset_file_version_history_table_name = get_table_name(
            ResourceKeys.ASSET_FILE_VERSION_HISTORY_STORAGE_TABLE)
    except Exception:
        asset_file_version_history_table_name = None
except Exception as e:
    logger.exception("Failed resolving resource names")
    raise e

lambda_client = boto3.client('lambda', config=retry_config)

# Orchestration bus the workflow completion event is published on when this handler finishes an
# execution: the abort API, and the lazy Step Functions reconciles that observe a completion first.
orchestration_bus_arn = os.environ.get("ORCHESTRATION_BUS_ARN", "")
orchestration_event_source_prefix = os.environ.get("ORCHESTRATION_EVENT_SOURCE_PREFIX", "")
events_retry_config = Config(connect_timeout=3, read_timeout=5, retries={'max_attempts': 2})
events_client = boto3.client('events', config=events_retry_config)


def emit_workflow_execution_completed(workflow_execution_id, workflow_database_id, workflow_id,
                                      execution_status, started_at, completed_at,
                                      execution_group_id=""):
    """This lambda's `workflow.execution.completed` announcement: the shared emitter bound to the
    events client and bus configuration resolved at import. Best-effort — skipped (logged) when no
    bus is configured, and a publish failure is logged rather than failing the terminal-status write
    that precedes it."""
    return eo.emit_workflow_execution_completed(
        events_client, orchestration_bus_arn, orchestration_event_source_prefix,
        workflow_execution_id, workflow_database_id, workflow_id, execution_status,
        started_at, completed_at, execution_group_id=execution_group_id)


def _announce_reconciled_completion(main_row, reconciled_snapshot):
    """Publish the completion event for a terminal status a lazy Step Functions reconcile has just
    written onto the main row.

    The reconciles poll executions the end-state lambda and the error handler did not finish — a
    StopExecution issued outside VAMS, a failed error-handler invocation, a throttled end-state lambda —
    so without this the run's terminal status would be recorded but never announced, and a consumer
    waiting on the event (a compliance evaluation pending its pipeline rule) would wait forever. Called
    only after the guarded write landed, so the announcement obeys the same exactly-once rule as the
    other writers. `reconciled_snapshot` carries what the poll wrote; `main_row` supplies the identity
    fields the snapshot does not (the workflow ids and the execution group), falling back to the
    composite key when the row lacks them."""
    status = reconciled_snapshot.get("executionStatus", "")
    if status not in TERMINAL_STATUSES:
        return
    row = main_row or {}
    workflow_database_id = row.get("workflowDatabaseId", "")
    workflow_id = row.get("workflowId", "")
    if not (workflow_database_id and workflow_id):
        composite = reconciled_snapshot.get("workflowDatabaseId:workflowId", "") or ""
        workflow_database_id, _, workflow_id = composite.partition(":")
    emit_workflow_execution_completed(
        reconciled_snapshot.get("workflowExecutionId", ""), workflow_database_id, workflow_id,
        status,
        started_at=(reconciled_snapshot.get("executionStartDate")
                    or row.get("executionStartDate", "")),
        completed_at=reconciled_snapshot.get("executionStopDate", ""),
        execution_group_id=row.get("executionGroupId", ""))

asset_table = dynamodb.Table(asset_storage_table_name)
asset_file_version_history_table = (
    dynamodb.Table(asset_file_version_history_table_name)
    if asset_file_version_history_table_name else None
)

# Upper bound on the number of distinct executions inspected per asset listing.
# Caps the DynamoDB main-row fetches + Step Functions describe_execution fan-out;
# older executions beyond this are surfaced via the NextToken continuation.
MAX_EXECUTIONS_INSPECTED = 200

# Upper bound on the "was this execution already served through the input direction?" reads one
# asset-listing page issues. Only a continuation whose input side is drained spends any, and each is a
# one-row query keyed exactly, so this is a latency bound rather than a correctness one: the cursor
# advances over every row read, so a page that spends the budget defers the rest to the next request
# instead of re-reading the same stretch.
MAX_ASSET_LIST_INPUT_ROW_PROBES = 100

# Default listing window: executions whose START date is on or after this many days before now.
# The caller can override the lower bound with an explicit `filterStartDate` query parameter.
DEFAULT_EXECUTION_LOOKBACK_DAYS = 90

# Upper bound on the global-list DynamoDB scan page size, so a single request cannot drive the
# per-candidate authorization fan-out (input/output asset reads + Casbin enforce) over an
# unbounded page. Excess is paged via NextToken.
MAX_GLOBAL_LIST_PAGE_SIZE = 100

# Upper bound on the index queries one global-list request issues while filling a page. Both the
# equality FilterExpression and the per-execution visibility check drop rows AFTER the query's Limit is
# spent, so a narrowly-scoped caller (or a narrow filter) needs several queries to collect one page's
# worth of visible rows. The wall-clock budget below is the authoritative meter; this cap only
# terminates a walk that makes no progress at all. At GLOBAL_LIST_QUERY_LIMIT rows per query it admits
# 100,000 candidates — a whole deployment's executions in a date window — in well under the budget
# (one 500-row query is tens of milliseconds), so a filter matching a few hundred rows among tens of
# thousands still fills its page. A FilterExpression drops rows BEFORE any asset is resolved, so the
# entity budget says nothing about how many candidates a filtered walk has to read.
MAX_GLOBAL_LIST_QUERIES_PER_REQUEST = 200
# Rows one query EVALUATES. DynamoDB applies Limit before the FilterExpression and before the
# visibility check, so a query limited to the display page size (50) against a filter — or a caller —
# that admits one row in a hundred returns half a row on average, and twenty such queries examined only
# the newest 1,000 executions of an index holding tens of thousands: the page ended empty with a "work
# budget" warning although matching executions existed further down. Five hundred stays well under
# DynamoDB's 1 MB page; the page itself is cut at page_size visible rows by the walk, so a permissive
# caller's unfiltered page costs one query either way.
GLOBAL_LIST_QUERY_LIMIT = 500

# Wall-clock budget for one global-list page-filling walk, and the authoritative meter: it is the only
# bound robust to per-row cost variance, DynamoDB throttling and adaptive retries, and the only one that
# addresses the API Gateway cliff. Sized against 29 s, which getConfig() enforces as the FLOOR for
# app.api.apiGatewayRest.apiGatewayTimeoutTime (infra/config/config.ts), not merely its default — so the
# arithmetic below holds for every deployment. This Lambda's own timeout is 15 minutes, so
# context.get_remaining_time_in_millis() says nothing about that cliff and is deliberately not used.
#
#   reserved outside the walk : ~4.0 s worst-case cold start (Casbin + boto3 + the SSM resource-name
#                               fetch) + ~0.3 s Tier-1 enforcer build + ~0.3 s response serialisation
#                               and audit write + ~0.1 s API Gateway overhead  = ~4.7 s
#   overshoot past the budget : the clock is checked before EACH ROW, so at most one row's work
#                               (~3-5 DynamoDB round trips) ~= 0.1 s. Checking only per query would
#                               overshoot by a whole query (~100 rows) instead.
#   total worst case          : 10 + 0.1 + 4.7 ~= 14.8 s, ~51% of the 29 s ceiling
#
# A request that exceeds the ceiling is discarded whole (504) while the Lambda keeps burning reads, which
# is strictly worse than a short page — hence the ~2x margin. A page cut short here says so in
# `warnings` and carries a continuation.
GLOBAL_LIST_WALK_BUDGET_SECONDS = 10

# Upper bound on the DISTINCT assets one global-list page resolves for authorization. The page size is
# already capped, but a page's cost is the number of assets its executions reference, not the number of
# rows: 100 executions over 100 assets each is 10,000 entity resolutions and the Casbin evaluations that
# follow. Beyond this bound the page stops resolving NEW assets, and a row whose assets are not all
# resolved is withheld rather than admitted on a weaker check — the listed rows are exactly the ones
# that passed the full rule. The bound is reported in the response `warnings`, so a shortened page is
# visible to the caller and continues from the same NextToken.
MAX_AUTHZ_ENTITIES_RESOLVED_PER_PAGE = 500

# Per-page distinct-entity budget. Empty (disarmed) for the single-execution paths — details, logs,
# abort and permanent delete each authorize ONE execution, so their cost is the run's own asset count
# and bounding it would deny access to a legitimately wide run. Armed only around a list page, where the
# cost is the whole page's.
_authz_entity_budget = {}


def _arm_authz_entity_budget(limit=MAX_AUTHZ_ENTITIES_RESOLVED_PER_PAGE):
    """Start a fresh per-page entity-resolution budget."""
    _authz_entity_budget.clear()
    _authz_entity_budget.update({"limit": limit, "exceeded": False})


def _disarm_authz_entity_budget():
    """Remove the budget, so the single-execution authorization paths are unbounded."""
    _authz_entity_budget.clear()


def _authz_entity_budget_exceeded():
    """True when the armed budget stopped a row from resolving its assets."""
    return bool(_authz_entity_budget.get("exceeded"))


def _authz_entities_within_budget(pairs):
    """True when resolving `pairs` keeps the armed page budget; always True when disarmed.

    Counted against the assets ALREADY resolved this request (`_asset_details_cache`), so a page over a
    few shared assets is never bounded however many rows reference them — only the breadth of distinct
    assets is. Flags the budget as exceeded when it refuses, so the caller reports the bound."""
    if not _authz_entity_budget:
        return True
    new = {pair for pair in pairs if all(pair) and pair not in _asset_details_cache}
    if len(_asset_details_cache) + len(new) > _authz_entity_budget["limit"]:
        _authz_entity_budget["exceeded"] = True
        return False
    return True


def _resolve_date_filter(query_params, param_name):
    """Validate and canonicalize a caller-supplied listing date bound, or None when absent.

    The value becomes a DynamoDB sort-key bound on executionStartDate, which is a lexicographic
    string compare rather than a date compare — an unvalidated value silently widens the window
    ('0' matches all history) or empties it ('9999' matches nothing) instead of erroring. Raises
    VAMSGeneralErrorResponse so the caller gets a 400."""
    raw = (query_params or {}).get(param_name)
    if raw is None or str(raw).strip() == "":
        return None
    candidate = str(raw).strip()
    (valid, message) = validate({param_name: {'value': candidate, 'validator': 'ISO8601_UTC'}})
    if not valid:
        logger.info(f"Rejected {param_name}: {message}")
        raise VAMSGeneralErrorResponse(
            f"{param_name} must be a UTC timestamp of the form YYYY-MM-DDTHH:MM:SSZ.")
    return normalize_iso8601_utc(candidate)


def _resolve_filter_start_date(query_params):
    """ISO-8601 lower bound on executionStartDate for the listing. Uses the caller's
    `filterStartDate` query parameter when provided; otherwise defaults to 90 days before now.
    Always returns a non-empty ISO-8601 string (the effective filter applied)."""
    supplied = _resolve_date_filter(query_params, 'filterStartDate')
    if supplied:
        return supplied
    cutoff = datetime.now(timezone.utc) - timedelta(days=DEFAULT_EXECUTION_LOOKBACK_DAYS)
    return cutoff.strftime("%Y-%m-%dT%H:%M:%SZ")

# Minimum seconds between Step Functions describe_execution polls for the same
# execution. A still-running execution is only re-polled if its stored
# executionStopDate is empty AND its lastSfnSyncCheckDate is older than this. This
# leans on what the table already holds (and on the end-state process-output lambda
# writing the stop date) to cut down on direct SFN calls, while still polling often
# enough to catch executions cancelled/aborted directly outside VAMS.
SFN_SYNC_MIN_INTERVAL_SECONDS = 30

# Step Functions terminal statuses that are NOT a successful completion. When a poll
# observes one of these, the listing also pulls error info + recent logs into the row.
NON_SUCCESS_TERMINAL_STATUSES = ("FAILED", "ABORTED", "TIMED_OUT")

# All Step Functions / VAMS terminal statuses. A pipeline or workflow row already in one
# of these is finished and is left untouched by an abort (only in-flight rows are aborted). SKIPPED is
# a refused trigger launch's record (er.EXECUTION_STATUS_SKIPPED), terminal from its first write.
TERMINAL_STATUSES = er.TERMINAL_EXECUTION_STATUSES

# Status written to the main row and to each still-running pipeline row by an abort.
ABORTED_STATUS = "ABORTED"

# What the logs route answers for a SKIPPED record, which never ran and so has no log.
SKIPPED_EXECUTION_LOG_MESSAGE = (
    "This launch was skipped by the workflow's concurrency restriction and did not run, so it has no "
    "logs.")

# What the abort route answers (400) for a SKIPPED record, which has nothing to stop.
SKIPPED_EXECUTION_ABORT_MESSAGE = "This execution was skipped and has nothing to abort."

# What the abort route answers (200). "Execution aborted" whenever this call stopped a running execution,
# whichever writer recorded ABORTED first. The not-running message when the execution was already
# terminal, or finished on its own between the abort's read and its write. The suffix is added when the
# abort still sent a stop request to a sub-process of a pipeline that did not finish on its own
# (ABORT_RESWEPT_TERMINAL_STATUSES).
EXECUTION_ABORTED_MESSAGE = "Execution aborted"
EXECUTION_NOT_RUNNING_ABORT_MESSAGE = "Execution was not running (status {status}), so it was not aborted."
EXECUTION_NOT_RUNNING_RESWEPT_SUFFIX = (
    " The sub-processes of its pipelines that did not finish on their own were sent a stop request.")

# Terminal pipeline-row statuses VAMS writes on a step it stopped without stopping the step's
# sub-processes for certain: ABORTED by an abort, and ABORTED or TIMED_OUT by a read that observed the
# run stopped outside VAMS (_mark_pipelines_for_reconciled_terminal). An abort sweeps these rows again;
# a row that finished on its own (SUCCEEDED, or FAILED from the end-state step or error handler, which
# stops its sub-processes first) is left alone.
ABORT_RESWEPT_TERMINAL_STATUSES = (ABORTED_STATUS, "TIMED_OUT")

# Main-row attributes the listing's lazy reconcile can change (build_execution_items).
LIST_RECONCILED_MAIN_ROW_ATTRIBUTES = (
    "executionStatus", "executionStartDate", "executionStopDate", "lastSfnSyncCheckDate",
    "executionLog", "executionError",
)

# Main-row attributes the details view's lazy reconcile can change (_reconcile_main_status).
DETAIL_RECONCILED_MAIN_ROW_ATTRIBUTES = (
    "executionStatus", "executionStopDate", "lastSfnSyncCheckDate", "executionLog", "executionError",
)

# Main-row attributes an abort writes.
ABORT_MAIN_ROW_ATTRIBUTES = (
    "executionStatus", "executionStopDate", "lastSfnSyncCheckDate",
)

# Main-row attributes the writer that COMPLETES an execution owns (executionOutputs.finalize_main_row,
# and the abort). A read-path reconcile that writes any of them is racing that writer, so it carries the
# terminal guard; one that writes none of them (a sync-check stamp) is not.
COMPLETION_OWNED_MAIN_ROW_ATTRIBUTES = (
    "executionStatus", "executionStopDate", "executionLog", "executionError",
)


def _persist_reconciled_main_row(table, main_item, attributes, only_if_not_terminal=False):
    """Write only the named attributes of a main execution row. The reconcile happens on read paths
    while the end-state lambda may be writing the same row, so a whole-item put would replace its
    attributes with the pre-completion snapshot the read started from.

    `only_if_not_terminal` adds the shared terminal-status guard, for a caller that decided to write a
    terminal status by reading the current one first: the read and the write are separate calls, so
    another writer can finish the execution in between and a plain write would revert it. Losing that
    race is the expected outcome for the second writer, so the ConditionalCheckFailed is logged and
    swallowed while any other write error surfaces. Returns True when the row was written and False
    when there was nothing to write or the terminal guard rejected the write."""
    reconciled = {attr: main_item[attr] for attr in attributes if attr in main_item}
    if not reconciled:
        return False
    names = {f"#a{i}": attr for i, attr in enumerate(reconciled)}
    values = {f":v{i}": main_item[attr] for i, attr in enumerate(reconciled)}
    expr = "SET " + ", ".join(f"{n} = {v}" for n, v in zip(names, values))
    if reconciled.get("executionStatus") in TERMINAL_STATUSES:
        # A terminal row is no longer ingesting outputs (abort, group abort, a run stopped outside
        # VAMS, the read-path expiry of an ingestion that never reported).
        expr += eo.REMOVE_INGESTION_PHASE
        for attr in eo.INGESTION_PHASE_ATTRIBUTES:
            main_item.pop(attr, None)
    kwargs = {}
    if only_if_not_terminal:
        kwargs["ConditionExpression"] = eo.not_terminal_condition(values)
    try:
        table.update_item(
            Key={"workflowExecutionId": main_item.get("workflowExecutionId", ""),
                 "workflowDatabaseId:workflowId": main_item.get("workflowDatabaseId:workflowId", "")},
            UpdateExpression=expr,
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
            **kwargs)
    except Exception as e:
        if not (only_if_not_terminal and eo.is_conditional_check_failure(e)):
            raise
        logger.info(f"Main execution row {main_item.get('workflowExecutionId', '')} already holds a "
                    f"terminal status; the {main_item.get('executionStatus', '')} write was skipped")
        return False
    return True


# Bounds on the log read a listing makes for an execution it finds terminated outside VAMS: the
# FilterLogEvents calls per execution, and the seconds ONE listing request may spend following
# nextToken across all of them, so the read stays inside the API's synchronous timeout. The first
# call for each execution is always made.
RECONCILE_LOG_CAPTURE_MAX_PAGES = 5
RECONCILE_LOG_CAPTURE_BUDGET_SECONDS = 5


def _fetch_execution_logs(log_group_arn, execution_id, execution_start_date="", deadline=None):
    """Best-effort capture of ONE workflow execution's CloudWatch log for its execution record.

    All workflow state machines log to one shared group, so the read is scoped to this execution by
    its id, anchored on its start date, and follows nextToken past empty pages within
    RECONCILE_LOG_CAPTURE_MAX_PAGES and ``deadline`` (common.workflows.executionLogCapture). The text
    keeps the newest events within the stored bound and is redacted. Returns '' on any failure or
    when logging is not configured (logs are non-critical)."""
    if not log_group_arn or not execution_id:
        return ""
    parts = log_group_arn.split(":log-group:")
    if len(parts) < 2:
        return ""
    log_group_name = parts[1]
    if log_group_name.endswith(":*"):
        log_group_name = log_group_name[:-2]
    try:
        text, _stream = elc.capture_execution_log(
            logs_client, log_group_name, execution_id,
            start_time_ms=elc.log_capture_start_ms(execution_start_date),
            max_pages=RECONCILE_LOG_CAPTURE_MAX_PAGES,
            deadline=deadline,
        )
        return text
    except Exception as e:
        logger.info(f"Could not fetch CloudWatch logs (non-critical): {e}")
        return ""


def _terminal_log_and_error(execution_id, main_item, describe_response, deadline=None):
    """For an execution a read path just found terminal, return (error_text, log_text).

    log_text is the execution's CloudWatch log scoped to it within the shared workflow log group
    (captured for any terminal status). error_text is the Step Functions error/cause message (the
    caller only stores it for non-success statuses). Best-effort: ('', '') on any failure, since
    diagnostics are non-critical to the read. Both land on the same main row, so they share one byte
    budget. Every read path that records a terminal status for a run stopped outside VAMS (the
    listing and the details view) captures through here, so whichever is read first stores the log."""
    error_text = ""
    try:
        err = describe_response.get('error', '') if describe_response else ''
        cause = describe_response.get('cause', '') if describe_response else ''
        error_text = redact_log_text(": ".join(p for p in (err, cause) if p))
    except Exception as e:
        logger.info(f"Could not read SFN error fields (non-critical): {e}")
    log_text = _fetch_execution_logs(
        main_item.get('executionLogGroupArn', ''), execution_id,
        execution_start_date=main_item.get('executionStartDate', ''),
        deadline=deadline)
    ((log_text, _log_truncated),
     (error_text, _error_truncated)) = er.truncate_text_budget(
        [log_text, error_text], total_limit=er.MAX_LOG_FIELD_BYTES)
    return error_text, log_text


def _decode_starting_token(starting_token):
    """Decode a base64 pagination token back into an ExclusiveStartKey, or None when it cannot be
    decoded (the caller returns a validation error rather than silently restarting at page 1)."""
    try:
        decoded = json.loads(base64.b64decode(starting_token).decode('utf-8'))
    except Exception as e:
        logger.exception(f"Invalid startingToken: {e}")
        return None
    return decoded if isinstance(decoded, dict) and decoded else None


def _split_asset_list_token(decoded):
    """Read an asset-list continuation into (inputs cursor, output cursor, drained, servedThrough).

    The asset listing walks two independent queries under one shared budget, so a continuation names
    a cursor for EACH direction plus whether the input side is drained — a cap reached through the
    output query has to be resumable on its own, and the output direction has to stay reachable once
    the input side is exhausted. A token naming none of these is the single-cursor input form.

    `servedThrough` is the oldest executionStartDate any earlier page already returned. Both GSIs are
    walked newest-first, so it is the high-water mark that lets the output query skip executions that
    were already served through the INPUT direction — the two queries are deduped only within one
    request, so without it a dual-role execution (an input for this asset AND its output target) is
    returned again on the page that first reaches the output side."""
    if not any(k in decoded for k in ('inputsKey', 'outputKey', 'inputsDone', 'servedThrough')):
        return decoded, None, False, '', ''
    inputs_key = decoded.get('inputsKey')
    output_key = decoded.get('outputKey')
    served_through = decoded.get('servedThrough') or ''
    served_through_id = decoded.get('servedThroughId') or ''
    return (inputs_key if isinstance(inputs_key, dict) and inputs_key else None,
            output_key if isinstance(output_key, dict) and output_key else None,
            bool(decoded.get('inputsDone')),
            served_through if isinstance(served_through, str) else '',
            served_through_id if isinstance(served_through_id, str) else '')


def _asset_list_input_row_key(input_item):
    """The ExclusiveStartKey that resumes WorkflowExecInputsByAssetGSI after this input row.

    A GSI continuation names both the index's own keys and the base table's, so a synthesized one
    carries all four. Returns None when the row is missing any of them, so a malformed row yields no
    cursor rather than one that resumes from the wrong place."""
    key = {
        'databaseId:assetId': input_item.get('databaseId:assetId'),
        'executionStartDate': input_item.get('executionStartDate'),
        'workflowExecutionId': input_item.get('workflowExecutionId'),
        'databaseId:assetId:inputAssetFileKey': input_item.get(
            'databaseId:assetId:inputAssetFileKey'),
    }
    return key if all(key.values()) else None


def _asset_list_output_row_key(cfg_item):
    """The ExclusiveStartKey that resumes WorkflowExecConfigByOutputAssetGSI after this row.

    Same four-key shape as the inputs cursor, over the configuration table's own keys."""
    key = {
        'outputDatabaseId:outputAssetId': cfg_item.get('outputDatabaseId:outputAssetId'),
        'executionStartDate': cfg_item.get('executionStartDate'),
        'workflowExecutionId': cfg_item.get('workflowExecutionId'),
        'recordType': cfg_item.get('recordType'),
    }
    return key if all(key.values()) else None


def _execution_reads_asset(inputs_table, execution_id, asset_partition_key):
    """Whether this execution has an input-file row for one asset — i.e. whether the asset listing's
    INPUT direction is the one that serves it.

    Asked of the base table, not the by-asset index: the inputs table is keyed (workflowExecutionId,
    'databaseId:assetId:inputAssetFileKey') and the file half of that sort key always carries a leading
    '/', so this asset's rows are exactly the '<db>:<asset>:/' prefix and one row of one key range
    answers it. Neither a databaseId nor an assetId can contain ':' (their validators exclude it), so
    the prefix cannot reach a neighbouring asset.

    A failed read answers False — serve the row. The alternative direction would withhold it while
    advancing the cursor past it, turning a recoverable duplicate into a row no page ever returns."""
    if not execution_id or not asset_partition_key:
        return False
    try:
        resp = inputs_table.query(
            KeyConditionExpression=(
                Key('workflowExecutionId').eq(execution_id)
                & Key('databaseId:assetId:inputAssetFileKey').begins_with(
                    f"{asset_partition_key}:/")),
            Limit=1,
        )
        return bool(resp.get('Items'))
    except Exception as e:
        logger.warning(f"Could not confirm whether execution {execution_id} read this asset "
                       f"(listing it): {e}")
        return False


def get_asset_details(databaseId, assetId):
    """Get asset details from DynamoDB, including an ARCHIVED asset's row
    (`executionAccess.read_asset_row_including_archived`): the active row first, then the archived
    one. Only a genuinely deleted asset, whose row exists in neither partition, returns None."""
    try:
        return ea.read_asset_row_including_archived(asset_table, databaseId, assetId)
    except Exception as e:
        logger.exception(f"Error getting asset details: {e}")
        raise Exception(f"Error retrieving asset.")


def _batch_get_rows(table_name, keys):
    """BatchGetItem `keys` (a list of full primary-key dicts) from one table through the shared
    `batch_get_items`, which chunks at the per-call key limit and re-requests UnprocessedKeys.

    Returns the rows that came back. Never raises: a failed or incomplete batch simply yields fewer
    rows, leaving the caller to resolve the remainder with its per-item read."""
    try:
        rows, _unresolved_keys = batch_get_items(dynamodb, table_name, keys)
    except Exception as e:
        logger.warning(f"Batch read of {table_name} failed "
                       f"(falling back to per-item reads): {e}")
        return []
    return rows


def prewarm_asset_details(pairs):
    """Resolve many asset rows in batched reads and populate `_asset_details_cache`, so the per-asset
    authorization loops that follow read from the memo instead of issuing one Query each.

    `pairs` is an iterable of (databaseId, assetId), which is the asset table's complete primary key —
    each pair addresses at most one item, so a batched read returns exactly what the per-item Query
    would have.

    Anything the batch does not resolve falls back to the single-row read, so the memo a caller sees is
    identical to what the one-at-a-time path would have produced: an asset that does not exist memoizes
    as None, which the authorization loops treat as a missing asset. The batch addresses the ACTIVE
    partition only, so an archived asset is a batch miss that the fall-back read then resolves from the
    archived partition — a miss must never be memoized as None here, or archiving an asset would
    downgrade its authorization to its database. Already-cached pairs are skipped, so a pair is never
    read twice. Returns every requested pair's row keyed by pair (None for an asset that exists in
    neither partition)."""
    requested = []
    wanted = []
    seen = set()
    for pair in pairs:
        database_id, asset_id = pair
        if not database_id or not asset_id or pair in seen:
            continue
        seen.add(pair)
        requested.append(pair)
        if pair not in _asset_details_cache:
            wanted.append(pair)

    # A single unresolved asset — the common case — is already one round-trip, so it goes straight to
    # the single-row read; batching starts to pay off from two.
    if len(wanted) > 1:
        wanted_keys = set(wanted)
        rows = _batch_get_rows(
            asset_storage_table_name,
            [{'databaseId': database_id, 'assetId': asset_id} for database_id, asset_id in wanted])
        for item in rows:
            pair = (item.get('databaseId', ''), item.get('assetId', ''))
            if pair in wanted_keys:
                _asset_details_cache[pair] = item

    # Single-row read for every pair the batch did not resolve, so a pair the caller asked for always
    # ends up in the memo (as a row, or as None for an asset that does not exist).
    for pair in wanted:
        if pair not in _asset_details_cache:
            _get_asset_details_cached(pair[0], pair[1])

    return {pair: _asset_details_cache.get(pair) for pair in requested}


def _apply_ingestion_hold(main_item, described):
    """The Step Functions view a read-path reconcile acts on for a run that may still be ingesting
    large outputs (common.largeObjectCopy.ingestion_hold).

    A run whose state machine SUCCEEDED on a definition that does not wait is still copying its
    outputs, and the copy engine records its outcome, so the poll is treated as if the run were
    still running (None: nothing to adopt). Past the maximum wait plus an hour the copies are taken
    to have stopped reporting and the run is recorded FAILED. Any other status is adopted as is."""
    if not described:
        return described
    hold = loc.ingestion_hold(main_item, described.get("status"))
    if hold == "hold":
        return None
    if hold == "expired":
        return {**described, "status": "FAILED", "error": "OutputIngestionTimeout",
                "cause": loc.REASON_NOT_REPORTED}
    return described


def build_execution_items(input_items, fetch_main_row, describe_execution,
                          persist_main_row, workflow_id_filter, workflow_database_id,
                          fetch_execution_log_and_error=None, on_terminal_observed=None,
                          config_rows=None):
    """Join WorkflowExecutionInputs rows with V2 main rows into the legacy wire
    shape. Dedupes by workflowExecutionId. Reconciles running status lazily.

    Polling policy (reduces Step Functions describe_execution calls):
      - If the row already has executionStopDate, it is terminal -> never poll.
      - Otherwise poll SFN only when lastSfnSyncCheckDate is unset or older than
        SFN_SYNC_MIN_INTERVAL_SECONDS. Every poll stamps lastSfnSyncCheckDate=now and
        persists, so rapid successive list calls do not each hit SFN. The end-state
        process-output lambda writes the stop date directly, so a successful execution
        is usually terminal in the table before the next poll window even opens.
      - The poll still happens once the window elapses, so executions cancelled/aborted
        directly in Step Functions (outside VAMS) are still detected.
      - When a poll observes a terminal status, pull the full execution log (and, for a
        non-success status, the error message) via fetch_execution_log_and_error and
        persist onto the row. The normal success path captures the log in the end-state
        process-output lambda; this covers terminations recorded out-of-band here.

    Callbacks (injected for testability):
      fetch_main_row(execution_id) -> main row dict or None
      describe_execution(arn) -> SFN describe_execution response or None
      persist_main_row(item) -> persist the reconcile (no return). `item` carries the row's two key
          attributes plus ONLY the attributes this poll produced — never the whole read-time row, so
          a concurrent terminal write is not reverted by the values the poll did not touch.
      fetch_execution_log_and_error(execution_id, main_item, describe_response) ->
          (error_text, log_text). log_text is the full CloudWatch execution log (captured
          for any terminal status); error_text is the specific SFN error/cause message
          (empty unless the status is a non-success terminal). ('', '') if unavailable.
    """
    result_items = []
    # Preserve newest-first ordering from the GSI query; track the first input
    # file seen per execution for the legacy single-file wire field.
    seen = {}
    for input_item in input_items:
        execution_id = input_item.get('workflowExecutionId', '')
        if not execution_id or execution_id in seen:
            continue
        seen[execution_id] = input_item

    for execution_id, input_item in seen.items():
        main_item = fetch_main_row(execution_id)
        if not main_item:
            continue

        # Optional workflow filter
        if workflow_id_filter:
            expected = er.workflow_composite_key(workflow_database_id, workflow_id_filter)
            if main_item.get('workflowDatabaseId:workflowId', '') != expected:
                continue

        start_date = main_item.get('executionStartDate', '')
        stop_date = main_item.get('executionStopDate', '')
        status = main_item.get('executionStatus', '')
        execution_error = main_item.get('executionError', '')
        execution_log = main_item.get('executionLog', '')

        # Lazy reconciliation. Only poll Step Functions when the execution is not yet
        # terminal in the table (no stop date) AND we have not polled it within the
        # min sync interval. This favors the table (and the stop date the process-output
        # lambda writes) over direct SFN calls, while still catching out-of-band aborts.
        last_sync = main_item.get('lastSfnSyncCheckDate', '')
        if (not stop_date and status != eqm.EXECUTION_STATUS_QUEUED
                and er.iso_seconds_since(last_sync) >= SFN_SYNC_MIN_INTERVAL_SECONDS):
            execution = describe_execution(main_item.get('workflow_execution_arn', ''))
            # Stamp the sync check time on every poll so a burst of list calls does not
            # each re-hit SFN; persist even when nothing else changed.
            main_item['lastSfnSyncCheckDate'] = er.iso_now()
            # What is written back is only what this poll PRODUCED, keyed by the row's own identity.
            # Writing the whole reconcilable set instead would carry the READ-time value of every
            # attribute the poll did not touch, and the end-state lambda can finish the execution
            # inside that window — which would revert its terminal status and blank the log and error
            # it captured once, at completion. The attributes are added below as the poll produces them.
            reconciled_snapshot = {
                'workflowExecutionId': main_item.get('workflowExecutionId', execution_id),
                'workflowDatabaseId:workflowId': main_item.get('workflowDatabaseId:workflowId', ''),
                'lastSfnSyncCheckDate': main_item['lastSfnSyncCheckDate'],
            }
            execution = _apply_ingestion_hold(main_item, execution)
            if execution:
                status = execution.get('status', status)
                sfn_stop = execution.get('stopDate')
                if sfn_stop:
                    stop_date = sfn_stop.strftime("%Y-%m-%dT%H:%M:%SZ") if hasattr(sfn_stop, "strftime") else str(sfn_stop)
                    sfn_start = execution.get('startDate')
                    if sfn_start and hasattr(sfn_start, "strftime") and not main_item.get('queuedAt'):
                        start_date = sfn_start.strftime("%Y-%m-%dT%H:%M:%SZ")
                    # A run that waited in the execution queue keeps its queue time as executionStartDate,
                    # the attribute the lists sort and page on; runStartDate holds when it ran.
                    main_item['executionStartDate'] = start_date
                    main_item['executionStopDate'] = stop_date
                    main_item['executionStatus'] = status
                    reconciled_snapshot['executionStartDate'] = start_date
                    reconciled_snapshot['executionStopDate'] = stop_date
                    reconciled_snapshot['executionStatus'] = status
                    # This poll observed a terminal status the end-state lambda did not
                    # record (e.g. a direct SFN cancel/abort). Capture the full execution
                    # log always, and the specific error message for non-success statuses.
                    if fetch_execution_log_and_error is not None:
                        err_text, log_text = fetch_execution_log_and_error(
                            execution_id, main_item, execution)
                        if log_text:
                            execution_log = log_text
                            main_item['executionLog'] = log_text
                            reconciled_snapshot['executionLog'] = log_text
                        if status in NON_SUCCESS_TERMINAL_STATUSES and err_text:
                            execution_error = err_text
                            main_item['executionError'] = err_text
                            reconciled_snapshot['executionError'] = err_text
                    # An execution stopped outside VAMS (a direct Step Functions stop) reaches
                    # neither the end-state lambda nor the error handler, so this read is the
                    # first place its termination is observed; the caller releases what the
                    # run still holds.
                    if on_terminal_observed is not None and status in TERMINAL_STATUSES:
                        on_terminal_observed(execution_id, main_item, status)
            persist_main_row(reconciled_snapshot)

        result_items.append({
            'workflowDatabaseId': main_item.get('workflowDatabaseId', ''),
            'workflowId': main_item.get('workflowId', ''),
            'workflowExecutionId': execution_id,
            'executionStatus': status,
            # triggerType + executionGroupId are surfaced so the asset-scoped board can apply the
            # same status/trigger/group filters as the global board. triggeredByUserId is the sub-line
            # of that board's Trigger column; it is already on this main row, so surfacing it costs
            # nothing and stops the column rendering half-empty on the asset tab.
            'triggerType': main_item.get('triggerType', ''),
            'triggeredByUserId': main_item.get('triggeredByUserId', ''),
            'executionGroupId': main_item.get('executionGroupId', ''),
            # True for a run of a system workflow (stamped at launch); a legacy row reads False. The
            # caller drops these unless includeSystem applies.
            'isSystem': er.execution_row_is_system(main_item),
            'startDate': start_date,
            'stopDate': stop_date,
            # Alias the dates under the same keys the global/workflow lists use, so the shared web
            # ExecutionsBoard (which reads executionStartDate/executionStopDate for the Started,
            # Stopped, Duration columns and sort) renders them on the asset Workflows tab too.
            'executionStartDate': start_date,
            'executionStopDate': stop_date,
            # Set only on a run that waited in the workflow execution queue.
            'queuedAt': main_item.get('queuedAt', ''),
            'runStartDate': main_item.get('runStartDate', ''),
            'inputAssetFileKey': input_item.get('inputAssetFileKey', ''),
            'databaseId': input_item.get('databaseId', ''),
            'assetId': input_item.get('assetId', ''),
            'executionError': redact_log_text(execution_error),
            # A shortened tail of the stored log keeps a full page under the Lambda response limit;
            # GET /workflows/executions/{executionId}/logs returns the whole stored log.
            # Only the newest window of the stored log is redacted before it is shortened, so a page
            # of 256 KB logs is not redacted whole (see elc.listed_log_text).
            'executionLog': elc.listed_log_text(execution_log),
            # The output kinds the run produced (File/Metadata/Result subset). Threaded in via the
            # per-request config-row memo the caller built (NOT free on this path — the auth pass
            # reads the config row lazily and discards it); legacy rows have no attribute -> [].
            'outputTypes': _row_output_types((config_rows or {}).get(execution_id)),
            # A SKIPPED record (a trigger launch a concurrency restriction refused) adds its count,
            # lock scope and fixed reason; every other row lists exactly as before.
            **er.skip_list_fields(main_item),
        })
    return result_items


def _row_output_types(config_row):
    """The outputTypes list to surface for a listed execution, from its configuration row.

    Defends the response against a config row that is absent, is not a dict, or whose outputTypes is
    not a list of strings: a legacy run has no attribute (-> []), and the value is only ever read, so
    anything that is not a clean list of strings is reported as []. Keeps a non-serializable or
    malformed value out of the JSON response."""
    value = (config_row or {}).get("outputTypes") if isinstance(config_row, dict) else None
    if not isinstance(value, list):
        return []
    return [str(v) for v in value if isinstance(v, str)]


def get_executions(event, database_id, asset_id, workflow_database_id, workflow_id, query_params):
    """List an asset's workflow executions (V2). Returns an API response.

    Enforces Tier 2 (GET on the requested asset) then, per execution, the same
    _execution_access_check rule the details/logs paths use — so a row this listing shows never 403s
    when it is opened. Resolves executions via the inputs GSI + V2 main rows, reconciles status, and
    returns
    `success(body={'message': {Items, filterStartDate, [filterEndDate], [NextToken], [warnings]}})`.
    The listing is lower-bounded by executionStartDate: the caller's `filterStartDate` query
    parameter, or 90 days before now by default; the applied value is echoed back as
    `filterStartDate`. A caller `filterEndDate` adds the upper bound and is echoed back when set.
    A `warnings` entry means the MAX_EXECUTIONS_INSPECTED cap withheld rows from this page.
    Runs of system workflows are left out unless `includeSystem=true`, or unless the listing is scoped
    to one system workflow, a system trigger value or an execution group (see _resolve_include_system);
    the applied value is echoed as `includeSystem`.
    """
    include_system_valid, include_system_explicit = _parse_include_system(query_params)
    if not include_system_valid:
        return validation_error(body={'message': INCLUDE_SYSTEM_INVALID_MESSAGE}, event=event)

    asset_of_workflow = get_asset_details(database_id, asset_id)

    # Tier 2 (GET on the requested asset) is decided before existence is reported, on the record or,
    # when there is none, on the requested ids (archived stand-in), so a refused caller gets the same
    # 403 for an existing and a missing asset.
    asset_of_workflow_allowed = False

    if len(claims_and_roles["tokens"]) > 0:
        casbin_enforcer = CasbinEnforcer(claims_and_roles)
        if casbin_enforcer.enforce(
                asset_authorization_object(asset_of_workflow, database_id, asset_id, include_archived=True),
                "GET"):
            asset_of_workflow_allowed = True

    if asset_of_workflow_allowed and not asset_of_workflow:
        return validation_error(status_code=404, body={'message': "Asset not found"}, event=event)

    if asset_of_workflow_allowed:
        logger.info("Listing executions (V2)")
        inputs_table = dynamodb.Table(workflow_execution_inputs_table)
        main_table = dynamodb.Table(workflow_execution_database_v2)

        partition_key = f"{database_id}:{asset_id}"
        # Lower-bound the listing by executionStartDate: the caller's filterStartDate, or 90 days
        # before now by default. The inputs GSI is sorted by executionStartDate, so this is a
        # key-range bound that stops the query at the cutoff instead of paging through older rows.
        filter_start_date = _resolve_filter_start_date(query_params)
        filter_end_date = _resolve_date_filter(query_params, 'filterEndDate') or ""
        key_condition = Key('databaseId:assetId').eq(partition_key)
        if filter_end_date:
            key_condition = key_condition & Key('executionStartDate').between(
                filter_start_date, filter_end_date)
        else:
            key_condition = key_condition & Key('executionStartDate').gte(filter_start_date)
        query_kwargs = {
            'IndexName': 'WorkflowExecInputsByAssetGSI',
            'KeyConditionExpression': key_condition,
            'ScanIndexForward': False,
        }

        # Resume from a prior page if the caller supplied a continuation token. A token that cannot
        # be decoded is a caller error: continuing without it would silently serve page 1 again.
        resume_output_key = None
        # True once the input side is exhausted — said by the continuation, or reached by this page's
        # own walk. That is the case the date high-water cannot describe: the mark is the OLDEST date
        # served, and rows below it are unserved output-only rows sitting in the same range as the
        # already-served dual-role ones. Such a page identifies an already-served execution per row
        # instead (`_execution_reads_asset`), which distinguishes the two.
        inputs_drained = False
        # The oldest executionStartDate an earlier page already returned, and the execution at that
        # exact date that was served. Empty on the first page.
        served_through = ''
        served_through_id = ''
        starting_token = query_params.get('startingToken') if query_params else None
        if starting_token:
            # An opaque token (common.pagingToken): one not issued for this caller and request is
            # refused with 400 "Invalid pagination token" before either query runs.
            decoded = read_token(starting_token)
            if not isinstance(decoded, dict) or not decoded:
                return validation_error(
                    body={'message': "startingToken is invalid."}, event=event)
            (resume_inputs_key, resume_output_key, inputs_drained,
             served_through, served_through_id) = _split_asset_list_token(decoded)
            # The cursor IS the last row served, so it supplies both halves of the high-water mark.
            if resume_inputs_key:
                query_kwargs['ExclusiveStartKey'] = resume_inputs_key
                if not served_through:
                    served_through = resume_inputs_key.get('executionStartDate', '')
                    served_through_id = resume_inputs_key.get('workflowExecutionId', '')

        # Page the asset's inputs GSI newest-first (sorted by executionStartDate),
        # deduping by workflowExecutionId as we go (first-seen wins = newest input
        # row for that execution). Stop once MAX_EXECUTIONS_INSPECTED distinct
        # executions are collected so the downstream main-row fetch + Step Functions
        # describe_execution fan-out stays bounded.
        #
        # Each direction carries its own resume point, and the input side records whether it ran to
        # exhaustion: the budget is spent across both queries, so a page that fills up on either one
        # has to say where BOTH stand or the unread direction becomes unreachable.
        # Memoized for the whole listing, so the excludeStatus check during the walk, the authorization
        # pass and the response builder below share one read of each execution's main row.
        main_row_memo = {}

        def _fetch_main_row(execution_id):
            if execution_id not in main_row_memo:
                r = main_table.query(
                    KeyConditionExpression=Key('workflowExecutionId').eq(execution_id),
                    ScanIndexForward=False,
                )
                rows = r.get('Items', [])
                main_row_memo[execution_id] = rows[0] if rows else None
            return main_row_memo[execution_id]

        # Per-request memo of execution configuration rows, so the per-asset auth pass and the
        # outputTypes projection share one read per execution. Output-only executions seed it for free
        # below (the by-output-asset GSI item IS the config row); input-direction executions fill it
        # lazily through the config_row_loader threaded into the auth check.
        config_row_memo = {}
        # One enforcer for the whole listing, and one Tier-2 decision per candidate, shared by the
        # excludeStatus check during the walk and the authorization pass after it.
        casbin_enforcer = CasbinEnforcer(claims_and_roles) if len(claims_and_roles["tokens"]) > 0 else None
        access_decisions = {}

        def _authorize_candidate(candidate_id, input_item):
            """(allowed, reason) for one candidate, by the same _execution_access_check rule the
            details/logs paths use, memoized for the request."""
            if candidate_id not in access_decisions:
                if casbin_enforcer is None:
                    access_decisions[candidate_id] = (False, "no tokens")
                else:
                    # The workflow ids come from the input row when it carries them — written at launch
                    # from the same workflow as the main row — and otherwise from the main row, which
                    # the output-direction placeholder rows need because they carry no workflow ids.
                    authorization_item = input_item
                    if not input_item.get('workflowId', ''):
                        authorization_item = _fetch_main_row(candidate_id) or input_item

                    def _config_row_loader(eid=candidate_id):
                        # The one config-row read the auth pass pays for this candidate lands in the
                        # memo, so the outputTypes projection reuses it rather than re-reading.
                        if eid not in config_row_memo:
                            config_row_memo[eid] = get_workflow_execution_configuration_row(eid)
                        return config_row_memo[eid]

                    access_decisions[candidate_id] = _execution_access_check(
                        candidate_id, authorization_item, "GET", casbin_enforcer=casbin_enforcer,
                        config_row_loader=_config_row_loader)
            return access_decisions[candidate_id]

        # excludeStatus (validated by the route handler). It is applied only to a candidate that has
        # passed the read check: such a candidate whose stored status it names is dropped DURING the
        # walk, before the page is cut, so the page is filled from the rows that remain and the cursor
        # moves past the dropped ones. A candidate the caller may not read is never dropped here — it
        # is handled exactly as it is without the parameter (it takes its place in the walk and the
        # authorization pass withholds it), so the page and its cursor do not depend on the status of
        # an execution the caller cannot read. Each status check is the memoized main-row read every
        # listed row already costs. At most MAX_EXECUTIONS_INSPECTED rows are dropped per page; a page
        # that reaches that bound stops at the last row it decided, with a continuation and a warning.
        # Empty: the walk is exactly as before.
        excluded_statuses, _message = parse_list_status_filter(query_params)
        excluded_ids = set()
        exclusion_drops = 0
        exclusion_budget_spent = False

        def _is_excluded(execution_id, input_item):
            allowed, _reason = _authorize_candidate(execution_id, input_item)
            if not allowed:
                return False
            row = _fetch_main_row(execution_id) or {}
            return row.get('executionStatus', '') in excluded_statuses

        deduped_inputs = {}
        # The caller's pageSize bounds the page, and MAX_EXECUTIONS_INSPECTED bounds the work; the
        # walk stops at whichever comes first. Capping HERE rather than slicing the finished list is
        # what keeps NextToken correct — the resume key is recorded against the last row actually
        # collected, so a smaller page defers the remainder instead of skipping it.
        try:
            requested_page_size = int(str(query_params.get('pageSize') or '0').strip())
        except (TypeError, ValueError):
            requested_page_size = 0
        inspect_cap = (min(MAX_EXECUTIONS_INSPECTED, requested_page_size)
                       if requested_page_size > 0 else MAX_EXECUTIONS_INSPECTED)
        bounded = False
        last_evaluated_key = None
        output_last_evaluated_key = None
        last_input_row_key = None
        # Declared with the other cursor state, not inside the output block: the token build below
        # reads it, and an input-side cap can skip that block entirely.
        last_output_row_key = None
        # Reads spent asking whether an output-direction candidate was already served through the input
        # direction. Only a page carrying a high-water mark spends any — a first page has served
        # nothing to check against — and a page whose inputs drain mid-request spends them too.
        input_row_probes = 0
        # Set when THAT budget - not the executions-inspected one - is what cut the page short. The two
        # name different limits, so a page stopped by the probe budget must not report the inspected
        # limit: the number it would quote is not the number that bound it.
        probe_budget_spent = False
        if inputs_drained:
            resp = {'Items': []}
        else:
            resp = inputs_table.query(**query_kwargs)
        while True:
            for input_item in resp.get('Items', []):
                execution_id = input_item.get('workflowExecutionId', '')
                if not execution_id or execution_id in deduped_inputs or execution_id in excluded_ids:
                    continue
                if excluded_statuses:
                    if exclusion_drops >= MAX_EXECUTIONS_INSPECTED:
                        # The check budget is spent, so this row cannot be decided: resume at the last
                        # row this page decided (kept or dropped), deferring this one.
                        bounded = True
                        exclusion_budget_spent = True
                        last_evaluated_key = last_input_row_key or resp.get('LastEvaluatedKey')
                        if last_input_row_key:
                            served_through = (last_input_row_key.get('executionStartDate', '')
                                              or served_through)
                            served_through_id = (last_input_row_key.get('workflowExecutionId', '')
                                                 or served_through_id)
                        break
                    if _is_excluded(execution_id, input_item):
                        exclusion_drops += 1
                        excluded_ids.add(execution_id)
                        last_input_row_key = _asset_list_input_row_key(input_item)
                        continue
                deduped_inputs[execution_id] = input_item
                last_input_row_key = _asset_list_input_row_key(input_item)
                if len(deduped_inputs) >= inspect_cap:
                    bounded = True
                    # Resume after the last row COLLECTED, not at the end of the DynamoDB page. The
                    # query reads a whole page (up to its Limit) while the cap can stop part-way
                    # through it, so `resp['LastEvaluatedKey']` points past rows this page never
                    # returned — resuming there skips them, and re-reading the page repeats the ones
                    # already served. The row-derived key is used whenever it is available, and the
                    # server's key only as the fallback for a page that yielded no new row.
                    last_evaluated_key = last_input_row_key or resp.get('LastEvaluatedKey')
                    # Advance the high-water mark to the row this page stops at. The GSI is walked
                    # newest-first, so the last row served is the oldest one served, and the output
                    # walk on a later page uses it to skip what the input direction already returned.
                    if last_input_row_key:
                        served_through = last_input_row_key.get('executionStartDate', '') or served_through
                        served_through_id = last_input_row_key.get('workflowExecutionId', '') or served_through_id
                    break
            if bounded or 'LastEvaluatedKey' not in resp:
                inputs_drained = inputs_drained or not bounded
                break
            query_kwargs['ExclusiveStartKey'] = resp['LastEvaluatedKey']
            resp = inputs_table.query(**query_kwargs)

        if bounded:
            logger.warning(
                "executionService inspected the most recent %d executions for asset %s; "
                "older executions were not listed", inspect_cap, asset_id)

        # An asset's history is the UNION of runs that read it and runs that wrote to it. The output
        # direction cannot be found through the inputs GSI at all: a results-only or
        # generate-from-nothing pipeline (inputFileArity 'none') writes no input rows, so its output
        # target is its only association with the asset.
        #
        # Queried second and merged, so an execution that is BOTH an input and the output target keeps
        # its input row (first-seen wins) and is listed once. Bounded by the same
        # MAX_EXECUTIONS_INSPECTED budget across both directions.
        # A page that spent its excludeStatus check budget on the input side stops there, with the input
        # cursor, rather than starting the output walk.
        if len(deduped_inputs) < inspect_cap and not exclusion_budget_spent:
            cfg_table = dynamodb.Table(workflow_execution_configuration_table)
            output_key_condition = Key('outputDatabaseId:outputAssetId').eq(
                er.output_asset_partition_key(database_id, asset_id))
            # An earlier page's oldest served row can bound this query from above. Both GSIs are walked
            # newest-first, so anything at or newer than that date has already been returned — through
            # the INPUT direction, which this query cannot see: dedupe is per-request, so a dual-role
            # execution (an input for this asset AND its output target) would otherwise be served
            # again on the page that first reaches the output side.
            #
            # NOT applied once the input side is exhausted, which is every page that reaches here: the
            # gate above is "the input walk did not fill the budget", and a walk that does not fill it
            # has drained. The bound rests on "newer than the mark was served", which holds only while
            # the input walk is still descending — after it drains, the mark is the OLDEST input row
            # served, and output-only rows newer than it were never served by either direction, so
            # bounding there would hide them permanently with no cursor left to reach them by, and the
            # output cursor (newer than the mark in that case) would fall outside the range. Such a
            # page identifies an already-served execution per row instead, which leaves the caller's
            # own filterEndDate as this query's only upper bound.
            output_upper_bound = filter_end_date
            if (served_through and not inputs_drained
                    and (not output_upper_bound or served_through < output_upper_bound)):
                output_upper_bound = served_through
            if output_upper_bound:
                # `between` is inclusive, so a row at exactly the boundary date is still returned; the
                # per-row guard below drops it. Keeping the bound inclusive is deliberate — excluding
                # it would need a synthesized "just below" timestamp, and two executions can legitimately
                # share a start date, so an exclusive bound could skip a sibling that was never served.
                output_key_condition = output_key_condition & Key('executionStartDate').between(
                    filter_start_date, output_upper_bound)
            else:
                output_key_condition = output_key_condition & Key('executionStartDate').gte(
                    filter_start_date)
            output_kwargs = {
                'IndexName': 'WorkflowExecConfigByOutputAssetGSI',  # pragma: allowlist secret
                'KeyConditionExpression': output_key_condition,
                'ScanIndexForward': False,
            }
            if resume_output_key:
                output_kwargs['ExclusiveStartKey'] = resume_output_key
            try:
                out_resp = cfg_table.query(**output_kwargs)
                while True:
                    for cfg_item in out_resp.get('Items', []):
                        if input_row_probes >= MAX_ASSET_LIST_INPUT_ROW_PROBES:
                            # The probe budget is spent, so this row cannot be decided. Checked BEFORE
                            # the cursor advances, so the cursor still names the last row this page
                            # fully evaluated and the undecided row is deferred rather than skipped.
                            # The page consumed a whole budget's worth of rows before reaching here, so
                            # the next request resumes further down and the walk makes progress.
                            bounded = True
                            probe_budget_spent = True
                            output_last_evaluated_key = (
                                last_output_row_key or out_resp.get('LastEvaluatedKey'))
                            break
                        if excluded_statuses and exclusion_drops >= MAX_EXECUTIONS_INSPECTED:
                            # Same deferral for the excludeStatus check budget.
                            bounded = True
                            exclusion_budget_spent = True
                            output_last_evaluated_key = (
                                last_output_row_key or out_resp.get('LastEvaluatedKey'))
                            break
                        execution_id = cfg_item.get('workflowExecutionId', '')
                        last_output_row_key = (_asset_list_output_row_key(cfg_item)
                                              or last_output_row_key)
                        if (not execution_id or execution_id in deduped_inputs
                                or execution_id in excluded_ids):
                            continue
                        row_date = cfg_item.get('executionStartDate', '')
                        if inputs_drained and served_through:
                            # The input side is exhausted, so "already served" is exactly "this
                            # execution has an input row for this asset" — asked of the row itself
                            # rather than inferred from a date, because at this point the served and
                            # the unserved share one date range. A row older than the mark cannot be
                            # one of them (the input walk has drained, and an input row older than the
                            # mark was served by THIS page and deduped above), which keeps the reads off
                            # the tail of the walk. The budget on these reads is enforced at the top of
                            # this loop.
                            if row_date >= served_through:
                                input_row_probes += 1
                                if _execution_reads_asset(
                                        inputs_table, execution_id, partition_key):
                                    continue
                        elif served_through and (row_date > served_through
                                                 or (row_date == served_through
                                                     and execution_id == served_through_id)):
                            # The counterpart, for a page whose input walk is still descending and whose
                            # range the mark therefore bounds: that bound is inclusive, so rows at
                            # exactly the high-water date still arrive. Newer than it was already
                            # served. AT it, only the one execution the cursor names was served — two
                            # executions can share a start date, so dropping the whole date would lose
                            # a sibling never returned.
                            continue
                        if excluded_statuses:
                            # The configuration row is this GSI item, so the read check reuses it.
                            config_row_memo.setdefault(execution_id, cfg_item)
                            placeholder = {'workflowExecutionId': execution_id}
                            if _is_excluded(execution_id, placeholder):
                                exclusion_drops += 1
                                excluded_ids.add(execution_id)
                                continue
                        # A placeholder input row: this execution has no input file for the asset (it
                        # only wrote here), so the per-row input fields the response builder reads are
                        # absent by design rather than missing.
                        deduped_inputs[execution_id] = {
                            'workflowExecutionId': execution_id,
                            'databaseId': database_id,
                            'assetId': asset_id,
                            'executionStartDate': cfg_item.get('executionStartDate', ''),
                        }
                        # The cfg_item IS this execution's configuration row (read from the
                        # by-output-asset GSI), so seed the config-row memo with it for free — the
                        # auth pass and the outputTypes projection below then cost no extra read for an
                        # output-only execution.
                        config_row_memo[execution_id] = cfg_item
                        if len(deduped_inputs) >= inspect_cap:
                            bounded = True
                            # Same precedence as the input direction: resume after the last row
                            # COLLECTED, since the cap can stop part-way through a query page and the
                            # server's key points past rows this page never returned.
                            output_last_evaluated_key = (last_output_row_key
                                                         or out_resp.get('LastEvaluatedKey'))
                            break
                    if bounded or 'LastEvaluatedKey' not in out_resp:
                        break
                    output_kwargs['ExclusiveStartKey'] = out_resp['LastEvaluatedKey']
                    out_resp = cfg_table.query(**output_kwargs)
            except Exception as e:
                # Best-effort: the input-matched executions are still returned. A missing index on an
                # un-migrated deployment must degrade the listing, not fail it.
                logger.warning(f"Could not list executions by output asset (non-fatal): {e}")

        def _describe(arn):
            if not arn:
                return None
            try:
                return sfn.describe_execution(executionArn=arn)
            except Exception as e:
                logger.exception(e)
                return None

        def _persist(item):
            # Persist the lazily-reconciled main row (status/dates/sync-time/log/error) to V2.
            #
            # A reconcile that writes any attribute a COMPLETING writer owns takes the shared terminal
            # guard: the poll and this write are separate calls, so the end-state lambda can finish the
            # execution in between, and its status — written from inside the state machine, with the log
            # it captured at completion — is the authoritative one. Keyed on the attributes rather than
            # on the status value, so a poll reporting a stop date under some other status is guarded
            # too. A sync-stamp-only write needs no guard: it touches nothing a terminal writer owns,
            # and guarding it would leave a row that somehow holds a terminal status without a stop date
            # re-polling Step Functions on every request.
            #
            # A terminal status this poll wrote is one no other writer recorded, so the completion event
            # has not been published either: the reconcile that won the guard announces it.
            written = _persist_reconciled_main_row(
                main_table, item, LIST_RECONCILED_MAIN_ROW_ATTRIBUTES,
                only_if_not_terminal=any(
                    attr in item for attr in COMPLETION_OWNED_MAIN_ROW_ATTRIBUTES))
            if written:
                _announce_reconciled_completion(
                    main_row_memo.get(item.get('workflowExecutionId', '')), item)

        log_capture_deadline = time.monotonic() + RECONCILE_LOG_CAPTURE_BUDGET_SECONDS

        def _fetch_execution_log_and_error(execution_id, main_item, describe_response):
            return _terminal_log_and_error(
                execution_id, main_item, describe_response, deadline=log_capture_deadline)

        # Tier-2 once per deduped execution, evaluated by the same _execution_access_check rule the
        # details/logs paths use, so a row this tab lists cannot 403 when it is opened. Enforcing GET on
        # the REQUESTED asset alone (done above) is not enough: an execution that also read another asset,
        # or wrote into one, exposes that asset's data too, and the details path requires GET on every one
        # of them.
        #
        # The workflow ids come from the input row when it carries them — authoritative-by-construction,
        # written at launch from the same workflow as the main row — and otherwise from the main row,
        # which the output-direction placeholder rows need because they are synthesized from the
        # configuration index and carry no workflow ids. Either way the read is the memoized one the
        # response builder also uses. One enforcer for the whole listing, and the configuration row is
        # read lazily per candidate, only after its workflow GET passes.
        authorized_inputs = []
        for input_item in deduped_inputs.values():
            if casbin_enforcer is None:
                continue
            candidate_id = input_item.get('workflowExecutionId', '')
            allowed, reason = _authorize_candidate(candidate_id, input_item)
            if allowed:
                authorized_inputs.append(input_item)
            else:
                logger.info(f"Execution {candidate_id} is not listed for asset {asset_id}: {reason}")

        # Each direction (input-side, then output-target) is read newest-first, but they are read as
        # two separate queries and concatenated — so without this the output-only executions all trail
        # the input-side ones regardless of date, and an asset whose newest activity was a pipeline
        # writing INTO it shows that run below much older entries. Sorted here rather than in each
        # caller so the API, the web tab, and the CLI all get one chronological list.
        authorized_inputs.sort(key=lambda i: i.get('executionStartDate') or '', reverse=True)

        items = build_execution_items(
            input_items=authorized_inputs,
            fetch_main_row=_fetch_main_row,
            describe_execution=_describe,
            persist_main_row=_persist,
            workflow_id_filter=workflow_id or '',
            workflow_database_id=workflow_database_id or '',
            fetch_execution_log_and_error=_fetch_execution_log_and_error,
            on_terminal_observed=_settle_reconciled_terminal,
            config_rows=config_row_memo,
        )

        # Apply the optional equality filters (same semantics as the global board) so the asset
        # Executions tab's filters work.
        #
        # workflowId / workflowDatabaseId are accepted as QUERY parameters here in addition to the
        # `.../executions/{workflowId}` path form threaded through build_execution_items above. The
        # path form cannot be driven from a browser: its companion `workflowDatabaseId` is read from
        # a GET request BODY, which fetch/XHR cannot send. So a UI restricted to the path form could
        # only ever supply half the composite key.
        #
        # These are matched per FIELD (via _global_list_matches_filters) rather than against the
        # `workflowDatabaseId:workflowId` composite the path form builds. That difference is
        # load-bearing: the composite comparison treats a missing database as the empty string, so
        # `workflowId` alone yields the key ":wf1", which matches no row and returns an empty list
        # with no indication the filter was the cause. Per-field equality makes a database-less
        # workflow filter behave as asked instead.
        extra_filters = {
            "workflowId": (query_params.get("workflowId") or "").strip(),
            "workflowDatabaseId": (query_params.get("workflowDatabaseId") or "").strip(),
            "status": (query_params.get("status") or "").strip(),
            "triggerType": _stored_trigger_type(query_params.get("triggerType")),
            "groupId": (query_params.get("groupId") or "").strip(),
            "triggeredByUserId": (query_params.get("triggeredByUserId") or "").strip(),
        }
        # System runs: hidden unless asked for, or unless the listing is scoped to one system
        # workflow — by the path form (workflowId + the body's workflowDatabaseId) or by the query form.
        # A post-filter like the equality filters above, so the index cursor stays correct and a page
        # can come back short (or empty) with a NextToken, exactly as a filtered page does today.
        # The path form's database arrives in the request body, which a browser cannot send on a GET,
        # so the query form's workflowDatabaseId completes it as well.
        scoped_workflow_id = workflow_id or extra_filters["workflowId"]
        scoped_workflow_database_id = ((workflow_database_id if workflow_id else '')
                                       or extra_filters["workflowDatabaseId"])
        include_system = _resolve_include_system(
            include_system_explicit, casbin_enforcer,
            scoped_workflow_database_id or '', scoped_workflow_id or '',
            trigger_type=extra_filters["triggerType"], group_id=extra_filters["groupId"])
        if not include_system:
            extra_filters["excludeSystem"] = True
        # The walk excluded on the STORED status; a row this request's reconcile moved into an
        # excluded status is dropped here too.
        if excluded_statuses:
            extra_filters["excludeStatus"] = excluded_statuses
        if any(extra_filters.values()):
            items = [it for it in items if _global_list_matches_filters(it, extra_filters)]

        # Surface the effective start-date filter that was applied (the caller's filterStartDate
        # or the default 90-days-before-now), so the response is self-describing. The upper bound is
        # echoed only when the caller supplied one — there is no default end date. includeSystem
        # echoes whether system runs were included.
        result = {"Items": items, "filterStartDate": filter_start_date,
                  "includeSystem": include_system}
        if filter_end_date:
            result["filterEndDate"] = filter_end_date

        # Surface a continuation token when the candidate set was capped with more
        # rows available, so large assets are not silently cut off at the newest 200.
        #
        # The token names where EACH direction stands: the input cursor while that query still has
        # rows, then `inputsDone` plus the output cursor once it is drained. A cap reached through the
        # output query is therefore just as continuable as one reached through the inputs — and an
        # output-only execution (inputFileArity 'none') stays reachable, since the output direction is
        # walked in sequence rather than restarted from the newest row on every page.
        if bounded:
            # An input walk that EXHAUSTED still served its oldest row, so the mark advances to it —
            # without this, a page whose inputs drained and whose output walk then capped emitted no
            # mark at all, and the next page re-served every dual-role execution below its cursor.
            #
            # Advanced HERE, after the output walk, and deliberately not where the row was read: while
            # the walk is running the mark still means "what an EARLIER page served", which is what
            # bounds the output range and drops rows above it. Advancing it before the output walk would
            # narrow this page's own output query to the oldest input row it just served and drop every
            # output-only execution newer than that — trading a duplicate for a row no page returns.
            if inputs_drained and last_input_row_key:
                served_through = last_input_row_key.get('executionStartDate', '') or served_through
                served_through_id = (last_input_row_key.get('workflowExecutionId', '')
                                     or served_through_id)
            token_payload = {}
            if inputs_drained:
                token_payload['inputsDone'] = True
            elif last_evaluated_key:
                token_payload['inputsKey'] = last_evaluated_key
            # Carried forward explicitly. Once the inputs drain there is no inputsKey to derive it
            # from, yet the output walk still needs to know which executions earlier pages returned
            # through the input direction — without it, the page that first reaches the output side
            # re-serves every dual-role execution.
            if served_through:
                token_payload['servedThrough'] = served_through
                if served_through_id:
                    token_payload['servedThroughId'] = served_through_id
            if output_last_evaluated_key:
                token_payload['outputKey'] = output_last_evaluated_key
            if 'inputsKey' in token_payload or 'outputKey' in token_payload:
                result["NextToken"] = issue_token(token_payload)
            # Named so a capped page reads as a stated bound rather than the end of the asset's
            # history. The advice matches what the response offers: a token is present whenever the
            # walk can continue, and its absence means this really is the end.
            continuation = ("continue with NextToken to see the rest"
                            if "NextToken" in result else
                            "narrow the date range to see the rest")
            # Only a SERVER-side budget is a withheld-rows condition worth warning about. A page bounded
            # by the caller's own pageSize is an ordinary page: it carries NextToken and warning-free
            # output, so a client paging normally is not told its request hit a limit. The probe budget
            # is checked first and reported on its own terms - it is a different limit with a different
            # number, and it binds whatever pageSize the caller asked for.
            if probe_budget_spent:
                result["warnings"] = [
                    f"This page reached the limit of {MAX_ASSET_LIST_INPUT_ROW_PROBES} checks for "
                    f"executions an earlier page already listed, so older executions are not listed. "
                    f"Narrow the filters or {continuation}."]
            elif exclusion_budget_spent:
                result["warnings"] = [
                    f"This page reached the limit of {MAX_EXECUTIONS_INSPECTED} executions checked "
                    f"against excludeStatus, so older executions are not listed. Narrow the filters "
                    f"or {continuation}."]
            elif inspect_cap >= MAX_EXECUTIONS_INSPECTED:
                result["warnings"] = [
                    f"This page reached the limit of {MAX_EXECUTIONS_INSPECTED} executions inspected "
                    f"for this asset, so older executions are not listed. Narrow the filters or "
                    f"{continuation}."]

        return success(body={'message': result})
    else:
        return authorization_error(body={'message': "Not Authorized"})


def get_execution_main_row(execution_id, consistent_read=False):
    """Fetch the single V2 main execution row by workflowExecutionId (PK), or None."""
    return ea.read_execution_main_row(dynamodb.Table(workflow_execution_database_v2), execution_id,
                                      consistent_read=consistent_read)


def get_pipeline_execution_rows(execution_id):
    """All PipelineExecutions rows for an execution, via PipelineExecByWorkflowExecGSI
    (PK workflowExecutionId). Returns a list (possibly empty)."""
    pexec_table = dynamodb.Table(pipeline_executions_table)
    items = []
    query_kwargs = {
        'IndexName': 'PipelineExecByWorkflowExecGSI',
        'KeyConditionExpression': Key('workflowExecutionId').eq(execution_id),
    }
    resp = pexec_table.query(**query_kwargs)
    while True:
        items.extend(resp.get('Items', []))
        if 'LastEvaluatedKey' not in resp:
            break
        query_kwargs['ExclusiveStartKey'] = resp['LastEvaluatedKey']
        resp = pexec_table.query(**query_kwargs)
    return items


def get_execution_input_assets(execution_id):
    """Distinct (databaseId, assetId) input-file assets tied to an execution
    (`executionAccess.read_execution_input_assets`), so a read or an abort can enforce the asset-level
    action on every asset the run touched."""
    return ea.read_execution_input_assets(dynamodb.Table(workflow_execution_inputs_table), execution_id)


# The abort's `warnings` entry when the outer state machine execution could not be confirmed stopped.
MAIN_EXECUTION_STOP_UNCONFIRMED_WARNING = (
    "The workflow execution could not be confirmed stopped and may still be running; any concurrency "
    "lock it holds is kept until it ends. Repeat the abort to retry the stop.")


QUEUED_ABORT_REMOVED = "removed"
QUEUED_ABORT_REQUESTED = "requested"
QUEUED_ABORT_STARTED = "started"


def _present_queued_pipeline_rows(main_item, rows):
    """A run waiting in the workflow execution queue has started no step: present every step of a QUEUED run
    with no execution ARN as NEW with no start date. A run queued before the launch wrote its first step NEW
    stored that step RUNNING; the details view (and the CLI, MCP and web, which show it) must not report a
    step running while the run waits. The stored rows are not changed; the promoter sets step 1 RUNNING when
    the run starts."""
    if (main_item.get('executionStatus') != eqm.EXECUTION_STATUS_QUEUED
            or main_item.get('workflow_execution_arn')):
        return rows
    presented = []
    for row in rows:
        if row.get('executionStatus') == 'RUNNING':
            row = dict(row, executionStatus='NEW', executionStartDate='')
        presented.append(row)
    return presented


def _remove_queued_run(execution_id, main_item):
    """Take a QUEUED run out of the queue for an abort.

    The queued row is the one thing the abort and the promoter both want, so a conditional delete of it
    decides who wins. REMOVED: this call won, the run never starts. Otherwise the promoter claimed the run:
    with no execution ARN recorded yet the abort sets ``abortRequested`` (guarded on the ARN still being
    empty), and the promoter stops the run it starts; REQUESTED. If the ARN is there by then the run
    started first: STARTED, and the caller aborts it as a running execution."""
    lane = main_item.get('queueLane', '')
    queue_key = main_item.get('queueKey', '')
    # The table is deployed and named whatever the switch says, so a run queued before the queue was turned
    # off is still taken out of it here.
    queue_table = dynamodb.Table(get_table_name(ResourceKeys.WORKFLOW_EXECUTION_QUEUE_STORAGE_TABLE))
    if lane and queue_key and eqm.abort_queued(queue_table, lane, queue_key):
        return QUEUED_ABORT_REMOVED
    if not eqm.config_from_env().enabled and not main_item.get('workflow_execution_arn'):
        # No promoter is deployed with the queue off, so nothing can have claimed the run: end it here.
        return QUEUED_ABORT_REMOVED
    try:
        dynamodb.Table(workflow_execution_database_v2).update_item(
            Key={'workflowExecutionId': execution_id,
                 'workflowDatabaseId:workflowId': main_item.get('workflowDatabaseId:workflowId', '')},
            UpdateExpression='SET abortRequested = :t',
            ConditionExpression='executionStatus = :q AND (attribute_not_exists(workflow_execution_arn) '
                                'OR workflow_execution_arn = :empty)',
            ExpressionAttributeValues={':t': True, ':q': eqm.EXECUTION_STATUS_QUEUED, ':empty': ''})
        return QUEUED_ABORT_REQUESTED
    except botocore.exceptions.ClientError as e:
        if e.response.get('Error', {}).get('Code') != 'ConditionalCheckFailedException':
            raise
        return QUEUED_ABORT_STARTED


def _stop_sfn_execution(execution_arn):
    """Best-effort Step Functions StopExecution for the abort. Returns True when the execution runs no
    further: the stop succeeded, there is no execution to stop, or the stop failed and DescribeExecution
    shows the execution ended. False when it may still be running; the abort then keeps its locks."""
    if not execution_arn:
        return True
    try:
        sfn.stop_execution(executionArn=execution_arn)
        return True
    except sfn.exceptions.ExecutionDoesNotExist:
        logger.info(f"Execution already gone (nothing to stop): {execution_arn}")
        return True
    except botocore.exceptions.ClientError as e:
        logger.warning(f"Could not stop execution {execution_arn} (continuing): {e}")
        return el.sfn_execution_has_ended(sfn, execution_arn)


def _stop_sfn_execution_reporting(execution_arn):
    """Best-effort Step Functions StopExecution for a registered sub-execution. Returns
    (ok, reason); a missing/already-stopped execution is ok, a real failure (e.g. AccessDenied)
    returns its error code as reason for the caller to surface as a warning."""
    if not execution_arn:
        return True, ""
    try:
        sfn.stop_execution(executionArn=execution_arn)
        return True, ""
    except sfn.exceptions.ExecutionDoesNotExist:
        return True, ""
    except botocore.exceptions.ClientError as e:
        code = e.response.get('Error', {}).get('Code', '')
        # Already-stopped is benign; anything else is a real warning.
        if code in ('ExecutionAlreadyStopped', 'ExecutionLimitExceeded'):
            return True, ""
        logger.warning(f"Could not stop registered sub-execution {execution_arn}: {e}")
        return False, code or str(e)
    except Exception as e:
        logger.warning(f"Could not stop registered sub-execution {execution_arn}: {e}")
        return False, str(e)


def _terminate_batch_job_reporting(job_id):
    """Best-effort AWS Batch TerminateJob for a registered job. Returns (ok, reason).

    A job already in a terminal state is accepted rather than reported: TerminateJob is a no-op on a
    finished job, and an abort racing a job that just completed is normal, not a failure. A real
    failure (a missing permission, say) returns its error code so the caller can surface a warning
    naming what was left running.
    """
    if not job_id:
        return True, ""
    try:
        batch_client.terminate_job(jobId=job_id, reason="Aborted by VAMS execution abort")
        return True, ""
    except botocore.exceptions.ClientError as e:
        code = e.response.get('Error', {}).get('Code', '')
        logger.warning(f"Could not terminate registered Batch job {job_id}: {e}")
        return False, code or str(e)
    except Exception as e:
        logger.warning(f"Could not terminate registered Batch job {job_id}: {e}")
        return False, str(e)


def _cancel_deadline_job_reporting(farm_id, queue_id, job_id):
    """Best-effort Deadline Cloud cancel of a farm job. Returns (ok, reason).

    The Deadline task runs through `createJob.waitForTaskToken`, so Step Functions does NOT own the
    job — stopping the state machine abandons the token and leaves the farm rendering, which is why
    an explicit cancel exists rather than relying on the parent stop.

    The client is forwarded from this module rather than resolved inside the shared helper, so the
    abort path's client is the one used and the failure path supplies its own.
    """
    return eo.cancel_deadline_job_reporting(farm_id, queue_id, job_id,
                                            deadline_client=deadline_client)


# Sub-process resource types the abort path can stop (mirrors registerPipelineExecution). The set and
# the per-type constants are shared with the failure path in common.workflows.executionOutputs so the
# two cannot diverge on what is abortable; other registered types are tracked and displayed but left
# running, and the abort response names them under `notAbortable`.
RESOURCE_TYPE_STEP_FUNCTIONS_EXECUTION = eo.RESOURCE_TYPE_STEP_FUNCTIONS_EXECUTION
# An AWS Batch job a pipeline submitted ITSELF. A job submitted by a nested state machine through the
# Step Functions `.sync` integration needs no entry here: Step Functions owns that job's lifecycle, so
# stopping the sub-execution already terminates it.
RESOURCE_TYPE_BATCH_JOB = eo.RESOURCE_TYPE_BATCH_JOB
# A Deadline Cloud farm job the workflow submitted through createJob.waitForTaskToken. Step Functions
# owns the token, not the job, so stopping the execution leaves the job running on the farm.
RESOURCE_TYPE_DEADLINE_CLOUD_JOB = eo.RESOURCE_TYPE_DEADLINE_CLOUD_JOB
# A SageMaker training job / pipeline execution a pipeline registered in the deployment account.
RESOURCE_TYPE_SAGEMAKER_TRAINING_JOB = eo.RESOURCE_TYPE_SAGEMAKER_TRAINING_JOB
RESOURCE_TYPE_SAGEMAKER_PIPELINE_EXECUTION = eo.RESOURCE_TYPE_SAGEMAKER_PIPELINE_EXECUTION
ABORTABLE_RESOURCE_TYPES = eo.ABORTABLE_RESOURCE_TYPES

# The discovery constants and helpers are shared with the failure path in
# common.workflows.executionOutputs, so the two cannot diverge on which jobs they find. Re-exported
# here because the abort path reads them directly.
DEADLINE_PIPELINE_EXECUTION_PARAMETER = eo.DEADLINE_PIPELINE_EXECUTION_PARAMETER
DEADLINE_DISCOVERY_MAX_JOBS = eo.DEADLINE_DISCOVERY_MAX_JOBS
DEADLINE_TERMINAL_TASK_RUN_STATUSES = eo.DEADLINE_TERMINAL_TASK_RUN_STATUSES


def _deadline_farm_queue_for_pipeline(pipeline_row):
    """(farmId, queueId) for a DeadlineCloud pipeline execution, read from its pipeline DEFINITION.

    The definition reader is forwarded from this module rather than resolved inside the shared
    helper: the pipeline table is read here, and executionOutputs is imported by lambdas that hold
    no read on it.
    """
    return eo.deadline_farm_queue_for_pipeline(pipeline_row, get_pipeline_definition)


def _discover_deadline_job_id(farm_id, queue_id, pipeline_execution_id):
    """The id of the still-running Deadline job this pipeline execution submitted, or "".

    Why discovery exists rather than relying on the registration alone: the job is registered by the
    job-status callback, which only runs when Deadline emits a status CHANGE. A job that is submitted
    and sits queued — no worker has picked it up yet — produces no status change, so there is nothing
    to register from and the registration-driven cancel has no id to act on. Every submitted job does
    carry the pipeline execution id as a reserved job parameter, so it can be found from the
    execution being aborted without any event having occurred.
    """
    return eo.discover_deadline_job_id(farm_id, queue_id, pipeline_execution_id,
                                       deadline_client=deadline_client)


def _abort_registered_sub_process(sub):
    """Best-effort abort of one registered sub-process. Dispatches on the entry's resourceType.

    Returns a non-fatal warning string when the sub-process could not be stopped (a real stop failure,
    or a resource type VAMS cannot stop), or "" when nothing needs to be surfaced (stopped cleanly, or
    no actionable locator). The structured record of a type VAMS cannot stop is `_not_abortable_entry`,
    kept separate so this return stays a plain string. The returned message names the sub-process by
    its display identifier (never a full ARN); the full ARN is logged. Never raises."""
    resource_type = sub.get("resourceType", "") or RESOURCE_TYPE_STEP_FUNCTIONS_EXECUTION
    if resource_type == RESOURCE_TYPE_STEP_FUNCTIONS_EXECUTION:
        execution_arn = sub.get("executionArn", "")
        if not execution_arn:
            return ""
        ok, err = _stop_sfn_execution_reporting(execution_arn)
        if not ok:
            return f"Sub-process abort failed for {eo.display_identifier(execution_arn)}: {err}"
        return ""
    if resource_type == RESOURCE_TYPE_BATCH_JOB:
        # Only pipelines that submit their Batch job THEMSELVES register it: when a nested state
        # machine submits through the Step Functions `.sync` integration, Step Functions owns the
        # job and stopping that execution already terminates it. A self-submitted job has no such
        # owner, so without this it would keep running (and billing) after an abort.
        job_id = sub.get("jobId", "") or sub.get("jobArn", "")
        if not job_id:
            return ""
        ok, err = _terminate_batch_job_reporting(job_id)
        if not ok:
            return f"Sub-process abort failed for Batch job {eo.display_identifier(job_id)}: {err}"
        return ""
    if resource_type == RESOURCE_TYPE_DEADLINE_CLOUD_JOB:
        farm_id = sub.get("farmId", "")
        queue_id = sub.get("queueId", "")
        job_id = sub.get("jobId", "")
        if not job_id:
            return ""
        if not (farm_id and queue_id):
            # A locator with no farm or queue cannot address a job, so nothing is cancelled - but the
            # job was registered, so it is named rather than dropped. Staying silent here would report a
            # clean abort while a farm job kept running, which is the one outcome this return value
            # exists to prevent; every other unaddressable type reaches the same conclusion below.
            logger.info(f"Registered Deadline Cloud job {job_id} names no farm or queue; "
                        f"it cannot be cancelled.")
            return (f"Sub-process abort failed for Deadline Cloud job {job_id}: its registration names "
                    f"no farm or queue, so it could not be cancelled; it may still be running on the "
                    f"farm.")
        ok, err = _cancel_deadline_job_reporting(farm_id, queue_id, job_id)
        if not ok:
            return (f"Sub-process abort failed for Deadline Cloud job {job_id}: {err}; it may still "
                    f"be running on the farm.")
        return ""
    if resource_type in (RESOURCE_TYPE_SAGEMAKER_TRAINING_JOB,
                         RESOURCE_TYPE_SAGEMAKER_PIPELINE_EXECUTION):
        # Shared with the failure path so the two cannot diverge on how a SageMaker job is stopped or
        # which stop errors are the normal already-finished race. The abort path's client is the one
        # used; a None client is reported as left running.
        return eo.stop_registered_sub_process(sub, sagemaker_client=sagemaker_client)
    # A type VAMS cannot stop (an external bridge's own compute, say). Surface what was left running.
    locator = eo.sub_process_locator(sub)
    logger.info(f"Registered sub-process of type '{resource_type}' cannot be aborted by VAMS: {locator}")
    return (f"Sub-process of type '{resource_type}' ({eo.display_identifier(locator)}) could not be "
            f"aborted: VAMS cannot stop this resource type; it may still be running.")


def _sends_stop_request(sub):
    """Whether `_abort_registered_sub_process` sends a stop request for this registration: an abortable
    type that carries the locator its stop call addresses. Mirrors that dispatcher's locator checks."""
    resource_type = sub.get("resourceType", "") or RESOURCE_TYPE_STEP_FUNCTIONS_EXECUTION
    if resource_type == RESOURCE_TYPE_STEP_FUNCTIONS_EXECUTION:
        return bool(sub.get("executionArn"))
    if resource_type == RESOURCE_TYPE_BATCH_JOB:
        return bool(sub.get("jobId") or sub.get("jobArn"))
    if resource_type == RESOURCE_TYPE_DEADLINE_CLOUD_JOB:
        return bool(sub.get("jobId") and sub.get("farmId") and sub.get("queueId"))
    if resource_type == RESOURCE_TYPE_SAGEMAKER_TRAINING_JOB:
        return bool(sub.get("trainingJobArn"))
    if resource_type == RESOURCE_TYPE_SAGEMAKER_PIPELINE_EXECUTION:
        return bool(sub.get("pipelineExecutionArn"))
    return False


def _not_abortable_entry(sub):
    """The structured record of a registered sub-process VAMS cannot stop, for the abort response's
    `notAbortable` list: {resourceType, label, stageName, locator}; None for an abortable type."""
    sub = sub or {}
    resource_type = sub.get("resourceType", "") or RESOURCE_TYPE_STEP_FUNCTIONS_EXECUTION
    if resource_type in ABORTABLE_RESOURCE_TYPES:
        return None
    return {
        "resourceType": str(resource_type),
        "label": str(sub.get("label", "") or ""),
        "stageName": str(sub.get("stageName", "") or ""),
        "locator": str(eo.sub_process_display_locator(sub)),
    }


def _metadata_source_entities(config_row):
    """The entities an execution captured metadata from (`executionAccess.metadata_source_entities`)."""
    return ea.metadata_source_entities(config_row)


def _read_assets_of_execution(input_assets, metadata_source_assets):
    """The distinct assets an execution read (`executionAccess.read_assets_of_execution`)."""
    return ea.read_assets_of_execution(input_assets, metadata_source_assets)


def _execution_workflow_casbin_object(casbin_enforcer, workflow_database_id, workflow_id):
    """The workflow Casbin object for a run's workflow, shaped exactly as the workflow routes shape
    theirs (workflowService._workflow_casbin_object): every attribute of the definition row rides along
    so the ABAC-visible `category` and `name` are present, with `name` falling back to `workflowName`.
    A rule scoped on those fields therefore decides an execution the same way it decides the workflow.

    The ids from the execution's own row stay authoritative, so a definition that no longer resolves
    (the workflow was deleted while its runs remain) is still authorized on the ids alone.

    The definition read is memoized per ENFORCER, keyed by (databaseId, workflowId): a list page
    authorizes every row against its workflow and many rows share one, so the page pays one read per
    distinct workflow. An enforcer is built per request, so the memo cannot carry a row — and the
    attributes an ABAC rule reads from it — across requests."""
    memo = _workflow_definition_cache.get(casbin_enforcer)
    if memo is None:
        memo = {}
        _workflow_definition_cache[casbin_enforcer] = memo
    key = (workflow_database_id, workflow_id)
    if key not in memo:
        # A definition that cannot be read contributes no attributes rather than failing the check: the
        # identity fields below still gate the object, so an ABAC rule written on them keeps working and
        # one on category/name simply does not match.
        try:
            memo[key] = get_workflow_definition(workflow_database_id, workflow_id) or {}
        except Exception:
            logger.exception(
                "Could not read the workflow definition for an execution authorization object")
            memo[key] = {}
    return ea.workflow_casbin_object(memo[key], workflow_database_id, workflow_id)


def _execution_access_check(execution_id, main_item, asset_action, config_row=None,
                            config_row_loader=None, casbin_enforcer=None, entities_out=None):
    """The Tier-2 rule over the entities an execution actually read or wrote: workflow GET, GET on EVERY
    database whose metadata was captured, `asset_action` on EVERY distinct asset the run read, and
    `asset_action` on the asset it wrote to whenever the configuration row names one.

    Every asset is required rather than any one of them: the read paths return the metadata of all of
    them, so a caller who can reach only some must not reach the execution. The assets a run read are its
    input-file assets plus the assets named purely as metadata sources. The asset a run WROTE to gates it
    on the same footing, independently of whether the run also read anything: the read paths return that
    asset's identity, the inventory of files written into it, the metadata produced against it and the
    pipelines' results text, so it is a data-level association of the run either way — and the launch
    already required POST on it. A run that names no output asset (a results-only run) has none, leaving
    workflow GET as the sole control, which is what makes such a run readable at all. The output gate
    keys on the ids being PRESENT rather than on `outputLocationType`: the read paths project the ids
    whenever they are set (assemble_execution_details supplies a default type when the attribute is
    absent), so ids-present is exactly the condition under which the identity is disclosed.

    An asset that no longer resolves substitutes the DATABASE it lived in, under the same action, so a run
    outlives the asset it ran against instead of becoming unreachable to everyone. That applies to the
    output asset too.

    The workflow itself is never modified by these operations, so workflow access is always GET. The
    per-asset action varies by operation: an abort changes the run's effect on the assets (POST), while
    detail/log reads only require GET.

    Every read path — authorize_execution_access (details/logs/abort), _execution_visible_to_caller (the
    global list) and the per-asset listing (get_executions) — evaluates this one function, so a row any
    list shows cannot 403 when its details are opened.

    The configuration row is read LAZILY, only after workflow GET passes: a row the caller cannot see at
    all must not pay for a read. Every remaining check needs it (both the metadata sources and the output
    target live on it), so a candidate that clears workflow GET costs exactly one read. `config_row`
    supplies an already-read item; `config_row_loader` is a zero-argument callable
    used instead, so a caller that also needs the row for its own projection (the global list, which
    reports the output target) memoizes the same single read. `casbin_enforcer` may be passed in so a
    batch caller builds one enforcer for a whole page instead of one per row.

    `entities_out`, when a list, receives the (databaseId, assetId) pairs the rule resolved (the assets
    the run read and the asset it wrote to), so a single-execution read can name them in its audit record
    without a read of its own.

    Returns (allowed: bool, denied_reason: str); denied_reason is for logging only."""
    if len(claims_and_roles["tokens"]) == 0:
        return False, "no tokens"

    if casbin_enforcer is None:
        casbin_enforcer = CasbinEnforcer(claims_and_roles)

    def load_config_row():
        if config_row is not None:
            return config_row
        if config_row_loader is not None:
            return config_row_loader()
        return get_workflow_execution_configuration_row(execution_id)

    # The rule is the shared one (`executionAccess.execution_access_decision`); this route supplies
    # its memoized reads. The run's assets and its output asset resolve together in batched reads
    # before any enforcement (`prewarm_asset_details`), so a run over many assets costs a few
    # round-trips, and the memo is shared across a whole list page. A list page resolves a bounded
    # number of DISTINCT assets (`_authz_entities_within_budget`); a row past that bound is denied,
    # and the caller is told the bound applied (response `warnings`) and continues from the same
    # NextToken.
    return ea.execution_access_decision(
        main_item, asset_action,
        enforce=lambda obj, action: _enforce_cached(casbin_enforcer, obj, action),
        workflow_object=lambda database_id, workflow_id: _execution_workflow_casbin_object(
            casbin_enforcer, database_id, workflow_id),
        config_row=load_config_row,
        input_assets=lambda: get_execution_input_assets(execution_id),
        asset_row=lambda database_id, asset_id: _get_asset_details_cached(database_id, asset_id),
        prewarm_assets=lambda pairs: prewarm_asset_details(pairs),
        entities_within_budget=lambda pairs: _authz_entities_within_budget(pairs),
        entities_out=entities_out,
    )


def authorize_execution_access(execution_id, main_item, asset_action, config_row=None):
    """Tier-2 authorization for an execution operation (details, logs, abort). `config_row` supplies an
    already-read configuration row so a caller that holds one does not pay for a second read.

    Returns (allowed: bool, denied_reason: str); the rule itself is _execution_access_check. An allowed
    execution's (databaseId, assetId) pairs are held for this request's audit record (the first decision
    per execution: a details read that also checks a blocking run keeps its own)."""
    entities = []
    allowed, reason = _execution_access_check(execution_id, main_item, asset_action, config_row=config_row,
                                              entities_out=entities)
    if allowed:
        _held_execution_entities.setdefault(execution_id, entities)
    return allowed, reason


# The (databaseId, assetId) pairs each execution this request was allowed to read resolved during its
# access check, keyed by execution id; cleared per request. Read only to name the ids on the audit record.
_held_execution_entities = {}


def _held_execution_ids(execution_id):
    """The databaseId (and assetId) to record for a read of one execution: named only when the run's
    resolved assets share one database (and are one asset), so a run across databases names none."""
    pairs = {pair for pair in _held_execution_entities.get(execution_id) or [] if all(pair)}
    databases = {database_id for database_id, _ in pairs}
    ids = {}
    if len(databases) == 1:
        ids["database_id"] = next(iter(databases))
        if len(pairs) == 1:
            ids["asset_id"] = next(iter(pairs))[1]
    return ids


def authorize_abort(execution_id, main_item, config_row=None):
    """Abort authorization: workflow GET + POST on every asset the run read and on the asset it wrote to
    — the abort changes the run's effect on those assets, so write access is required — plus GET on every
    captured metadata-source database."""
    return authorize_execution_access(execution_id, main_item, "POST", config_row=config_row)


# Per-file entries the details response returns for a run that is ingesting outputs.
MAX_INGESTION_FILES_RETURNED = 100


def _output_ingestion_fields(main_item, execution_status=""):
    """executionPhase / outputIngestion for the details response, only while a RUNNING run's large
    outputs are being copied into the asset (additive: absent for every other run, including every
    terminal one, whose stored phase a terminal writer removes). outputIngestion carries the run's
    counters and each copy's status and part progress (at most MAX_INGESTION_FILES_RETURNED)."""
    status = execution_status or main_item.get("executionStatus", "")
    if (main_item.get("executionPhase") != loc.EXECUTION_PHASE_INGESTING_OUTPUTS
            or status in TERMINAL_STATUSES):
        return {}
    fields = {"executionPhase": main_item["executionPhase"]}
    progress = main_item.get("outputIngestion")
    ingestion = {
        key: int((progress or {}).get(key) or 0)
        for key in ("filesTotal", "filesDone", "bytesTotal", "bytesDone")}
    files, truncated = _ingestion_file_progress(main_item.get("workflowExecutionId", ""), main_item)
    ingestion["files"] = files
    ingestion["filesTruncated"] = truncated
    fields["outputIngestion"] = ingestion
    return fields


def _ingestion_file_progress(execution_id, main_item=None):
    """([{relativeKey, status, bytesTotal, partsTotal, partsDone, error}], truncated) of the run's
    copy jobs, from one index query (eventually consistent: display only). Best-effort: a read
    failure returns no entries. With the run's ``main_item`` the read also checks for copies that
    ended unreported (_reconcile_ended_copies, at most once per interval per run)."""
    if not execution_id:
        return [], False
    try:
        table = dynamodb.Table(get_table_name(ResourceKeys.LARGE_OBJECT_COPY_JOBS_STORAGE_TABLE))
        rows = loc.jobs_for_execution(table, execution_id)
    except Exception as e:
        logger.warning(f"Could not read the output copy progress of execution {execution_id}: {e}")
        return [], False
    if main_item is not None:
        _reconcile_ended_copies(rows, main_item)
    rows = sorted(rows, key=lambda row: row.get("relativeKey", ""))
    files = []
    for row in rows[:MAX_INGESTION_FILES_RETURNED]:
        job_status = row.get("status", loc.STATUS_QUEUED)
        files.append({
            "relativeKey": row.get("relativeKey", ""),
            "status": job_status,
            "bytesTotal": int(row.get("sourceSize") or 0),
            "partsTotal": int(row.get("partCount") or 0),
            "partsDone": min(int(row.get("partsCopied") or 0), int(row.get("partCount") or 0)),
            "error": (row.get("error") or "") if job_status in (loc.STATUS_FAILED,
                                                               loc.STATUS_CANCELLED) else "",
        })
    return files, len(rows) > MAX_INGESTION_FILES_RETURNED


def _reconcile_ended_copies(rows, main_item):
    """Backstop for a missed status change event of the copy state machine: hand the copy engine
    each unfinished job whose execution already ended outside its states (at most
    MAX_RECONCILE_CHECKS_PER_READ describes per check), so its run is finalized without waiting out
    MAX_OUTPUT_INGESTION_WAIT_HOURS. A run is checked at most once per
    COPY_RECONCILE_CHECK_INTERVAL_SECONDS, whatever the number of viewers polling its details: the
    check is claimed on the run's row first. Asynchronous and idempotent; never raises."""
    function_name = os.environ.get(loc.ENV_ENGINE_FUNCTION_NAME, "")
    if not function_name:
        return
    if not any(row.get("executionArn") and row.get("status") not in loc.TERMINAL_JOB_STATUSES
               for row in rows or []):
        return
    if not _claim_copy_reconcile_check(main_item):
        return
    try:
        for execution_arn in loc.ended_copy_executions(sfn, rows):
            lambda_client.invoke(FunctionName=function_name, InvocationType="Event",
                                 Payload=json.dumps({"action": "reconcile", "executionArn": execution_arn}))
    except Exception as e:
        logger.warning(f"Could not hand an ended output copy to the copy engine: {e}")


def _claim_copy_reconcile_check(main_item):
    """Claim this interval's ended-copy check of a run by stamping its row (a conditional write, so
    one of several concurrent reads wins). False when the run was checked within the interval, or
    the stamp could not be written (logged; the next read tries again)."""
    key = {"workflowExecutionId": main_item.get("workflowExecutionId", ""),
           "workflowDatabaseId:workflowId": main_item.get("workflowDatabaseId:workflowId", "")}
    if not all(key.values()):
        return False
    now = datetime.now(timezone.utc)
    cutoff = (now - timedelta(seconds=loc.COPY_RECONCILE_CHECK_INTERVAL_SECONDS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        dynamodb.Table(workflow_execution_database_v2).update_item(
            Key=key,
            UpdateExpression="SET #c = :n",
            ConditionExpression="attribute_exists(workflowExecutionId) AND (attribute_not_exists(#c) OR #c <= :cut)",
            ExpressionAttributeNames={"#c": loc.COPY_RECONCILE_CHECK_ATTRIBUTE},
            ExpressionAttributeValues={":n": now.strftime("%Y-%m-%dT%H:%M:%SZ"), ":cut": cutoff},
        )
        return True
    except botocore.exceptions.ClientError as e:
        if e.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
            logger.info(f"Could not stamp the copy check of execution {key['workflowExecutionId']}: {e}")
        return False
    except Exception as e:
        logger.info(f"Could not stamp the copy check of execution {key['workflowExecutionId']}: {e}")
        return False


def _cancel_output_copies(execution_id):
    """Stop the large object copy jobs of an execution and abort their multipart uploads; one warning
    per copy that could not be stopped or cleaned up. Never raises."""
    try:
        table = dynamodb.Table(get_table_name(ResourceKeys.LARGE_OBJECT_COPY_JOBS_STORAGE_TABLE))
        # The deploy window's AccessDenied and throttles are waited out briefly: the abort route
        # answers an API call (#1123 L1).
        return loc.cancel_execution_copy_jobs(table, sfn, _copy_s3_client(), execution_id,
                                              lambda_client, loc.engine_function_name(),
                                              max_wait_seconds=loc.API_CALLER_WAIT_SECONDS)
    except Exception as e:
        logger.exception(f"Could not cancel the output copies of execution {execution_id}: {e}")
        return []


_copy_s3 = None


def _copy_s3_client():
    """Region-routing S3 client for aborting copy uploads, built on first use."""
    global _copy_s3
    if _copy_s3 is None:
        from common.s3 import region_routing_s3_client
        _copy_s3 = region_routing_s3_client()
    return _copy_s3


def abort_execution(event, execution_id):
    """Abort a running workflow execution and reconcile the stored statuses.

    Order of operations:
      1. Resolve the V2 main row (404 if unknown).
      2. Authorize: workflow GET + POST on every asset the run read and on the asset it
         wrote to (403 if denied).
      3. Stop the main (outer) Step Functions execution FIRST, so it schedules no further
         pipeline task while the sub-processes below are being stopped.
      4. Stop each still-running pipeline's registered sub-processes (Step Functions executions,
         Batch jobs, Deadline Cloud jobs and SageMaker training jobs / pipeline executions are
         stopped; other resource types warn and are listed under `notAbortable`) and mark every
         non-terminal pipeline row ABORTED (with a stop date).
      5. Re-read the pipeline rows and stop anything registered since step 4's read.
      6. Mark the main row ABORTED (with a stop date).

    Repeating an abort is a supported operation and is the remedy for a sub-process whose
    asynchronous registration landed after the previous abort's last read: rows an earlier abort
    stamped ABORTED, and rows a read marked ABORTED or TIMED_OUT for a run stopped outside VAMS, are
    swept again, while rows that finished on their own are left alone.

    The response says "Execution aborted" whenever this call stopped a running execution, including when
    another writer (the Step Functions status-change push for this call's own stop, say) recorded ABORTED
    first. An execution that was not running (already terminal, or finished on its own between the read
    and the guarded write) answers a 200 whose message names its status instead."""
    main_item = get_execution_main_row(execution_id)
    if not main_item:
        return validation_error(status_code=404, body={'message': "Execution not found"}, event=event)

    allowed, reason = authorize_abort(execution_id, main_item)
    if not allowed:
        logger.info(f"Abort not authorized for execution {execution_id}: {reason}")
        return authorization_error()

    # A SKIPPED record never ran: there is no state machine, pipeline or lock of its own to stop, so
    # the abort is refused (after the same authorization as any abort, so a caller who may not reach
    # the execution still gets the refusal above) and nothing is written. Every other terminal status
    # keeps the idempotent re-sweep below.
    if er.is_skip_record(main_item):
        return validation_error(body={'message': SKIPPED_EXECUTION_ABORT_MESSAGE}, event=event)

    if main_item.get('executionStatus', '') == eqm.EXECUTION_STATUS_QUEUED:
        outcome = _remove_queued_run(execution_id, main_item)
        if outcome == QUEUED_ABORT_REQUESTED:
            logger.info(f"Abort of execution {execution_id} recorded while it was being started")
            return success(body={'message': EXECUTION_ABORTED_MESSAGE, 'aborted': True})
        if outcome == QUEUED_ABORT_STARTED:
            # It started before the abort could take it out of the queue: abort the running execution.
            main_item = get_execution_main_row(execution_id) or main_item
        # QUEUED_ABORT_REMOVED continues below: no state machine to stop, so the same steps mark the
        # pipeline rows, write ABORTED, release the locks and the slot, and announce the end.

    now = er.iso_now()
    main_table = dynamodb.Table(workflow_execution_database_v2)
    # Non-fatal warnings surfaced to the caller alongside the success response, and the registered
    # sub-processes of a type VAMS cannot stop, listed once per locator so the caller can name what was
    # left running.
    warnings = []
    not_abortable_subs = []
    not_abortable_locators = set()

    # 1) Stop the main (outer) Step Functions execution FIRST. A running parent is what schedules the
    # next pipeline task, so stopping it before reading the pipeline rows closes the window in which a
    # task starts (and registers its own Batch/farm job) after this request has already looked.
    main_stopped = _stop_sfn_execution(main_item.get('workflow_execution_arn', ''))
    if not main_stopped:
        warnings.append(MAIN_EXECUTION_STOP_UNCONFIRMED_WARNING)

    # Stop the run's large output copies and discard their partial uploads. A run that is waiting on
    # them, or whose state machine already ended on a definition that does not wait, still has them
    # running; a run with no large outputs has none.
    warnings.extend(_cancel_output_copies(execution_id))

    # 2) Abort each still-running pipeline's registered sub-processes, then mark their rows ABORTED.
    # Registration arrives ASYNCHRONOUSLY (the pipeline emits an EventBridge event and
    # registerPipelineExecution writes the row), so a job the pipeline had already submitted can land
    # on the row after this read — which is what the second pass below is for. Every sub-process
    # attempted is remembered, so the second pass stops only what the first one had not yet seen.
    attempted_subs = set()
    marked_pipelines = set()
    # Rows that had finished ON THEIR OWN before this request read them. Their sub-processes ended
    # with them, so neither pass issues stop calls against them, which would report "may still be
    # running" for work that completed normally.
    #
    # A row a PREVIOUS abort stamped ABORTED is deliberately NOT in this set. It is terminal, so no
    # other path in the product ever stops its sub-processes again — and a registration that arrived
    # after that abort's last read lands on exactly such a row. Sweeping it makes repeating the abort
    # the remedy for that orphan; the stop calls are no-ops on a resource that has already finished.
    # The same holds for a row a read marked ABORTED or TIMED_OUT for a run stopped outside VAMS: the
    # read stopped none of its sub-processes (ABORT_RESWEPT_TERMINAL_STATUSES).
    pre_terminal_pipelines = set()
    # Stop requests this call sent to registered or discovered sub-processes.
    stop_requests = 0

    def _stop_row_sub_processes(row):
        nonlocal stop_requests
        saw_deadline_job = False
        for sub in row.get('registeredSubExecutions', []) or []:
            sub = sub or {}
            if sub.get('resourceType') == RESOURCE_TYPE_DEADLINE_CLOUD_JOB and sub.get('jobId'):
                saw_deadline_job = True
            identity = json.dumps(sub, sort_keys=True, default=str)
            if identity in attempted_subs:
                continue
            attempted_subs.add(identity)
            # Step Functions executions, self-submitted Batch jobs, Deadline Cloud farm jobs and
            # SageMaker training jobs / pipeline executions are stopped; a resource type with no stop
            # API surfaces a warning naming what was left running AND a structured notAbortable entry,
            # so the caller is not told the abort was complete when it was not.
            if _sends_stop_request(sub):
                stop_requests += 1
            warning = _abort_registered_sub_process(sub)
            if warning:
                warnings.append(warning)
            not_abortable = _not_abortable_entry(sub)
            # Deduplicated on the registered locator itself, not the display tail the entry carries.
            registered_locator = str(eo.sub_process_locator(sub))
            if not_abortable and registered_locator not in not_abortable_locators:
                not_abortable_locators.add(registered_locator)
                not_abortable_subs.append(not_abortable)

        # A DeadlineCloud step whose job was never REGISTERED still has a live job on the farm.
        # Registration is driven by Deadline's job-status events, and a job that is submitted but not
        # yet assigned a worker produces no status change — so there is nothing to register from, and
        # relying on the registration alone leaves a queued job running with a task token nobody will
        # resolve. Stopping the state machine does not help: the task is
        # `createJob.waitForTaskToken`, so Step Functions owns the token, not the job. Find it by the
        # pipeline execution id the job carries as a reserved parameter.
        if saw_deadline_job or row.get('pipelineExecutionType', '') != 'DeadlineCloud':
            return
        pipeline_execution_id = row.get('pipelineExecutionId', '')
        discovery_key = f"deadlineDiscovery::{pipeline_execution_id}"
        if discovery_key in attempted_subs:
            return
        attempted_subs.add(discovery_key)
        farm_id, queue_id = _deadline_farm_queue_for_pipeline(row)
        if not (farm_id and queue_id):
            warnings.append(
                f"Sub-process abort could not resolve the Deadline farm or queue for pipeline "
                f"execution {pipeline_execution_id}, so any job it submitted may still be running "
                f"on the farm.")
            return
        job_id = _discover_deadline_job_id(farm_id, queue_id, pipeline_execution_id)
        if not job_id:
            # No non-terminal job carries this execution's id: either it finished on its own or it
            # was never submitted. Both are fine, and neither leaves work running.
            return
        stop_requests += 1
        ok, err = _cancel_deadline_job_reporting(farm_id, queue_id, job_id)
        if not ok:
            warnings.append(
                f"Sub-process abort failed for Deadline Cloud job {job_id}: {err}; it may still be "
                f"running on the farm.")

    pipeline_rows = get_pipeline_execution_rows(execution_id)
    for prow in pipeline_rows:
        status = prow.get('executionStatus', '')
        if status in TERMINAL_STATUSES and status not in ABORT_RESWEPT_TERMINAL_STATUSES:
            pre_terminal_pipelines.add(prow.get('pipelineExecutionId', ''))
            continue  # finished on its own; leave as-is

        _stop_row_sub_processes(prow)

        # Status + stop date only, conditioned on the row not already being terminal: the pipeline
        # is still running, so a whole-item write would replace any registration or output the
        # pipeline recorded since this request read the row.
        marked_pipelines.add(prow.get('pipelineExecutionId', ''))
        eo.set_pipeline_status(
            dynamodb, pipeline_executions_table,
            prow.get('pipelineExecutionId', ''), prow.get('workflowExecutionId', ''),
            ABORTED_STATUS, stop_date=prow.get('executionStopDate') or now)

    # 3) Second pass over the SAME rows, re-read. A sub-process registered between the first read and
    # here would otherwise never be stopped and never be reported: the abort stamps the rows terminal,
    # and a terminal row is no longer a candidate for this API, so the job would keep running (and
    # billing) with no in-product remedy. Rows are re-read regardless of status for that reason — the
    # late registration lands on a row this request has just marked ABORTED.
    for prow in get_pipeline_execution_rows(execution_id):
        if prow.get('pipelineExecutionId', '') in pre_terminal_pipelines:
            # Finished on its own before the abort began, so this request never stopped anything on it
            # and has nothing to catch up on. Skipped rather than re-read for sub-processes: a step
            # that finished normally has already released its own, and attempting them would attach a
            # "may still be running" warning to an abort that left nothing running.
            continue
        _stop_row_sub_processes(prow)
        if (prow.get('executionStatus', '') not in TERMINAL_STATUSES
                and prow.get('pipelineExecutionId', '') not in marked_pipelines):
            # A pipeline row that appeared inside the window: mark it too, so the run has no
            # still-RUNNING row left behind an ABORTED main row.
            eo.set_pipeline_status(
                dynamodb, pipeline_executions_table,
                prow.get('pipelineExecutionId', ''), prow.get('workflowExecutionId', ''),
                ABORTED_STATUS, stop_date=prow.get('executionStopDate') or now)

    # 4) Mark the main row ABORTED (unless it already reached a terminal state). The status read above
    # and the write below are separate calls, so the write carries the same terminal guard: an end-state
    # lambda that finishes the execution inside that window keeps its status instead of being reverted.
    prior_status = main_item.get('executionStatus', '')
    if prior_status not in TERMINAL_STATUSES:
        main_item['executionStatus'] = ABORTED_STATUS
        if not main_item.get('executionStopDate'):
            main_item['executionStopDate'] = now
        main_item['lastSfnSyncCheckDate'] = now
        # Stopping the state machine skips its error handler, so the abort publishes the completion
        # event itself once the ABORTED status lands, after the locks are released below.
        aborted_here = _persist_reconciled_main_row(main_table, main_item, ABORT_MAIN_ROW_ATTRIBUTES,
                                                    only_if_not_terminal=True)
    else:
        aborted_here = False

    # The run is terminal, so a launch under a locking restriction may now take the same assets, files or
    # file versions. A no-op under `none`; best-effort (an unreleased row expires through the table's TTL).
    # Only once the state machine is known to run no further: one that may still be running keeps its
    # locks for its end-state step or error handler to release, or for a repeated abort.
    if main_stopped:
        el.release_locks_for_execution(
            dynamodb, locks_table_name=workflow_execution_locks_table,
            workflow_table_name=workflow_database, inputs_table_name=workflow_execution_inputs_table,
            workflow_execution_id=execution_id,
            workflow_database_id=main_item.get('workflowDatabaseId', ''),
            workflow_id=main_item.get('workflowId', ''))
        eqm.release_slot_if_enabled(dynamodb, execution_id)

    # Announced once the locks are free, so a consumer that relaunches on the event (the compliance
    # callback's waiting pipeline rules) is not refused again by the run it was told had ended.
    if aborted_here:
        emit_workflow_execution_completed(
            execution_id, main_item.get('workflowDatabaseId', ''), main_item.get('workflowId', ''),
            ABORTED_STATUS, started_at=main_item.get('executionStartDate', ''),
            completed_at=main_item['executionStopDate'],
            execution_group_id=main_item.get('executionGroupId', ''))

    # `stopped` says whether this call ended the run (or removed it from the queue); a group abort reads it
    # instead of the message text, so a run that finished on its own is never reported as aborted.
    stopped = True
    if aborted_here:
        message = EXECUTION_ABORTED_MESSAGE
        logger.info(f"Aborted execution {execution_id}")
    else:
        # Already terminal when read, or another writer recorded a terminal status before the guarded
        # write. In the second case the local row now says ABORTED, so the stored status is read back,
        # strongly consistent so that it is the status that refused the write.
        if prior_status in TERMINAL_STATUSES:
            final_status = prior_status
        else:
            final_status = (get_execution_main_row(execution_id, consistent_read=True) or {}).get(
                'executionStatus') or "unknown"
        if prior_status not in TERMINAL_STATUSES and final_status == ABORTED_STATUS:
            # This call stopped the running execution, and another writer recorded ABORTED first: the
            # Step Functions status-change push for this call's own stop, a concurrent abort, or a read
            # that reconciled the stop. That writer announced the completion, so no event is sent here.
            message = EXECUTION_ABORTED_MESSAGE
            logger.info(f"Aborted execution {execution_id}; another writer recorded ABORTED first")
        else:
            stopped = False
            not_running_status = final_status
            message = EXECUTION_NOT_RUNNING_ABORT_MESSAGE.format(status=final_status)
            if stop_requests:
                message += EXECUTION_NOT_RUNNING_RESWEPT_SUFFIX
            logger.info(f"Abort of execution {execution_id}: not running ({final_status}), status left as is")
    # AUDIT LOG: execution aborted — it stops a run mid-flight, so who stopped it is audit-worthy.
    log_actions(event, "workflowExecutionAbort", {
        "executionId": execution_id,
        "workflowId": main_item.get('workflowId', ''),
        "workflowDatabaseId": main_item.get('workflowDatabaseId', ''),
        "operation": "abort",
    })
    # Include a "warnings" list only when a best-effort sub-process abort failed, and a "notAbortable"
    # list only when a registered sub-process is of a type VAMS cannot stop.
    body = {'message': message, 'aborted': stopped}
    if not stopped:
        body['status'] = not_running_status
    if warnings:
        body['warnings'] = warnings
    if not_abortable_subs:
        body['notAbortable'] = not_abortable_subs
    return success(body=body)


# ---------------------------------------------------------------------------
# Execution details + logs (read APIs)
# ---------------------------------------------------------------------------

# Valid log retrieval modes for the logs API.
LOG_MODE_TRUNCATED = "truncated"
LOG_MODE_FULL = "full"

# Rule the logId / stageName log parameters are bound by: they select from the pipeline's source list,
# which only the full-mode, pipeline-scoped view builds.
LOG_SOURCE_PARAMS_RULE = "logId and stageName are accepted only with mode 'full' and a pipelineExecutionId"

# Upper bound on CloudWatch events returned by a single full-search logs call.
MAX_LOG_EVENTS_PER_CALL = 1000

# Slack subtracted from an execution's recorded start when bounding a live log search, covering clock
# skew between the recorded start and the first emitted event.
LOG_SEARCH_WINDOW_MARGIN_MS = 5 * 60 * 1000

# Bounds on following FilterLogEvents' nextToken past pages that hold no events. CloudWatch Logs
# returns a page per slice of the group it searched, and "a returned page might only be partially full,
# or even empty ... If the results don't include a nextToken, then pagination is finished"
# (FilterLogEvents API reference). On a group holding many streams -- the shared workflow log group, a
# shared Lambda log group -- the first page of a search for one run is often empty with the run's
# events on a later page, so a read that stops there reports none. A read therefore follows the token
# until a page holds events or the token is absent, and stops on whichever bound below comes first,
# returning the token it would have read next so the caller continues from there:
#
#   MAX_LOG_PAGES_PER_READ              pages one source's read issues, counting the first. Bounds the
#                                       walk when the clock does not, e.g. against a fast empty group.
#   LOG_EMPTY_PAGE_WALK_BUDGET_SECONDS  wall-clock budget for the reads that follow an empty page,
#                                       shared by every source of ONE logs request. A pipeline-scoped
#                                       request reads the shared group plus up to
#                                       MAX_REGISTERED_LOGS_INSPECTED registered sources, and the whole
#                                       request must answer inside the 29 s API Gateway ceiling (see
#                                       GLOBAL_LIST_WALK_BUDGET_SECONDS for what is reserved outside a
#                                       walk). The clock is checked before each follow-up read, so the
#                                       overshoot is one read. FilterLogEvents is also throttled per
#                                       account and Region (5 to 25 transactions per second depending on
#                                       the Region, not adjustable) and that quota is shared with every
#                                       other caller in the account, which is why the walk is bounded in
#                                       time rather than left to the adaptive retry. The first read of
#                                       each source is never charged to this budget.
MAX_LOG_PAGES_PER_READ = 10
LOG_EMPTY_PAGE_WALK_BUDGET_SECONDS = 6

# Upper bound on registered sub-process logs / sub-executions read per logs request. A pipeline may
# register an unbounded number of these; each read is a CloudWatch/SFN API call, so a single logs GET
# must not fan out without limit. Excess entries are skipped and flagged in the response warnings.
MAX_REGISTERED_LOGS_INSPECTED = 20
MAX_REGISTERED_SUB_EXECUTIONS_INSPECTED = 20

# Bounds on deriving a registered sub-state-machine's per-stage status at read time. The definition is
# parsed only when it fits the byte cap (ASL can approach 1 MB); the stage frame stops at the stage and
# depth caps; the history is paged at most MAX_SUB_STAGE_HISTORY_PAGES times per sub-execution and
# MAX_SUB_STAGE_HISTORY_PAGES_PER_REQUEST times per details request, terminal sub-executions first, so
# a polling client cannot turn one details GET into an unbounded GetExecutionHistory burst. A stopped
# page walk is flagged historyTruncated rather than reported as complete; a failure cause is shortened
# to MAX_SUB_STAGE_ERROR_CHARS after anything structured has been read from it.
MAX_SUB_STATE_MACHINE_DEFINITION_BYTES = 256 * 1024
MAX_SUB_STAGES_REPORTED = 50
MAX_SUB_STAGE_DEPTH = 3
MAX_SUB_STAGE_HISTORY_PAGES = 5
MAX_SUB_STAGE_HISTORY_PAGES_PER_REQUEST = 20
MAX_SUB_STAGE_ERROR_CHARS = 256
SUB_STAGE_HISTORY_PAGE_SIZE = 1000

# Bounds on reading a registered Deadline Cloud job's session logs. The queue's log group is shared by
# every job of the queue and its lines carry no VAMS id, so the read names the job's own session
# streams exactly (FilterLogEvents takes at most 100 names): ListSessions is paged at most
# MAX_DEADLINE_SESSION_PAGES times and the MAX_DEADLINE_SESSIONS_READ most recently started sessions
# are read.
MAX_DEADLINE_SESSIONS_READ = 10
MAX_DEADLINE_SESSION_PAGES = 5
DEADLINE_SESSIONS_PAGE_SIZE = 100
DEADLINE_CLIENT_UNAVAILABLE = "Deadline Cloud client unavailable"

# Upper bound on rows collected per sub-collection (output files/metadata/results, input files/metadata)
# in the execution-details view, so an output-heavy execution does not read without limit. This bounds
# the READ; what bounds the assembled response is MAX_DETAIL_COLLECTION_BYTES_RETURNED below, since a
# row count says nothing about how large each row is. A collection hitting the cap is flagged truncated.
MAX_DETAIL_ROWS_PER_COLLECTION = 2000

# Rows returned per input collection (inputFiles, inputMetadata, inputDatabaseMetadata) once the detail
# view is assembled. These rows are the heaviest in the response — a metadata row carries an arbitrary
# key/value map and an input-file row a full asset-relative path — so they are trimmed at this
# watermark, below the read cap above, rather than only when the read cap itself is reached. A trimmed
# collection is named in truncatedCollections, so a partial section is never returned unflagged.
MAX_DETAIL_INPUT_ROWS_RETURNED = 1000

# Byte budget for one returned metadata collection, measured over the serialized rows.
#
# A row count alone cannot bound the response: a metadata row carries an entity's whole captured map,
# which is itself bounded only per entity (MAX_METADATA_ENTRIES_PER_ENTITY entries /
# MAX_METADATA_BYTES_PER_ENTITY bytes in executeWorkflow), so the row cap admits wildly different
# payloads. Measured on real serialization, 1000 rows of 200 entries is 11.9 MB — roughly twice the
# 6 MB Lambda synchronous-response limit, which fails the whole request with a 502 instead of
# returning the flagged partial view the caps exist to produce. At the scale VAMS targets (thousands
# of files, hundreds of metadata entries each) that is reachable, not hypothetical.
#
# Per-collection ceiling, applied to whatever share of the response budget a collection is granted. It
# bounds any single collection on its own; the whole-response arithmetic below is what decides how much
# each one actually gets. Hitting it names the collection in truncatedCollections, the same signal the
# row caps raise, so a client cannot mistake a bounded view for a complete one.
MAX_DETAIL_COLLECTION_BYTES_RETURNED = 4 * 1024 * 1024

# Whole-response byte ceiling the detail view assembles within, under the 6 MB Lambda synchronous
# response limit. The remainder covers the envelope: the pipelines section (with each step's rendered
# config body) and the JSON structure around all of it.
#
# Distinct from MAX_DETAIL_ROWS_PER_COLLECTION, which bounds the READ (how many rows are fetched from
# DynamoDB) and says nothing about their size. This bounds what is RETURNED, in bytes.
#
# Counted in WIRE bytes (_wire_bytes), not in the bytes a row serializes to on its own: the response
# carries the body as a JSON *string*, so every quote and backslash in a row is escaped a second time
# on the way out. Measured on escape-heavy values that is a 1.4x difference and approaches 2x when a
# row is quote-dense, which is the difference between this ceiling and a payload the Lambda
# synchronous-response limit rejects with a 502 carrying no body — and therefore none of the
# truncatedCollections flags either.
DETAIL_RESPONSE_BYTE_CEILING = 5 * 1024 * 1024

# Hard ceiling on the assembled response as Lambda returns it — the whole envelope, not the sum of the
# collection budgets — under the 6 MB synchronous-response limit. The budget arithmetic above is
# per-collection and additive, so parts it does not charge for (the envelope's own keys, the separators
# between rows, a section another bound holds a share of) can still carry the total past the limit. This
# is measured on the finished payload and trimmed against, so what the caller receives is bounded by
# what was actually counted rather than by the sum of the estimates.
DETAIL_PAYLOAD_WIRE_CEILING = 5632 * 1024

# Order the response budget is allocated in: the file collections are served first and the metadata
# collections divide what is left. Files answer "what did this run read and write", which nothing else
# in the response supplies; a truncated metadata collection can be paged in full from the dedicated
# metadata route, while a truncated file collection has no such fallback.
#
# Priority is not exemption. When the file collections alone would breach the ceiling they are trimmed
# too and named in truncatedCollections: the 6 MB Lambda limit returns a 502 with no body at all, which
# is strictly worse than a correctly flagged partial. Files first, metadata second, both bounded.
DETAIL_FILE_BUDGET_COLLECTIONS = ("inputFiles", "outputs.files")

# Floor the metadata collections are granted regardless of how large the file collections are, so a
# file-heavy execution still shows some of the metadata it read rather than empty tables. The files are
# capped at the ceiling less this floor, so granting it never pushes the response over the ceiling.
MIN_DETAIL_METADATA_BYTES_RETURNED = 256 * 1024

# Share of the response ceiling the fixed section (the per-step entries and their rendered configuration
# bodies) may occupy before the collections divide the rest.
#
# The section is charged against the ceiling but is not itself bounded by a collection cap, and one part
# of it grows without limit: each step's inline configuration body is capped in the low hundreds of KB
# and a workflow may carry MAX_SPECIFIED_PIPELINES steps, so the bodies alone can exceed the whole
# response — a 502 with no body at all, reached before a single collection row is allocated and with
# nothing named in truncatedCollections. Holding this share shortens the bodies instead, which is
# recoverable: the step keeps renderedConfigLocation, the pointer to the fully rendered object.
MAX_DETAIL_FIXED_SECTION_BYTES = 2 * 1024 * 1024

# Floor an inline configuration body is kept at. A body shortened below this is dropped rather than
# reported as a fragment too short to read as configuration; either way the step is flagged truncated
# and keeps its renderedConfigLocation.
MIN_DETAIL_RENDERED_CONFIG_BYTES = 4 * 1024

# Rows per page of the paged detail-metadata read, and the cap a caller's pageSize is clamped to. The
# paged route returns ONE collection, so it has the whole response to itself and can carry far more
# rows per call than the detail view grants a collection sharing with everything else.
DEFAULT_DETAIL_METADATA_PAGE_SIZE = 100
MAX_DETAIL_METADATA_PAGE_SIZE = 500

# Scope discriminator on an input-metadata row (mirrors executionRecords.build_input_metadata_record).
# 'asset' rows describe an asset or one of its files; a 'database' row describes a metadata-source
# database's own metadata and carries no assetId, so it is reported as its own detail collection.
INPUT_METADATA_SCOPE_ASSET = "asset"
INPUT_METADATA_SCOPE_DATABASE = "database"

# Byte budget for one page of the paged detail-metadata read, measured over the serialized rows. Rows
# are added until the next one would cross it, and the page's NextToken then resumes at the first row
# left out — so unlike the detail view's trim, nothing is dropped, it is deferred to the next page.
MAX_DETAIL_METADATA_PAGE_BYTES = 4 * 1024 * 1024

# Upper bound on rows SCANNED (as opposed to returned) by one paged detail-metadata request. The
# collections are stored together and split by scope, so a request for the database-scope subset can
# read past a large number of asset-scope rows before filling a page. Reaching the bound ends the page
# early with a continuation token at the last row scanned, so the walk resumes without skipping rows.
MAX_DETAIL_METADATA_ROWS_SCANNED = 20000

# Rows requested per underlying DynamoDB query when the collection is a scope-filtered subset. `Limit`
# applies BEFORE the scope split, so requesting only the rows still needed would take one query per
# matching row when the subset is sparse.
DETAIL_METADATA_QUERY_PAGE_SIZE = 200

# The paged detail-FILES read reuses the metadata read's bounds: files carry the same per-row shape
# order of magnitude and share the one Lambda-proxy response ceiling, so one set of page/byte/scan
# bounds covers both. The input collection is a single-partition query over the workflow-level inputs
# table and the output collection a step-walk over the per-pipeline output-files table, neither of
# which is scope-split, so no query-page-size-vs-remainder constant is needed for files.
DEFAULT_DETAIL_FILES_PAGE_SIZE = DEFAULT_DETAIL_METADATA_PAGE_SIZE
MAX_DETAIL_FILES_PAGE_SIZE = MAX_DETAIL_METADATA_PAGE_SIZE
MAX_DETAIL_FILES_PAGE_BYTES = MAX_DETAIL_METADATA_PAGE_BYTES
MAX_DETAIL_FILES_ROWS_SCANNED = MAX_DETAIL_METADATA_ROWS_SCANNED

# The detail view's metadata collections, addressable individually by the paged read. 'input' and
# 'inputDatabase' are the scope split of the one per-pipeline input-metadata table; 'output' is the
# per-pipeline output-metadata table.
DETAIL_METADATA_COLLECTION_INPUT = "input"
DETAIL_METADATA_COLLECTION_INPUT_DATABASE = "inputDatabase"
DETAIL_METADATA_COLLECTION_OUTPUT = "output"
DETAIL_METADATA_COLLECTIONS = (
    DETAIL_METADATA_COLLECTION_INPUT,
    DETAIL_METADATA_COLLECTION_INPUT_DATABASE,
    DETAIL_METADATA_COLLECTION_OUTPUT,
)

# Upper bound on the number of active executions abort_group aborts per request. Each abort is a
# multi-round-trip synchronous operation (per-member auth + SFN StopExecution + row writes), so a
# very large group is processed in bounded passes: the response flags moreRemaining=true and the
# caller re-invokes to continue (no silent partial abort, and no 15-min Lambda timeout at scale).
MAX_GROUP_ABORT_PER_REQUEST = 200
# Time bound on the same pass. About 0.15 s per member put 200 members past API Gateway's 29 second
# limit (a 504 although the abort completed), so the pass also stops after this many seconds and answers
# moreRemaining=true with what it aborted so far.
GROUP_ABORT_TIME_BUDGET_SECONDS = 18.0


def _query_all(table_name, key_condition):
    """Query a DynamoDB table fully (following pagination) for a key condition."""
    table = dynamodb.Table(table_name)
    items = []
    kwargs = {'KeyConditionExpression': key_condition}
    resp = table.query(**kwargs)
    while True:
        items.extend(resp.get('Items', []))
        if 'LastEvaluatedKey' not in resp:
            break
        kwargs['ExclusiveStartKey'] = resp['LastEvaluatedKey']
        resp = table.query(**kwargs)
    return items


def _query_capped(table_name, key_condition, max_items):
    """Query a table for a key condition but stop once max_items rows are collected. Returns
    (items, truncated) where truncated is True when more rows exist beyond the cap. Used by the
    execution-details assembly to bound each output/input sub-collection so the assembled response
    cannot exceed the Lambda synchronous-response limit for an output-heavy execution."""
    table = dynamodb.Table(table_name)
    items = []
    kwargs = {'KeyConditionExpression': key_condition, 'Limit': max_items}
    resp = table.query(**kwargs)
    while True:
        items.extend(resp.get('Items', []))
        if len(items) >= max_items:
            return items[:max_items], (len(items) > max_items or 'LastEvaluatedKey' in resp)
        if 'LastEvaluatedKey' not in resp:
            return items, False
        kwargs['ExclusiveStartKey'] = resp['LastEvaluatedKey']
        resp = table.query(**kwargs)


def _wire_bytes(value):
    """UTF-8 size `value` occupies in the response as it is actually SENT.

    The response carries its body as a JSON *string* (models.common.success serializes the body, and the
    integration returns that object verbatim), so every quote and backslash inside a row is escaped a
    SECOND time on the way out. Measuring the plain serialization therefore under-counts: 1.4x on
    escape-heavy values and close to 2x on quote-dense ones, enough for a payload assembled inside a
    5 MiB budget to breach the 6 MB Lambda synchronous-response limit — which fails the request with a
    502 carrying no body, losing the rows and the truncation flags together. Every byte budget in the
    detail and paged-metadata views is counted in these units.

    An unserializable value measures as 0 rather than raising — the response serializer is where that
    failure belongs."""
    try:
        return len(json.dumps(json.dumps(value, default=str)).encode("utf-8"))
    except Exception:
        return 0


# What an empty string occupies on the wire: its two quotes, escaped once more by the body's own
# serialization. Subtracted so a text's measure is the bytes its characters add inside a string value.
_EMPTY_STRING_WIRE_BYTES = len(json.dumps(json.dumps("")).encode("utf-8"))


def _text_wire_bytes(text):
    """Bytes `text` adds to the response as it is SENT, in _wire_bytes units, when it is (part of) a
    string value: a CJK character costs 7 (`\\\\uXXXX`), a quote or backslash 4, plain ASCII 1."""
    return max(0, _wire_bytes(text or "") - _EMPTY_STRING_WIRE_BYTES)


def _cut_text_to_wire_budget(text, budget):
    """The longest prefix of `text` whose _text_wire_bytes fits `budget` ("" when nothing fits).

    Binary search over the character count: the per-character wire cost ranges from 1 to 14 bytes, so
    no byte offset maps to a character offset directly. Slicing a str never splits a code point."""
    if budget <= 0 or not text:
        return ""
    if _text_wire_bytes(text) <= budget:
        return text
    low, high = 0, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        if _text_wire_bytes(text[:middle]) <= budget:
            low = middle
        else:
            high = middle - 1
    return text[:low]


def _rows_serialized_bytes(rows):
    """Wire size of a collection's rows (see _wire_bytes). Measured on the same shape the response
    returns, so the budget arithmetic reflects what the caller actually receives."""
    return sum(_wire_bytes(row) for row in rows)


def _detail_payload_wire_bytes(details):
    """Size of the finished detail response as Lambda returns it: the details view inside the response
    envelope models.common.success builds around it, body included as the JSON string it is sent as.

    The per-collection budgets are estimates that charge for rows and not for the structure around them,
    so this is what says whether the assembled response actually fits. An unserializable payload measures
    as 0 — the response serializer is where that raises."""
    try:
        body = json.dumps({'message': details}, default=_json_default)
        return len(json.dumps({"isBase64Encoded": False, "statusCode": 200,
                               "headers": commonHeaders(), "body": body}).encode("utf-8"))
    except Exception:
        return 0


# Order the collections are given up in when the finished payload exceeds the hard ceiling: least costly
# to lose first. The three metadata collections have a paged route a caller can read them in full from,
# so they go before outputs.results (no paged route, and for a run with no input files those results ARE
# its output) and before the file collections, which nothing else in the API supplies. Same priority the
# budget allocation applies up front, in reverse — files are served first, so they are surrendered last.
DETAIL_PAYLOAD_TRIM_ORDER = (
    ("outputs", "metadata"),
    ("inputDatabaseMetadata",),
    ("inputMetadata",),
    ("outputs", "results"),
    ("outputs", "files"),
    ("inputFiles",),
)


def _enforce_detail_payload_ceiling(details, ceiling=DETAIL_PAYLOAD_WIRE_CEILING):
    """Trim the assembled details view until the payload it will be sent as fits `ceiling`, naming every
    collection it takes rows from in truncatedCollections. Mutates `details`; returns the final size.

    The budgets the collections were granted are per-collection and additive, so they cannot see the
    response as a whole: the envelope's own fields, the separators between rows, and any section held
    under a separate share all add bytes no collection was charged for. Exceeding the Lambda
    synchronous-response limit fails the request with a 502 carrying no body — losing the rows AND the
    truncation flags that exist to report exactly this — so the finished payload is measured and trimmed
    against rather than assumed to follow from the estimates.

    Rows are dropped from the tail of one collection at a time in DETAIL_PAYLOAD_TRIM_ORDER, enough to
    cover the overshoot, then the payload is re-measured; a collection emptied without clearing it yields
    to the next. When no collection has rows left the payload is returned as it stands and the overrun is
    logged: what remains is the fixed section, which is bounded on its own path."""
    actual = _detail_payload_wire_bytes(details)
    if actual <= ceiling:
        return actual
    truncated = set(details.get("truncatedCollections") or [])
    while actual > ceiling:
        progressed = False
        for path in DETAIL_PAYLOAD_TRIM_ORDER:
            container = details
            for key in path[:-1]:
                container = container.get(key) or {}
            rows = container.get(path[-1])
            if not isinstance(rows, list) or not rows:
                continue
            name = ".".join(path)
            before = len(rows)
            dropped = 0
            while rows and dropped <= actual - ceiling:
                dropped += _wire_bytes(rows.pop())
            truncated.add(name)
            progressed = True
            actual = _detail_payload_wire_bytes(details)
            logger.info(f"Detail collection {name} trimmed to {len(rows)} of {before} rows so the "
                        f"response fits {ceiling} bytes (now {actual}).")
            if actual <= ceiling:
                break
        if not progressed:
            logger.warning(f"Execution details payload is {actual} bytes with every collection emptied; "
                           f"the untrimmable section exceeds {ceiling} bytes on its own.")
            break
    details["truncatedCollections"] = sorted(truncated)
    return actual


def _allocate_detail_byte_budgets(file_bytes, ceiling=DETAIL_RESPONSE_BYTE_CEILING,
                                  metadata_floor=MIN_DETAIL_METADATA_BYTES_RETURNED,
                                  fixed_bytes=0):
    """Split the response byte ceiling between the file collections and the metadata collections.

    `fixed_bytes` is the part of the response no bound can trim — the per-step entries and their
    rendered configuration bodies, which identify what ran and are the point of the view. It is charged
    against the ceiling BEFORE the collections divide it, so a run with several large configuration
    bodies trims its collections instead of overflowing: those bodies are echoed per step and each is
    capped in the low hundreds of KB, so a few steps consume most of a megabyte on their own.

    Files are served first out of what is left: they get what they need up to
    `ceiling - fixed_bytes - metadata_floor`, and the metadata collections divide the remainder.
    Returns (file_budget, metadata_budget).

    Reserving the metadata floor out of the FILE allowance (rather than adding it on top afterwards) is
    what keeps the total within the ceiling: a file-heavy execution is trimmed to the reduced allowance
    and flagged, instead of the response overflowing by the floor's worth of bytes and relying on a log
    line nobody reads. Both budgets are therefore real bounds, and their sum never exceeds the ceiling.

    A ceiling smaller than the floor still yields a non-negative pair, so a misconfigured pair degrades
    to "metadata only" rather than producing a negative budget that would drop every row. Fixed bytes
    exceeding the ceiling on their own collapse both budgets to zero rather than going negative: the
    collections are then empty and flagged, which is the most the bound can do about a part of the
    response it cannot trim."""
    collections_ceiling = max(0, ceiling - max(0, fixed_bytes))
    metadata_floor = max(0, min(metadata_floor, collections_ceiling))
    file_budget = max(0, collections_ceiling - metadata_floor)
    if file_bytes < file_budget:
        # Files fit inside their allowance, so the metadata collections take everything they leave.
        return file_budget, max(metadata_floor, collections_ceiling - file_bytes)
    # Files are at or over the allowance: they are trimmed to it (and flagged by the trim), and the
    # metadata collections get exactly the reserved floor.
    return file_budget, metadata_floor


def _trim_rows_to_byte_budget(rows, name, truncated,
                              max_bytes=MAX_DETAIL_COLLECTION_BYTES_RETURNED):
    """Drop rows from the end of an already row-trimmed collection until it serializes within
    max_bytes, naming it in `truncated` when anything is dropped.

    The row caps cannot bound the response on their own: a metadata row carries a whole entity's
    captured map, so a collection at the row cap ranges from a few hundred KB to several times the
    Lambda synchronous-response limit. Exceeding that limit fails the request outright, which loses
    even the truncation flags — strictly worse than returning fewer rows and saying so.

    Rows are measured cumulatively in order and the first row that would cross the budget ends the
    collection, so the retained prefix is deterministic and a caller sees whole rows rather than a
    truncated map. A single row larger than the whole budget is still kept, since a collection that
    silently came back empty would read as 'this run captured nothing'."""
    kept = []
    used = 0
    for row in rows:
        row_bytes = _wire_bytes(row)
        if kept and used + row_bytes > max_bytes:
            truncated.add(name)
            logger.info(f"Detail collection {name} trimmed to {len(kept)} of {len(rows)} rows to stay "
                        f"within {max_bytes} bytes (would have been {used + row_bytes}).")
            return kept
        kept.append(row)
        used += row_bytes
    return kept


def _trim_returned_rows(rows, name, truncated, max_rows=MAX_DETAIL_INPUT_ROWS_RETURNED,
                        max_bytes=MAX_DETAIL_COLLECTION_BYTES_RETURNED):
    """Trim an assembled detail collection to max_rows AND to a byte budget, naming it in the
    `truncated` set when rows are dropped. Returns the trimmed list. Applied per collection after
    the input-metadata split, so each collection's own flag reflects only its own trim."""
    if len(rows) > max_rows:
        truncated.add(name)
        rows = rows[:max_rows]
    return _trim_rows_to_byte_budget(rows, name, truncated, max_bytes=max_bytes)


def _trim_returned_rows_per_pipeline(rows, name, truncated,
                                     max_rows=MAX_DETAIL_INPUT_ROWS_RETURNED,
                                     max_bytes=MAX_DETAIL_COLLECTION_BYTES_RETURNED):
    """Trim a PER-PIPELINE detail collection to max_rows, taking an even share from each producing
    pipeline rather than a prefix of the assembled list. Names the collection in `truncated` when rows
    are dropped, and preserves both the pipeline order and each pipeline's own row order.

    The rows arrive grouped by pipeline (the assembly walks the steps in order), so a prefix trim
    spends the whole budget on the first pipelines and returns NONE of the later ones'. For a
    collection whose purpose is to say which metadata each pipeline read, a pipeline with no rows reads
    as "this step read nothing" — a claim about the step, not a visible consequence of the cap. Taking
    a share from each keeps every pipeline represented, so the truncation flag is the only thing a
    reader has to interpret.

    The BYTE budget is spent by the same round-robin rather than applied to the assembled result: a
    trailing byte trim would cut whole pipelines off the end, which is the prefix-trim problem the
    round-robin exists to avoid. Both bounds therefore stop the walk together, and either one naming
    the collection in `truncated` reports the same thing — the view is a subset."""
    groups = {}
    order = []
    for row in rows:
        pipeline_id = row.get("pipelineId", "")
        if pipeline_id not in groups:
            groups[pipeline_id] = []
            order.append(pipeline_id)
        groups[pipeline_id].append(row)
    if len(rows) > max_rows:
        truncated.add(name)
    # Round-robin one row per pipeline per pass, so a pipeline with fewer rows than its even share
    # leaves its remainder to the others instead of reserving it.
    kept = {pipeline_id: [] for pipeline_id in order}
    taken = 0
    used = 0
    depth = 0
    stop = False
    while taken < max_rows and not stop:
        progressed = False
        for pipeline_id in order:
            if depth >= len(groups[pipeline_id]):
                continue
            row = groups[pipeline_id][depth]
            row_bytes = _wire_bytes(row)
            # Keep at least one row overall, so a collection of individually huge rows is not reported
            # as empty (which would read as "this run captured nothing").
            if taken and used + row_bytes > max_bytes:
                truncated.add(name)
                logger.info(f"Detail collection {name} trimmed to {taken} of {len(rows)} rows to stay "
                            f"within {max_bytes} bytes.")
                stop = True
                break
            kept[pipeline_id].append(row)
            used += row_bytes
            taken += 1
            progressed = True
            if taken >= max_rows:
                break
        if not progressed:
            break
        depth += 1
    return [row for pipeline_id in order for row in kept[pipeline_id]]


def get_workflow_definition(workflow_database_id, workflow_id):
    """Fetch the workflow definition row (for description + pipeline name/description
    cross-fetch). Returns the item or {}."""
    return ea.read_workflow_definition(dynamodb.Table(workflow_database), workflow_database_id,
                                       workflow_id)


def get_pipeline_definition(pipeline_database_id, pipeline_id):
    """Fetch a pipeline definition row (for human-readable name/description). Returns {}
    when the pipeline cannot be found (e.g. deleted), so the detail view degrades gracefully."""
    if not pipeline_database_id or not pipeline_id:
        return {}
    table = dynamodb.Table(pipeline_database)
    resp = table.get_item(Key={'databaseId': pipeline_database_id, 'pipelineId': pipeline_id})
    return resp.get('Item', {}) or {}


def get_pipeline_definitions(pairs):
    """Resolve many pipeline definition rows in batched reads, keyed by (databaseId, pipelineId).

    (databaseId, pipelineId) is the pipeline table's complete primary key, so each pair addresses at
    most one item. A pair the batch does not resolve falls back to the per-item
    `get_pipeline_definition`, and a pipeline that no longer exists maps to {} — the same graceful
    degradation the single-row read gives the detail view."""
    wanted = []
    seen = set()
    for pair in pairs:
        database_id, pipeline_id = pair
        if not database_id or not pipeline_id or pair in seen:
            continue
        seen.add(pair)
        wanted.append(pair)

    definitions = {}
    # A single-step workflow is already one round-trip, so it goes straight to the single-row read;
    # batching starts to pay off from two steps.
    if len(wanted) > 1:
        rows = _batch_get_rows(
            pipeline_database,
            [{'databaseId': database_id, 'pipelineId': pipeline_id}
             for database_id, pipeline_id in wanted])
        for item in rows:
            pair = (item.get('databaseId', ''), item.get('pipelineId', ''))
            if pair in seen:
                definitions[pair] = item

    for pair in wanted:
        if pair not in definitions:
            definitions[pair] = get_pipeline_definition(pair[0], pair[1])

    return definitions


def _scrub_pipeline_detail(prow, pipeline_def, rendered_config="", rendered_config_truncated=False,
                           config_snapshot=None):
    """Public-facing per-pipeline detail. Cross-fetches a human-readable name/description
    from the pipeline definition and exposes only non-internal status/timing/type fields, plus
    the exact rendered input configuration body that was sent to this pipeline and the template
    snapshot (which template/tags/override + config format the run used).

    Deliberately omitted as internal: every S3 bucket/prefix field (input/output/aux/temp),
    all ARNs (pipelineResourceArn, sub-execution arns), and the STS/vended-role fields.

    The one exception is renderedConfigLocation, emitted whenever the object exists. The config
    body always goes to Amazon S3 for the pipeline to read, and it is the FULLY rendered body —
    `renderedConfig` inline is post-user-tag / pre-system-tag, a different stage of the same body.
    So a caller wanting what the step actually ran with needs this pointer even when the inline copy
    is complete. It is scoped to that one object (bucket + key of this step's config.json), and a
    caller reading this response has already cleared the execution-detail authorization gate.
    `renderedConfigTruncated` is the truncation signal and is emitted unconditionally."""
    # V2 pipeline records carry a human-readable pipelineName; fall back to category, then the id.
    name = (pipeline_def.get('pipelineName', '') or pipeline_def.get('pipelineId', '')
            or prow.get('pipelineId', ''))
    snapshot = config_snapshot or {}
    detail = {
        "pipelineId": prow.get('pipelineId', ''),
        "pipelineDatabaseId": prow.get('pipelineDatabaseId', ''),
        # Per-pipeline-execution id: the log endpoint's pipelineExecutionId parameter, letting the
        # detail view request logs scoped to this one step. Validated back against the execution
        # server-side before any of its logs are returned.
        "pipelineExecutionId": prow.get('pipelineExecutionId', ''),
        "name": name,
        "description": pipeline_def.get('description', ''),
        "pipelineType": pipeline_def.get('category', ''),
        "pipelineExecutionType": prow.get('pipelineExecutionType', ''),
        "endStatePipeline": prow.get('endStatePipeline', 'false') == 'true',
        "executionStatus": prow.get('executionStatus', ''),
        "executionStartDate": prow.get('executionStartDate', ''),
        "executionStopDate": prow.get('executionStopDate', ''),
        # The exact configuration body delivered to this pipeline at run time (empty if none / not
        # yet recorded). truncated flags an offloaded/oversized body the detail view capped.
        "renderedConfig": rendered_config,
        "renderedConfigTruncated": rendered_config_truncated,
        # Template snapshot the run resolved from (from the input-configuration row).
        "templateId": snapshot.get('templateId', ''),
        "templateTags": snapshot.get('templateTags', []),
        "customTemplateOverrideUsed": bool(snapshot.get('customTemplateOverrideUsed', False)),
        "configFormat": snapshot.get('configFormat', ''),
        # The systemConfig THIS STEP ran under (pipeline systemConfig merged with the chosen
        # template's overrides), plus the overrides alone so a reader can see what the template
        # changed. Empty for a run recorded before these were captured.
        "effectiveSystemConfig": snapshot.get('effectiveSystemConfig', {}) or {},
        "templateOverrides": snapshot.get('templateOverrides', {}) or {},
    }
    # Location of the full config body, for a truncated inline copy only. bucket is the step's run
    # bucket from the pipeline-execution row; key is the per-execution config.json the pipeline read.
    # Emitted as a {bucket, key} pair — the shape the asset records use for an S3 object location —
    # rather than a bare key, because a key alone does not identify the object across the run bucket
    # and the auxiliary bucket.
    #
    # Emitted whenever the object exists, NOT only when the inline body was truncated. The two fields
    # describe different STAGES of the same body: `renderedConfig` is post-user-tag / pre-system-tag
    # (templateResolution defers the system tags — see its docstring), while this object is the fully
    # rendered body the step actually ran with. So a caller wanting what ran needs this pointer even
    # when the inline copy is complete, which is the common case. Withholding it there left the API
    # with no route to the real config at all, short of the caller reconstructing an internal S3 key.
    # `renderedConfigTruncated` remains the truncation signal on its own — it is emitted
    # unconditionally above, so nothing depended on this field's absence to convey it.
    config_s3_key = snapshot.get('inputConfigurationFileS3Key', '') or ''
    if config_s3_key:
        detail["renderedConfigLocation"] = rendered_config_location(prow, config_s3_key)
    return detail


def rendered_config_location(prow, config_s3_key):
    """The renderedConfigLocation of one step: `bucket` and `key` (the bucket name and the full key, as
    before), plus, for a run recorded with its run bucket's registration, `bucketId` (the registration,
    its identity inside VAMS) and `relativeKey` (the key without the registration's prefix). A run
    recorded before the registration was captured gets the two fields as before and no others."""
    location = {
        "bucket": prow.get('S3AssetPipelineBucket', '') or '',
        "key": config_s3_key,
    }
    bucket_id = prow.get('S3AssetPipelineBucketId', '') or ''
    if bucket_id:
        prefix = prow.get('S3AssetPipelineBucketBasePrefix', '') or ''
        location["bucketId"] = bucket_id
        location["relativeKey"] = config_s3_key[len(prefix):] if config_s3_key.startswith(prefix) else config_s3_key
    return location


def _scrub_input_file(row):
    """Public-facing input-file record (asset-relative locator only; no S3 internals). versionId is
    the concrete S3 version the run read (resolved at launch); empty for folder/whole-asset inputs."""
    return {
        "databaseId": row.get('databaseId', ''),
        "assetId": row.get('assetId', ''),
        "inputAssetFileKey": row.get('inputAssetFileKey', ''),
        "versionId": row.get('versionId', ''),
    }


def _scrub_input_metadata(row):
    """Public-facing input-metadata record (asset-relative filePath + the metadata and attributes
    maps; the internal source S3 key is omitted).

    scope says what the metadata describes: 'asset' for an asset/file row, 'database' for a
    metadata-source database's own metadata (empty assetId, '/' filePath). Rows stored before the
    discriminator existed carry none, so they read as asset metadata.

    'attributes' is that file's ATTRIBUTES, reported separately from 'metadata' because the two are
    independently gated by a pipeline's metadataInputs (fileMetadata vs fileAttributes). Reporting them
    apart is what makes a per-step fileAttributes gate observable through the API: a step the gate
    excluded shows an empty map while a step it allowed shows the values. A row is empty here when the
    run captured no attributes for that file, and asset/database-scope rows always are.

    'expanded' is true for a file record that metadataInputs.assetFileMetadata added by expanding a
    whole-asset or folder selection: context the step was handed, not one of its input files. It is
    false on every other row, including rows stored before the flag existed."""
    return {
        "databaseId": row.get('databaseId', ''),
        "assetId": row.get('assetId', ''),
        "filePath": row.get('filePath', ''),
        "scope": row.get('scope', '') or INPUT_METADATA_SCOPE_ASSET,
        "metadata": row.get('metadata', {}) or {},
        "attributes": row.get('attributes', {}) or {},
        "expanded": row.get('expanded') is True,
    }


def _scrub_output_file(row):
    """Public-facing output-file traceability record. Exposes the asset-relative path,
    type, and size/contentType/version when available; the underlying S3 bucket/key are
    internal and omitted. Size/contentType may be absent if a lifecycle policy has already
    expired a temporary output file -- the listing still surfaces the (path, type)."""
    out = {
        "relativeFilePath": row.get('relativeFilePath', ''),
        "fileType": row.get('fileType', ''),
    }
    if row.get('fileSize') not in (None, ""):
        # fileSize is stored as a DynamoDB Number (Decimal); coerce to int so the response is
        # JSON-serializable (json.dumps cannot encode Decimal).
        try:
            out["fileSize"] = int(row.get('fileSize'))
        except (ValueError, TypeError):
            out["fileSize"] = row.get('fileSize')
    if row.get('contentType'):
        out["contentType"] = row.get('contentType')
    if row.get('s3VersionId'):
        out["s3VersionId"] = row.get('s3VersionId')
    # The version of the asset file the output became, recorded when the write-back landed it (#1929);
    # s3VersionId is the staging copy's. Absent on rows without it (see _enrich_output_files_with_asset_versions).
    if row.get('assetFileVersionId'):
        out["assetFileVersionId"] = row.get('assetFileVersionId')
    # Set only for a file a large object copy job ingested: its outcome and the asset file version
    # the copy created.
    if row.get('ingestionStatus'):
        out["ingestionStatus"] = row.get('ingestionStatus')
    return out


def _scrub_output_metadata(row):
    """Public-facing output-metadata record (target path + key/value + type; source S3 omitted).

    metadataType tells apart the two rows a step records when it writes one key to a file as both file
    metadata and a file attribute. A row recorded before the type was stored reads it from its source
    file name (see er.output_metadata_type)."""
    return {
        "targetFilePath": row.get('targetFilePath', ''),
        "metadataKey": row.get('metadataKey', ''),
        "metadataValue": row.get('metadataValue', ''),
        "metadataType": er.output_metadata_type(row),
    }


def _existing_typed_output_metadata_twins(legacy_rows):
    """The (pipelineExecutionId, sort-key value) pairs of the typed rows that supersede `legacy_rows`
    and exist in the output-metadata table, read in one batch. A read that fails or does not complete
    reports no twin, so the legacy row is shown rather than dropped."""
    keys = [er.typed_output_metadata_row_key(row) for row in legacy_rows]
    found = _batch_get_rows(pipeline_execution_output_metadata_table, keys)
    return {(row.get('pipelineExecutionId', ''), row.get('targetFilePath:metadataKey', ''))
            for row in found}


def _scrub_output_result(row):
    """Public-facing output-result record (relative path + content; internal S3 key omitted)."""
    return {
        "relativeFilePath": row.get('relativeFilePath', ''),
        "resultsContent": row.get('resultsContent', ''),
        "resultsContentTruncated": row.get('resultsContentTruncated', False),
    }


def get_workflow_execution_configuration_row(execution_id):
    """Fetch the workflow-execution configuration row (PK workflowExecutionId, SK 'configuration').

    Returns the item, or {} when the row genuinely does not exist — a legacy run, or one whose row has
    already been deleted by a permanent delete.

    A FAILED read raises. This row is load-bearing for authorization, not just for projection: it
    carries the metadata-source databases and assets the read gate checks and the output-target ids the
    gate also enforces. Answering a failed read with {} makes an execution look as though it read
    and wrote nothing, which removes every data-level check and leaves workflow GET alone — so a
    DynamoDB throttle would silently turn a denial into an approval. Failing the request is the only
    safe answer: `lambda_handler` maps a throttle to its own response and anything else to a 500, and a
    caller retries.

    Callers that need "absent" to be distinguishable from "unreadable" get that for free — absent
    returns {}, unreadable never returns."""
    return ea.read_execution_configuration_row(
        dynamodb.Table(workflow_execution_configuration_table), execution_id)


def get_produced_file_versions(execution_id):
    """Map an execution's produced asset file versions, keyed by (databaseId, assetId,
    normalizedFilePath) -> versionId, from the asset file version-history table.

    Reads the sparse WorkflowExecutionIdIndex GSI (only workflow-produced versions carry
    changeWorkflowExecutionId). Best-effort: returns {} when the table is not configured
    (older deployments) or on any read failure, so output enrichment degrades to path-only."""
    if not asset_file_version_history_table or not execution_id:
        return {}
    versions = {}
    try:
        kwargs = {
            'IndexName': 'WorkflowExecutionIdIndex',
            'KeyConditionExpression': Key('changeWorkflowExecutionId').eq(execution_id),
        }
        resp = asset_file_version_history_table.query(**kwargs)
        while True:
            for row in resp.get('Items', []):
                key = (row.get('databaseId', ''), row.get('assetId', ''),
                       row.get('filePath', ''))
                version_id = row.get('versionId', '')
                if version_id and version_id != 'null':
                    versions[key] = version_id
            if 'LastEvaluatedKey' not in resp:
                break
            kwargs['ExclusiveStartKey'] = resp['LastEvaluatedKey']
            resp = asset_file_version_history_table.query(**kwargs)
    except Exception as e:
        logger.exception(f"Failed reading produced file versions for {execution_id}: {e}")
        return {}
    return versions


def _enrich_output_files_with_asset_versions(output_files, execution_id, config_row):
    """Annotate each asset output file with its target asset identity and, when available, the
    authoritative S3 file version it produced. Only applies when the execution's output target
    is an asset.

    assetId / databaseId are derived from the execution's asset output target (the configuration
    row), so they are set on every output file for an asset-output execution. assetFileVersionId
    is the only field sourced from the version-history table and is added only when a matching
    record exists (e.g. it is absent for legacy executions written before version history). Mutates
    and returns output_files."""
    if (config_row.get('outputLocationType') or 'asset') != 'asset':
        return output_files
    output_database_id = config_row.get('outputDatabaseId', '')
    output_asset_id = config_row.get('outputAssetId', '')
    produced = get_produced_file_versions(execution_id)
    for f in output_files:
        if output_asset_id:
            f['assetId'] = output_asset_id
        if output_database_id:
            f['databaseId'] = output_database_id
        # History filePath is asset-relative with one leading slash; the output record's
        # relativeFilePath has no leading slash, so normalize before matching.
        normalized = er.normalize_file_key(f.get('relativeFilePath', ''))
        file_version_id = produced.get((output_database_id, output_asset_id, normalized))
        # The version recorded on the row at write-back wins; history fills only a row that has none.
        if file_version_id and not f.get('assetFileVersionId'):
            f['assetFileVersionId'] = file_version_id
    return output_files


def _state_machine_version_number(version_arn):
    """arn:p:states:r:a:stateMachine:<machine>:<n> -> n; None for an unqualified state machine ARN, an
    alias ARN, or any value that is not a published version ARN."""
    parts = version_arn.split(":") if isinstance(version_arn, str) else []
    if len(parts) != 8 or parts[2] != "states" or parts[5] != "stateMachine":
        return None
    number = parts[7]
    if not (number.isascii() and number.isdigit()):
        return None
    return int(number)


def _workflow_version_fields(main_item, workflow_def):
    """The published state machine version the run started on, as the detail view reports it.

    workflowVersion is the number from the execution row's workflowVersionArn: None for a run started
    on the unqualified state machine ARN, or a stored value that does not parse. workflowVersionCurrent
    compares that ARN with the workflow record's current workflowVersionArn: True or False when both
    are recorded, None when either is missing. A False means the workflow's state machine has been
    redeployed since the run: every save from the workflow builder redeploys it, as does an API or CLI
    update that supplies the step list, and so does a change to a setting a step's pipeline contributes
    to the state machine. It says nothing about workflowSystemConfig or the pipeline names and
    descriptions, which are read live and change without a redeploy; each step's effectiveSystemConfig
    is the snapshot it ran under. The ARNs themselves are not returned: like every other ARN this view
    omits, they carry the account id and Region."""
    run_arn = main_item.get('workflowVersionArn') or ''
    current_arn = (workflow_def or {}).get('workflowVersionArn') or ''
    run_arn = run_arn if isinstance(run_arn, str) else ''
    current_arn = current_arn if isinstance(current_arn, str) else ''
    return {
        "workflowVersion": _state_machine_version_number(run_arn),
        "workflowVersionCurrent": (run_arn == current_arn) if run_arn and current_arn else None,
    }


def assemble_execution_details(execution_id, main_item, config_row=None, include_sub_executions=False):
    """Assemble the full, traceability-focused detail view for an execution.

    Cross-fetches workflow + per-pipeline definitions for human-readable names/descriptions,
    and gathers per-pipeline inputs (files/metadata/configuration) and outputs
    (files/metadata/results). Input metadata is reported in two collections: asset/file metadata under
    inputMetadata, and each metadata-source database's own metadata under inputDatabaseMetadata (it
    belongs to no asset). Tolerates partially-populated executions (still running) and records the
    end-state lambda has not written yet. Scrubs all internal fields (ARNs, S3 bucket/key/prefix
    locations, STS/vended-role fields).

    Collections are bounded three ways, and every bound that cuts a collection names it in
    truncatedCollections, so a partial section is always flagged:

      - READ: each read stops at MAX_DETAIL_ROWS_PER_COLLECTION rows.
      - ROWS: the input collections are trimmed to MAX_DETAIL_INPUT_ROWS_RETURNED.
      - BYTES: the whole response is assembled within DETAIL_RESPONSE_BYTE_CEILING. The file
        collections are served first and the metadata collections divide the remainder, with
        MIN_DETAIL_METADATA_BYTES_RETURNED reserved so a file-heavy run still shows some metadata.
        Files are prioritized, not exempt: a run whose files alone exceed the allowance has them
        trimmed and flagged too, because breaching the Lambda response limit returns no body at all.

    The fixed section (pipelines + inputConfigurations) is charged against the ceiling before the
    collections divide it and is held to MAX_DETAIL_FIXED_SECTION_BYTES of it. Every step is always
    reported; what yields is each step's inline renderedConfig, shortened or dropped with
    renderedConfigTruncated set, renderedConfigLocation kept as the route to the fully rendered object,
    and "pipelines"/"inputConfigurations" named in truncatedCollections.

    The two input-metadata collections share one read, so a read-cap hit flags both; a row or byte trim
    flags only the collection actually trimmed.

    The input-metadata rows are per pipeline execution and describe the entities that step read, so
    both their read and their trim are shared out across the steps rather than spent first-come: each
    pipeline reads at most its own share of the collection budget, and the trim keeps a share of each
    pipeline's rows. A pipeline's rows are therefore thinned by a cap, never dropped wholesale — which
    would read as that step having read no metadata.

    `config_row` supplies an already-read configuration row (the authorization pass reads the same one)
    so assembling the view does not repeat that read.

    Every step lists its availableLogs — the log sources the logs route can read for it, by name. With
    `include_sub_executions` each step also reports its registered sub-processes with live status and,
    for a Step Functions sub-execution, the per-stage status derived from the state machine definition
    and the execution history; that view pages Step Functions history, so it is opt-in."""
    workflow_def = get_workflow_definition(
        main_item.get('workflowDatabaseId', ''), main_item.get('workflowId', ''))
    workflow_version = _workflow_version_fields(main_item, workflow_def)

    # Per-pipeline rows, with name/description cross-fetched (cache by pipeline key).
    pipeline_rows = _present_queued_pipeline_rows(main_item, get_pipeline_execution_rows(execution_id))
    pipeline_def_cache = {}
    pipelines = []
    output_files = []
    output_metadata = []
    output_results = []
    input_files = []
    input_metadata = []
    input_configurations = []
    # Track which sub-collections were capped so the response can flag partial data (no silent cap).
    truncated = set()

    def _collect(target, table_name, pexec, scrub, name, pipeline_id="", per_pipeline_cap=0,
                 rows_filter=None):
        """Append up to the per-collection cap (across all pipelines) from a pexec-keyed table,
        recording truncation. Stamps each scrubbed row with the producing pipelineId so the UI can
        attribute outputs/metadata to the pipeline that produced them. Bounds the assembled response
        for output-heavy executions.

        per_pipeline_cap additionally bounds ONE pipeline's share of the collection budget. Without it
        the budget is first-come across the steps, so one row-heavy early pipeline can consume the whole
        collection and later pipelines contribute nothing — for a per-pipeline collection that reads as
        those steps having no rows. Left at 0 (the shared first-come budget) for collections whose rows
        are attributed to a pipeline but not compared across them.

        rows_filter, when given, receives the stored rows read for this step and returns the ones to
        report."""
        remaining = MAX_DETAIL_ROWS_PER_COLLECTION - len(target)
        if per_pipeline_cap > 0:
            remaining = min(remaining, per_pipeline_cap)
        if remaining <= 0:
            truncated.add(name)
            return
        rows, was_truncated = _query_capped(table_name, Key('pipelineExecutionId').eq(pexec), remaining)
        if rows_filter is not None:
            rows = rows_filter(rows)
        for r in rows:
            scrubbed = scrub(r)
            scrubbed["pipelineId"] = pipeline_id
            target.append(scrubbed)
        if was_truncated:
            truncated.add(name)

    # A step may read up to what is left of the input-metadata budget, minus a floor reserved for each
    # step still to be read — so a row-heavy step is not capped by an even share the other steps cannot
    # use, and a step late in the order is still guaranteed rows.
    #
    # A fixed even share (budget // steps) was the wrong bound: four arity-none steps holding one
    # database row each reserved four-fifths of the budget, so a 5-step run whose first step read 900
    # files returned 399 of them and flagged the collection truncated, while the same run on one step
    # returned all 900. Reserving only the floor means that run now returns all 900 and flags nothing.
    #
    # When the steps genuinely want more than the budget, the earlier ones fill first and the later ones
    # fall back on their floor. That favors read order over evenness, which is the right trade here: the
    # alternative needs each step's row count before reading any of them, and the collection is flagged
    # truncated either way.
    _input_metadata_remaining = [MAX_DETAIL_ROWS_PER_COLLECTION]
    _input_metadata_steps_left = [max(1, len(pipeline_rows))]
    # Half the budget spread across the steps, so the reserve cannot itself starve an early step.
    _input_metadata_floor = max(1, MAX_DETAIL_ROWS_PER_COLLECTION // (2 * max(1, len(pipeline_rows))))

    def _input_metadata_share():
        """This step's read cap: what is left, less a floor for each step still to come."""
        _input_metadata_steps_left[0] = max(0, _input_metadata_steps_left[0] - 1)
        reserved = _input_metadata_floor * _input_metadata_steps_left[0]
        return max(1, _input_metadata_remaining[0] - reserved)

    # Every step's definition resolves in batched reads up front, so a multi-step workflow costs a few
    # round-trips rather than one per step. Repeated pipelines collapse to a single key.
    pipeline_def_cache.update(get_pipeline_definitions(
        (prow.get('pipelineDatabaseId', ''), prow.get('pipelineId', '')) for prow in pipeline_rows))

    # Log-group ARNs are derived in the partition/region/account of the execution's own log group.
    reference_log_group_arn = main_item.get('executionLogGroupArn', '') or ''
    # One history-page budget for the whole request; stages are derived after every step's summary is
    # known so the finished sub-executions draw on it first.
    history_page_budget = [MAX_SUB_STAGE_HISTORY_PAGES_PER_REQUEST]
    pending_sub_executions = []

    for prow in pipeline_rows:
        pexec_id = prow.get('pipelineExecutionId', '')
        pkey = (prow.get('pipelineDatabaseId', ''), prow.get('pipelineId', ''))
        if pkey not in pipeline_def_cache:
            pipeline_def_cache[pkey] = get_pipeline_definition(pkey[0], pkey[1])

        # Resolve this pipeline's rendered input configuration (the exact config body sent to the
        # pipeline). It is per-pipeline-execution; attach it to the pipeline detail so the UI can show
        # each pipeline's config inline. The flat list indexes the steps that recorded a configuration
        # and carries the truncation flag; the body itself is reported once, on the pipeline entry,
        # because a body echoed in both places charges the response twice for the same bytes.
        pipeline_config = ""
        pipeline_config_truncated = False
        # The template snapshot (which template/tags/override the run used, and the config format)
        # lives on the same configuration row; carry it onto the pipeline detail so the UI's
        # per-pipeline template section renders and the config editor highlights the right format.
        config_snapshot = {}
        if pexec_id:
            for row in _query_all(pipeline_execution_input_configuration_table,
                                  Key('pipelineExecutionId').eq(pexec_id)):
                pipeline_config = row.get('inputConfiguration', '')
                pipeline_config_truncated = row.get('inputConfigurationTruncated', False)
                config_snapshot = row
                input_configurations.append({
                    "pipelineId": prow.get('pipelineId', ''),
                    "inputConfigurationTruncated": pipeline_config_truncated,
                })

        detail = _scrub_pipeline_detail(
            prow, pipeline_def_cache[pkey], pipeline_config, pipeline_config_truncated,
            config_snapshot)
        detail["availableLogs"] = [
            al.public_entry(entry)
            for entry in _available_logs_for_pipeline(prow, reference_log_group_arn)]
        if include_sub_executions:
            pending, subs_truncated, sub_warnings = _pipeline_sub_executions(prow)
            detail["subExecutions"] = [summary for summary, _sub in pending]
            detail["subExecutionsTruncated"] = subs_truncated
            detail["subExecutionWarnings"] = sub_warnings
            pending_sub_executions.extend((summary, sub, sub_warnings) for summary, sub in pending)
        pipelines.append(detail)

        if not pexec_id:
            continue

        _pid = prow.get('pipelineId', '')
        # Input metadata is recorded per pipeline execution, each pipeline's rows describing the
        # entities IT read; gather (capped, with each pipeline bounded to its share of what the earlier
        # steps left) then dedupe within a pipeline below.
        _before = len(input_metadata)
        _collect(input_metadata, pipeline_execution_input_metadata_table, pexec_id,
                 _scrub_input_metadata, "inputMetadata", _pid,
                 per_pipeline_cap=_input_metadata_share())
        _input_metadata_remaining[0] = max(
            0, _input_metadata_remaining[0] - (len(input_metadata) - _before))
        # Outputs per pipeline execution (files / metadata / results), each capped and tagged
        # with the producing pipelineId for per-pipeline attribution in the UI.
        _collect(output_files, pipeline_execution_output_files_table, pexec_id,
                 _scrub_output_file, "outputs.files", _pid)
        _collect(output_metadata, pipeline_execution_output_metadata_table, pexec_id,
                 _scrub_output_metadata, "outputs.metadata", _pid,
                 rows_filter=er.drop_superseded_output_metadata_rows)
        _collect(output_results, pipeline_execution_output_results_table, pexec_id,
                 _scrub_output_result, "outputs.results", _pid)

    if pending_sub_executions:
        _fill_sub_execution_stages(pending_sub_executions, history_page_budget)

    # Input files are tracked at the workflow-execution level (not per-pipeline).
    _input_rows, _input_trunc = _query_capped(
        workflow_execution_inputs_table, Key('workflowExecutionId').eq(execution_id),
        MAX_DETAIL_ROWS_PER_COLLECTION)
    input_files = [_scrub_input_file(row) for row in _input_rows]
    if _input_trunc:
        truncated.add("inputFiles")
    input_files = _trim_returned_rows(input_files, "inputFiles", truncated)


    # Dedupe input metadata by (pipelineId, scope, databaseId, assetId, filePath) — the row's full
    # identity. A database row carries an empty assetId and a '/' filePath, so dropping any of the
    # entity keys would collapse it into an asset-level row (or into the legacy flat row, which has
    # empty ids too). pipelineId is part of the identity because the rows are per-pipeline-execution
    # and each pipeline reads a different set of entities: the collections answer which metadata went
    # into which pipeline, so two pipelines' rows for the same entity are two distinct facts, not one
    # row read twice. A key without it keeps whichever pipeline was collected last and reports that
    # pipeline as the only reader.
    deduped_md = {}
    for md in input_metadata:
        deduped_md[(md.get("pipelineId", ""), md.get("scope", ""), md.get("databaseId", ""),
                    md.get("assetId", ""), md.get("filePath", ""))] = md
    input_metadata = list(deduped_md.values())

    # Database metadata is its own detail collection: it describes a metadata-source database rather
    # than an asset, so a client rendering asset/file columns cannot present it in the same table.
    input_database_metadata = [md for md in input_metadata
                               if md.get("scope") == INPUT_METADATA_SCOPE_DATABASE]
    input_metadata = [md for md in input_metadata
                      if md.get("scope") != INPUT_METADATA_SCOPE_DATABASE]
    # Both collections come from the one capped input-metadata read, and a dropped row's scope is not
    # knowable, so a READ-cap hit flags both rather than only the one that happens to look short. This
    # is the one coarse case: the two collections cannot be distinguished for rows that were never
    # read. The per-collection trim below is exact, because it runs after the scope split.
    if "inputMetadata" in truncated:
        truncated.add("inputDatabaseMetadata")

    # For asset-output executions, join each output file to the authoritative S3 asset file
    # version it produced (via the version-history table). Best-effort: leaves entries
    # path-only when no history record exists (e.g. legacy runs).
    #
    # Runs BEFORE the byte budget is measured: enrichment adds assetId/databaseId/assetFileVersionId to
    # every output-file row, so measuring beforehand would under-count the collection and let the
    # assembled response exceed the ceiling the budget exists to hold.
    if config_row is None:
        config_row = get_workflow_execution_configuration_row(execution_id)
    output_files = _enrich_output_files_with_asset_versions(output_files, execution_id, config_row)

    # The file collections are served first (DETAIL_FILE_BUDGET_COLLECTIONS), sharing ONE allowance so
    # the pair cannot breach the ceiling by each spending it: inputFiles is granted first and the output
    # files take what it leaves. Either one trimmed is named in truncatedCollections — neither has a
    # paged route to escalate to, so the flag is the caller's only signal.
    #
    # The per-step entries and their rendered configuration bodies are charged against the ceiling before
    # the collections divide it, and are held to their own share of it (MAX_DETAIL_FIXED_SECTION_BYTES).
    # A step's identity is never dropped — reporting what ran is the point of the view — so what yields
    # is the inline configuration body: shortened or removed, flagged with renderedConfigTruncated, and
    # left with renderedConfigLocation as the route to the fully rendered object. Without the share, a
    # run whose steps carry large bodies breaches the Lambda synchronous-response limit on the fixed
    # section alone, before a collection is allocated a byte and with nothing named as partial.
    _fixed_bytes = (_rows_serialized_bytes(pipelines)
                    + _rows_serialized_bytes(input_configurations))
    # Stage lists are the first part of the section to yield: each sub-execution keeps its summary and
    # loses its stages, and the collection is named. The configuration bodies below are shortened only
    # if the section is still over; they keep renderedConfigLocation as a route to the full object,
    # whereas a stage list has no pointer and is re-derived on the next read.
    if _fixed_bytes > MAX_DETAIL_FIXED_SECTION_BYTES and any(
            sub.get("stages") for p in pipelines for sub in (p.get("subExecutions") or [])):
        for _pipeline in pipelines:
            for _sub in _pipeline.get("subExecutions") or []:
                if _sub.get("stages"):
                    _sub["stages"] = []
                    _sub["stagesTruncated"] = True
        truncated.add("pipelines.subExecutions")
        _fixed_bytes = (_rows_serialized_bytes(pipelines)
                        + _rows_serialized_bytes(input_configurations))
    if _fixed_bytes > MAX_DETAIL_FIXED_SECTION_BYTES:
        _config_shortened_pipelines = set()

        def _shorten_rendered_config(entry, max_bytes):
            """Hold one step's inline body to max_bytes of serialized JSON, dropping it when what would
            be left is too short to read as configuration. True when the body changed."""
            body = entry.get("renderedConfig") or ""
            if not body or len(json.dumps(body).encode("utf-8")) <= max_bytes:
                return False
            entry["renderedConfig"] = ("" if max_bytes < MIN_DETAIL_RENDERED_CONFIG_BYTES
                                       else body.encode("utf-8")[:max_bytes].decode("utf-8", "ignore"))
            entry["renderedConfigTruncated"] = True
            _config_shortened_pipelines.add(entry.get("pipelineId", ""))
            return True

        # Every step is granted the same share of what the step entries themselves leave, so the section
        # reports each step's configuration to the same depth rather than serving the first steps in full
        # and leaving the last ones nothing.
        _body_bytes = sum(len(json.dumps(p.get("renderedConfig") or "").encode("utf-8"))
                          for p in pipelines)
        _config_share = max(0, MAX_DETAIL_FIXED_SECTION_BYTES - (_fixed_bytes - _body_bytes))
        _config_share //= max(1, len(pipelines))
        for _pipeline in pipelines:
            _shorten_rendered_config(_pipeline, _config_share)
        _fixed_bytes = (_rows_serialized_bytes(pipelines)
                        + _rows_serialized_bytes(input_configurations))
        if _fixed_bytes > MAX_DETAIL_FIXED_SECTION_BYTES:
            # A share derived from the bodies can still land over: escaping inflates each body's
            # serialized size, and enough steps put the entries' own fields over the share on their own.
            # Dropping the inline copies is the last move that keeps every step reported.
            for _pipeline in pipelines:
                _shorten_rendered_config(_pipeline, 0)
            _fixed_bytes = (_rows_serialized_bytes(pipelines)
                            + _rows_serialized_bytes(input_configurations))
        if _config_shortened_pipelines:
            # Named like any other bounded part of the response: the bodies live on the pipeline entries
            # and the flat list indexes them, so both sections report partial configuration.
            truncated.add("pipelines")
            truncated.add("inputConfigurations")
    _file_budget, _metadata_budget = _allocate_detail_byte_budgets(
        _rows_serialized_bytes(input_files) + _rows_serialized_bytes(output_files),
        fixed_bytes=_fixed_bytes)
    input_files = _trim_rows_to_byte_budget(input_files, "inputFiles", truncated,
                                            max_bytes=_file_budget)
    output_files = _trim_returned_rows_per_pipeline(
        output_files, "outputs.files", truncated,
        max_rows=MAX_DETAIL_ROWS_PER_COLLECTION,
        max_bytes=max(0, _file_budget - _rows_serialized_bytes(input_files)))

    # Both metadata collections are per-pipeline, so the trim takes a share from each producing pipeline
    # rather than a prefix — a prefix would return the first pipelines' rows and none of the later ones'.
    #
    # The metadata collections divide what the files left (_metadata_budget). They share it rather than
    # each taking it, so the assembled response stays within DETAIL_RESPONSE_BYTE_CEILING: each is
    # granted the remainder after the ones before it. A collection trimmed here is named in
    # truncatedCollections and can be read in full from the paged metadata route, which is why metadata
    # yields to files rather than the other way round.
    _metadata_remaining = _metadata_budget

    def _grant(rows, name):
        """Trim `rows` to what the metadata allowance has left, then charge the retained bytes to it."""
        nonlocal _metadata_remaining
        kept = _trim_returned_rows_per_pipeline(rows, name, truncated,
                                                max_bytes=max(0, _metadata_remaining))
        _metadata_remaining -= _rows_serialized_bytes(kept)
        return kept

    # Granted in order of what a trimmed collection costs the caller, not in the order they are reported.
    # outputs.results has no paged route, so a row trimmed from it is unreachable — and for a run with no
    # input files those results ARE its output. It is therefore served first, and the three collections
    # that DO have a paged route to escalate to divide what it leaves. This is the same reasoning that
    # puts files ahead of metadata, applied one level down.
    output_results = _grant(output_results, "outputs.results")
    input_metadata = _grant(input_metadata, "inputMetadata")
    input_database_metadata = _grant(input_database_metadata, "inputDatabaseMetadata")
    output_metadata = _grant(output_metadata, "outputs.metadata")

    # Reported from the same helper the authorization pass gates on, so the databases a client is told
    # about are exactly the ones access to this view required.
    metadata_source_databases, _metadata_source_assets = _metadata_source_entities(config_row)

    return {
        "workflowExecutionId": execution_id,
        "workflowId": main_item.get('workflowId', ''),
        "workflowDatabaseId": main_item.get('workflowDatabaseId', ''),
        # Human-readable name for UI display (breadcrumbs/headers); falls back to the id downstream.
        "workflowName": workflow_def.get('workflowName', ''),
        "workflowDescription": workflow_def.get('description', ''),
        # The published state machine version the run started on, and whether it is still the
        # workflow's current deployment (see _workflow_version_fields).
        "workflowVersion": workflow_version["workflowVersion"],
        "workflowVersionCurrent": workflow_version["workflowVersionCurrent"],
        # The workflow's systemConfig as it stands NOW. The workflow-level settings are the outer gate
        # of the workflow -> pipeline -> template chain; each pipeline step's own resolved settings are
        # snapshotted per step (see effectiveSystemConfig on each pipeline entry). This one is read live
        # rather than snapshotted, so a settings view must label it as current, not as-run.
        "workflowSystemConfig": workflow_def.get('systemConfig', {}) or {},
        "executionStatus": main_item.get('executionStatus', ''),
        "executionStartDate": main_item.get('executionStartDate', ''),
        "executionStopDate": main_item.get('executionStopDate', ''),
        # Set only on a run that waited in the workflow execution queue.
        "queuedAt": main_item.get('queuedAt', ''),
        "runStartDate": main_item.get('runStartDate', ''),
        "triggerType": main_item.get('triggerType', ''),
        "triggeredByUserId": main_item.get('triggeredByUserId', ''),
        "executionError": redact_log_text(main_item.get('executionError', '')),
        # Large outputs still being copied into the asset (the run stays RUNNING meanwhile).
        **_output_ingestion_fields(main_item),
        # Output target of the run: where outputs were written. locationType 'none' = results-only
        # (no asset outputs); 'asset' carries the destination asset/database ids.
        "outputLocationType": (config_row or {}).get('outputLocationType', '') or 'asset',
        "outputDatabaseId": (config_row or {}).get('outputDatabaseId', ''),
        "outputAssetId": (config_row or {}).get('outputAssetId', ''),
        # The (dynamic-tag-templated) output base path this run wrote under; '/' = asset root.
        "outputFileBaseExecutionPathExtension":
            (config_row or {}).get('outputFileBaseExecutionPathExtension', '') or '/',
        # The metadata sources of the run (never input files): every database whose metadata was
        # captured, and the assets named purely as sources, in selection order. metadataSourceDatabaseId
        # is the single database the CALLER named, which only a run with no input files has — a run with
        # input files derives its databases from them instead, so the databases list is what a client
        # should render. It reports every captured database, including the ones derived from the input
        # files that do not gate the read. All three are always sent, empty when none, so a client can
        # tell "no source" from "a source that carries no metadata" — the latter yields a selection here
        # with no metadata row.
        "metadataSourceDatabaseId": (config_row or {}).get('inputMetadataDatabaseId', ''),
        "metadataSourceDatabases": [
            d for d in ((config_row or {}).get('metadataSourceDatabases') or []) if d
        ],
        "metadataSourceAssets": [
            {"databaseId": s.get('databaseId', ''), "assetId": s.get('assetId', '')}
            for s in ((config_row or {}).get('metadataSourceAssets') or [])
        ],
        "pipelines": pipelines,
        "inputFiles": input_files,
        "inputMetadata": input_metadata,
        # The metadata-source database's own metadata (read-only input), separate from inputMetadata
        # because it belongs to no asset.
        "inputDatabaseMetadata": input_database_metadata,
        "inputConfigurations": input_configurations,
        "outputs": {
            "files": output_files,
            "metadata": output_metadata,
            "results": output_results,
        },
        # Names of any sub-collections that are partial (empty when the view is complete): read at the
        # MAX_DETAIL_ROWS_PER_COLLECTION read cap, or trimmed to MAX_DETAIL_INPUT_ROWS_RETURNED for the
        # input collections. Names are "inputFiles", "inputMetadata", "inputDatabaseMetadata",
        # "outputs.files", "outputs.metadata", "outputs.results", plus "pipelines" and
        # "inputConfigurations" when the step section's configuration bodies were bounded, and
        # "pipelines.subExecutions" when its sub-execution stage lists were dropped.
        "truncatedCollections": sorted(truncated),
    }


def _caller_may_read_execution(execution_id):
    """Whether the caller passes the details read check on another execution: True only when its main
    row exists and the same Tier-2 rule the details route enforces allows GET. A missing row, a denial
    and a failed read all answer False, so the answer never tells a caller that a run it cannot read
    exists. Costs one main-row read plus that run's own access check."""
    if not execution_id:
        return False
    try:
        blocking_item = get_execution_main_row(execution_id)
        if not blocking_item:
            return False
        allowed, reason = authorize_execution_access(execution_id, blocking_item, "GET")
        if not allowed:
            logger.info(f"Blocking execution withheld from a skip record's details: {reason}")
        return allowed
    except Exception as error:
        logger.warning(f"Could not check access to blocking execution {execution_id}: {error}")
        return False


def skip_details_block(main_item, input_files):
    """The details view's `skip` block for a SKIPPED record: the fixed reason, the lock scope, how many
    launches were refused, the first and last refusal, the first MAX_SKIP_DETAIL_FILES files they named
    (the rest page through the details files route, collection=input) and, only for a caller who may
    read it, the run that held the lock."""
    count = er.stored_int(main_item.get("skippedLaunchCount"))
    files = list(input_files)[:er.MAX_SKIP_DETAIL_FILES]
    # Files are listed for the first MAX_SKIP_RECORD_INPUT_ROWS refusals only, so a larger count means
    # some refusals' files were never written.
    truncated = (len(input_files) > len(files) or count > er.MAX_SKIP_RECORD_INPUT_ROWS)
    blocking_id = main_item.get("blockingExecutionId", "") or ""
    block = ExecutionSkipDetailsModel(
        reason=main_item.get("skipReason", "") or "",
        scope=main_item.get("skipScope", "") or "",
        count=count,
        firstSkippedDate=main_item.get("executionStartDate", "") or "",
        lastSkippedDate=main_item.get("lastSkippedDate", "") or "",
        files=files,
        filesTruncated=truncated,
        blockingExecutionId=blocking_id if _caller_may_read_execution(blocking_id) else None,
    ).dict(exclude_none=True)
    return block


def get_execution_details(event, execution_id, include_sub_executions=False):
    """Return the full detail/traceability view for an execution (404 if unknown).

    Authorization mirrors list-executions reads: workflow GET, GET on a captured metadata-source
    database, and GET on every asset the run read and on the asset it wrote to. The configuration row
    both need is read once and threaded through."""
    main_item = get_execution_main_row(execution_id)
    if not main_item:
        return validation_error(status_code=404, body={'message': "Execution not found"}, event=event)

    config_row = get_workflow_execution_configuration_row(execution_id)
    allowed, reason = authorize_execution_access(execution_id, main_item, "GET",
                                                 config_row=config_row)
    if not allowed:
        logger.info(f"Details access not authorized for execution {execution_id}: {reason}")
        return authorization_error()

    # Safety net: reconcile a non-terminal row against SFN (RUNNING is written at launch, so the
    # common path skips the poll) so an out-of-band abort never shows RUNNING forever.
    _reconcile_main_status(execution_id, main_item)

    details = assemble_execution_details(execution_id, main_item, config_row=config_row,
                                         include_sub_executions=include_sub_executions)
    # A SKIPPED record (a trigger launch a concurrency restriction refused) also says why, how often and
    # for which files; every other execution's view is unchanged.
    if er.is_skip_record(main_item):
        details["skip"] = skip_details_block(main_item, details.get("inputFiles") or [])
    # The assembly's budgets are per-collection estimates; this measures the payload that will actually
    # be sent and trims until it fits, so a response cannot exceed the Lambda limit (a 502 with no body,
    # and none of the truncation flags) on structure no collection was charged for.
    _enforce_detail_payload_ceiling(details)
    return success(body={'message': details})


# ---------------------------------------------------------------------------
# Paged detail metadata (one collection at a time)
# ---------------------------------------------------------------------------

def _detail_metadata_step_order(execution_id, pipeline_id_filter=""):
    """The execution's pipeline executions in a STABLE order, as (pipelineExecutionId, pipelineId).

    Every metadata collection is keyed on pipelineExecutionId, so paging across a multi-step execution
    walks the steps one after another and the continuation token names a POSITION in this order. The
    order must therefore be the same on every request of the same execution, whatever order DynamoDB
    returns the rows in — sorted by pipelineExecutionId, which is unique per step. Sorting on the start
    date would be unstable (two steps of a parallel workflow can share one), and a step's position
    shifting between requests is what makes a token skip or repeat rows.

    `pipeline_id_filter` narrows to one step's rows; the order of what remains is unchanged, so a token
    is only valid alongside the same filter it was issued with."""
    steps = []
    for prow in get_pipeline_execution_rows(execution_id):
        pexec_id = prow.get('pipelineExecutionId', '')
        pipeline_id = prow.get('pipelineId', '')
        if not pexec_id:
            continue
        if pipeline_id_filter and pipeline_id != pipeline_id_filter:
            continue
        steps.append((pexec_id, pipeline_id))
    steps.sort(key=lambda step: step[0])
    return steps


def _encode_detail_metadata_token(step_index, last_evaluated_key, collection="",
                                  pipeline_id_filter=""):
    """Encode the paged read's resume point: which step to continue in, and where within it.

    Both halves are required. A step index alone resumes a partially-read step from its beginning
    (repeating rows), and a LastEvaluatedKey alone cannot say which step it belongs to. `stepKey` pins
    the index to the step it was computed for, so a token issued before the execution gained a step is
    detected rather than silently applied to a different step.

    The token also carries the query it was issued for. Each collection reads a DIFFERENT table and
    each pipelineId filter a different step list, so a resume point is only meaningful against the same
    pair: replaying an inputMetadata token against the output collection would apply one table's key to
    another, and replaying a filterless token under a filter would index into a shorter step list. Both
    serve wrong rows with a 200, which is worse than an error."""
    return base64.b64encode(json.dumps({
        "stepIndex": step_index,
        "stepKey": last_evaluated_key.get("pipelineExecutionId", "") if last_evaluated_key else "",
        "lastEvaluatedKey": last_evaluated_key or None,
        "collection": collection or "",
        "pipelineIdFilter": pipeline_id_filter or "",
    }).encode("utf-8")).decode("utf-8")


def _decode_detail_metadata_token(token, steps, collection="", pipeline_id_filter=""):
    """Decode a paged-read continuation token into (step_index, last_evaluated_key), or None when it
    cannot be used against `steps`.

    Returning None is a caller error (a 400), never a silent restart at page 1: continuing without the
    token would re-serve rows the caller already has, and continuing with a stale step index would skip
    rows. The stored stepKey is re-checked against the step now at that index, so a token whose step
    order has changed underneath it is refused rather than resumed in the wrong step.

    The token is also refused when the collection or pipelineId filter it was issued for differs from
    the one now being read. Each collection reads a different table and each filter a different step
    list, so a cross-applied resume point serves rows from the wrong query with a 200 rather than
    failing — silently skipping or repeating rows. Both are matched exactly, which also refuses a token
    minted before this binding existed: such a token cannot prove which query produced it, and a walk
    that restarts is recoverable where one served the wrong rows is not."""
    decoded = _decode_starting_token(token)
    if decoded is None:
        return None
    if (decoded.get("collection", "") or "") != (collection or ""):
        return None
    if (decoded.get("pipelineIdFilter", "") or "") != (pipeline_id_filter or ""):
        return None
    try:
        step_index = int(decoded.get("stepIndex", -1))
    except (TypeError, ValueError):
        return None
    if step_index < 0 or step_index > len(steps):
        return None
    last_evaluated_key = decoded.get("lastEvaluatedKey") or None
    if last_evaluated_key is not None and not isinstance(last_evaluated_key, dict):
        return None
    step_key = decoded.get("stepKey", "") or ""
    if step_key:
        # A within-step resume point only means anything in the step it came from.
        if step_index >= len(steps) or steps[step_index][0] != step_key:
            return None
    return step_index, last_evaluated_key


def _detail_metadata_collection_source(collection):
    """(table_name, scrub, row_scope_filter) for a detail metadata collection.

    row_scope_filter is None when the table holds only this collection's rows, and otherwise the
    predicate selecting this collection's subset of the shared input-metadata table — 'input' is the
    scope=='asset' rows and 'inputDatabase' the scope=='database' rows, matching the split the detail
    view makes. A row stored before the discriminator existed reads as asset metadata, exactly as
    _scrub_input_metadata defaults it."""
    if collection == DETAIL_METADATA_COLLECTION_OUTPUT:
        return pipeline_execution_output_metadata_table, _scrub_output_metadata, None
    if collection == DETAIL_METADATA_COLLECTION_INPUT_DATABASE:
        return (pipeline_execution_input_metadata_table, _scrub_input_metadata,
                lambda row: (row.get('scope', '') or INPUT_METADATA_SCOPE_ASSET)
                == INPUT_METADATA_SCOPE_DATABASE)
    return (pipeline_execution_input_metadata_table, _scrub_input_metadata,
            lambda row: (row.get('scope', '') or INPUT_METADATA_SCOPE_ASSET)
            != INPUT_METADATA_SCOPE_DATABASE)


def page_detail_metadata(execution_id, collection, page_size, token, pipeline_id_filter=""):
    """One page of a detail metadata collection, walking the execution's steps in a stable order.

    Returns {"Items": [...], "collection": ..., ["NextToken": ...]}. Rows carry the same scrubbed shape
    the details view returns, plus the producing pipelineId, so a client renders them with identical
    columns.

    Rows are read step by step. A step whose rows fill the page yields a token holding both the step
    position and that step's own LastEvaluatedKey, so the next request continues inside the same step;
    a step read to exhaustion advances the position instead. Nothing is dropped by a bound here — the
    page ends and the token resumes at the first row left out, which is what makes the walk complete
    across every step rather than only bounded within one.

    Raises VAMSGeneralErrorResponse for an unusable token (the handler maps it to a 400)."""
    steps = _detail_metadata_step_order(execution_id, pipeline_id_filter)
    table_name, scrub, scope_filter = _detail_metadata_collection_source(collection)

    step_index, last_evaluated_key = 0, None
    if token:
        resumed = _decode_detail_metadata_token(token, steps, collection, pipeline_id_filter)
        if resumed is None:
            raise VAMSGeneralErrorResponse("startingToken is invalid.")
        step_index, last_evaluated_key = resumed

    table = dynamodb.Table(table_name)
    items = []
    used_bytes = 0
    scanned = 0
    # Set when a bound (page size / bytes / scan cap) ends the page with rows still unread, carrying the
    # exact resume point so the next page starts at the first row this one left out.
    next_token = None

    while step_index < len(steps) and next_token is None:
        pexec_id, pipeline_id = steps[step_index]
        # The scope-filtered collections read a fixed query page rather than only the rows still needed:
        # Limit applies before the scope split, so sizing it to the remainder would take one query per
        # matching row whenever the subset is sparse.
        remaining = page_size - len(items)
        query_limit = (DETAIL_METADATA_QUERY_PAGE_SIZE if scope_filter is not None
                       else max(1, remaining))
        kwargs = {'KeyConditionExpression': Key('pipelineExecutionId').eq(pexec_id),
                  'Limit': query_limit}
        if last_evaluated_key is not None:
            kwargs['ExclusiveStartKey'] = last_evaluated_key
        resp = table.query(**kwargs)
        rows = resp.get('Items', [])
        step_last_key = resp.get('LastEvaluatedKey')
        # Where a bound firing inside this query page resumes: the key of the last row this page
        # RETURNED. It starts as the key this query itself continued after, so a bound that fires before
        # anything here is returned resumes exactly where this query did — the rows in this page are then
        # re-read on the next request rather than stepped over. It advances only on a returned row, so a
        # row skipped by the scope filter never becomes a resume point for rows that follow it.
        resume_after = last_evaluated_key
        # A legacy output row whose typed twin exists (a step retried across the upgrade) is skipped
        # like a row outside the scope, so each entry is listed once whichever page holds its twin.
        superseded = set()
        if collection == DETAIL_METADATA_COLLECTION_OUTPUT and rows:
            kept = {id(row) for row in er.drop_superseded_output_metadata_rows(
                rows, typed_row_exists=_existing_typed_output_metadata_twins)}
            superseded = {id(row) for row in rows if id(row) not in kept}

        for row in rows:
            scanned += 1
            if scope_filter is not None and not scope_filter(row):
                continue
            if id(row) in superseded:
                continue
            scrubbed = scrub(row)
            scrubbed["pipelineId"] = pipeline_id
            row_bytes = _detail_metadata_row_bytes(scrubbed)
            # Keep at least one row per page: a page that came back empty while a token said there was
            # more would stall the walk on a single oversized row.
            if items and (len(items) >= page_size
                          or used_bytes + row_bytes > MAX_DETAIL_METADATA_PAGE_BYTES):
                # Resume at THIS row, not after it: it has not been returned.
                next_token = _encode_detail_metadata_token(step_index, resume_after, collection,
                                                           pipeline_id_filter)
                break
            items.append(scrubbed)
            used_bytes += row_bytes
            resume_after = _detail_metadata_resume_key(row, pexec_id)
        if next_token is not None:
            break

        if step_last_key is not None:
            # More rows in this step. Continue in it — on this pass when the page has room, on the next
            # request otherwise.
            last_evaluated_key = step_last_key
            if len(items) >= page_size or scanned >= MAX_DETAIL_METADATA_ROWS_SCANNED:
                next_token = _encode_detail_metadata_token(step_index, step_last_key, collection,
                                                           pipeline_id_filter)
            continue

        # This step is exhausted; the next page (or this one) starts the following step at its beginning.
        step_index += 1
        last_evaluated_key = None
        if step_index < len(steps) and (len(items) >= page_size
                                        or scanned >= MAX_DETAIL_METADATA_ROWS_SCANNED):
            next_token = _encode_detail_metadata_token(step_index, None, collection,
                                                       pipeline_id_filter)

    result = {"Items": items, "collection": collection}
    # Absent on the last page: its presence is what tells a client there is more, so it must never be
    # emitted for a walk that reached the final step's final row.
    if next_token is not None:
        result["NextToken"] = next_token
    return result


def _detail_metadata_row_bytes(row):
    """Wire size of one scrubbed metadata row (see _wire_bytes), the units MAX_DETAIL_METADATA_PAGE_BYTES
    is expressed in — the page's rows are embedded in the body string, so their escapes are re-escaped on
    the way out just as the detail view's are."""
    return _wire_bytes(row)


def _detail_metadata_resume_key(row, pexec_id):
    """The ExclusiveStartKey that resumes a step's query AFTER `row`, built from the row's own primary
    key. The sort-key attribute differs per collection (the input table sorts on
    'databaseId:assetId:filePath', the output table on 'targetFilePath:metadataKey'), so it is taken
    from the row rather than named here — which also keeps this correct for a row shape that gains a
    different sort key."""
    key = {'pipelineExecutionId': row.get('pipelineExecutionId', '') or pexec_id}
    for attr in ('databaseId:assetId:filePath', 'targetFilePath:metadataKey'):
        if attr in row:
            key[attr] = row[attr]
    return key


def get_execution_details_metadata(event, execution_id, query_params):
    """Return one page of one of an execution's metadata collections (404 if the execution is unknown).

    Authorization is the SAME Tier-2 rule the details view enforces (workflow GET, GET on every captured
    metadata-source database, GET on every asset the run read), evaluated for GET — so exactly the
    callers who can open the details page can page its metadata, and no others."""
    main_item = get_execution_main_row(execution_id)
    if not main_item:
        return validation_error(status_code=404, body={'message': "Execution not found"}, event=event)

    config_row = get_workflow_execution_configuration_row(execution_id)
    allowed, reason = authorize_execution_access(execution_id, main_item, "GET",
                                                 config_row=config_row)
    if not allowed:
        logger.info(f"Details metadata access not authorized for execution {execution_id}: {reason}")
        return authorization_error()

    request = parse(dict(query_params or {}), model=DetailMetadataPageRequestModel)
    # Clamped rather than rejected (as the execution lists treat pageSize): the cap bounds the RESPONSE
    # size, so an over-large request is answered with a bounded page and its NextToken.
    page_size = min(request.pageSize or DEFAULT_DETAIL_METADATA_PAGE_SIZE,
                    MAX_DETAIL_METADATA_PAGE_SIZE)
    result = page_detail_metadata(
        execution_id, request.collection, page_size, request.resolved_starting_token(),
        pipeline_id_filter=request.pipelineId or "")
    return success(body={'message': result})


# ---------------------------------------------------------------------------
# Paged detail FILES read (input + output file collections). Mirrors the metadata read above.
# ---------------------------------------------------------------------------

# Primary-key attributes of the two file tables, used to build an ExclusiveStartKey that resumes a
# query AFTER a returned row. Input files live on the workflow-level inputs table (one partition per
# execution); output files on the per-pipeline output-files table (one partition per pipeline step).
_INPUT_FILE_SORT_KEY = "databaseId:assetId:inputAssetFileKey"
_OUTPUT_FILE_SORT_KEY = "fileType:relativeFilePath"


def _encode_detail_files_token(step_index, last_evaluated_key, collection="",
                               pipeline_id_filter=""):
    """Encode the files read's resume point. Same binding contract as the metadata token: it carries
    the step position, that step's own LastEvaluatedKey (pinned by stepKey), and the collection +
    pipelineId filter it was issued for, so a token cannot be cross-applied to a different collection
    or filter and silently serve the wrong rows. The 'input' collection is a single logical step
    (step 0) over the workflow-level inputs table; 'output' walks the pipeline steps."""
    return base64.b64encode(json.dumps({
        "stepIndex": step_index,
        "stepKey": (last_evaluated_key or {}).get("pipelineExecutionId", "")
        if last_evaluated_key else "",
        "lastEvaluatedKey": last_evaluated_key or None,
        "collection": collection or "",
        "pipelineIdFilter": pipeline_id_filter or "",
    }).encode("utf-8")).decode("utf-8")


def _decode_detail_files_token(token, steps, collection="", pipeline_id_filter=""):
    """Decode a files continuation token into (step_index, last_evaluated_key), or None when it cannot
    be used against `steps`. Refused (a 400, never a silent restart) on a decode failure, a step index
    out of range, a stepKey that no longer matches the step now at that index, or a collection /
    pipelineId filter it was not issued for — exactly like the metadata token, for the same
    skip/repeat-rows reasons. For the input collection `steps` is a single synthetic entry, so a
    stored stepKey (only set for the output step-walk) is matched there too."""
    decoded = _decode_starting_token(token)
    if decoded is None:
        return None
    if (decoded.get("collection", "") or "") != (collection or ""):
        return None
    if (decoded.get("pipelineIdFilter", "") or "") != (pipeline_id_filter or ""):
        return None
    try:
        step_index = int(decoded.get("stepIndex", -1))
    except (TypeError, ValueError):
        return None
    if step_index < 0 or step_index > len(steps):
        return None
    last_evaluated_key = decoded.get("lastEvaluatedKey") or None
    if last_evaluated_key is not None and not isinstance(last_evaluated_key, dict):
        return None
    step_key = decoded.get("stepKey", "") or ""
    if step_key:
        if step_index >= len(steps) or steps[step_index][0] != step_key:
            return None
    return step_index, last_evaluated_key


def _detail_files_resume_key(row, partition_attr, partition_value, sort_attr):
    """The ExclusiveStartKey that resumes a file query AFTER `row`, from the row's own primary key.
    partition_attr is 'workflowExecutionId' for input files and 'pipelineExecutionId' for output
    files; sort_attr the matching table's sort key."""
    key = {partition_attr: row.get(partition_attr, '') or partition_value}
    if sort_attr in row:
        key[sort_attr] = row[sort_attr]
    return key


def page_detail_files(execution_id, collection, page_size, token, pipeline_id_filter=""):
    """One page of a detail FILE collection.

    Returns {"Items": [...], "collection": ..., ["NextToken": ...]}. Rows carry the same scrubbed
    shape the details view returns (output files also tagged with the producing pipelineId), so a
    client renders them with identical columns.

    - collection 'input': a single-partition query over the workflow-level inputs table
      (workflowExecutionId PK), scrubbed by _scrub_input_file. Modeled as one synthetic step so the
      token machinery is shared with the output walk. pipeline_id_filter does not apply (input files
      are workflow-level, not per-pipeline) and is ignored.
    - collection 'output': a step-walk over the per-pipeline output-files table in the SAME stable
      step order the metadata read uses (_detail_metadata_step_order), scrubbed by _scrub_output_file,
      each row tagged with its pipelineId. pipeline_id_filter narrows to one step.

    Nothing is dropped by a bound — the page ends and the NextToken resumes at the first row left out,
    which is what makes the walk complete across every partition. Raises VAMSGeneralErrorResponse for
    an unusable token (the handler maps it to a 400)."""
    if collection == DETAIL_FILE_COLLECTION_OUTPUT:
        steps = _detail_metadata_step_order(execution_id, pipeline_id_filter)
        table = dynamodb.Table(pipeline_execution_output_files_table)
        partition_attr = "pipelineExecutionId"
        sort_attr = _OUTPUT_FILE_SORT_KEY
        scrub = _scrub_output_file
        effective_filter = pipeline_id_filter or ""
    else:
        # Input files are workflow-level: one partition keyed on workflowExecutionId. Represent it as a
        # single synthetic step so the step-walk loop and token binding are shared. The pipelineId
        # filter is meaningless here, so it is forced empty for the token binding too (a token issued
        # for input is never valid under a filter, and vice versa).
        steps = [(execution_id, "")]
        table = dynamodb.Table(workflow_execution_inputs_table)
        partition_attr = "workflowExecutionId"
        sort_attr = _INPUT_FILE_SORT_KEY
        scrub = _scrub_input_file
        effective_filter = ""

    step_index, last_evaluated_key = 0, None
    if token:
        resumed = _decode_detail_files_token(token, steps, collection, effective_filter)
        if resumed is None:
            raise VAMSGeneralErrorResponse("startingToken is invalid.")
        step_index, last_evaluated_key = resumed

    items = []
    used_bytes = 0
    scanned = 0
    next_token = None

    while step_index < len(steps) and next_token is None:
        partition_value, pipeline_id = steps[step_index]
        remaining = max(1, page_size - len(items))
        kwargs = {'KeyConditionExpression': Key(partition_attr).eq(partition_value),
                  'Limit': remaining}
        if last_evaluated_key is not None:
            kwargs['ExclusiveStartKey'] = last_evaluated_key
        resp = table.query(**kwargs)
        rows = resp.get('Items', [])
        # Continuation is decided on the key's PRESENCE, never its value (Rule 14): DynamoDB omits the
        # key when a partition is exhausted, and testing the value instead loops forever against an
        # under-stubbed reader. step_last_key is read only after presence is established, as the key to
        # resume from.
        step_has_more = 'LastEvaluatedKey' in resp
        step_last_key = resp['LastEvaluatedKey'] if step_has_more else None
        resume_after = last_evaluated_key

        for row in rows:
            scanned += 1
            scrubbed = scrub(row)
            if collection == DETAIL_FILE_COLLECTION_OUTPUT:
                scrubbed["pipelineId"] = pipeline_id
            row_bytes = _wire_bytes(scrubbed)
            # Keep at least one row per page so an oversized single row cannot stall the walk.
            if items and (len(items) >= page_size
                          or used_bytes + row_bytes > MAX_DETAIL_FILES_PAGE_BYTES):
                next_token = _encode_detail_files_token(step_index, resume_after, collection,
                                                        effective_filter)
                break
            items.append(scrubbed)
            used_bytes += row_bytes
            resume_after = _detail_files_resume_key(row, partition_attr, partition_value, sort_attr)
        if next_token is not None:
            break

        if step_has_more:
            last_evaluated_key = step_last_key
            if len(items) >= page_size or scanned >= MAX_DETAIL_FILES_ROWS_SCANNED:
                next_token = _encode_detail_files_token(step_index, step_last_key, collection,
                                                        effective_filter)
            continue

        step_index += 1
        last_evaluated_key = None
        if step_index < len(steps) and (len(items) >= page_size
                                        or scanned >= MAX_DETAIL_FILES_ROWS_SCANNED):
            next_token = _encode_detail_files_token(step_index, None, collection, effective_filter)

    result = {"Items": items, "collection": collection}
    if next_token is not None:
        result["NextToken"] = next_token
    return result


def get_execution_details_files(event, execution_id, query_params):
    """Return one page of one of an execution's FILE collections (404 if the execution is unknown).

    Authorization is the SAME Tier-2 rule the details view enforces (workflow GET, GET on every
    captured metadata-source database, GET on every asset the run read), evaluated for GET — identical
    to the metadata read — so exactly the callers who can open the details page can page its files."""
    main_item = get_execution_main_row(execution_id)
    if not main_item:
        return validation_error(status_code=404, body={'message': "Execution not found"}, event=event)

    config_row = get_workflow_execution_configuration_row(execution_id)
    allowed, reason = authorize_execution_access(execution_id, main_item, "GET",
                                                 config_row=config_row)
    if not allowed:
        logger.info(f"Details files access not authorized for execution {execution_id}: {reason}")
        return authorization_error()

    request = parse(dict(query_params or {}), model=DetailFilesPageRequestModel)
    # Clamped rather than rejected (as the lists treat pageSize): the cap bounds the RESPONSE size.
    page_size = min(request.pageSize or DEFAULT_DETAIL_FILES_PAGE_SIZE, MAX_DETAIL_FILES_PAGE_SIZE)
    result = page_detail_files(
        execution_id, request.collection, page_size, request.resolved_starting_token(),
        pipeline_id_filter=request.pipelineId or "")
    return success(body={'message': result})


def handle_details_files_request(event):
    """Validate the executionId path param, enforce API authorization, return one page of one of the
    execution's file collections. Mirrors handle_details_metadata_request."""
    pathParams = event.get('pathParameters', {}) or {}
    queryParameters = event.get('queryStringParameters', {}) or {}
    execution_id = pathParams.get('executionId', '')
    if not execution_id:
        return validation_error(body={'message': 'Missing path parameter (executionId) in API call'}, event=event)

    logger.info("Validating path parameters")
    (valid, message) = validate({
        'executionId': {'value': execution_id, 'validator': 'GUID'},
    })
    if not valid:
        logger.error(message)
        return validation_error(body={'message': message}, event=event)

    if not _enforce_api(event):
        return authorization_error()

    logger.info(f"Getting execution details files {execution_id}")
    return get_execution_details_files(event, execution_id, queryParameters)


# ---------------------------------------------------------------------------
# Paged result text read (/details/results). Output-only; no collection param.
# ---------------------------------------------------------------------------

# Token binding for the results read: the files token's machinery, under its own collection name, so a
# files token cannot be replayed here (or a results token there) and serve the wrong rows.
DETAIL_RESULTS_TOKEN_COLLECTION = "results"
_OUTPUT_RESULT_SORT_KEY = "relativeFilePath"


def page_execution_results(execution_id, token=""):
    """One page of a run's result text: as many output-results rows as fit the response budget.

    Rows are walked in the SAME stable step order the metadata/files reads use, then in sort-key order
    within a step, and their resultsContent is concatenated in that order. A row is added while the
    page's text AS SENT (_text_wire_bytes: after the body's JSON escaping and the proxy's second
    escaping) stays within EXECUTION_RESULT_RESPONSE_MAX_BYTES; the first row that does not fit ends the
    page and NextToken resumes AT it, so concatenating every page yields the whole result. The budget
    is payload safety (the Lambda-proxy limit), not a UX preview.

    A single row larger than the whole budget cannot be deferred, so it is cut to the longest prefix
    that fits and the page is flagged resultContentTruncated. Rows are bounded at write time, so only a
    corrupt or oversized row reaches that path. The flag is also set when a row on the page was stored
    already truncated. A legacy/empty run returns the empty shape. The row's internal s3Key is never
    surfaced. Raises VAMSGeneralErrorResponse for an unusable token (the handler maps it to a 400)."""
    steps = _detail_metadata_step_order(execution_id)
    step_index, last_evaluated_key = 0, None
    if token:
        resumed = _decode_detail_files_token(token, steps, DETAIL_RESULTS_TOKEN_COLLECTION, "")
        if resumed is None:
            raise VAMSGeneralErrorResponse("startingToken is invalid.")
        step_index, last_evaluated_key = resumed

    results_table = dynamodb.Table(pipeline_execution_output_results_table)
    budget = er.EXECUTION_RESULT_RESPONSE_MAX_BYTES
    parts = []
    used_wire_bytes = 0
    row_count = 0
    truncated = False
    next_token = None

    while step_index < len(steps) and next_token is None:
        pexec_id, _pipeline_id = steps[step_index]
        query_kwargs = {'KeyConditionExpression': Key('pipelineExecutionId').eq(pexec_id)}
        if last_evaluated_key is not None:
            query_kwargs['ExclusiveStartKey'] = last_evaluated_key
        resp = results_table.query(**query_kwargs)
        # Continuation is decided on the key's PRESENCE, never its value (Rule 14).
        step_has_more = 'LastEvaluatedKey' in resp
        resume_after = last_evaluated_key

        for row in resp.get('Items', []):
            content = _scrub_output_result(row).get('resultsContent', '') or ''
            content_wire_bytes = _text_wire_bytes(content)
            if used_wire_bytes + content_wire_bytes > budget:
                if parts:
                    next_token = _encode_detail_files_token(
                        step_index, resume_after, DETAIL_RESULTS_TOKEN_COLLECTION, "")
                    break
                # Alone over the budget: deferring it would stall the walk, so it is cut and consumed.
                content = _cut_text_to_wire_budget(content, budget)
                content_wire_bytes = _text_wire_bytes(content)
                truncated = True
            parts.append(content)
            used_wire_bytes += content_wire_bytes
            row_count += 1
            if row.get('resultsContentTruncated'):
                truncated = True
            resume_after = _detail_files_resume_key(
                row, 'pipelineExecutionId', pexec_id, _OUTPUT_RESULT_SORT_KEY)
        if next_token is not None:
            break

        if step_has_more:
            last_evaluated_key = resp['LastEvaluatedKey']
            continue
        step_index += 1
        last_evaluated_key = None

    result_content = "".join(parts)
    result = {
        "resultContent": result_content,
        "resultContentTruncated": truncated,
        "resultRowCount": row_count,
        "resultContentBytes": len(result_content.encode('utf-8')),
    }
    if next_token is not None:
        result["NextToken"] = next_token
    return result


def get_execution_results(event, execution_id, query_params=None):
    """Return one page of a run's result text (404 if the execution is unknown). See
    page_execution_results for the page shape; NextToken is absent on the last page.

    Authorization is the SAME Tier-2 rule the details view enforces, evaluated for GET."""
    main_item = get_execution_main_row(execution_id)
    if not main_item:
        return validation_error(status_code=404, body={'message': "Execution not found"}, event=event)

    config_row = get_workflow_execution_configuration_row(execution_id)
    allowed, reason = authorize_execution_access(execution_id, main_item, "GET",
                                                 config_row=config_row)
    if not allowed:
        logger.info(f"Details results access not authorized for execution {execution_id}: {reason}")
        return authorization_error()

    request = parse(dict(query_params or {}), model=ExecutionResultsPageRequestModel)
    result = page_execution_results(execution_id, request.resolved_starting_token())
    return success(body={'message': result})


def handle_details_results_request(event):
    """Validate the executionId path param, enforce API authorization, return one page of the result
    text. Mirrors handle_details_metadata_request (no collection; startingToken/NextToken only)."""
    pathParams = event.get('pathParameters', {}) or {}
    queryParameters = event.get('queryStringParameters', {}) or {}
    execution_id = pathParams.get('executionId', '')
    if not execution_id:
        return validation_error(body={'message': 'Missing path parameter (executionId) in API call'}, event=event)

    logger.info("Validating path parameters")
    (valid, message) = validate({
        'executionId': {'value': execution_id, 'validator': 'GUID'},
    })
    if not valid:
        logger.error(message)
        return validation_error(body={'message': message}, event=event)

    if not _enforce_api(event):
        return authorization_error()

    logger.info(f"Getting execution results {execution_id}")
    return get_execution_results(event, execution_id, queryParameters)


def _reconcile_main_status(execution_id, main_item, force=False, raise_on_failure=False):
    """Lazily reconcile a non-terminal main row's status against Step Functions (in place). No-op
    when already terminal or polled within SFN_SYNC_MIN_INTERVAL_SECONDS. Best-effort for a read.

    `force` skips the poll interval, for the status change event that reports the execution ended
    (handle_sfn_status_change). `raise_on_failure` (the status change event) re-raises a failed
    DescribeExecution or a failed guarded write instead of logging it, so the event is retried by
    Lambda's asynchronous retries.
    A lost guard is never a failure: another writer finished the row.

    The row was non-terminal when this request read it, and the write below carries the terminal guard
    so it stays that way: the end-state lambda can finish the execution between the read and the write,
    and a plain write would then push a pre-completion snapshot back over it — reverting the status and
    the stop date the completing writer set."""
    if main_item.get("executionStopDate") or main_item.get("executionStatus", "") in TERMINAL_STATUSES:
        return
    last_sync = main_item.get("lastSfnSyncCheckDate", "")
    if not force and er.iso_seconds_since(last_sync) < SFN_SYNC_MIN_INTERVAL_SECONDS:
        return
    arn = main_item.get("workflow_execution_arn", "")
    if not arn:
        return
    try:
        described = sfn.describe_execution(executionArn=arn)
    except Exception as e:
        if raise_on_failure:
            logger.warning(f"Status reconcile poll of execution {execution_id} failed; "
                           f"the status change event will be retried: {e}")
            raise
        logger.info(f"Details status reconcile poll failed (non-critical): {e}")
        return
    described = _apply_ingestion_hold(main_item, described) or {
        "status": main_item.get("executionStatus", "") or "RUNNING"}
    main_item["lastSfnSyncCheckDate"] = er.iso_now()
    # Only what this poll produced is written back, keyed by the row's own identity — never the whole
    # read-time row, whose executionStopDate is the empty string this reconcile started from.
    reconciled_snapshot = {
        "workflowExecutionId": main_item.get("workflowExecutionId", execution_id),
        "workflowDatabaseId:workflowId": main_item.get("workflowDatabaseId:workflowId", ""),
        "lastSfnSyncCheckDate": main_item["lastSfnSyncCheckDate"],
    }
    status = described.get("status", main_item.get("executionStatus", ""))
    sfn_stop = described.get("stopDate")
    if sfn_stop:
        stop_date = sfn_stop.strftime("%Y-%m-%dT%H:%M:%SZ") if hasattr(sfn_stop, "strftime") else str(sfn_stop)
        main_item["executionStopDate"] = stop_date
        main_item["executionStatus"] = status
        reconciled_snapshot["executionStopDate"] = stop_date
        reconciled_snapshot["executionStatus"] = status
        if status in TERMINAL_STATUSES:
            # A run stopped outside VAMS reaches neither the end-state lambda nor the error handler,
            # and once this write lands no listing reconciles it again, so its log is captured here
            # exactly as the listing's reconcile would.
            err_text, log_text = _terminal_log_and_error(
                execution_id, main_item, described,
                deadline=time.monotonic() + RECONCILE_LOG_CAPTURE_BUDGET_SECONDS)
            if log_text:
                main_item["executionLog"] = log_text
                reconciled_snapshot["executionLog"] = log_text
            if status in NON_SUCCESS_TERMINAL_STATUSES and err_text:
                main_item["executionError"] = err_text
                reconciled_snapshot["executionError"] = err_text
    else:
        # Still running: keep RUNNING (never regress to NEW) and persist the sync-check stamp.
        main_item["executionStatus"] = status or main_item.get("executionStatus", "")
        reconciled_snapshot["executionStatus"] = main_item["executionStatus"]
    try:
        written = _persist_reconciled_main_row(
            dynamodb.Table(workflow_execution_database_v2), reconciled_snapshot,
            DETAIL_RECONCILED_MAIN_ROW_ATTRIBUTES,
            only_if_not_terminal=True)
    except Exception as e:
        if raise_on_failure:
            logger.warning(f"Could not persist the reconciled main row of execution {execution_id}; "
                           f"the status change event will be retried: {e}")
            raise
        logger.info(f"Could not persist reconciled main row (non-critical): {e}")
        written = False
    # The locks go whenever Step Functions reports the run ended, whether or not this poll's write
    # landed (another writer may have recorded the status first). They go before the announcement, as
    # in the listing reconcile, so a consumer that relaunches on the event can take the lock again.
    if sfn_stop and status in TERMINAL_STATUSES:
        _settle_reconciled_terminal(execution_id, main_item, status)
    # A terminal status this poll wrote is one no other writer recorded, so the completion event has
    # not been published either: the reconcile that won the guard announces it.
    if written:
        _announce_reconciled_completion(main_item, reconciled_snapshot)


# The Step Functions execution status change event (EventBridge default bus) the execution service
# consumes, and the statuses its rule matches (infra: lambdaBuilder/workflowFunctions.ts,
# buildWorkflowStatusChangeRule).
SFN_STATUS_CHANGE_SOURCE = "aws.states"
SFN_STATUS_CHANGE_DETAIL_TYPE = "Step Functions Execution Status Change"


def is_sfn_status_change_event(event):
    """True for an EventBridge Step Functions execution status change event. An API Gateway request
    cannot be one: the proxy integration builds the event itself, and it has no top-level `source` or
    `detail-type`. The handler trusts nothing in the event beyond the execution it names: the status it
    records comes from its own DescribeExecution call."""
    return (isinstance(event, dict)
            and event.get("source") == SFN_STATUS_CHANGE_SOURCE
            and event.get("detail-type") == SFN_STATUS_CHANGE_DETAIL_TYPE
            and isinstance(event.get("detail"), dict))


def handle_sfn_status_change(event):
    """Reconcile a workflow execution Step Functions reports as ended, without waiting for a read.

    The rule matches every terminal status of the state machines named with the backend's `vams-`
    prefix in this account and Region, which several deployments can share, so the event is acted on
    only when its execution has a main row in THIS deployment whose recorded execution ARN is the
    event's. The reconcile is the details read path's own (_reconcile_main_status, poll interval
    skipped) under the shared terminal guard, so the push, a read and a VAMS terminal writer never
    revert each other, and a duplicate event finds the row terminal and does nothing.

    Unlike a read, the push raises when it cannot do its work: a failed main-row read, a failed
    DescribeExecution (for example throttling when many runs end at once), or a failed guarded write.
    EventBridge delivers the event asynchronously, so a raise makes Lambda retry it (twice, with
    backoff), and a retry is safe: nothing was written, or the row is now
    terminal and the retry ends like a duplicate. A lost guard is not a failure. An event whose
    retries are all spent is dropped, and the run falls back to the read paths, which reconcile the
    status when the run is next read.

    Applies to every workflow run, not only system runs: what it writes is exactly what the next read
    would have written, and it releases the locks and settles the pipeline rows of a run stopped
    outside VAMS at once instead of when someone opens it. A run that finished through the state
    machine is already terminal when the event arrives, so it costs one read. A feature that launched
    the run (a system pipeline run) sees the result on the row it reads by its stored
    workflowExecutionId; this handler names no pipeline and calls no feature. Never logs the event's
    input or output. Returns a small dict for the log; EventBridge ignores it."""
    detail = event.get("detail") or {}
    execution_arn = detail.get("executionArn", "") or ""
    execution_id = detail.get("name", "") or ""
    status = detail.get("status", "") or ""
    if os.environ.get(EXECUTION_SERVICE_ROUTES_ENV, "") == ROUTE_SET_PERMANENT_DELETE:
        return {"handled": False, "reason": "not served by this function"}
    if status not in TERMINAL_STATUSES:
        return {"handled": False, "reason": "not a terminal status"}
    (valid, _message) = validate({'executionId': {'value': execution_id, 'validator': 'GUID'}})
    if not valid or not execution_arn:
        logger.info("Ignored a status change event that names no VAMS workflow execution")
        return {"handled": False, "reason": "not a workflow execution"}
    main_item = get_execution_main_row(execution_id)
    if not main_item or main_item.get("workflow_execution_arn", "") != execution_arn:
        logger.info(f"Ignored the {status} status change of {execution_id}: no execution of this "
                    f"deployment has that execution ARN")
        return {"handled": False, "reason": "no matching execution"}
    logger.info(f"Step Functions reported execution {execution_id} {status}")
    if main_item.get("executionStopDate") or main_item.get("executionStatus", "") in TERMINAL_STATUSES:
        if status in NON_SUCCESS_TERMINAL_STATUSES and main_item.get("outputIngestionStartedDate"):
            # A read recorded the end first: it never stops copies, and its terminal write removed
            # executionPhase. outputIngestionStartedDate stays, so a run that was ingesting still has
            # its copies stopped here (jobs already ended are skipped).
            _cancel_output_copies(execution_id)
        return {"handled": True, "reconciled": False}
    _reconcile_main_status(execution_id, main_item, force=True, raise_on_failure=True)
    if (status in NON_SUCCESS_TERMINAL_STATUSES
            and main_item.get("executionPhase") == loc.EXECUTION_PHASE_INGESTING_OUTPUTS):
        # Stopped, failed or timed out outside VAMS while it waited on its large output copies: they
        # would otherwise keep copying into the asset of a run that has ended. This is the push
        # path, not a read, so it may stop them (a GET never does).
        _cancel_output_copies(execution_id)
    return {"handled": True, "reconciled": True}


def _settle_reconciled_terminal(execution_id, main_item, status):
    """Record what a READ path learned about an execution that ended outside VAMS: mark its unfinished
    pipeline rows stopped, then release its concurrency locks."""
    _mark_pipelines_for_reconciled_terminal(execution_id, main_item, status)
    _release_locks_for_reconciled_terminal(execution_id, main_item, status)


def _mark_pipelines_for_reconciled_terminal(execution_id, main_item, status):
    """Mark the non-terminal pipeline rows of an execution stopped outside VAMS with the stop a read
    path observed, so the run does not show a pipeline RUNNING under a stopped execution.

    Status and stop date only, through the same not-terminal-conditioned write the abort route uses: a
    pipeline that finishes on its own inside the window keeps its own end state. An outer FAILED marks
    the rows ABORTED (the step was cut off, it did not fail itself); a SUCCEEDED run leaves them alone.
    Display only: the sub-processes those steps registered are NOT stopped here, since a GET carries no
    stop side effects; an abort of the execution stops them. Best-effort: a failure is logged."""
    if status not in NON_SUCCESS_TERMINAL_STATUSES:
        return 0
    pipeline_status = ABORTED_STATUS if status == "FAILED" else status
    stop_date = main_item.get("executionStopDate") or er.iso_now()
    marked = 0
    try:
        for prow in get_pipeline_execution_rows(execution_id):
            if prow.get("executionStatus", "") in TERMINAL_STATUSES:
                continue
            eo.set_pipeline_status(
                dynamodb, pipeline_executions_table,
                prow.get("pipelineExecutionId", ""), prow.get("workflowExecutionId", "") or execution_id,
                pipeline_status, stop_date=prow.get("executionStopDate") or stop_date)
            marked += 1
    except Exception as e:
        logger.info(f"Could not mark the pipeline rows of execution {execution_id} observed {status} "
                    f"outside VAMS (non-critical): {e}")
    return marked


def _release_locks_for_reconciled_terminal(execution_id, main_item, status):
    """Release the concurrency locks of an execution whose termination a READ path observed.

    The end-state lambda and the error handler release locks for every execution that finishes through
    the state machine, and the abort route releases for one VAMS stopped. An execution stopped outside
    VAMS — a direct Step Functions StopExecution, or a state machine deleted under it — takes none of
    those paths: its locks would otherwise sit until the table's TTL, refusing every launch on the same
    asset, file, or file version for up to a day. Best-effort by the same contract as the other release
    sites (a failure is logged, never surfaced), and a no-op for the `none` restriction."""
    composite = main_item.get("workflowDatabaseId:workflowId", "") or ""
    workflow_database_id = main_item.get("workflowDatabaseId") or composite.split(":", 1)[0]
    workflow_id = main_item.get("workflowId") or (composite.split(":", 1)[1] if ":" in composite else "")
    released = el.release_locks_for_execution(
        dynamodb, locks_table_name=workflow_execution_locks_table, workflow_table_name=workflow_database,
        inputs_table_name=workflow_execution_inputs_table, workflow_execution_id=execution_id,
        workflow_database_id=workflow_database_id, workflow_id=workflow_id)
    if released:
        logger.info(f"Released {released} lock row(s) of execution {execution_id} observed {status} "
                    f"outside VAMS")
    eqm.release_slot_if_enabled(dynamodb, execution_id)


def _log_search_window_start(main_item):
    """Epoch-ms lower bound for a live log search: the execution's own start, less a small margin.

    The margin covers clock skew between the recorded start and the first emitted event. Returns None
    when the row carries no parseable start date, which leaves the search unbounded (the prior
    behavior) rather than guessing a window."""
    raw = (main_item or {}).get('executionStartDate', '') or ''
    if not raw:
        return None
    try:
        parsed = datetime.strptime(raw, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None
    return int(parsed.timestamp() * 1000) - LOG_SEARCH_WINDOW_MARGIN_MS


def _log_walk_deadline():
    """The monotonic-clock deadline for one logs request's empty-page follow-up reads."""
    return time.monotonic() + LOG_EMPTY_PAGE_WALK_BUDGET_SECONDS


def _filter_log_events_past_empty_pages(kwargs, walk_deadline=None):
    """FilterLogEvents with ``kwargs``, following nextToken past pages that hold no events.

    Returns the last page read. Its ``events`` are the first non-empty page's, and its ``nextToken``
    is present whenever more may follow -- including when MAX_LOG_PAGES_PER_READ or the
    ``walk_deadline`` (``time.monotonic()`` seconds; one request's shared budget, else
    LOG_EMPTY_PAGE_WALK_BUDGET_SECONDS from now) stopped the walk on an empty page. The first read's
    exception propagates to the caller. A later read that fails ends the walk on the page before it,
    whose token is the one that read was continuing from."""
    if walk_deadline is None:
        walk_deadline = _log_walk_deadline()
    resp = logs_client.filter_log_events(**kwargs)
    pages_read = 1
    while not resp.get('events'):
        if 'nextToken' not in resp:
            break
        if pages_read >= MAX_LOG_PAGES_PER_READ or time.monotonic() >= walk_deadline:
            break
        try:
            following = logs_client.filter_log_events(**dict(kwargs, nextToken=resp['nextToken']))
        except Exception as e:
            logger.info(f"Log read stopped after an empty page (non-critical): {e}")
            break
        resp = following
        pages_read += 1
    return resp


def _full_log_search(log_group_arn, filter_terms, query_params, default_start_time=None,
                     walk_deadline=None):
    """Live CloudWatch FilterLogEvents search within the shared workflow log group.

    filter_terms is the list of REQUIRED literal terms the search is scoped to (e.g. the
    execution id, and -- for a pipeline-scoped search -- the pipeline execution id). Every
    term is AND-ed into the filter pattern so results are restricted to exactly that
    execution (and pipeline, when given) and nothing else. An optional caller filterPattern
    is appended as an additional term. Returns {events, nextToken}.

    default_start_time (epoch ms) bounds the search when the caller supplies no startTime. The
    workflow log group is SHARED by every state machine and retained for ten years, and
    FilterLogEvents spends a bounded scan budget across streams in the group: on a group holding
    older streams, an unbounded search returns those streams' events and reports nothing for a run
    that finished seconds ago, even though the events are present (verified against a group where a
    stream-scoped query returned 12 events and the same unbounded group-wide query returned 0).
    Anchoring on the execution's own start makes the search look where its events actually are.

    A page with no events and a nextToken is followed (``_filter_log_events_past_empty_pages``,
    bounded by MAX_LOG_PAGES_PER_READ and ``walk_deadline``), so the result is the first page that
    holds events, or the outstanding token when the bound stopped the walk first."""
    if not log_group_arn:
        return {"events": [], "nextToken": None}
    parts = log_group_arn.split(":log-group:")
    if len(parts) < 2:
        return {"events": [], "nextToken": None}
    log_group_name = parts[1]
    if log_group_name.endswith(":*"):
        log_group_name = log_group_name[:-2]

    # Build an AND-ed term filter pattern. Each required scope term is quoted so the match
    # is on the literal id; this is what guarantees a pipeline-scoped search returns only
    # that pipeline execution's events.
    terms = [f'"{t}"' for t in filter_terms if t]
    # The caller's filterPattern is treated as a single LITERAL term (a substring to match),
    # NOT raw CloudWatch filter-pattern syntax. Embedded double-quotes are stripped so it cannot
    # break out of the quoted term and inject OR (`?`)/negation that would neutralize the AND-ed
    # execution-scope terms above and surface other executions' events from the shared log group.
    caller_pattern = (query_params.get('filterPattern') or '').strip().replace('"', '')
    if caller_pattern:
        terms.append(f'"{caller_pattern}"')
    filter_pattern = " ".join(terms)

    kwargs = {
        'logGroupName': log_group_name,
        'limit': min(int(query_params.get('limit', 100) or 100), MAX_LOG_EVENTS_PER_CALL),
    }
    if filter_pattern:
        kwargs['filterPattern'] = filter_pattern
    if query_params.get('startTime'):
        kwargs['startTime'] = int(query_params['startTime'])
    elif default_start_time:
        # Caller's explicit startTime always wins; this only fills the unbounded case.
        kwargs['startTime'] = int(default_start_time)
    if query_params.get('endTime'):
        kwargs['endTime'] = int(query_params['endTime'])
    if query_params.get('nextToken'):
        kwargs['nextToken'] = query_params['nextToken']

    try:
        resp = _filter_log_events_past_empty_pages(kwargs, walk_deadline)
    except Exception as e:
        logger.info(f"Full log search failed (non-critical): {e}")
        return {"events": [], "nextToken": None}

    events = [
        {"timestamp": e.get('timestamp'), "message": e.get('message', '')}
        for e in resp.get('events', [])
    ]
    return {"events": events, "nextToken": resp.get('nextToken')}


def step_invocation_log_group_arn(pipeline_row, reference_log_group_arn=""):
    """The log group of the resource a step INVOKED, derived from what the execute path already
    recorded — or "" when the step's execution type has no reachable invocation log.

    This is the step's SECONDARY log: the primary per-step log is whatever the pipeline's own
    sub-process registered, whereas this is the log of the invocation the top-level state machine made.
    For a Lambda step (every use-case pipeline's vamsExecute) that log exists and holds the reason a
    launch failed, but nothing pointed at it, so it was unreachable from the execution view.

    Supported by execution type:
      Lambda        -> /aws/lambda/{functionName}, derived from pipelineResourceArn.
      SQS           -> none. A queue has no invocation log; the CONSUMER's log is a separate resource
                       VAMS does not own, and a pipeline that wants it can register it explicitly.
      EventBridge   -> none, for the same reason: the bus does not log deliveries by default.
      DeadlineCloud -> none here. Its job logs are the queue's session logs, offered from the
                       REGISTERED job (_available_logs_for_pipeline), not from a CloudWatch group
                       derivable from the pipeline.
    Returning "" for those is deliberate: an empty section labelled "no log" is worse than no section.
    """
    row = pipeline_row or {}
    if (row.get("pipelineExecutionType") or "Lambda") != "Lambda":
        return ""
    resource = row.get("pipelineResourceArn") or ""
    if not resource:
        return ""
    # pipelineResourceArn holds either a bare function name or a full function ARN.
    function_name = resource.split(":function:")[-1].split(":")[0] if ":" in resource else resource
    if not function_name:
        return ""
    # Partition / region / account come from an ARN rather than being assumed: the resource's own ARN
    # when it is one, else the execution's log-group ARN (always same-account, same-partition, and
    # already on the main row). Nothing is hard-coded, so this holds in GovCloud and ISO partitions.
    partition, region, account = "", os.environ.get("AWS_REGION", ""), ""
    for candidate in (resource, reference_log_group_arn):
        if not candidate.startswith("arn:"):
            continue
        parts = candidate.split(":")
        if len(parts) > 4 and parts[4]:
            partition = partition or parts[1]
            region = parts[3] or region
            account = account or parts[4]
            break
    if not (partition and region and account):
        return ""
    return f"arn:{partition}:logs:{region}:{account}:log-group:/aws/lambda/{function_name}:*"


def _fetch_registered_log_events(log_group_arn, log_stream_name, query_params, log_stream_prefix="",
                                 scope_terms=None, default_start_time=None, next_token=None,
                                 log_stream_names=None, walk_deadline=None):
    """Best-effort fetch of events from a registered sub-process log location. Returns
    (True, events, nextToken) on success or (False, reason, None) on a real failure (e.g.
    AccessDenied), never raising; the caller surfaces a failure as a warning and classifies it.

    Scoping precedence within the log group: an explicit list of exact stream names
    (`log_stream_names`, e.g. a Deadline Cloud job's sessions) or an exact logStreamName (one stream)
    takes priority; otherwise a logStreamPrefix narrows to streams under that prefix (e.g. an AWS
    Batch/ECS task family); with neither, the whole group is read. `scope_terms` (e.g. an execution
    id) are AND-ed into the filter pattern as required literal terms so a group SHARED across
    executions (a nested state machine's own log group) returns only this execution's events, not
    every execution's; the caller passes none for a stream it registered itself. `next_token`
    continues an earlier page of this same read. A page with no events and a nextToken is followed
    as `_full_log_search` follows one, within MAX_LOG_PAGES_PER_READ and `walk_deadline`."""
    parts = (log_group_arn or "").split(":log-group:")
    if len(parts) < 2:
        return False, "unparseable log group ARN", None
    log_group_name = parts[1]
    if log_group_name.endswith(":*"):
        log_group_name = log_group_name[:-2]
    kwargs = {
        'logGroupName': log_group_name,
        'limit': min(int(query_params.get('limit', 100) or 100), MAX_LOG_EVENTS_PER_CALL),
    }
    # Scope to the exact streams when named; else to a stream prefix; else read the whole group.
    if log_stream_names:
        kwargs['logStreamNames'] = [str(n) for n in log_stream_names if n]
    elif log_stream_name:
        kwargs['logStreamNames'] = [log_stream_name]
    elif log_stream_prefix:
        kwargs['logStreamNamePrefix'] = log_stream_prefix
    filter_pattern = " ".join(f'"{t}"' for t in (scope_terms or []) if t)
    if filter_pattern:
        kwargs['filterPattern'] = filter_pattern
    if query_params.get('startTime'):
        kwargs['startTime'] = int(query_params['startTime'])
    elif default_start_time:
        # Same reason as _full_log_search: a registered group (e.g. a shared Lambda log group) can
        # hold far older streams, and an unbounded search spends its scan budget there.
        kwargs['startTime'] = int(default_start_time)
    if query_params.get('endTime'):
        kwargs['endTime'] = int(query_params['endTime'])
    if next_token:
        kwargs['nextToken'] = next_token
    try:
        resp = _filter_log_events_past_empty_pages(kwargs, walk_deadline)
    except botocore.exceptions.ClientError as e:
        code = e.response.get('Error', {}).get('Code', '')
        logger.warning(f"Could not read registered log {log_group_arn}: {e}")
        return False, code or str(e), None
    except Exception as e:
        logger.warning(f"Could not read registered log {log_group_arn}: {e}")
        return False, str(e), None
    events = [
        {"timestamp": e.get('timestamp'), "message": e.get('message', ''),
         "logGroupName": log_group_name}
        for e in resp.get('events', [])
    ]
    return True, events, resp.get('nextToken')


# A small set of Step Functions history event types that summarize what an execution did, kept
# concise so the whole-execution view reads as a state-transition timeline rather than raw history.
_SFN_HISTORY_SUMMARY_TYPES = (
    "ExecutionStarted", "ExecutionSucceeded", "ExecutionFailed", "ExecutionAborted",
    "ExecutionTimedOut",
    "TaskStateEntered", "TaskStateExited", "TaskSucceeded", "TaskFailed", "TaskTimedOut",
    "TaskScheduled", "TaskStarted",
    "MapStateEntered", "MapStateExited", "ParallelStateEntered", "ParallelStateExited",
    "PassStateEntered", "PassStateExited", "ChoiceStateEntered", "ChoiceStateExited",
    "WaitStateEntered", "WaitStateExited", "SucceedStateEntered", "FailStateEntered",
)


def _sfn_history_event_line(ev):
    """One human-readable timeline line for a Step Functions history event: the state/resource name
    when the event carries one, plus a failure error/cause when present. Returns "" to skip an event
    that has no useful summary detail."""
    ev_type = ev.get("type", "")
    # State name lives on the *StateEntered/*StateExited detail blocks.
    for detail_key in ("stateEnteredEventDetails", "stateExitedEventDetails"):
        detail = ev.get(detail_key)
        if detail and detail.get("name"):
            return f"{ev_type}: {detail['name']}"
    # Task events carry resource + resourceType.
    for detail_key in ("taskScheduledEventDetails", "taskStartedEventDetails",
                       "taskSucceededEventDetails", "taskFailedEventDetails",
                       "taskTimedOutEventDetails"):
        detail = ev.get(detail_key)
        if detail:
            resource = detail.get("resource", "") or detail.get("resourceType", "")
            err = detail.get("error", "")
            cause = detail.get("cause", "")
            suffix = f" — {err}: {cause}" if err else ""
            return f"{ev_type}{(' ' + resource) if resource else ''}{suffix}"
    # Execution-level failure/abort/timeout carry an error + cause.
    for detail_key in ("executionFailedEventDetails", "executionAbortedEventDetails",
                       "executionTimedOutEventDetails"):
        detail = ev.get(detail_key)
        if detail:
            err = detail.get("error", "")
            cause = detail.get("cause", "")
            return f"{ev_type}{(' — ' + err + ': ' + cause) if err else ''}"
    return ev_type


def _sfn_execution_history_events(execution_arn, query_params, stage_name=""):
    """The Step Functions execution history as a formatted, chronological event list — the
    authoritative record of what the whole workflow execution did, available immediately (no
    CloudWatch ingestion lag). Returns {"events": [{timestamp, message}], "nextToken": ...}; empty
    on any failure (best-effort, never raises). Only summary-worthy event types are kept, and with
    `stage_name` only the events between that state's Entered and Exited. The caller's nextToken is a
    CloudWatch token and is never forwarded here."""
    if not execution_arn:
        return {"events": [], "nextToken": None}
    kwargs = {
        "executionArn": execution_arn,
        "maxResults": min(int(query_params.get("limit", 100) or 100), MAX_LOG_EVENTS_PER_CALL),
        "includeExecutionData": False,
    }
    try:
        resp = sfn.get_execution_history(**kwargs)
    except Exception as e:
        logger.info(f"SFN get_execution_history failed (non-critical): {e}")
        return {"events": [], "nextToken": None}
    raw = resp.get("events", []) or []
    if stage_name:
        raw = ses.history_events_for_stage(raw, stage_name)
    events = []
    for ev in raw:
        if ev.get("type", "") not in _SFN_HISTORY_SUMMARY_TYPES:
            continue
        line = _sfn_history_event_line(ev)
        if not line:
            continue
        ts = ev.get("timestamp")
        # describe/history timestamps are datetimes; expose epoch millis like CloudWatch events.
        ts_ms = int(ts.timestamp() * 1000) if hasattr(ts, "timestamp") else ts
        events.append({"timestamp": ts_ms, "message": line})
    return {"events": events, "nextToken": resp.get("nextToken")}


def _error_code(error):
    """The AWS error code of a botocore ClientError, else the exception class name."""
    response = getattr(error, "response", None)
    if isinstance(response, dict):
        code = (response.get("Error") or {}).get("Code", "")
        if code:
            return code
    return error.__class__.__name__


def _describe_state_machine_cached(state_machine_arn):
    """DescribeStateMachine for a sub-state-machine, once per invocation per ARN: {"definition": the
    parsed ASL dict or None, "logGroupArn": its CloudWatch logging destination or "", "name": the state
    machine name}. Best-effort: a failure yields an empty result, memoised too, so a machine that
    cannot be described is asked about once per request. The definition is parsed only when it fits
    MAX_SUB_STATE_MACHINE_DEFINITION_BYTES."""
    empty = {"definition": None, "logGroupArn": "", "name": ""}
    if not state_machine_arn or not isinstance(state_machine_arn, str):
        return dict(empty)
    cached = _state_machine_describe_cache.get(state_machine_arn)
    if cached is not None:
        return cached
    result = dict(empty)
    result["name"] = state_machine_arn.split(":")[-1]
    try:
        desc = sfn.describe_state_machine(stateMachineArn=state_machine_arn)
    except Exception as e:
        logger.info(f"describe_state_machine failed for {state_machine_arn} (non-critical): {e}")
        _state_machine_describe_cache[state_machine_arn] = result
        return result
    if isinstance(desc, dict):
        name = desc.get("name")
        if isinstance(name, str) and name:
            result["name"] = name
        for dest in (desc.get("loggingConfiguration") or {}).get("destinations", []) or []:
            arn = ((dest or {}).get("cloudWatchLogsLogGroup") or {}).get("logGroupArn", "")
            if isinstance(arn, str) and arn:
                result["logGroupArn"] = arn
                break
        raw = desc.get("definition")
        if isinstance(raw, str) and 0 < len(raw.encode("utf-8")) <= MAX_SUB_STATE_MACHINE_DEFINITION_BYTES:
            try:
                parsed = json.loads(raw)
            except ValueError:
                parsed = None
            if isinstance(parsed, dict):
                result["definition"] = parsed
    _state_machine_describe_cache[state_machine_arn] = result
    return result


def _describe_batch_job_cached(job_id):
    """batch:DescribeJobs for one job, once per invocation per job id: (job, errorCode). `job` is the
    described job dict, or None when Batch no longer lists it (an empty `jobs` — terminal jobs are kept
    for about seven days) or when the call failed, in which case `errorCode` names the failure and is
    "" otherwise. Best-effort: never raises; a failure is memoised too, so an unreachable job is asked
    about once per request. The pipeline state machines discard the SubmitJob result, so this is how a
    Batch stage's container log stream is resolved."""
    if not job_id or not isinstance(job_id, str):
        return None, ""
    cached = _batch_job_describe_cache.get(job_id)
    if cached is not None:
        return cached
    try:
        resp = batch_client.describe_jobs(jobs=[job_id])
    except Exception as e:
        logger.info(f"describe_jobs failed for {job_id} (non-critical): {e}")
        result = (None, _error_code(e))
        _batch_job_describe_cache[job_id] = result
        return result
    jobs = resp.get("jobs") if isinstance(resp, dict) else None
    job = jobs[0] if isinstance(jobs, list) and jobs and isinstance(jobs[0], dict) else None
    result = (job, "")
    _batch_job_describe_cache[job_id] = result
    return result


# The GetJob fields the sub-process summary reads. The memo keeps only these: the response also carries
# the job parameters, which include the task token, and nothing downstream may ever see them.
_DEADLINE_JOB_SUMMARY_FIELDS = ("name", "taskRunStatus", "lifecycleStatus", "lifecycleStatusMessage",
                                "startedAt", "endedAt")


def _get_deadline_job_cached(farm_id, queue_id, job_id):
    """deadline:GetJob for one farm job, once per invocation per (farm, queue, job): (job, errorCode).
    `job` is the described job's summary fields (never its parameters), or None when the call failed or
    the client is unavailable in this partition, in which case `errorCode` names the failure and is ""
    otherwise. Best-effort: never raises; a failure is memoised too."""
    if not (farm_id and queue_id and job_id):
        return None, ""
    key = (farm_id, queue_id, job_id)
    cached = _deadline_job_cache.get(key)
    if cached is not None:
        return cached
    if deadline_client is None:
        result = (None, DEADLINE_CLIENT_UNAVAILABLE)
        _deadline_job_cache[key] = result
        return result
    try:
        resp = deadline_client.get_job(farmId=farm_id, queueId=queue_id, jobId=job_id)
    except Exception as e:
        logger.info(f"get_job failed for Deadline job {job_id} (non-critical): {e}")
        result = (None, _error_code(e))
        _deadline_job_cache[key] = result
        return result
    resp = resp if isinstance(resp, dict) else {}
    result = ({field: resp.get(field) for field in _DEADLINE_JOB_SUMMARY_FIELDS}, "")
    _deadline_job_cache[key] = result
    return result


def _list_deadline_sessions_cached(farm_id, queue_id, job_id):
    """deadline:ListSessions for one farm job, once per invocation per (farm, queue, job):
    (sessions, errorCode). Each session is {sessionId, startedAt, endedAt, lifecycleStatus}; pages are
    followed up to MAX_DEADLINE_SESSION_PAGES. A failure or an unavailable client yields ([], code),
    memoised too. Best-effort: never raises."""
    if not (farm_id and queue_id and job_id):
        return [], ""
    key = (farm_id, queue_id, job_id)
    cached = _deadline_sessions_cache.get(key)
    if cached is not None:
        return cached
    if deadline_client is None:
        result = ([], DEADLINE_CLIENT_UNAVAILABLE)
        _deadline_sessions_cache[key] = result
        return result
    sessions, token, pages = [], None, 0
    try:
        while pages < MAX_DEADLINE_SESSION_PAGES:
            kwargs = {"farmId": farm_id, "queueId": queue_id, "jobId": job_id,
                      "maxResults": DEADLINE_SESSIONS_PAGE_SIZE}
            if token:
                kwargs["nextToken"] = token
            resp = deadline_client.list_sessions(**kwargs)
            pages += 1
            for session in (resp.get("sessions") if isinstance(resp, dict) else None) or []:
                if isinstance(session, dict) and session.get("sessionId"):
                    sessions.append({"sessionId": str(session["sessionId"]),
                                     "startedAt": session.get("startedAt"),
                                     "endedAt": session.get("endedAt"),
                                     "lifecycleStatus": session.get("lifecycleStatus", "") or ""})
            token = resp.get("nextToken") if isinstance(resp, dict) else None
            if not token:
                break
    except Exception as e:
        logger.info(f"list_sessions failed for Deadline job {job_id} (non-critical): {e}")
        result = ([], _error_code(e))
        _deadline_sessions_cache[key] = result
        return result
    result = (sessions, "")
    _deadline_sessions_cache[key] = result
    return result


SAGEMAKER_CLIENT_UNAVAILABLE = "SageMaker client unavailable"


def _describe_sagemaker_cached(key, describe, fields):
    """One SageMaker Describe* call per invocation per registered ARN: (described, errorCode).
    `describe(client)` performs the call; only `fields` of the response are kept, so a training job's
    hyperparameters and a pipeline execution's parameters never reach the memo or the response.
    `described` is None when the call failed or the client is unavailable in this partition, in which
    case `errorCode` names the failure and is "" otherwise. Best-effort: never raises; a failure is
    memoised too."""
    cached = _sagemaker_describe_cache.get(key)
    if cached is not None:
        return cached
    if sagemaker_client is None:
        result = (None, SAGEMAKER_CLIENT_UNAVAILABLE)
        _sagemaker_describe_cache[key] = result
        return result
    try:
        resp = describe(sagemaker_client)
    except Exception as e:
        logger.info(f"SageMaker describe failed for {key} (non-critical): {e}")
        result = (None, _error_code(e))
        _sagemaker_describe_cache[key] = result
        return result
    resp = resp if isinstance(resp, dict) else {}
    result = ({field: resp.get(field) for field in fields}, "")
    _sagemaker_describe_cache[key] = result
    return result


def _resolve_sfn_log_group_arn(state_machine_arn):
    """Resolve a Step Functions state machine's CloudWatch log group ARN from its logging
    configuration, so a registered sub-SFN's logs can be read even when the pipeline reported only
    the state-machine/execution ARN (no explicit logGroupArn). Returns "" when the state machine has
    no CloudWatch logging destination or cannot be described (best-effort, never raises). Reads the
    per-invocation description memo."""
    return _describe_state_machine_cached(state_machine_arn)["logGroupArn"]


# The DescribeExecution statuses the sub-execution vocabulary carries; any other value
# (PENDING_REDRIVE) is reported UNKNOWN.
_SFN_EXECUTION_STATUSES = frozenset((ses.STATUS_RUNNING, ses.STATUS_SUCCEEDED, ses.STATUS_FAILED,
                                     ses.STATUS_ABORTED, ses.STATUS_TIMED_OUT))


def _sub_execution_summary(sub):
    """Live status of one registered sub-process: (summary, warnings).

    A Step Functions execution is described (status, dates, error); a Batch job is described through
    the per-request batch:DescribeJobs memo, its status folded onto the execution vocabulary and its
    container log stream kept; a Deadline Cloud job is described through the per-request
    deadline:GetJob memo, its task-run and lifecycle statuses folded onto the vocabulary and its farm,
    queue and job ids kept (ids only — never the job's parameters, which carry the task token); a
    SageMaker training job or pipeline execution is described through the per-request SageMaker memo,
    its status folded onto the vocabulary and its name or id tails kept (never the ARN, which carries the
    account id and Region, and never its hyperparameters or pipeline parameters); any other type is
    reported UNKNOWN with `abortable` false. Dates are ISO strings at capture — the detail view's byte
    budget serialises this block before the response encoder runs, and that encoder handles only Decimal.
    Every AWS failure becomes a warning string; nothing here raises. `stages` and the stage
    bookkeeping start empty; _sub_execution_stages fills them for Step Functions executions."""
    sub = sub or {}
    resource_type = sub.get("resourceType") or RESOURCE_TYPE_STEP_FUNCTIONS_EXECUTION
    summary = {
        "resourceType": resource_type,
        "label": sub.get("label", "") or "",
        "stageName": sub.get("stageName", "") or "",
        # Whether VAMS can stop this type on abort. Rendered as a note on the sub-process card and
        # mirrored by the abort response's `notAbortable` list.
        "abortable": resource_type in ABORTABLE_RESOURCE_TYPES,
        "resourceName": "",
        "status": ses.STATUS_UNKNOWN,
        "startDate": "",
        "stopDate": "",
        "error": "",
        "cause": "",
        "stageSource": "none",
        "stagesTruncated": False,
        "historyTruncated": False,
        "stages": [],
    }
    warnings = []
    if resource_type == RESOURCE_TYPE_STEP_FUNCTIONS_EXECUTION:
        execution_arn = sub.get("executionArn", "") or ""
        state_machine_arn = (sub.get("stateMachineArn", "")
                             or ses.state_machine_arn_from_execution_arn(execution_arn))
        summary["resourceName"] = state_machine_arn.split(":")[-1] if state_machine_arn else ""
        if not execution_arn:
            return summary, warnings
        try:
            described = sfn.describe_execution(executionArn=execution_arn)
        except Exception as e:
            warnings.append(f"Sub-execution status unavailable for "
                            f"{summary['resourceName'] or 'sub-execution'}: {_error_code(e)}")
            return summary, warnings
        raw_status = described.get("status", "") or ""
        summary["status"] = raw_status if raw_status in _SFN_EXECUTION_STATUSES else ses.STATUS_UNKNOWN
        summary["startDate"] = ses.iso_utc(described.get("startDate"))
        summary["stopDate"] = ses.iso_utc(described.get("stopDate"))
        summary["error"] = described.get("error", "") or ""
        # Redact BEFORE the slice: a cause that carries a DescribeJobs object holds the task token in
        # an environment {"Name","Value"} pair, and a cut mid-value would keep whatever fits.
        summary["cause"] = redact_log_text(described.get("cause", "") or "")[:MAX_SUB_STAGE_ERROR_CHARS]
        return summary, warnings
    if resource_type == RESOURCE_TYPE_BATCH_JOB:
        job_id = sub.get("jobId", "") or ""
        summary["resourceName"] = job_id
        if not job_id:
            return summary, warnings
        job, error_code = _describe_batch_job_cached(job_id)
        if error_code:
            warnings.append(f"Batch job status unavailable for {job_id}: {error_code}")
            return summary, warnings
        if job is None:
            # Batch describes terminal jobs for about seven days; an older job is simply absent.
            warnings.append(f"Batch job {job_id} is no longer described by AWS Batch")
            return summary, warnings
        summary["status"] = ses.map_batch_status(job.get("status", ""))
        summary["resourceName"] = job.get("jobName") or job_id
        summary["startDate"] = ses.iso_utc(job.get("startedAt"))
        summary["stopDate"] = ses.iso_utc(job.get("stoppedAt"))
        summary["cause"] = redact_log_text(job.get("statusReason", "") or "")[:MAX_SUB_STAGE_ERROR_CHARS]
        summary["batch"] = {"jobId": job_id, "logStreamName": ses.batch_log_stream_from_job(job)}
        return summary, warnings
    if resource_type == RESOURCE_TYPE_DEADLINE_CLOUD_JOB:
        farm_id = str(sub.get("farmId", "") or "")
        queue_id = str(sub.get("queueId", "") or "")
        job_id = str(sub.get("jobId", "") or "")
        summary["resourceName"] = job_id
        if not job_id:
            return summary, warnings
        summary["deadline"] = {"farmId": farm_id, "queueId": queue_id, "jobId": job_id}
        if not (farm_id and queue_id):
            warnings.append(f"Deadline Cloud job status unavailable for {job_id}: its registration "
                            f"names no farm or queue")
            return summary, warnings
        job, error_code = _get_deadline_job_cached(farm_id, queue_id, job_id)
        if error_code or job is None:
            warnings.append(f"Deadline Cloud job status unavailable for {job_id}: "
                            f"{error_code or 'no job described'}")
            return summary, warnings
        summary["status"] = ses.map_deadline_status(job.get("taskRunStatus", ""),
                                                    job.get("lifecycleStatus", ""))
        summary["resourceName"] = job.get("name") or job_id
        summary["startDate"] = ses.iso_utc(job.get("startedAt"))
        summary["stopDate"] = ses.iso_utc(job.get("endedAt"))
        summary["cause"] = redact_log_text(job.get("lifecycleStatusMessage") or "")[:MAX_SUB_STAGE_ERROR_CHARS]
        return summary, warnings
    if resource_type == RESOURCE_TYPE_SAGEMAKER_TRAINING_JOB:
        training_job_arn = str(sub.get("trainingJobArn", "") or "")
        job_name = ses.sagemaker_training_job_name_from_arn(training_job_arn)
        summary["resourceName"] = job_name
        if not training_job_arn:
            return summary, warnings
        # The name only: the ARN carries the account id and Region, which no sub-process summary exposes.
        summary["sageMaker"] = {"trainingJobName": job_name}
        if not job_name:
            warnings.append("SageMaker training job status unavailable: its registration is not a "
                            "training-job ARN")
            return summary, warnings
        job, error_code = _describe_sagemaker_cached(
            training_job_arn, lambda client: client.describe_training_job(TrainingJobName=job_name),
            ("TrainingJobName", "TrainingJobStatus", "TrainingStartTime", "TrainingEndTime",
             "FailureReason"))
        if error_code or job is None:
            warnings.append(f"SageMaker training job status unavailable for {job_name}: "
                            f"{error_code or 'no job described'}")
            return summary, warnings
        summary["status"] = ses.map_sagemaker_training_status(job.get("TrainingJobStatus", ""))
        summary["resourceName"] = job.get("TrainingJobName") or job_name
        summary["startDate"] = ses.iso_utc(job.get("TrainingStartTime"))
        summary["stopDate"] = ses.iso_utc(job.get("TrainingEndTime"))
        summary["cause"] = redact_log_text(job.get("FailureReason") or "")[:MAX_SUB_STAGE_ERROR_CHARS]
        return summary, warnings
    if resource_type == RESOURCE_TYPE_SAGEMAKER_PIPELINE_EXECUTION:
        pipeline_execution_arn = str(sub.get("pipelineExecutionArn", "") or "")
        pipeline_name, execution_id = ses.sagemaker_pipeline_execution_ids_from_arn(pipeline_execution_arn)
        summary["resourceName"] = execution_id
        if not pipeline_execution_arn:
            return summary, warnings
        # Pipeline name and execution id tails only; the ARN stays on the registration row.
        summary["sageMaker"] = {"pipelineName": pipeline_name, "pipelineExecutionId": execution_id}
        if not execution_id:
            warnings.append("SageMaker pipeline execution status unavailable: its registration is not a "
                            "pipeline-execution ARN")
            return summary, warnings
        execution, error_code = _describe_sagemaker_cached(
            pipeline_execution_arn,
            lambda client: client.describe_pipeline_execution(
                PipelineExecutionArn=pipeline_execution_arn),
            ("PipelineExecutionDisplayName", "PipelineExecutionStatus", "CreationTime",
             "LastModifiedTime", "FailureReason"))
        if error_code or execution is None:
            warnings.append(f"SageMaker pipeline execution status unavailable for {execution_id}: "
                            f"{error_code or 'no execution described'}")
            return summary, warnings
        summary["status"] = ses.map_sagemaker_pipeline_status(
            execution.get("PipelineExecutionStatus", ""))
        summary["resourceName"] = execution.get("PipelineExecutionDisplayName") or execution_id
        summary["startDate"] = ses.iso_utc(execution.get("CreationTime"))
        if summary["status"] in (ses.STATUS_SUCCEEDED, ses.STATUS_FAILED, ses.STATUS_ABORTED):
            summary["stopDate"] = ses.iso_utc(execution.get("LastModifiedTime"))
        summary["cause"] = redact_log_text(execution.get("FailureReason") or "")[:MAX_SUB_STAGE_ERROR_CHARS]
        return summary, warnings
    return summary, warnings


def _sfn_history_pages(execution_arn, page_budget):
    """Raw GetExecutionHistory events of a sub-execution, oldest first with execution data, paged
    under MAX_SUB_STAGE_HISTORY_PAGES and the request's shared budget. Returns (events, truncated,
    ok): `truncated` when pages remained unread, `ok` False when a call failed (events read so far are
    kept). `page_budget` is a one-element list the request decrements across its sub-executions. The
    caller's CloudWatch nextToken never reaches this call."""
    events, token, pages = [], None, 0
    while pages < MAX_SUB_STAGE_HISTORY_PAGES and page_budget[0] > 0:
        kwargs = {"executionArn": execution_arn, "maxResults": SUB_STAGE_HISTORY_PAGE_SIZE,
                  "includeExecutionData": True, "reverseOrder": False}
        if token:
            kwargs["nextToken"] = token
        try:
            resp = sfn.get_execution_history(**kwargs)
        except Exception as e:
            logger.info(f"get_execution_history failed for {execution_arn} (non-critical): {e}")
            return events, True, False
        pages += 1
        page_budget[0] -= 1
        events.extend(resp.get("events") or [])
        token = resp.get("nextToken")
        if not token:
            return events, False, True
    return events, True, True


def _sub_execution_stages(summary, sub, page_budget, warnings):
    """Fill a Step Functions sub-execution summary with its stages: the state machine's definition
    (memoised describe) is the frame, the execution history supplies each stage's status, and a Batch
    stage's container log stream is then resolved through DescribeJobs on the job id the history
    submitted. Other resource types have no stages. Mutates `summary`; a failed history read is named
    in `warnings` and leaves the frame's stages NOT_STARTED with historyTruncated set."""
    if summary.get("resourceType") != RESOURCE_TYPE_STEP_FUNCTIONS_EXECUTION:
        return
    execution_arn = sub.get("executionArn", "") or ""
    state_machine_arn = (sub.get("stateMachineArn", "")
                         or ses.state_machine_arn_from_execution_arn(execution_arn))
    described = _describe_state_machine_cached(state_machine_arn)
    frame, frame_truncated = [], False
    if described["definition"] is not None:
        frame, frame_truncated = ses.stages_from_definition(
            described["definition"], max_stages=MAX_SUB_STAGES_REPORTED, max_depth=MAX_SUB_STAGE_DEPTH)
    events, history_truncated = [], False
    if execution_arn:
        events, history_truncated, ok = _sfn_history_pages(execution_arn, page_budget)
        if not ok:
            warnings.append(f"Execution history unavailable for "
                            f"{summary.get('resourceName') or execution_arn.split(':')[-1]}")
    summary["historyTruncated"] = bool(history_truncated)
    if not frame and not events:
        summary["stageSource"] = "none"
        return
    folded = ses.fold_history(events, frame, max_stages=MAX_SUB_STAGES_REPORTED,
                              max_error_chars=MAX_SUB_STAGE_ERROR_CHARS)
    summary["stages"] = folded["stages"]
    summary["stageSource"] = "definition" if frame else "history"
    summary["stagesTruncated"] = bool(frame_truncated or folded["stagesTruncated"])
    _resolve_batch_stage_streams(summary, warnings)


def _resolve_batch_stage_streams(summary, warnings):
    """Fill the container log stream of every Batch stage that recorded a job id but no stream. The
    pipeline state machines discard the SubmitJob result, so the history carries the job id
    (TaskSubmitted) and nothing else; DescribeJobs on that id, memoised per request, supplies
    container.logStreamName (else the last attempt's). A job Batch no longer lists leaves the stream
    empty with no warning — the logs view then reads the prefix-only source as `unscoped`; a failed
    call is named in `warnings` and leaves the stream empty too. Mutates the stages in place."""
    for stage in summary.get("stages") or []:
        batch = stage.get("batch") if isinstance(stage, dict) else None
        if not isinstance(batch, dict):
            continue
        job_id = batch.get("jobId") or ""
        if not job_id or batch.get("logStreamName"):
            continue
        job, error_code = _describe_batch_job_cached(job_id)
        if error_code:
            warnings.append(f"Batch job log stream unavailable for {job_id}: {error_code}")
            continue
        if job is None:
            continue
        stream = ses.batch_log_stream_from_job(job)
        if stream:
            stage["batch"] = {"jobId": job_id, "logStreamName": stream}


def _pipeline_sub_executions(pipeline_row):
    """Phase one of one step's sub-execution view: a summary per registered sub-process (one describe
    each) up to MAX_REGISTERED_SUB_EXECUTIONS_INSPECTED. Returns (pending, truncated, warnings), where
    `pending` pairs each summary with its registered entry for the stage pass."""
    registered = [s for s in ((pipeline_row or {}).get("registeredSubExecutions") or [])
                  if isinstance(s, dict)]
    pending, warnings = [], []
    for sub in registered[:MAX_REGISTERED_SUB_EXECUTIONS_INSPECTED]:
        summary, sub_warnings = _sub_execution_summary(sub)
        pending.append((summary, sub))
        warnings.extend(sub_warnings)
    return pending, len(registered) > MAX_REGISTERED_SUB_EXECUTIONS_INSPECTED, warnings


def _fill_sub_execution_stages(pending, page_budget):
    """Phase two across the whole request: derive stages for every (summary, sub, warnings) triple,
    terminal sub-executions first, so a long-running one cannot spend the shared history budget
    before the finished ones are reported."""
    order = sorted(range(len(pending)),
                   key=lambda i: 0 if pending[i][0].get("status") in TERMINAL_STATUSES else 1)
    for i in order:
        summary, sub, warnings = pending[i]
        _sub_execution_stages(summary, sub, page_budget, warnings)


def _available_logs_for_pipeline(pipeline_row, reference_log_group_arn):
    """Every log source of one step, deduplicated by location: the step's invocation log, each
    registered log location (a name-only entry gets its ARN from the reference ARN's partition, region
    and account), each registered Step Functions sub-execution's state machine log destination
    (memoised describe), and each registered Deadline Cloud job's queue session log group. Entries carry
    the private _logGroupArn/_executionArns/_deadline* keys the read path needs;
    availableLogs.public_entry projects them for a response."""
    row = pipeline_row or {}
    invocation_arn = step_invocation_log_group_arn(row, reference_log_group_arn)
    registered_logs = [log for log in (row.get("registeredLogs") or []) if isinstance(log, dict)]
    registered_subs = [
        s for s in (row.get("registeredSubExecutions") or [])
        if isinstance(s, dict) and s.get("resourceType") == RESOURCE_TYPE_STEP_FUNCTIONS_EXECUTION]
    sub_machine_logs = []
    for sub in registered_subs[:MAX_REGISTERED_SUB_EXECUTIONS_INSPECTED]:
        execution_arn = sub.get("executionArn", "") or ""
        state_machine_arn = (sub.get("stateMachineArn", "")
                             or ses.state_machine_arn_from_execution_arn(execution_arn))
        resolved = _resolve_sfn_log_group_arn(state_machine_arn)
        if resolved:
            sub_machine_logs.append({"logGroupArn": resolved, "stageName": sub.get("stageName", "") or "",
                                     "label": "", "executionArn": execution_arn})
    deadline_jobs = [
        {"farmId": s.get("farmId", ""), "queueId": s.get("queueId", ""), "jobId": s.get("jobId", "")}
        for s in (row.get("registeredSubExecutions") or [])
        if isinstance(s, dict) and s.get("resourceType") == RESOURCE_TYPE_DEADLINE_CLOUD_JOB
    ][:MAX_REGISTERED_SUB_EXECUTIONS_INSPECTED]
    return al.build_available_logs(invocation_arn, registered_logs, sub_machine_logs,
                                   reference_log_group_arn, deadline_jobs=deadline_jobs)


# Warning prefix per log-source kind, interpolated into the logs view's retrieval-failure warnings;
# the texts are the source names the workflows API reference documents.
_SOURCE_WARNING_PREFIX = {
    al.KIND_INVOCATION: "Step invocation log",
    al.KIND_REGISTERED: "Sub-process log",
    al.KIND_SUB_STATE_MACHINE: "Sub-SFN log",
    al.KIND_DEADLINE_CLOUD_JOB: "Deadline Cloud session log",
}


def _deadline_session_streams(source):
    """The session log streams of a Deadline Cloud job source: (streamNames, errorCode). Sessions of
    every job the source carries are listed through the per-request memo and the
    MAX_DEADLINE_SESSIONS_READ most recently started are named (a stream is named by its session id).
    A listing failure yields ([], code); a job with no session yet yields ([], "")."""
    sessions = []
    for job in source.get("_deadlineJobs") or ([source["_deadline"]] if source.get("_deadline") else []):
        listed, error_code = _list_deadline_sessions_cached(
            job.get("farmId", ""), job.get("queueId", ""), job.get("jobId", ""))
        if error_code:
            return [], error_code
        sessions.extend(listed)
    sessions.sort(key=lambda s: ses.iso_utc(s.get("startedAt")), reverse=True)
    return [s["sessionId"] for s in sessions[:MAX_DEADLINE_SESSIONS_READ]], ""


def _log_source_status(source, status, event_count):
    """One logSources entry: the public projection of a source plus how its read went."""
    entry = al.public_entry(source)
    entry["status"] = status
    entry["eventCount"] = event_count
    return entry


def _batch_stream_summaries(pipeline_row, sources):
    """Sub-execution summaries with stages, derived only when a Batch source registered with a stream
    prefix needs its exact container stream: the registration carries a prefix, the sub-state-machine
    history carries the submitted job id, and DescribeJobs on that id names the stream (the pipeline
    machines discard the SubmitJob result, so the history alone never has it); [] otherwise, so the
    common logs call pays nothing."""
    needs_stream = any(
        s["kind"] == al.KIND_REGISTERED and s["sourceType"] == al.SOURCE_TYPE_BATCH
        and s["logStreamPrefix"] and not s["logStreamName"]
        for s in sources)
    if not needs_stream:
        return []
    pending, _truncated, _warnings = _pipeline_sub_executions(pipeline_row)
    _fill_sub_execution_stages([(summary, sub, []) for summary, sub in pending],
                               [MAX_SUB_STAGE_HISTORY_PAGES_PER_REQUEST])
    return [summary for summary, _sub in pending]


def get_execution_logs(event, execution_id, query_params):
    """Return execution logs in one of two modes (404 if the execution is unknown):

      - truncated (default): the stored execution log + error. When a pipelineExecutionId
        is supplied, the stored per-pipeline log record for that pipeline instead.
      - full: a live CloudWatch FilterLogEvents search scoped to this execution (and, when
        pipelineExecutionId is supplied, scoped strictly to that one pipeline execution).
        With pipelineExecutionId the full view also lists every log source of that step (logSources)
        with how its read went, stamps each sub-process event with its source's logId, and accepts
        logId (one source, paged with nextToken) and stageName (one sub-state-machine stage).

    Authorization mirrors list-executions reads: workflow GET, GET on a captured metadata-source
    database, and GET on every asset the run read and on the asset it wrote to."""
    main_item = get_execution_main_row(execution_id)
    if not main_item:
        return validation_error(status_code=404, body={'message': "Execution not found"}, event=event)

    allowed, reason = authorize_execution_access(execution_id, main_item, "GET")
    if not allowed:
        logger.info(f"Logs access not authorized for execution {execution_id}: {reason}")
        return authorization_error()

    mode = (query_params.get('mode') or LOG_MODE_TRUNCATED).strip().lower()
    if mode not in (LOG_MODE_TRUNCATED, LOG_MODE_FULL):
        return validation_error(
            body={'message': f"mode must be '{LOG_MODE_TRUNCATED}' or '{LOG_MODE_FULL}'"}, event=event)

    pipeline_execution_id = (query_params.get('pipelineExecutionId') or '').strip()

    # When a pipeline is specified, confirm it belongs to THIS execution before returning
    # any of its logs. This both validates the request and guarantees a pipeline-scoped
    # search can only ever surface logs for a pipeline of this execution.
    pipeline_row = None
    if pipeline_execution_id:
        for prow in get_pipeline_execution_rows(execution_id):
            if prow.get('pipelineExecutionId', '') == pipeline_execution_id:
                pipeline_row = prow
                break
        if pipeline_row is None:
            return validation_error(
                status_code=404,
                body={'message': "Pipeline execution not found for this execution"}, event=event)

    # logId / stageName select one log source, or one stage, out of the pipeline's full-mode source
    # list; outside that view there is no list to select from.
    log_id = (query_params.get('logId') or '').strip()
    stage_name = (query_params.get('stageName') or '').strip()
    if (log_id or stage_name) and (mode != LOG_MODE_FULL or pipeline_row is None):
        return validation_error(body={'message': LOG_SOURCE_PARAMS_RULE}, event=event)

    # A SKIPPED record never ran, so there is no log to read: the answer says so in the same response
    # shape, without a CloudWatch search or a Step Functions history read. (A pipelineExecutionId was
    # already answered 404 above, since the record has no pipeline rows.)
    if er.is_skip_record(main_item):
        if mode == LOG_MODE_TRUNCATED:
            return success(body={'message': {
                "mode": LOG_MODE_TRUNCATED,
                "executionLog": SKIPPED_EXECUTION_LOG_MESSAGE,
                "executionError": "",
                "logsSource": "stored",
            }})
        return success(body={'message': {
            "mode": LOG_MODE_FULL,
            "pipelineExecutionId": "",
            "events": [],
            "nextToken": None,
            "warnings": [SKIPPED_EXECUTION_LOG_MESSAGE],
        }})

    if mode == LOG_MODE_TRUNCATED:
        if pipeline_execution_id:
            log_rows = _query_all(pipeline_execution_logs_table,
                                  Key('pipelineExecutionId').eq(pipeline_execution_id))
            result_log = ""
            error_log = ""
            for row in log_rows:
                result_log = result_log or row.get('resultLog', '')
                error_log = error_log or row.get('errorLog', '')
            # The end-state lambda captures the stored logs synchronously as the run completes,
            # before CloudWatch has finished ingesting the run's events, so the stored resultLog
            # can be empty even for a succeeded pipeline. Fall back to a live pipeline-scoped search
            # so a caller always gets whatever CloudWatch holds now (logsSource flags the origin).
            logs_source = "stored"
            if not result_log and not error_log:
                live = _full_log_search(
                    main_item.get('executionLogGroupArn', ''),
                    [execution_id, pipeline_execution_id], query_params,
                    default_start_time=_log_search_window_start(main_item))
                if live["events"]:
                    result_log = "\n".join(e.get('message', '') for e in live["events"])
                    logs_source = "live"
            return success(body={'message': {
                "mode": LOG_MODE_TRUNCATED,
                "pipelineExecutionId": pipeline_execution_id,
                "resultLog": redact_log_text(result_log),
                "errorLog": redact_log_text(error_log),
                "logsSource": logs_source,
            }})
        # Whole-execution truncated logs. The stored executionLog is read as the run ends, while
        # CloudWatch is still ingesting its events, so it can be empty or hold only part of the log;
        # it also never holds the events logged after it was read. A live execution-scoped CloudWatch
        # search is read too, and whichever holds more of the log's lines is served, so the stored
        # copy is served only when the live read is empty, unavailable, or shorter (the log group's
        # retention has dropped events, or the run's log runs past one page). With neither, the Step
        # Functions execution history is served — the authoritative record of what the whole
        # execution did, available immediately with no ingestion lag. (The Step Functions state
        # machine's own CloudWatch logs do not reliably carry the executionId as a filterable
        # literal, which is why the CloudWatch search can be empty for the whole run.)
        execution_log = main_item.get('executionLog', '')
        logs_source = "stored"
        live = _full_log_search(
            main_item.get('executionLogGroupArn', ''), [execution_id], query_params,
            default_start_time=_log_search_window_start(main_item))
        live_log = "\n".join(e.get('message', '') for e in live["events"])
        # A stored copy marked as possibly incomplete gives way to a live read that is not shorter.
        live_lines, stored_lines = elc.held_log_lines(live_log), elc.held_log_lines(execution_log)
        if live["events"] and (live_lines > stored_lines or (
                live_lines == stored_lines and elc.log_may_be_incomplete(execution_log))):
            execution_log = live_log
            logs_source = "live"
        elif not execution_log:
            history = _sfn_execution_history_events(
                main_item.get('workflow_execution_arn', ''), query_params)
            if history["events"]:
                execution_log = "\n".join(e.get('message', '') for e in history["events"])
                logs_source = "sfnHistory"
        return success(body={'message': {
            "mode": LOG_MODE_TRUNCATED,
            "executionLog": redact_log_text(execution_log),
            "executionError": redact_log_text(main_item.get('executionError', '')),
            "logsSource": logs_source,
        }})

    # mode == full: live CloudWatch search, strictly scoped to this execution (and pipeline).
    log_group_arn = main_item.get('executionLogGroupArn', '')
    # Lower bound shared by every live read below, so none of them scans unbounded history.
    window_start = _log_search_window_start(main_item)
    # One budget for every read below that follows an empty page, so the sources together stay inside
    # LOG_EMPTY_PAGE_WALK_BUDGET_SECONDS however many of them this request reads.
    walk_deadline = _log_walk_deadline()
    scope_terms = [execution_id]
    if pipeline_execution_id:
        scope_terms.append(pipeline_execution_id)
    # With a logId the caller asked for one source; the shared-group search is that source's read.
    search = {"events": [], "nextToken": None}
    if not log_id:
        search = _full_log_search(log_group_arn, scope_terms, query_params,
                                  default_start_time=window_start, walk_deadline=walk_deadline)

    # When scoped to a pipeline, read every log source that pipeline offers (its invocation log, what
    # it registered, and each sub-state-machine's own group) and report how each read went.
    # Best-effort throughout: a failure on any source is a named warning and a status, never an error.
    sub_process_events = []
    warnings = []
    log_sources = []
    selected_events, selected_token, selected_history = [], None, []
    if pipeline_row is not None:
        all_sources = _available_logs_for_pipeline(pipeline_row, log_group_arn)
        sources = all_sources
        if log_id:
            sources = [s for s in sources if s["logId"] == log_id]
            if not sources:
                return validation_error(
                    status_code=404,
                    body={'message': "Log source not found for this pipeline execution"}, event=event)
        if stage_name:
            sources = [s for s in sources if s["stageName"] == stage_name]
        registered_logs = pipeline_row.get('registeredLogs', []) or []
        prefixes = al.registered_prefixes(registered_logs)
        # A Batch source registered with only a stream prefix is read as the exact stream resolved for
        # its stage — DescribeJobs on the job id the sub-state-machine history submitted — when there
        # is one; a job Batch no longer lists leaves the prefix read, reported unscoped.
        sub_summaries = _batch_stream_summaries(pipeline_row, sources)
        registered_seen = 0
        for source in sources:
            if source["kind"] == al.KIND_REGISTERED:
                registered_seen += 1
                if registered_seen > MAX_REGISTERED_LOGS_INSPECTED:
                    # Capped so an unbounded registration list cannot turn one logs GET into an
                    # unbounded CloudWatch burst; the source is still listed, as skipped.
                    log_sources.append(_log_source_status(source, al.STATUS_SKIPPED, 0))
                    continue
            resolved_stream = ""
            if (source["kind"] == al.KIND_REGISTERED and source["sourceType"] == al.SOURCE_TYPE_BATCH
                    and source["logStreamPrefix"] and not source["logStreamName"]):
                resolved_stream = al.resolve_batch_stream(source, sub_summaries)
            session_streams = None
            if source["kind"] == al.KIND_DEADLINE_CLOUD_JOB:
                # The queue group is shared by every job of the queue and its lines carry no VAMS id,
                # so the only correct read is by the job's own session streams. No session yet is a
                # source not found, not a group read; a listing failure is named like a read failure.
                session_streams, session_error = _deadline_session_streams(source)
                if session_error or not session_streams:
                    status = al.classify_read(False, session_error, None) if session_error \
                        else al.STATUS_NOT_FOUND
                    if session_error:
                        warnings.append(f"{_SOURCE_WARNING_PREFIX[source['kind']]} retrieval failed for "
                                        f"{source['logGroupName']}: {session_error}")
                    log_sources.append(_log_source_status(source, status, 0))
                    continue
            plan = al.plan_source_read(source, prefixes, resolved_stream, stream_names=session_streams)
            # A registered group may be shared across executions of the same pipeline, so the read is
            # scoped to this execution unless the plan says the stream is this run's own. The invocation
            # log is the step's own resource: its lines carry the invoke body's workflow execution id but
            # never the pipeline execution id, so that read is scoped to the execution alone.
            source_terms = [execution_id] if source["kind"] == al.KIND_INVOCATION else scope_terms
            ok, payload, token = _fetch_registered_log_events(
                source["_logGroupArn"], plan["logStreamName"], query_params,
                log_stream_prefix=plan["logStreamPrefix"],
                scope_terms=source_terms if plan["scoped"] else None,
                default_start_time=window_start,
                next_token=(query_params.get('nextToken') if log_id else None),
                log_stream_names=plan.get("logStreamNames"),
                walk_deadline=walk_deadline)
            status = al.classify_read(ok, payload, token, unscoped=plan["unscoped"])
            events = [dict(e, logId=source["logId"]) for e in payload] if ok else []
            if not ok:
                # Non-fatal and named: a missing IAM grant on this group must not fail the logs GET,
                # but it should say which log could not be read rather than silently omitting it.
                warnings.append(f"{_SOURCE_WARNING_PREFIX[source['kind']]} retrieval failed for "
                                f"{source['logGroupName']}: {payload}")
            log_sources.append(_log_source_status(source, status, len(events)))
            if log_id:
                selected_events, selected_token = events, token
            else:
                sub_process_events.extend(events)
        # The cap is counted over the sources this call iterated, so a logId or stageName selection
        # that skipped nothing is not warned about the length of the whole registration list.
        if registered_seen > MAX_REGISTERED_LOGS_INSPECTED:
            warnings.append(
                f"Only the first {MAX_REGISTERED_LOGS_INSPECTED} of {registered_seen} "
                f"registered logs were read.")

        # Every registered Step Functions sub-execution surfaces ITS execution history (the sub-SFN's
        # own state timeline), stamped with the logId of the source its state machine logs to (empty
        # when it has no logging destination). With a logId only that source's sub-executions are read.
        log_id_by_execution_arn = {
            arn: s["logId"] for s in all_sources for arn in (s.get("_executionArns") or [])}
        registered_subs = [
            s for s in (pipeline_row.get('registeredSubExecutions', []) or [])
            if (s or {}).get('resourceType') == RESOURCE_TYPE_STEP_FUNCTIONS_EXECUTION]
        for sub in registered_subs[:MAX_REGISTERED_SUB_EXECUTIONS_INSPECTED]:
            sub_exec_arn = sub.get('executionArn', '')
            if not sub_exec_arn:
                continue
            source_log_id = log_id_by_execution_arn.get(sub_exec_arn, "")
            if log_id and source_log_id != log_id:
                continue
            sub_hist = _sfn_execution_history_events(sub_exec_arn, query_params, stage_name=stage_name)
            lines = [dict(e, logId=source_log_id) for e in sub_hist["events"]]
            if log_id:
                selected_history.extend(lines)
            else:
                sub_process_events.extend(lines)
        if len(registered_subs) > MAX_REGISTERED_SUB_EXECUTIONS_INSPECTED:
            warnings.append(
                f"Only the first {MAX_REGISTERED_SUB_EXECUTIONS_INSPECTED} of "
                f"{len(registered_subs)} registered sub-executions were read.")

    # Every log string surfaced to the caller passes through the credential redactor first: a
    # CloudWatch/history message can carry an inline token, AWS key, or JWT (see common.logRedaction).
    message = {
        "mode": LOG_MODE_FULL,
        "pipelineExecutionId": pipeline_execution_id,
        "events": redact_log_events(selected_events if log_id else search["events"]),
        "nextToken": selected_token if log_id else search["nextToken"],
    }
    # For the WHOLE execution (no single pipeline in scope), include the Step Functions execution
    # history — the authoritative timeline of the run's state transitions, present even when the
    # CloudWatch text search returns nothing. For one selected source, its sub-execution's history.
    if not pipeline_execution_id:
        history = _sfn_execution_history_events(
            main_item.get('workflow_execution_arn', ''), query_params)
        if history["events"]:
            message["sfnHistoryEvents"] = redact_log_events(history["events"])
    elif log_id and selected_history:
        message["sfnHistoryEvents"] = redact_log_events(al.sort_events(selected_history))
    if sub_process_events:
        message["subProcessEvents"] = redact_log_events(al.sort_events(sub_process_events))
    if pipeline_row is not None:
        message["logSources"] = log_sources
    if warnings:
        message["warnings"] = warnings
    return success(body={'message': message})


def _parse_include_sub_executions(query_params):
    """(flag, message) for the details route's includeSubExecutions parameter: absent or empty is
    false, 'true'/'false' are themselves, anything else is the message a 400 carries."""
    raw = (query_params or {}).get('includeSubExecutions')
    if raw is None or str(raw).strip() == "":
        return False, ""
    value = str(raw).strip()
    if value == "true":
        return True, ""
    if value == "false":
        return False, ""
    return False, "includeSubExecutions must be 'true' or 'false'"


def handle_details_request(event):
    """Validate the executionId path param and the includeSubExecutions flag, enforce API authorization, return details."""
    pathParams = event.get('pathParameters', {}) or {}
    execution_id = pathParams.get('executionId', '')
    if not execution_id:
        return validation_error(body={'message': 'Missing path parameter (executionId) in API call'}, event=event)

    logger.info("Validating path parameters")
    (valid, message) = validate({
        'executionId': {'value': execution_id, 'validator': 'GUID'},
    })
    if not valid:
        logger.error(message)
        return validation_error(body={'message': message}, event=event)

    include_sub_executions, message = _parse_include_sub_executions(
        event.get('queryStringParameters', {}) or {})
    if message:
        logger.error(message)
        return validation_error(body={'message': message}, event=event)

    if not _enforce_api(event):
        return authorization_error()

    logger.info(f"Getting execution details {execution_id}")
    return get_execution_details(event, execution_id, include_sub_executions)


def handle_details_metadata_request(event):
    """Validate the executionId path param, enforce API authorization, return one page of one of the
    execution's metadata collections."""
    pathParams = event.get('pathParameters', {}) or {}
    queryParameters = event.get('queryStringParameters', {}) or {}
    execution_id = pathParams.get('executionId', '')
    if not execution_id:
        return validation_error(body={'message': 'Missing path parameter (executionId) in API call'}, event=event)

    logger.info("Validating path parameters")
    (valid, message) = validate({
        'executionId': {'value': execution_id, 'validator': 'GUID'},
    })
    if not valid:
        logger.error(message)
        return validation_error(body={'message': message}, event=event)

    if not _enforce_api(event):
        return authorization_error()

    logger.info(f"Getting execution details metadata {execution_id}")
    return get_execution_details_metadata(event, execution_id, queryParameters)


def _numeric_log_param_error(query_params):
    """Message naming the first of limit/startTime/endTime that is not an integer, or "". The log
    readers pass these straight to int(), so a non-numeric value must fail as a 400 here."""
    for name in ('limit', 'startTime', 'endTime'):
        raw = query_params.get(name)
        if raw is None or str(raw).strip() == "":
            continue
        try:
            int(str(raw).strip())
        except ValueError:
            return f"{name} is invalid. Must be an integer."
    return ""


def handle_logs_request(event):
    """Validate the executionId path param, enforce API authorization, return logs."""
    pathParams = event.get('pathParameters', {}) or {}
    queryParameters = event.get('queryStringParameters', {}) or {}
    execution_id = pathParams.get('executionId', '')
    if not execution_id:
        return validation_error(body={'message': 'Missing path parameter (executionId) in API call'}, event=event)

    logger.info("Validating path parameters")
    (valid, message) = validate({
        'executionId': {'value': execution_id, 'validator': 'GUID'},
    })
    if not valid:
        logger.error(message)
        return validation_error(body={'message': message}, event=event)

    message = _numeric_log_param_error(queryParameters)
    if message:
        logger.error(message)
        return validation_error(body={'message': message}, event=event)

    # logId / stageName are echoed into lookups and a history filter; a malformed value is refused as
    # caller input here, ahead of authorization, like the numeric parameters above.
    log_source_params = {}
    if (queryParameters.get('logId') or '').strip():
        log_source_params['logId'] = {'value': queryParameters['logId'].strip(), 'validator': 'ID'}
    if (queryParameters.get('stageName') or '').strip():
        log_source_params['stageName'] = {'value': queryParameters['stageName'].strip(),
                                          'validator': 'SFN_STATE_NAME'}
    if log_source_params:
        (valid, message) = validate(log_source_params)
        if not valid:
            logger.error(message)
            return validation_error(body={'message': message}, event=event)

    if not _enforce_api(event):
        return authorization_error()

    logger.info(f"Getting execution logs {execution_id}")
    return get_execution_logs(event, execution_id, queryParameters)


def _enforce_api(event):
    """Tier-1 API authorization helper (shared by the detail/log GET handlers)."""
    if len(claims_and_roles["tokens"]) > 0:
        casbin_enforcer = CasbinEnforcer(claims_and_roles)
        if casbin_enforcer.enforceAPI(event):
            return True
    return False


def _enforce_api_route(event, route_path, method):
    """Tier-1 API authorization against a route OTHER than the one being served, for an operation
    that delegates to a second endpoint. Fails closed on empty tokens."""
    if len(claims_and_roles["tokens"]) == 0:
        return False
    probe = {
        "requestContext": {
            "http": {"method": method, "path": route_path},
            "authorizer": event.get("requestContext", {}).get("authorizer"),
        },
    }
    return CasbinEnforcer(claims_and_roles).enforceAPI(probe)


def handle_delete_request(event):
    """Validate the executionId path param and abort the execution."""
    pathParams = event.get('pathParameters', {}) or {}

    execution_id = pathParams.get('executionId', '')
    if not execution_id:
        return validation_error(body={'message': 'Missing path parameter (executionId) in API call'}, event=event)

    logger.info("Validating path parameters")
    (valid, message) = validate({
        'executionId': {'value': execution_id, 'validator': 'GUID'},
    })
    if not valid:
        logger.error(message)
        return validation_error(body={'message': message}, event=event)

    # Tier-1 API authorization.
    method_allowed_on_api = False
    if len(claims_and_roles["tokens"]) > 0:
        casbin_enforcer = CasbinEnforcer(claims_and_roles)
        if casbin_enforcer.enforceAPI(event):
            method_allowed_on_api = True

    if not method_allowed_on_api:
        return authorization_error()

    logger.info(f"Aborting workflow execution {execution_id}")
    return abort_execution(event, execution_id)


def handle_get_request(event):
    """Validate path/body params, enforce API authorization, and list executions.

    Note on ordering: parameter validation runs BEFORE the Tier-1 enforceAPI check
    here (the reverse of the gold-standard placement) to preserve this endpoint's
    existing response behavior exactly -- a malformed request returns its 400
    validation error regardless of the caller's API authorization. excludeStatus is
    checked after Tier 1, as the global list does.
    """
    pathParams = event.get('pathParameters', {}) or {}
    queryParameters = event.get('queryStringParameters', {})

    # Set 50 maxItems/pageSize to avoid performance issues with state machine API throttling.
    validate_pagination_info(queryParameters, 50)

    # workflowId is optional in the path (list all of the asset's executions when absent).
    workflowId = pathParams.get('workflowId', '')

    # Parse the request body to JSON (optional workflowDatabaseId filter).
    body = {}
    if event.get('body'):
        try:
            body = json.loads(event['body'])
            logger.info(f"Request body parsed ({len(body) if isinstance(body, dict) else 0} field(s))")
        except json.JSONDecodeError as e:
            logger.exception(f"Invalid JSON in request body: {e}")
            return validation_error(body={'message': 'Invalid JSON in request body'}, event=event)

    # Validate path parameters first, then the body fields (workflowDatabaseId), matching
    # the original combined-validation ordering so error messages are unchanged.
    logger.info("Validating path parameters")
    (valid, message) = validate({
        'workflowId': {'value': workflowId, 'validator': 'ID', 'optional': True},
        'assetId': {'value': pathParams.get('assetId', ''), 'validator': 'ASSET_ID'},
        'databaseId': {'value': pathParams.get('databaseId', ''), 'validator': 'ID'},
    })
    if not valid:
        logger.error(message)
        return validation_error(body={'message': message}, event=event)

    # The query-parameter form of the workflow filter (get_executions applies these as equality
    # filters). Validated to the same rule as the path/body form: an unvalidated value would be
    # compared as-is and return an empty list, which is indistinguishable from "this asset has no
    # executions for that workflow" — the caller could not tell a typo from a genuine empty result.
    (valid, message) = validate({
        'workflowId': {
            'value': (queryParameters.get('workflowId') or '') if queryParameters else '',
            'validator': 'ID', 'optional': True,
        },
        'workflowDatabaseId': {
            'value': (queryParameters.get('workflowDatabaseId') or '') if queryParameters else '',
            'validator': 'ID', 'allowGlobalKeyword': True, 'optional': True,
        },
    })
    if not valid:
        logger.error(message)
        return validation_error(body={'message': message}, event=event)

    # Body field validation (workflowDatabaseId) via the request model.
    request_model = parse(body, model=ListExecutionsRequestModel)
    workflow_database_id = request_model.workflowDatabaseId

    # Tier-1 API authorization.
    method_allowed_on_api = False
    if len(claims_and_roles["tokens"]) > 0:
        casbin_enforcer = CasbinEnforcer(claims_and_roles)
        if casbin_enforcer.enforceAPI(event):
            method_allowed_on_api = True

    if not method_allowed_on_api:
        return authorization_error()

    # excludeStatus: known statuses only, and never the one the status filter selects (fixed 400s).
    # excludeStatus is validated after Tier 1, as the global list does.
    _excluded, message = parse_list_status_filter(queryParameters)
    if message:
        return validation_error(body={'message': message}, event=event)

    logger.info("Listing Workflow Executions")
    return get_executions(
        event, pathParams.get('databaseId'), pathParams['assetId'],
        workflow_database_id, workflowId, queryParameters)


# ---------------------------------------------------------------------------
# Global (asset-less) execution list
# ---------------------------------------------------------------------------

def _execution_visible_to_caller(execution_id, main_item, casbin_enforcer=None, config_row=None,
                                 config_row_loader=None):
    """True when the caller may see an execution in a list: the same rule the details/logs paths
    enforce, evaluated for GET. A listed row therefore never 403s when it is opened. Empty tokens ->
    not visible.

    `casbin_enforcer` may be passed in so a batch caller (the global list) builds one enforcer for the
    whole page instead of one per row; `config_row` / `config_row_loader` share the caller's single
    configuration read (see _execution_access_check)."""
    allowed, _reason = _execution_access_check(
        execution_id, main_item, "GET", config_row=config_row,
        config_row_loader=config_row_loader, casbin_enforcer=casbin_enforcer)
    return allowed


# Query parameter both execution lists accept to list runs of system workflows (isSystem on the
# workflow row, stamped onto the execution main row at launch). Hidden by default.
INCLUDE_SYSTEM_PARAM = "includeSystem"
INCLUDE_SYSTEM_INVALID_MESSAGE = "includeSystem must be true or false."


def _parse_include_system(query_params):
    """(valid, value) for the includeSystem query parameter.

    value is True / False when the caller sent it (case-insensitive "true" / "false"), and None when
    absent or blank, which leaves the default to _resolve_include_system. Anything else is invalid, so a
    typo is a 400 rather than a silently applied default."""
    raw = (query_params or {}).get(INCLUDE_SYSTEM_PARAM)
    if raw is None:
        return True, None
    text = str(raw).strip().lower()
    if text == "":
        return True, None
    if text in ("true", "false"):
        return True, text == "true"
    return False, None


def _resolve_include_system(explicit, casbin_enforcer, workflow_database_id, workflow_id,
                            trigger_type="", group_id=""):
    """Whether this listing returns system runs.

    An explicit includeSystem wins. Otherwise system runs are hidden, except when the listing is scoped
    to ONE workflow (both halves of its key) that is itself a system workflow the caller may GET: its
    runs are what such a view is for, so they show by default. The workflow GET gate keeps the default
    from saying anything about a workflow the caller cannot see (its rows would be withheld by the
    per-row workflow GET anyway), and the definition read is the one the per-row authorization memoizes
    for the same enforcer. Any failure falls back to hiding system runs, which never hides a user run.

    For the same reason a listing narrowed to a system trigger value (``trigger_type``, matching
    sp.is_system_trigger: the runs a system feature launched, each of a system workflow) or to one
    execution group (``group_id``: runs launched together, which a caller names to see that batch, a
    system feature's batch included) shows system runs by default; with them hidden such a listing of a
    system batch could only ever be empty. Core names no trigger value or group for this.

    Presentation only: this decides which rows a page includes, never whether a caller may see a row —
    every row still passes the same per-row visibility check."""
    if explicit is not None:
        return explicit
    if sp.is_system_trigger(trigger_type):
        return True
    if (group_id or "").strip():
        return True
    if not workflow_database_id or not workflow_id or casbin_enforcer is None:
        return False
    try:
        workflow_obj = _execution_workflow_casbin_object(
            casbin_enforcer, workflow_database_id, workflow_id)
        if workflow_obj.get("isSystem") is not True:
            return False
        return _enforce_cached(casbin_enforcer, workflow_obj, "GET") is True
    except Exception:
        logger.exception("Could not resolve the system-workflow default for an execution listing")
        return False


def _global_list_matches_filters(main_item, filters):
    """Apply the optional global-list query filters to a main row. Supported filters (all AND-ed):
    workflowId, workflowDatabaseId, status, triggerType, groupId, triggeredByUserId, excludeStatus
    (a list of statuses a row must not carry; absent or empty excludes nothing), and excludeSystem
    (set when system runs are hidden: drops a row whose isSystem is exactly True)."""
    if filters.get("excludeSystem") and er.execution_row_is_system(main_item):
        return False
    if filters.get("workflowId") and main_item.get("workflowId", "") != filters["workflowId"]:
        return False
    if filters.get("workflowDatabaseId") and main_item.get("workflowDatabaseId", "") != filters["workflowDatabaseId"]:
        return False
    if filters.get("status") and main_item.get("executionStatus", "") != filters["status"]:
        return False
    if filters.get("excludeStatus") and main_item.get("executionStatus", "") in filters["excludeStatus"]:
        return False
    if filters.get("triggerType") and main_item.get("triggerType", "") != filters["triggerType"]:
        return False
    if filters.get("groupId") and main_item.get("executionGroupId", "") != filters["groupId"]:
        return False
    if filters.get("triggeredByUserId") and main_item.get("triggeredByUserId", "") != filters["triggeredByUserId"]:
        return False
    return True


# The global list is served from whichever index the request's filters key on. Each entry names the
# index, its partition-key attribute, and every attribute a continuation key for that index carries:
# the index's own keys plus the base table's (workflowExecutionId + workflowDatabaseId:workflowId).
# The two scoped indexes are the ones a workflow page or a group view read; the by-date index serves
# everything else. A FilterExpression against the constant by-date partition would otherwise have to
# examine every execution newer than the wanted ones before finding the first match.
GLOBAL_LIST_INDEXES = {
    "workflow": {
        "IndexName": "WorkflowExecutionsByWorkflowGSI",
        "partitionKey": "workflowDatabaseId:workflowId",
        "keyAttributes": ("workflowDatabaseId:workflowId", "executionStartDate", "workflowExecutionId"),
    },
    "group": {
        "IndexName": "WorkflowExecutionsByGroupGSI",
        "partitionKey": "executionGroupId",
        "keyAttributes": ("executionGroupId", "executionStartDate", "workflowExecutionId",
                          "workflowDatabaseId:workflowId"),
    },
    "date": {
        "IndexName": "WorkflowExecutionsByDateGSI",
        "partitionKey": "allListPartition",
        "keyAttributes": ("allListPartition", "executionStartDate", "workflowExecutionId",
                          "workflowDatabaseId:workflowId"),
    },
}


def _select_global_list_index(filters):
    """(index descriptor, partition value, filter keys the key condition already answers).

    A workflow scope needs BOTH halves of the composite key; a workflow id on its own falls back to the
    by-date index with the id as a filter. The web's workflow filters send both halves (the option
    carries the workflow's own database); a CLI or API caller can still send the id alone, which is
    not a single-workflow scope. A group id keys the group index. Everything else walks the by-date
    index."""
    if filters.get("workflowId") and filters.get("workflowDatabaseId"):
        return (GLOBAL_LIST_INDEXES["workflow"],
                er.workflow_composite_key(filters["workflowDatabaseId"], filters["workflowId"]),
                ("workflowId", "workflowDatabaseId"))
    if filters.get("groupId"):
        return GLOBAL_LIST_INDEXES["group"], filters["groupId"], ("groupId",)
    return GLOBAL_LIST_INDEXES["date"], er.ALL_EXECUTIONS_LIST_PARTITION, ()


def _global_list_row_key(main_item, index=None):
    """The ExclusiveStartKey that resumes the walked index's query after this row.

    A GSI continuation names both the index's own keys and the base table's, so a synthesized one
    carries every attribute the index descriptor lists (the by-date index when none is given). Returns
    None when the row is missing any of them, so a malformed row yields no token rather than one that
    resumes from the wrong place."""
    index = index or GLOBAL_LIST_INDEXES["date"]
    key = {name: main_item.get(name) for name in index["keyAttributes"]}
    return key if all(key.values()) else None


def _global_list_row(main_item, config_row=None):
    """Public-facing global-list row (no S3/ARN internals).

    The output target (`outputLocationType` / `outputAssetId` / `outputDatabaseId`) lives on the
    execution's CONFIGURATION row, not on this main row. It is threaded in from the caller rather than
    read here so the projection shares whatever read the visibility check already needed, keeping a
    listed row at ONE configuration read rather than two. The caller reads it lazily, so a row that is
    filtered out never pays for one at all."""
    config_row = config_row or {}
    return {
        "workflowExecutionId": main_item.get("workflowExecutionId", ""),
        "workflowId": main_item.get("workflowId", ""),
        "workflowDatabaseId": main_item.get("workflowDatabaseId", ""),
        "executionStatus": main_item.get("executionStatus", ""),
        "executionStartDate": main_item.get("executionStartDate", ""),
        "executionStopDate": main_item.get("executionStopDate", ""),
        # Set only on a run that waited in the workflow execution queue.
        "queuedAt": main_item.get("queuedAt", ""),
        "runStartDate": main_item.get("runStartDate", ""),
        "triggerType": main_item.get("triggerType", ""),
        "triggeredByUserId": main_item.get("triggeredByUserId", ""),
        "executionGroupId": main_item.get("executionGroupId", ""),
        # True for a run launched from a system workflow; a legacy row without the flag reads False.
        "isSystem": er.execution_row_is_system(main_item),
        "outputLocationType": config_row.get("outputLocationType", ""),
        "outputAssetId": config_row.get("outputAssetId", ""),
        "outputDatabaseId": config_row.get("outputDatabaseId", ""),
        # The output kinds the run produced (File/Metadata/Result subset). Read from the same
        # already-threaded config row, so it is zero extra reads; legacy rows have no attribute -> [].
        "outputTypes": _row_output_types(config_row),
        # Count, lock scope and reason of a SKIPPED record; absent on every other row.
        **er.skip_list_fields(main_item),
    }


def get_global_executions(event, query_params):
    """List executions across all assets (asset-less), permission-filtered by the caller's access to
    each execution's input and output assets. Queries the by-date GSI newest-first (bounded by the
    date-range key condition), applies the optional equality filters + per-execution visibility check,
    and returns a NextToken page (Rule 15).

    Both filters drop rows AFTER the query's `Limit` is spent, so one query rarely yields a full page for
    a narrow filter or a narrowly-scoped caller. The query is therefore WALKED — repeated from its own
    LastEvaluatedKey until the page is full or the index is exhausted — under two bounds
    (MAX_GLOBAL_LIST_QUERIES_PER_REQUEST and GLOBAL_LIST_WALK_BUDGET_SECONDS) plus the per-page entity
    budget. A page cut short by any of them says which in `warnings` and carries a continuation, so a
    short page is a stated bound rather than an apparent absence of executions. A full page is a best
    effort, never a guarantee: the enforceable promise is that a short page always says why and always
    carries a usable continuation."""
    filters = {
        "workflowId": (query_params.get("workflowId") or "").strip(),
        "workflowDatabaseId": (query_params.get("workflowDatabaseId") or "").strip(),
        "status": (query_params.get("status") or "").strip(),
        "triggerType": _stored_trigger_type(query_params.get("triggerType")),
        "groupId": (query_params.get("groupId") or "").strip(),
        "triggeredByUserId": (query_params.get("triggeredByUserId") or "").strip(),
    }
    include_system_valid, include_system_explicit = _parse_include_system(query_params)
    if not include_system_valid:
        return validation_error(body={"message": INCLUDE_SYSTEM_INVALID_MESSAGE}, event=event)
    # excludeStatus (validated by the route handler): rows of these statuses drop in the query's
    # FilterExpression, before the page is cut, so a page stays full and the cursor stays exact. Only
    # added to the filters when given, so a request without it builds the same query as before.
    excluded_statuses, _message = parse_list_status_filter(query_params)
    if excluded_statuses:
        filters["excludeStatus"] = excluded_statuses
    # Recency window (default 90 days) / custom range, applied as the GSI sort-key condition.
    filter_start_date = _resolve_filter_start_date(query_params)
    filter_end_date = _resolve_date_filter(query_params, "filterEndDate") or ""
    # pageSize/maxItems were normalized to valid ints by validate_pagination_info in the handler;
    # cap the page so a single request cannot drive the per-candidate authorization fan-out
    # (input-asset + output-asset reads + Casbin enforce per row) over an unbounded page.
    try:
        page_size = int(query_params.get("pageSize") or query_params.get("maxItems") or 50)
    except (TypeError, ValueError):
        page_size = 50
    page_size = min(max(1, page_size), MAX_GLOBAL_LIST_PAGE_SIZE)
    main_table = dynamodb.Table(workflow_execution_database_v2)

    # Key condition: the selected index's partition + executionStartDate range (newest-first below).
    # Every global-list index sorts on executionStartDate, so the date window is a key condition on all
    # three and a workflow or group scope reads only its own executions.
    list_index, partition_value, keyed_filters = _select_global_list_index(filters)
    key_cond = Key(list_index["partitionKey"]).eq(partition_value)
    if filter_start_date and filter_end_date:
        key_cond = key_cond & Key("executionStartDate").between(filter_start_date, filter_end_date)
    elif filter_start_date:
        key_cond = key_cond & Key("executionStartDate").gte(filter_start_date)
    elif filter_end_date:
        key_cond = key_cond & Key("executionStartDate").lte(filter_end_date)

    # Remaining equality filters (status/trigger/workflow/group/user) as a FilterExpression so unmatched
    # rows drop before the per-row visibility fan-out. The Python filter below stays as a safety net,
    # and still checks the keyed filters too.
    _filter_attr = {
        "workflowId": "workflowId", "workflowDatabaseId": "workflowDatabaseId",
        "status": "executionStatus", "triggerType": "triggerType",
        "groupId": "executionGroupId", "triggeredByUserId": "triggeredByUserId",
    }
    filter_expr = None
    for fkey, attr_name in _filter_attr.items():
        if filters.get(fkey) and fkey not in keyed_filters:
            cond = Attr(attr_name).eq(filters[fkey])
            filter_expr = cond if filter_expr is None else (filter_expr & cond)
    if excluded_statuses:
        cond = ~Attr("executionStatus").is_in(excluded_statuses)
        filter_expr = cond if filter_expr is None else (filter_expr & cond)
    query_kwargs = {
        "IndexName": list_index["IndexName"],
        "KeyConditionExpression": key_cond,
        "ScanIndexForward": False,  # newest first
        # DynamoDB applies Limit BEFORE the FilterExpression and before the visibility check, so a
        # query evaluates more rows than the page shows; the walk cuts the page at page_size visible
        # rows itself (see GLOBAL_LIST_QUERY_LIMIT).
        "Limit": GLOBAL_LIST_QUERY_LIMIT,
    }
    # The FilterExpression is attached once the page's enforcer exists (below): whether system runs
    # are hidden can depend on the scoped workflow, which is read through that enforcer's memo.
    starting_token = query_params.get("startingToken") or query_params.get("NextToken")
    if starting_token:
        # An opaque token (common.pagingToken): one not issued for this caller and request is
        # refused with 400 "Invalid pagination token" before anything is read.
        decoded = read_token(starting_token)
        if not isinstance(decoded, dict) or not decoded:
            return validation_error(body={"message": "startingToken is invalid."}, event=event)
        query_kwargs["ExclusiveStartKey"] = decoded

    # Dedup by workflowExecutionId (one main row per execution; guard defensively).
    items = []
    seen = set()
    # One CasbinEnforcer + a fresh per-request asset cache for the whole page: the visibility check
    # re-reads the same few assets and re-evaluates the same policy across many rows, so build the
    # enforcer once and memoize both the asset lookups and the decisions rather than repeating them per
    # row. The decision memo belongs to the enforcer built just below, so the page starts with an empty
    # one by construction; it is cleared here as well, so a decision cannot outlive the page even if a
    # future change hands this path a longer-lived enforcer. The entity budget is armed here (and only
    # here): it bounds the breadth of a PAGE, whereas the single-execution paths authorize one run and
    # must not be bounded by it.
    _asset_details_cache.clear()
    _authz_decision_cache.clear()
    _arm_authz_entity_budget()
    page_enforcer = CasbinEnforcer(claims_and_roles) if claims_and_roles.get("tokens") else None
    # System runs are hidden unless asked for, or unless the listing is scoped to one system workflow,
    # a system trigger value or an execution group
    # (_resolve_include_system). Hidden server-side as one more FilterExpression term on the walked
    # index — `attribute_not_exists(isSystem) OR isSystem <> true`, so a legacy row with no flag and any
    # row whose flag is not exactly true stay listed — and again by the Python safety net. A row the
    # FilterExpression drops never reaches the loop below, so it never moves last_row_key; it is
    # skipped all the same, because the cursor is either the last row the loop returned or the query's
    # LastEvaluatedKey, and DynamoDB has already read past the dropped rows in both cases. The
    # continuation semantics and the token format are unchanged.
    include_system = _resolve_include_system(
        include_system_explicit, page_enforcer,
        filters["workflowDatabaseId"], filters["workflowId"],
        trigger_type=filters["triggerType"], group_id=filters["groupId"])
    if not include_system:
        filters["excludeSystem"] = True
        system_cond = Attr("isSystem").not_exists() | Attr("isSystem").ne(True)
        filter_expr = system_cond if filter_expr is None else (filter_expr & system_cond)
    if filter_expr is not None:
        query_kwargs["FilterExpression"] = filter_expr
    # The key of the last row this page FULLY evaluated. Any stop that leaves unread rows in the current
    # query page resumes from it rather than from that query's LastEvaluatedKey, which points PAST the
    # rows the page never returned — so a withheld row is deferred to the next request rather than
    # skipped. It also covers the case where a bound stops a page mid-way through a query DynamoDB then
    # reports as exhausted, leaving no LastEvaluatedKey to continue from at all.
    last_row_key = None
    last_resp = None
    queries_issued = 0
    rows_examined = 0
    entity_bound_reached = False
    work_budget_reached = False
    # True when a stop left unevaluated rows behind in the query page currently being walked.
    stopped_mid_page = False
    deadline = time.monotonic() + GLOBAL_LIST_WALK_BUDGET_SECONDS
    try:
        while True:
            # `query_kwargs` is built ONCE above, so IndexName, the key condition, ScanIndexForward,
            # Limit and the equality FilterExpression ride on every query of the walk; only the
            # continuation key below changes.
            try:
                last_resp = main_table.query(**query_kwargs)
            except botocore.exceptions.ClientError as e:
                # A continuation token names the keys of the index it was minted on. Sent back with
                # filters that select another index, DynamoDB rejects it as an invalid start key; that
                # is the caller's token, not a server fault.
                if ("ExclusiveStartKey" in query_kwargs
                        and e.response.get("Error", {}).get("Code") == "ValidationException"):
                    return validation_error(
                        body={"message": "startingToken does not belong to this listing's filters."},
                        event=event)
                raise
            queries_issued += 1
            page_rows = last_resp.get("Items", [])
            for main_item in page_rows:
                # Checked per ROW, not per query: one row's authorization is a few round trips, one
                # query's is up to a hundred rows' worth, so the per-row check is what keeps the
                # overshoot past the budget bounded (see GLOBAL_LIST_WALK_BUDGET_SECONDS).
                if time.monotonic() > deadline:
                    work_budget_reached = True
                    stopped_mid_page = True
                    break
                # The page is full. Rows left in this query page are unread, so the continuation is the
                # last row evaluated rather than the query's own LastEvaluatedKey, which points past them.
                # A page that fills on the query's final row leaves nothing unread and falls through to
                # the query-boundary check, so the query's own continuation (or its absence, at the end
                # of the index) stands.
                if len(items) >= page_size:
                    stopped_mid_page = True
                    break
                execution_id = main_item.get("workflowExecutionId", "")
                if not execution_id or execution_id in seen:
                    continue
                seen.add(execution_id)
                row_key = _global_list_row_key(main_item, list_index)
                rows_examined += 1
                if _global_list_matches_filters(main_item, filters):
                    # AT MOST one configuration read per execution, shared by the visibility check (which
                    # authorizes on the metadata sources and the output asset, both recorded there) and
                    # the row projection (which reports the output target). Memoized and lazy: a row the
                    # caller cannot see at all never reaches the read — eagerly reading here would charge
                    # a lookup for every candidate the visibility filter then discards, which for a
                    # narrowly-scoped role is most of the page.
                    cached_config_row = {}

                    def _config_row(execution_id=execution_id, cache=cached_config_row):
                        if "item" not in cache:
                            cache["item"] = get_workflow_execution_configuration_row(execution_id)
                        return cache["item"]

                    visible = _execution_visible_to_caller(
                        execution_id, main_item, page_enforcer, config_row_loader=_config_row)
                    if _authz_entity_budget_exceeded():
                        # This row was WITHHELD by the breadth bound rather than decided, and the bound
                        # never resets within a request, so every later row needing a new asset would be
                        # withheld too. Stop here WITHOUT advancing the cursor past this row, so the next
                        # request re-evaluates it against a fresh budget.
                        entity_bound_reached = True
                        stopped_mid_page = True
                        break
                    if visible:
                        items.append(_global_list_row(main_item, _config_row()))
                # Only a row that was fully evaluated advances the cursor.
                last_row_key = row_key
            if entity_bound_reached or work_budget_reached or stopped_mid_page:
                break
            # Full exactly on the last row of this query: the query's own continuation applies.
            if len(items) >= page_size:
                break
            if "LastEvaluatedKey" not in last_resp:
                break  # index exhausted: the genuine end of the list
            if page_enforcer is None:
                # No authenticated identity, so no row can ever pass. Unreachable through the API (the
                # Tier-1 check denies first), but the walk must not spin to the query cap.
                break
            if (queries_issued >= MAX_GLOBAL_LIST_QUERIES_PER_REQUEST
                    or time.monotonic() > deadline):
                work_budget_reached = True
                break
            query_kwargs["ExclusiveStartKey"] = last_resp["LastEvaluatedKey"]
    finally:
        # The budget bounds a list page only; leaving it armed would bound a single-execution
        # authorization later in the same invocation.
        _disarm_authz_entity_budget()
    logger.info(f"Global execution list: queries={queries_issued} rowsExamined={rows_examined} "
                f"items={len(items)} entityBound={entity_bound_reached} "
                f"workBudget={work_budget_reached}")

    # Echo the applied recency window so the caller can show the active range (matches the per-asset
    # list's filterStartDate echo). filterEndDate is included only when the caller set one.
    # includeSystem echoes whether this page included system runs, so a caller that left it unset can
    # show the default the server applied (true for a listing scoped to one system workflow).
    result = {"Items": items, "filterStartDate": filter_start_date, "includeSystem": include_system}
    if filter_end_date:
        result["filterEndDate"] = filter_end_date
    # A stop that left rows unread in the current query page resumes from the last row FULLY evaluated,
    # never from that query's LastEvaluatedKey, which points past them — that is what makes a withheld row
    # deferred rather than skipped, and it is also the only continuation available when a bound stops a
    # page part-way through a query DynamoDB reports as exhausted. A malformed row yields no synthesized
    # key, so such a page falls back to the server key (continuable, though it can then skip the
    # unevaluated rows) and, failing that, offers no token at all. A walk that consumed its query pages to
    # the end simply continues from the last query's own continuation.
    if stopped_mid_page:
        next_key = last_row_key or (last_resp or {}).get("LastEvaluatedKey")
    else:
        next_key = (last_resp or {}).get("LastEvaluatedKey")
    if next_key is not None:
        result["NextToken"] = issue_token(next_key)
    # Every reason this page may be shorter than pageSize, APPENDED in order — the entity bound first,
    # because it is the pre-existing message and callers index it. Overwriting instead of appending would
    # silently drop one bound's explanation.
    warnings = []
    if entity_bound_reached:
        # The page reached the distinct-entity bound, so rows whose assets it did not resolve were
        # withheld rather than admitted unchecked. Named so a short page is a stated bound, not an
        # apparent absence of executions. The advice matches what the response actually offers: a token
        # is present whenever the walk can continue, and its absence means this really is the end.
        continuation = ("continue with NextToken to see the rest"
                        if "NextToken" in result else
                        "read them by narrowing to fewer executions per page")
        warnings.append(
            f"This page reached the limit of {MAX_AUTHZ_ENTITIES_RESOLVED_PER_PAGE} distinct assets "
            f"resolved for permission checks, so some executions were not evaluated and are not "
            f"listed. Narrow the filters or {continuation}.")
    if work_budget_reached:
        # The walk spent its per-request budget before filling the page. Deliberately states no
        # entity-count constant, so a caller (or a test) matching on the distinct-asset limit cannot be
        # satisfied by this message instead.
        continuation = ("continue with NextToken to see the rest"
                        if "NextToken" in result else
                        "read them by narrowing the date range")
        warnings.append(
            f"This page stopped at its per-request work budget after reading {queries_issued} pages of "
            f"the execution index, so executions that match may not be listed. Narrow the filters or "
            f"{continuation}.")
    if warnings:
        result["warnings"] = warnings
    return success(body={"message": result})


# ---------------------------------------------------------------------------
# Re-run
# ---------------------------------------------------------------------------

def _to_asset_relative_key(full_key, asset_root_s3_key):
    """Convert a stored FULL asset-bucket key (assetRootS3Key + relative) back to the asset-relative
    key the execute request expects (leading '/'; '/' = whole asset). A key the asset root holds
    becomes its path in the asset (common.assetLocations.relative_path_in), the path the execute
    request reads back to that same key: a single-file asset's own previews and the companion entries
    named like its file included. The root itself ('/assetId/', or a single file's object) collapses
    back to '/'."""
    body = (full_key or "").lstrip("/")
    root = normalize_location(asset_root_s3_key)
    if root:
        if body == root or body == root.rstrip("/") or body == root.rstrip("/") + "/":
            return "/"
        path = relative_path_in(root, body)
        if path is not None:
            return path
    return "/" + body


def _reconstruct_execute_request(execution_id, main_item, config_row):
    """Rebuild the asset-less execute request body from an execution's stored records.

    inputFiles come from the workflow-input rows (databaseId/assetId/relativeFileKey); the output
    target and the metadata-source selection from the configuration row; per-pipeline template
    parameters from each pipeline's input-configuration snapshot (templateId + templateTags +
    customTemplateOverrideUsed). The output is the V2 execute body shape (see
    models.executions.ExecuteWorkflowRequestV2Model)."""
    input_files = []
    # A version the original caller named (versionPinned) is read again; a file selected without a
    # version takes its current version. A row recorded before versionPinned existed reads as not
    # pinned, so it re-runs on the current version as it always has.
    for row in _query_all(workflow_execution_inputs_table, Key("workflowExecutionId").eq(execution_id)):
        # inputAssetFileKey is the normalized FULL asset-bucket key (assetRootS3Key + relative);
        # relativeFileKey must be asset-relative, so strip the stored asset root before re-emitting.
        full_key = row.get("inputAssetFileKey", "/")
        asset_root = row.get("assetRootS3Key", "") or ""
        entry = {
            "databaseId": row.get("databaseId", ""),
            "assetId": row.get("assetId", ""),
            "relativeFileKey": _to_asset_relative_key(full_key, asset_root),
        }
        if row.get("versionPinned") is True and row.get("versionId"):
            entry["versionId"] = row["versionId"]
        input_files.append(entry)

    pipeline_execution_parameters = {}
    for prow in get_pipeline_execution_rows(execution_id):
        pexec_id = prow.get("pipelineExecutionId", "")
        pipeline_id = prow.get("pipelineId", "")
        if not pexec_id or not pipeline_id:
            continue
        cfg_rows = _query_all(pipeline_execution_input_configuration_table,
                              Key("pipelineExecutionId").eq(pexec_id))
        cfg = cfg_rows[0] if cfg_rows else {}
        params = {}
        if cfg.get("templateId"):
            params["templateId"] = cfg.get("templateId")
        # The tag values are the caller's own input, so a list trimmed at capture cannot be
        # re-resolved from anywhere — not even from the template, unlike a truncated override body.
        # Checked before the truthiness test below so a list trimmed all the way to empty fails here
        # rather than replaying as no tags at all.
        if cfg.get("templateTagsTruncated"):
            raise VAMSGeneralErrorResponse(
                "This execution's template tag values were too large to store in full, so the run "
                "cannot be reproduced exactly. Start a new execution with the tag values instead of "
                "re-running.")
        if cfg.get("templateTags"):
            params["templateTags"] = cfg.get("templateTags")
        # A template-less override run has no templateId; re-run needs the raw override body, which
        # is snapshotted (inline) on the config record. When that body was truncated at capture, it
        # cannot be faithfully reproduced: rather than silently launching a divergent run (a
        # template-less pipeline would fall through to an empty config), fail the re-run explicitly.
        if cfg.get("customTemplateOverrideUsed") and cfg.get("customTemplateOverride"):
            if cfg.get("customTemplateOverrideTruncated") and not cfg.get("templateId"):
                raise VAMSGeneralErrorResponse(
                    "This execution's custom configuration was too large to store in full, so the "
                    "run cannot be reproduced exactly. Start a new execution with the configuration "
                    "instead of re-running.")
            if not cfg.get("customTemplateOverrideTruncated"):
                params["customTemplateOverride"] = cfg.get("customTemplateOverride")
        if params:
            pipeline_execution_parameters[pipeline_id] = params

    # A SKIPPED record never ran, so it has no pipeline rows to read the parameters from: its
    # configuration row carries the template parameters the refused trigger launch named, and a re-run
    # replays those rather than falling back to the workflow's defaults.
    if er.is_skip_record(main_item) and not pipeline_execution_parameters:
        stored = config_row.get("pipelineExecutionParameters") or {}
        if isinstance(stored, dict):
            pipeline_execution_parameters = {
                str(pipeline_id): dict(params) for pipeline_id, params in stored.items()
                if isinstance(params, dict)}

    # The metadata sources travel in their own fields, never as inputFiles: they are entities, not
    # files, so re-emitting them as inputFiles would fail an arity-'none' workflow's own no-input-files
    # rule. They are recorded on the configuration row only (there is no workflow-input row for a
    # metadata source), and a row written before they existed yields empty values. The database field
    # replays the caller's NAMED selection (inputMetadataDatabaseId) rather than the captured set: a run
    # with input files derives its databases from those files, so the re-run derives the same ones from
    # the same inputFiles, and naming them here would instead be read as an arity-'none' selection.
    #
    # The source assets are the caller's own selection, so a list trimmed at capture cannot be
    # re-resolved from anywhere. Checked before the list is read so a list trimmed all the way to
    # empty fails here rather than replaying as no metadata sources at all.
    if config_row.get("metadataSourceAssetsTruncated"):
        raise VAMSGeneralErrorResponse(
            "This execution's metadata source asset list was too large to store in full, so the run "
            "cannot be reproduced exactly. Start a new execution with the metadata source assets "
            "instead of re-running.")
    _metadata_source_databases, metadata_source_assets = _metadata_source_entities(config_row)
    body = {
        "inputFiles": input_files,
        "metadataSourceDatabaseId": config_row.get("inputMetadataDatabaseId", "") or "",
        "metadataSourceAssets": [{"databaseId": database_id, "assetId": asset_id}
                                 for database_id, asset_id in metadata_source_assets],
        "outputAssetId": config_row.get("outputAssetId", ""),
        "outputDatabaseId": config_row.get("outputDatabaseId", ""),
        "pipelineExecutionParameters": pipeline_execution_parameters,
        "triggerType": "manual",
    }
    # Preserve the original run's output base path extension so a re-run writes to the same layout.
    # ALWAYS send it when the configuration row has one, including "/" (asset root): omitting the field
    # means "inherit the workflow's default", so a run recorded at the asset root would silently adopt a
    # default added to the workflow after that run — writing somewhere the original never did. The
    # stored value is the RESOLVED one, so a re-run reproduces the original folder rather than
    # re-resolving per-run tags; that is what "same layout" means for a re-run.
    if "outputFileBaseExecutionPathExtension" in config_row:
        body["outputFileBaseExecutionPathExtension"] = (
            config_row.get("outputFileBaseExecutionPathExtension") or "/")
    return body


def _skip_record_rerun_refusal(main_item, input_files):
    """The 400 message for re-running a SKIPPED record whose files a single-file workflow cannot take
    in one execution, else "".

    A skip record collects the files of every launch it refused: repeated uploads into one asset land
    on one `asset` or `deployment` record. Each of those launches carried one file, but a re-run
    replays the record as one execution, which a workflow taking one input file per execution
    (inputFileArity 'one', the default) refuses with its generic file-count message. Refusing up front
    names the cause instead. Only the workflow's own arity is read: a first step whose template sets
    'one' under a 'multi' workflow still gets the execute route's message naming that step. A record
    whose workflow cannot be read is left to the execute route, which answers for it."""
    if not er.is_skip_record(main_item) or len(input_files) < 2:
        return ""
    workflow = get_workflow_definition(main_item.get("workflowDatabaseId", ""),
                                       main_item.get("workflowId", ""))
    if not workflow or validation_rules._arity(workflow.get("systemConfig") or {}) != "one":
        return ""
    return (f"This skipped record holds {len(input_files)} input files, but its workflow takes one "
            "input file per execution, so the record cannot be re-run as one execution. Run the "
            "workflow on the files one at a time.")


def rerun_execution(event, execution_id, request_model):
    """Reconstruct the execute request from the stored records and launch a NEW execution via the
    asset-less V2 execute handler (lambda cross-call). Re-validation of the caller's permissions on
    every referenced asset/workflow/pipeline happens inside the execute handler itself, so this only
    resolves the original execution + reconstructs the body. Returns the new execution response."""
    main_item = get_execution_main_row(execution_id)
    if not main_item:
        return validation_error(status_code=404, body={"message": "Execution not found"}, event=event)

    # The caller must be able to see the original execution (workflow GET + GET on every asset it read
    # and on the asset it wrote to).
    if not _execution_visible_to_caller(execution_id, main_item):
        logger.info(f"Re-run not authorized for execution {execution_id}")
        return authorization_error()

    # A system-pipeline run is launched by the feature that owns it, with a server-only context the
    # stored records do not replay; re-running it as an ordinary run would execute it outside that
    # feature. Checked after the visibility check, so the refusal reveals nothing to a caller who
    # cannot see the execution.
    if sp.is_system_trigger(main_item.get("triggerType")):
        logger.info(f"Re-run refused for system execution {execution_id}")
        return validation_error(body={"message": sp.SYSTEM_RERUN_REFUSED_MESSAGE}, event=event)

    workflow_database_id = main_item.get("workflowDatabaseId", "")
    workflow_id = main_item.get("workflowId", "")
    execute_path = f"/workflows/{workflow_database_id}/{workflow_id}/execute"
    # A re-run launches a new execution, so the caller must hold Tier-1 on the execute route too.
    # The delegated invoke is a lambdaCrossCall, which enforceAPI auto-approves, so the route check
    # runs here against the caller's own constraints.
    if not _enforce_api_route(event, execute_path, "POST"):
        logger.info(f"Re-run denied: caller lacks API access to the execute route for "
                    f"{workflow_database_id}:{workflow_id}")
        return authorization_error()

    if not execute_workflow_v2_function:
        logger.error("EXECUTE_WORKFLOW_V2_LAMBDA_FUNCTION_NAME not configured; cannot re-run")
        return general_error(body={"message": "Re-run is not available in this deployment."}, event=event)

    config_row = get_workflow_execution_configuration_row(execution_id)
    body = _reconstruct_execute_request(execution_id, main_item, config_row)
    # Checked after the visibility and route checks, so the refusal reveals nothing to a caller who
    # may not see the record or launch its workflow.
    refusal = _skip_record_rerun_refusal(main_item, body["inputFiles"])
    if refusal:
        logger.info(f"Re-run refused for skip record {execution_id}: more files than one execution "
                    f"of its workflow takes")
        return validation_error(body={"message": refusal}, event=event)
    if request_model.executionGroupId:
        body["executionGroupId"] = request_model.executionGroupId

    # Invoke the V2 execute handler as the CALLING user (propagate identity so its two-tier auth runs
    # against the caller, not a system principal). Build the execute handler's event shape.
    username = claims_and_roles["tokens"][0] if claims_and_roles.get("tokens") else SYSTEM_USER_ID
    invoke_event = {
        "requestContext": {
            "http": {"method": "POST", "path": execute_path},
            "authorizer": event.get("requestContext", {}).get("authorizer"),
        },
        "pathParameters": {"workflowDatabaseId": workflow_database_id, "workflowId": workflow_id},
        "queryStringParameters": {},
        # Stored template-tag values are DynamoDB numerics, so the delegated body needs the same
        # Decimal-aware encoder the response path uses.
        "body": json.dumps(body, default=_json_default),
        # Propagate the caller's REAL MFA state so the delegated execute handler does not activate
        # MFA-gated roles for a non-MFA session (a re-run must not exceed a direct execute's rights).
        "lambdaCrossCall": {"userName": username,
                            "mfaEnabled": bool(claims_and_roles.get("mfaEnabled", False))},
    }
    response = lambda_client.invoke(
        FunctionName=execute_workflow_v2_function,
        InvocationType="RequestResponse",
        Payload=json.dumps(invoke_event).encode("utf-8"))
    payload = response.get("Payload")
    if payload:
        inner = json.loads(payload.read().decode("utf-8"))
        status_code = inner.get("statusCode", 500)
        inner_body = json.loads(inner["body"]) if inner.get("body") else {}
        if status_code == 200:
            # AUDIT LOG: re-run. The delegated invoke audits the new execution's own launch, but that
            # entry cannot say the run was a RE-run of an earlier one, so the provenance is recorded
            # here: which execution was replayed, and which new execution it produced.
            log_actions(event, "workflowExecutionRerun", {
                "sourceExecutionId": execution_id,
                "workflowId": main_item.get('workflowId', ''),
                "workflowDatabaseId": main_item.get('workflowDatabaseId', ''),
                "newExecutionId": (inner_body.get("message") or {}).get("executionId", "")
                if isinstance(inner_body.get("message"), dict) else "",
                "operation": "rerun",
            })
            return success(body=inner_body)
        return validation_error(status_code=status_code, body=inner_body, event=event)
    return internal_error(event=event)


# ---------------------------------------------------------------------------
# Permanent delete (DynamoDB rows only)
# ---------------------------------------------------------------------------

def _delete_all_rows(table_name, key_condition, key_attrs):
    """Delete every row matching key_condition from a table. key_attrs is the ordered (PK, SK) attr
    name list used to build each delete Key. Paginates the query and deletes through a batch_writer
    (batches of 25 with auto-retry) rather than one delete_item per row, so an output-heavy execution
    with many sub-rows deletes in far fewer round-trips."""
    table = dynamodb.Table(table_name)
    with table.batch_writer() as batch:
        for row in _query_all(table_name, key_condition):
            batch.delete_item(Key={attr: row[attr] for attr in key_attrs if attr in row})


def permanent_delete_execution(event, execution_id):
    """Permanently delete an execution's DynamoDB rows across all sub-tables (admin-gated at the
    route/permission level; not-in-progress guarded here). Does NOT touch Step Functions history.

    Removes: main row, workflow inputs, workflow configuration, output index, the end-state step's
    ingest ledger, and — per pipeline — the PipelineExecutions row plus its input/output/log/config
    sub-rows."""
    main_item = get_execution_main_row(execution_id)
    if not main_item:
        return validation_error(status_code=404, body={"message": "Execution not found"}, event=event)

    # The configuration row carries both the metadata sources the authorization pass checks and the
    # output-target ids the index cleanup below needs, and it is deleted at the end, so read it once
    # here (re-reading a deleted row would return {}).
    config_row = get_workflow_execution_configuration_row(execution_id)

    # Authorize like an abort (workflow GET + POST on every asset the run read and on the asset it wrote
    # to — a destructive op).
    allowed, reason = authorize_abort(execution_id, main_item, config_row=config_row)
    if not allowed:
        logger.info(f"Permanent delete not authorized for execution {execution_id}: {reason}")
        return authorization_error()

    # Guard: the execution must not be in progress (reconcile against SFN when not yet terminal).
    status = main_item.get("executionStatus", "")
    if (not main_item.get("executionStopDate") and status not in TERMINAL_STATUSES
            and main_item.get("executionPhase") == loc.EXECUTION_PHASE_INGESTING_OUTPUTS):
        # Its outputs are still being copied into the asset, whatever its state machine reports.
        return validation_error(body={
            "message": "Execution is in progress; abort it before permanent delete."}, event=event)
    if not main_item.get("executionStopDate") and status == eqm.EXECUTION_STATUS_QUEUED:
        # Waiting in the workflow execution queue: it has no state machine yet, but it holds its queued row,
        # its concurrency locks and a share of the queue counter, which only an abort gives back.
        return validation_error(body={
            "message": "Execution is in progress; abort it before permanent delete."}, event=event)
    if not main_item.get("executionStopDate") and status not in TERMINAL_STATUSES:
        arn = main_item.get("workflow_execution_arn", "")
        if arn:
            try:
                described = sfn.describe_execution(executionArn=arn)
                if not described.get("stopDate"):
                    return validation_error(body={
                        "message": "Execution is in progress; abort it before permanent delete."},
                        event=event)
            except botocore.exceptions.ClientError as e:
                # A Step Functions execution whose history has expired (or was deleted) can no longer
                # be running, so a stale non-terminal row is still deletable.
                error_code = e.response.get('Error', {}).get('Code', '')
                if error_code != 'ExecutionDoesNotExist':
                    # A failed lookup (throttling, a denied DescribeExecution) is a service fault, not a
                    # caller error, and the 400 below logs at WARNING, so this line is the ERROR.
                    logger.error(f"Could not confirm execution terminal state for {execution_id} "
                                 f"(error code {error_code or 'unknown'}; continuing to guard): {e}")
                    return validation_error(body={
                        "message": "Execution is in progress; abort it before permanent delete."},
                        event=event)
                logger.info(f"Step Functions execution no longer exists for {execution_id}; "
                            "treating the row as not in progress")
            except Exception as e:
                logger.exception(f"Could not confirm execution terminal state for {execution_id} "
                                 f"(continuing to guard): {e}")
                return validation_error(body={
                    "message": "Execution is in progress; abort it before permanent delete."}, event=event)

    # Per-pipeline sub-rows.
    for prow in get_pipeline_execution_rows(execution_id):
        pexec_id = prow.get("pipelineExecutionId", "")
        if not pexec_id:
            continue
        _delete_all_rows(pipeline_execution_input_configuration_table,
                         Key("pipelineExecutionId").eq(pexec_id),
                         ["pipelineExecutionId", "recordType"])
        _delete_all_rows(pipeline_execution_input_metadata_table,
                         Key("pipelineExecutionId").eq(pexec_id),
                         ["pipelineExecutionId", "databaseId:assetId:filePath"])
        _delete_all_rows(pipeline_execution_input_files_table,
                         Key("pipelineExecutionId").eq(pexec_id),
                         ["pipelineExecutionId", "databaseId:assetId:inputAssetFileKey"])
        _delete_all_rows(pipeline_execution_output_files_table,
                         Key("pipelineExecutionId").eq(pexec_id),
                         ["pipelineExecutionId", "fileType:relativeFilePath"])
        _delete_all_rows(pipeline_execution_output_metadata_table,
                         Key("pipelineExecutionId").eq(pexec_id),
                         ["pipelineExecutionId", "targetFilePath:metadataKey"])
        _delete_all_rows(pipeline_execution_output_results_table,
                         Key("pipelineExecutionId").eq(pexec_id),
                         ["pipelineExecutionId", "relativeFilePath"])
        _delete_all_rows(pipeline_execution_logs_table,
                         Key("pipelineExecutionId").eq(pexec_id),
                         ["pipelineExecutionId", "logType"])
        dynamodb.Table(pipeline_executions_table).delete_item(
            Key={"pipelineExecutionId": pexec_id, "workflowExecutionId": execution_id})

    # Workflow-level rows. The end-state step's ingest ledger is output-files rows under the run's own
    # partition (common.workflows.executionOutputs.ingest_ledger_partition).
    _delete_all_rows(pipeline_execution_output_files_table,
                     Key("pipelineExecutionId").eq(eo.ingest_ledger_partition(execution_id)),
                     ["pipelineExecutionId", "fileType:relativeFilePath"])
    _delete_all_rows(workflow_execution_inputs_table,
                     Key("workflowExecutionId").eq(execution_id),
                     ["workflowExecutionId", "databaseId:assetId:inputAssetFileKey"])
    dynamodb.Table(workflow_execution_configuration_table).delete_item(
        Key={"workflowExecutionId": execution_id, "recordType": "configuration"})

    # The output-asset relationship lives on the configuration row deleted just above (it carries the
    # output target and the composite key backing WorkflowExecConfigByOutputAssetGSI), so deleting that
    # row also removes the execution from the by-output-asset index.

    # Main row (query for the SK, then delete).
    dynamodb.Table(workflow_execution_database_v2).delete_item(
        Key={"workflowExecutionId": execution_id,
             "workflowDatabaseId:workflowId": main_item.get("workflowDatabaseId:workflowId", "")})

    logger.info(f"Permanently deleted execution records for {execution_id}")
    # AUDIT LOG: permanent delete — admin-only and irreversible, the highest-value audit event of the
    # execution surface: after this the execution's own records no longer evidence what happened.
    log_actions(event, "workflowExecutionPermanentDelete", {
        "executionId": execution_id,
        "workflowId": main_item.get('workflowId', ''),
        "workflowDatabaseId": main_item.get('workflowDatabaseId', ''),
        "operation": "permanentDelete",
    })
    return success(body={"message": "Execution records permanently deleted"})


# ---------------------------------------------------------------------------
# Abort-by-group
# ---------------------------------------------------------------------------

def _active_execution_filter():
    """DynamoDB filter for a main row that has not finished: its status is not terminal, and its stop date
    is blank. The status is the field every writer sets; a launched row (RUNNING or QUEUED) is written
    with ``executionStopDate`` as the EMPTY STRING, so the attribute exists and ``attribute_not_exists``
    alone would match no active row. A missing, null or empty stop date all count as not stopped; a real
    timestamp counts as stopped. Matches the in-memory test used for each row (``not stop date and status
    not in TERMINAL_STATUSES``)."""
    stop_blank = (Attr("executionStopDate").not_exists()
                  | Attr("executionStopDate").eq("")
                  | Attr("executionStopDate").attribute_type("NULL"))
    return ~Attr("executionStatus").is_in(list(TERMINAL_STATUSES)) & stop_blank


def _executions_in_group(group_id, counts=None):
    """Execution main rows in a group, via the sparse WorkflowExecutionsByGroupGSI (paginated).

    With ``counts`` (a dict), the query leaves out finished rows (a stop date, or a terminal status; see
    ``_active_execution_filter``) on the
    DynamoDB side and adds how many it left out to ``counts["terminal"]``, so a repeated group abort does
    not carry every row an earlier call finished back into the function. Without it, every row is returned."""
    main_table = dynamodb.Table(workflow_execution_database_v2)
    items = []
    kwargs = {
        "IndexName": "WorkflowExecutionsByGroupGSI",
        "KeyConditionExpression": Key("executionGroupId").eq(group_id),
        "ScanIndexForward": False,
    }
    if counts is not None:
        kwargs["FilterExpression"] = _active_execution_filter()
        counts.setdefault("terminal", 0)
    resp = main_table.query(**kwargs)
    while True:
        items.extend(resp.get("Items", []))
        if counts is not None:
            counts["terminal"] += max(0, int(resp.get("ScannedCount", 0)) - int(resp.get("Count", 0)))
        if "LastEvaluatedKey" not in resp:
            break
        kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]
        resp = main_table.query(**kwargs)
    return items


def abort_group(event, group_id):
    """Abort every active execution in a group. A group is enumerated via the ByGroupGSI (all members
    regardless of the caller's access), so authorization is checked FIRST on each member: members the
    caller cannot access are NOT reported by id (that would leak the existence/ids/count of other
    users' executions) — they are counted opaquely. Only authorized members appear in `results`.

    Each aborted member's `warnings` (prefixed with its execution id) and `notAbortable` entries
    (annotated with its `executionId`) are collected into top-level arrays of the same names, each
    present only when non-empty, so a group abort reports what it left running exactly as a single
    abort does."""
    started_at = time.monotonic()
    counts = {"terminal": 0}
    executions = _executions_in_group(group_id, counts=counts)
    if not executions and not counts.get("terminal"):
        return validation_error(status_code=404, body={"message": "No executions found for group"}, event=event)

    results = []
    already_terminal = int(counts.get("terminal") or 0)
    remaining = 0
    warnings = []
    not_abortable = []
    skipped_inaccessible = 0
    aborted_this_pass = 0
    attempted = 0  # members an abort was tried on; the per-request cap counts these, not only the aborted
    more_remaining = False
    for index, main_item in enumerate(executions):
        execution_id = main_item.get("workflowExecutionId", "")
        if not execution_id:
            continue
        # A finished member (SKIPPED included) is counted, never listed and never aborted: a repeated call
        # would otherwise list every member an earlier call finished again. The query already leaves most
        # out; this check covers a row that finished while the query read it.
        if main_item.get("executionStopDate") or main_item.get("executionStatus", "") in TERMINAL_STATUSES:
            already_terminal += 1
            continue
        # Authorize BEFORE anything else so an inaccessible member never surfaces its id/status.
        allowed, _reason = authorize_abort(execution_id, main_item)
        if not allowed:
            skipped_inaccessible += 1
            continue
        # Bound the number of (expensive, multi-round-trip) aborts per request. Once the cap is hit,
        # stop and signal moreRemaining so the caller re-invokes to continue — rather than risk a
        # 15-min Lambda timeout mid-group with no way to resume.
        if (attempted >= MAX_GROUP_ABORT_PER_REQUEST
                or time.monotonic() - started_at >= GROUP_ABORT_TIME_BUDGET_SECONDS):
            more_remaining = True
            # Active members this call did not reach, counted as the query returned them (access not
            # checked), so the caller sees how far the group is from done.
            remaining = len(executions) - index
            break
        resp = abort_execution(event, execution_id)
        attempted += 1
        member_body = {}
        if resp.get("body"):
            try:
                member_body = json.loads(resp["body"])
            except (TypeError, ValueError):
                member_body = {}
        if resp.get("statusCode") != 200:
            # The member's abort failed: say so, with the reason it gave.
            entry = {"executionId": execution_id, "status": "error"}
            reason = member_body.get("message") if isinstance(member_body, dict) else None
            if isinstance(reason, str) and reason:
                entry["message"] = reason
            results.append(entry)
            continue
        warnings.extend(f"{execution_id}: {warning}" for warning in member_body.get("warnings", []))
        not_abortable.extend({"executionId": execution_id, **entry}
                             for entry in member_body.get("notAbortable", []) if isinstance(entry, dict))
        if member_body.get("aborted") is False:
            # Not running when the abort reached it (finished on its own, or promoted and finished): nothing
            # was aborted, so it is counted with the finished members and not listed.
            already_terminal += 1
            continue
        aborted_this_pass += 1
        results.append({"executionId": execution_id, "status": "aborted"})
    # `results` lists only the members this call acted on (aborted or error), so a repeated call answers
    # in bounded size; the counts say how the rest of the group stands.
    message = {"groupId": group_id, "results": results, "abortedThisCall": aborted_this_pass,
               "alreadyTerminalCount": already_terminal}
    if skipped_inaccessible:
        message["skippedInaccessibleCount"] = skipped_inaccessible
    if more_remaining:
        # More active, authorized members remain beyond this request's cap; re-invoke to continue.
        message["moreRemaining"] = True
        message["remainingCount"] = remaining
    # AUDIT LOG: group abort — one call stops many runs. Each member's own abort is audited by
    # abort_execution, so this entry records the GROUP action: how many this pass stopped, how many were
    # withheld for access, and whether more remain beyond the per-request cap.
    log_actions(event, "workflowExecutionGroupAbort", {
        "executionGroupId": group_id,
        "abortedCount": aborted_this_pass,
        "skippedInaccessibleCount": skipped_inaccessible,
        "moreRemaining": bool(more_remaining),
        "operation": "abortGroup",
    })
    body = {"message": message}
    if warnings:
        body["warnings"] = warnings
    if not_abortable:
        body["notAbortable"] = not_abortable
    return success(body=body)


# ---------------------------------------------------------------------------
# New route handlers
# ---------------------------------------------------------------------------

def handle_global_list_request(event):
    """GET /workflows/executions — global (asset-less), permission-filtered list."""
    query_params = event.get("queryStringParameters", {}) or {}
    # Coerce non-numeric/negative pageSize/maxItems to a valid default (mirrors the asset-scoped
    # list) so a bad value returns a graceful page rather than a 500.
    validate_pagination_info(query_params, 50)
    if not _enforce_api(event):
        return authorization_error()
    # excludeStatus: known statuses only, and never the one the status filter selects (fixed 400s).
    _excluded, message = parse_list_status_filter(query_params)
    if message:
        return validation_error(body={'message': message}, event=event)
    return get_global_executions(event, query_params)


QUEUE_STATUS_UNAVAILABLE_MESSAGE = "The workflow execution queue status is not available right now."


def handle_queue_status_request(event):
    """GET /workflows/executions/queue: the queue's aggregate figures per lane.

    Deny by default: the Tier-1 route check runs first and a denial is the generic 403 (the audited
    handler records it). The answer names no execution, workflow or asset, so there is no per-run Tier-2
    check and nothing to leak. Bounded cost: per lane one GetItem and one one-row Query. Advisory only:
    launches are decided by the queue itself, not by this answer. With the queue off, enabled is false and
    no figure is sent; a table read that fails answers a generic 503."""
    if not _enforce_api(event):
        return authorization_error()
    cfg = eqm.config_from_env()
    if not cfg.enabled:
        return success(body={'message': {'enabled': False, 'lanes': []}})
    try:
        table = dynamodb.Table(get_table_name(ResourceKeys.WORKFLOW_EXECUTION_QUEUE_STORAGE_TABLE))
        lanes = []
        for lane in eqm.LANES:
            summary = eqm.status_summary(table, lane)
            summary['maxInFlight'] = cfg.cap_for(lane) or 0
            summary['maxQueued'] = cfg.max_queued
            lanes.append(summary)
    except Exception as e:
        logger.warning(f"Could not read the workflow execution queue: {e}")
        return service_unavailable(body={'message': QUEUE_STATUS_UNAVAILABLE_MESSAGE}, event=event)
    return success(body={'message': {
        'enabled': True, 'fairness': cfg.fairness, 'maxQueueWaitHours': cfg.max_wait_hours, 'lanes': lanes}})


def handle_rerun_request(event):
    """POST /workflows/executions/{executionId}/rerun."""
    path_params = event.get("pathParameters", {}) or {}
    execution_id = path_params.get("executionId", "")
    (valid, message) = validate({"executionId": {"value": execution_id, "validator": "GUID"}})
    if not valid:
        return validation_error(body={"message": message}, event=event)
    if not _enforce_api(event):
        return authorization_error()
    body = {}
    if event.get("body"):
        try:
            body = json.loads(event["body"])
        except json.JSONDecodeError:
            return validation_error(body={"message": "Invalid JSON in request body"}, event=event)
    request_model = parse(body, model=RerunExecutionRequestModel)
    return rerun_execution(event, execution_id, request_model)


def handle_permanent_delete_request(event):
    """DELETE /workflows/executions/{executionId}/permanent."""
    path_params = event.get("pathParameters", {}) or {}
    execution_id = path_params.get("executionId", "")
    (valid, message) = validate({"executionId": {"value": execution_id, "validator": "GUID"}})
    if not valid:
        return validation_error(body={"message": message}, event=event)
    if not _enforce_api(event):
        return authorization_error()
    body = {}
    if event.get("body"):
        try:
            body = json.loads(event["body"])
        except json.JSONDecodeError:
            return validation_error(body={"message": "Invalid JSON in request body"}, event=event)
    # Confirmation guard (confirmDelete must be true).
    parse(body, model=PermanentDeleteRequestModel)
    return permanent_delete_execution(event, execution_id)


def _route_set_of(event):
    """The route set the request's route belongs to (see EXECUTION_SERVICE_ROUTES_ENV)."""
    http = (event.get("requestContext") or {}).get("http") or {}
    method, path = http.get("method"), http.get("path", "")
    if method == "DELETE" and API_WORKFLOW_EXECUTION_PERMANENT.matches(path):
        return ROUTE_SET_PERMANENT_DELETE
    if method == "GET" and any(route.matches(path) for route in (
            API_WORKFLOW_EXECUTION_DETAILS, API_WORKFLOW_EXECUTION_DETAILS_METADATA,
            API_WORKFLOW_EXECUTION_DETAILS_FILES, API_WORKFLOW_EXECUTION_DETAILS_RESULTS)):
        return ROUTE_SET_DETAILS
    if method == "GET" and API_WORKFLOW_EXECUTION_LOGS.matches(path):
        return ROUTE_SET_LOGS
    return ROUTE_SET_SERVICE


def _route_served_here(event):
    """Whether this function's EXECUTION_SERVICE_ROUTES set includes the request's route."""
    route_set = os.environ.get(EXECUTION_SERVICE_ROUTES_ENV, "")
    if not route_set:
        return True
    if route_set not in ROUTE_SETS:
        logger.error(f"Unknown {EXECUTION_SERVICE_ROUTES_ENV} value {route_set!r}; serving no route")
        return False
    return _route_set_of(event) == route_set


def _execution_read_parameters(query_parameters):
    """The query an execution read asked. The log search term (filterPattern) is text the caller typed,
    so it is recorded under the redacted searchText key."""
    parameters = dict(query_parameters or {})
    term = parameters.pop('filterPattern', None)
    return search_text_parameters(parameters, {'filterPattern': term})


def _log_execution_read(event, action, response):
    """Record a successful execution read (the path ids and query it asked, never what it returned)
    and hand the response back."""
    status = response.get('statusCode') if isinstance(response, dict) else getattr(response, 'statusCode', None)
    if status != 200:
        return response
    path_parameters = event.get('pathParameters') or {}
    held = _held_execution_ids(path_parameters.get('executionId')) if path_parameters.get('executionId') else {}
    log_action(event, action, database_id=path_parameters.get('databaseId') or held.get('database_id'),
               asset_id=path_parameters.get('assetId') or held.get('asset_id'),
               workflowId=path_parameters.get('workflowId'),
               executionId=path_parameters.get('executionId'),
               request_parameters=_execution_read_parameters(event.get('queryStringParameters')))
    return response


@audited_handler
def lambda_handler(event, context: LambdaContext) -> APIGatewayProxyResponseV2:
    """Lambda handler for the workflow execution service API.

    GET .../executions[/{workflowId}]              -> list an asset's workflow executions.
    GET /workflows/executions                       -> global (asset-less) permission-filtered list.
    GET /workflows/executions/{executionId}/details -> full execution detail/traceability.
    GET /workflows/executions/{executionId}/details/metadata -> one page of one metadata collection.
    GET /workflows/executions/{executionId}/details/files -> one page of one file collection (input|output).
    GET /workflows/executions/{executionId}/details/results -> one page of the concatenated result text.
    GET /workflows/executions/{executionId}/logs    -> execution logs (truncated | full).
    POST /workflows/executions/{executionId}/rerun  -> re-run (new execution from stored records).
    DELETE /workflows/executions/{executionId}       -> abort a running execution (or ?groupId= group).
    DELETE /workflows/executions/{executionId}/permanent -> permanent delete of the DynamoDB rows."""
    global claims_and_roles
    # A Step Functions status change event is handled before the request log line: its detail carries
    # the execution's input and output, which this function must not log.
    if is_sfn_status_change_event(event):
        return handle_sfn_status_change(event)
    logger.info(f"Event: {event_log_summary(event)}")
    # Normalize the REST (v1) proxy event before the first requestContext.http /
    # queryStringParameters access (coerces null params to {} and injects the
    # v2-style http block the dispatch below reads).
    normalize_event(event)
    if not _route_served_here(event):
        return validation_error(status_code=404, body={"message": "Not Found"}, event=event)
    claims_and_roles = request_to_claims(event)
    bind_request(event, claims_and_roles)
    # Fresh per-request asset and decision caches: a warm container reuses module globals across
    # invocations, and every authorization path reads asset attributes through the asset memo, so a
    # carried-over row would decide the next request's ABAC check on stale attributes. The decision memo
    # is keyed per enforcer AND per caller identity, so it cannot answer this request with an earlier
    # one's decisions; it is cleared here too, as defense in depth against a future path that reuses an
    # enforcer. The entity budget starts disarmed; the list page arms it.
    _asset_details_cache.clear()
    _authz_decision_cache.clear()
    _state_machine_describe_cache.clear()
    _batch_job_describe_cache.clear()
    _deadline_job_cache.clear()
    _deadline_sessions_cache.clear()
    _sagemaker_describe_cache.clear()
    _held_execution_entities.clear()
    _disarm_authz_entity_budget()

    try:
        method = event['requestContext']['http']['method']
        path = event['requestContext']['http']['path']

        if method == 'GET':
            # Dispatch GETs by matching the master route templates (never hard-coded
            # path fragments) so the detail/log/global reads are routed before the asset list view.
            # The paged metadata sub-resource is matched before the details route it sits under: the
            # templates are exact-match so neither claims the other's path, but keeping the more
            # specific route first means a later template change cannot silently reroute it.
            if API_WORKFLOW_EXECUTION_DETAILS_METADATA.matches(path):
                return _log_execution_read(event, "workflowExecutionMetadataGet",
                                           handle_details_metadata_request(event))
            elif API_WORKFLOW_EXECUTION_DETAILS_FILES.matches(path):
                return _log_execution_read(event, "workflowExecutionFilesGet", handle_details_files_request(event))
            elif API_WORKFLOW_EXECUTION_DETAILS_RESULTS.matches(path):
                return _log_execution_read(event, "workflowExecutionResultsGet",
                                           handle_details_results_request(event))
            elif API_WORKFLOW_EXECUTION_DETAILS.matches(path):
                return _log_execution_read(event, "workflowExecutionGet", handle_details_request(event))
            elif API_WORKFLOW_EXECUTION_LOGS.matches(path):
                return _log_execution_read(event, "workflowExecutionLogsGet", handle_logs_request(event))
            elif API_WORKFLOW_EXECUTIONS_QUEUE.matches(path):
                return _log_execution_read(event, "workflowExecutionQueueGet", handle_queue_status_request(event))
            elif API_WORKFLOW_EXECUTIONS_GLOBAL.matches(path):
                return _log_execution_read(event, "workflowExecutionList", handle_global_list_request(event))
            else:
                return _log_execution_read(event, "workflowExecutionList", handle_get_request(event))
        elif method == 'POST':
            if API_WORKFLOW_EXECUTION_RERUN.matches(path):
                return handle_rerun_request(event)
            return validation_error(body={'message': "Method not allowed"}, event=event)
        elif method == 'DELETE':
            # Permanent delete is a distinct sub-resource; the bare execution DELETE is the abort
            # (which also accepts ?groupId= to abort a whole group).
            if API_WORKFLOW_EXECUTION_PERMANENT.matches(path):
                return handle_permanent_delete_request(event)
            query_params = event.get('queryStringParameters', {}) or {}
            group_id = (query_params.get('groupId') or '').strip()
            if group_id:
                if not _enforce_api(event):
                    return authorization_error()
                return abort_group(event, group_id)
            return handle_delete_request(event)
        else:
            return validation_error(body={'message': "Method not allowed"}, event=event)

    except ValidationError as v:
        logger.exception(f"Validation error: {v}")
        return validation_error(body={'message': _clean_validation_message(v)}, event=event)
    except VAMSGeneralErrorResponse as v:
        logger.exception(f"VAMS error: {v}")
        return general_error(body={'message': str(v)}, event=event)
    except botocore.exceptions.ClientError as err:
        if err.response['Error']['Code'] in ('LimitExceededException', 'ThrottlingException'):
            logger.exception("Throttling Error")
            return general_error(
                status_code=err.response['ResponseMetadata']['HTTPStatusCode'],
                body={'message': 'ThrottlingException: Too many requests within a given period.'},
                event=event
            )
        elif err.response['Error']['Code'] == 'ExecutionLimitExceeded':
            logger.exception("ExecutionLimitExceeded")
            return general_error(
                status_code=err.response['ResponseMetadata']['HTTPStatusCode'],
                body={'message': 'ExecutionLimitExceeded: Reached the maximum state machine execution limit of 1,000,000'},
                event=event
            )
        else:
            logger.exception(err)
            return internal_error(event=event)
    except Exception as e:
        logger.exception(e)
        return internal_error(event=event)
