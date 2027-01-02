# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Jobs service handler for VAMS API: the core Jobs framework's routes.

Routes (``common/apiRoutes.py`` ``JOB_ROUTES``):
  * ``GET /jobs``                 the caller's own jobs, newest first, paged
  * ``POST /jobs``                create a job of a registered kind (202)
  * ``GET /jobs/kinds``           the kinds the caller may use
  * ``GET /jobs/all-users``       one asset's jobs of every user, where the caller may read them
  * ``GET /jobs/{jobId}``         one of the caller's own jobs
  * ``POST /jobs/{jobId}/cancel`` stop one of the caller's own jobs
  * ``POST /jobs/{jobId}/outputs/{outputId}/url`` a short-lived link to one output of a job

The work is in ``common/jobs/service.py``; this module authenticates the route (Tier 1), builds the
caller's context, pages with sealed tokens and records the audit action. The routes are inert until
a kind registers (``common/jobKinds.py``, ``common/addonJobKinds.py``, ``custom/customJobKinds.py``).
"""

import json
from typing import Any, Dict, Optional, Tuple

import boto3
from botocore.config import Config
from aws_lambda_powertools.utilities.typing import LambdaContext

from common.apiRoutes import (
    API_JOB_BY_ID, API_JOB_CANCEL, API_JOB_OUTPUT_URL, API_JOBS, API_JOBS_ALL_USERS, API_JOBS_KINDS,
)
from common.jobs.createRoutes import job_create_routes
from common.jobs.kinds import JobContext
from common.jobs.registry import get_registry
from common.jobs.service import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE, JobError, JobService
from common.jobs.store import JobStore
from common.pagingToken import InvalidPagingTokenError, bind_request, issue_token, read_optional_token
from common.resourceNames import ResourceKeys, get_table_name
from customLogging.auditLogging import audited_handler, log_action
from customLogging.logger import safeLogger
from handlers.auth import request_to_claims
from handlers.authz import CasbinEnforcer
from models.common import (
    APIGatewayProxyResponseV2, VAMSGeneralErrorResponse, authorization_error, general_error,
    internal_error, success, validation_error,
)

retry_config = Config(retries={'max_attempts': 5, 'mode': 'adaptive'})
dynamodb = boto3.resource('dynamodb', config=retry_config)
logger = safeLogger(service_name="JobsService")

claims_and_roles = {}

try:
    jobs_table_name = get_table_name(ResourceKeys.JOBS_STORAGE_TABLE)
except Exception as e:
    logger.exception("Failed resolving resource names")
    raise e

# Merging the lanes here makes a malformed or repeated kind fail the Lambda at import (and the
# build, through the registry tests), never a request.
get_registry()

try:
    asset_table_name = get_table_name(ResourceKeys.ASSET_STORAGE_TABLE)
except Exception as e:
    logger.exception("Failed resolving resource names")
    raise e

asset_table = dynamodb.Table(asset_table_name)


def load_asset(database_id: str, asset_id: str) -> Optional[Dict[str, Any]]:
    """The live asset record (an archived asset is not in the live table), or None. The framework
    checks GET on it with the caller's enforcer for a job that has an asset."""
    return asset_table.get_item(Key={"databaseId": database_id, "assetId": asset_id}).get("Item")


try:
    database_table_name = get_table_name(ResourceKeys.DATABASE_STORAGE_TABLE)
except Exception as e:
    logger.exception("Failed resolving resource names")
    raise e

database_table = dynamodb.Table(database_table_name)


def load_database(database_id: str) -> Optional[Dict[str, Any]]:
    """The live database record (a deleted database is stored under another key), or None. The
    framework checks GET on it for a database-level job."""
    return database_table.get_item(Key={"databaseId": database_id}).get("Item")


store = JobStore(dynamodb.Table(jobs_table_name))
service = JobService(store, get_registry, asset_loader=load_asset, database_loader=load_database)

PAGING_PURPOSE = "jobs"


def _tier1(event: Dict[str, Any]) -> Optional[CasbinEnforcer]:
    """The enforcer when the caller may use this route, else None (empty tokens deny)."""
    if len(claims_and_roles.get("tokens", [])) > 0:
        enforcer = CasbinEnforcer(claims_and_roles)
        if enforcer.enforceAPI(event):
            return enforcer
    return None


def _error(error: JobError, event: Dict[str, Any]) -> APIGatewayProxyResponseV2:
    if error.status_code == 403:
        return authorization_error(event=event)
    body: Dict[str, Any] = {'message': error.message}
    if error.code:
        # A kind's refusal code (common/jobs/kinds.py ERROR_CODE_PATTERN), for clients that branch on it.
        body['code'] = error.code
    if error.retry_after_seconds:
        # A kind's retry hint, already bounded to 1-900 s and kept on a 429 or a 503 only.
        body['retryAfterSeconds'] = error.retry_after_seconds
    if error.details and error.status_code in (400, 404, 409, 429, 503):
        # A kind's refusal details (common/jobs/kinds.py bounded_details), beside the message and code.
        body['details'] = error.details
    if error.status_code == 400:
        return validation_error(body=body, event=event)
    response = general_error(status_code=error.status_code, body=body, event=event)
    if error.retry_after_seconds:
        response['headers']['Retry-After'] = str(error.retry_after_seconds)
    return response


def _page_size(params: Dict[str, Any]) -> int:
    for name in ("pageSize", "maxItems"):
        if params.get(name):
            try:
                return max(1, min(int(params[name]), MAX_PAGE_SIZE))
            except (TypeError, ValueError):
                raise JobError(400, "Invalid page size")
    return DEFAULT_PAGE_SIZE


def _page_response(event: Dict[str, Any], items, next_key) -> Dict[str, Any]:
    body: Dict[str, Any] = {"Items": items}
    if next_key:
        body["NextToken"] = issue_token(next_key, PAGING_PURPOSE)
    return body


def _json_body(event: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], Optional[APIGatewayProxyResponseV2]]:
    """The parsed JSON object of a create and None, or None and the 400 to answer."""
    body = event.get("body")
    if isinstance(body, str):
        try:
            body = json.loads(body)
        except (ValueError, RecursionError):
            # A deeply nested body raises RecursionError, not ValueError.
            return None, validation_error(body={'message': "Invalid request body"}, event=event)
    if not isinstance(body, dict):
        return None, validation_error(body={'message': "Request body is required"}, event=event)
    return body, None


def _create(event: Dict[str, Any], ctx: JobContext, kind_id: Any, params: Any) -> APIGatewayProxyResponseV2:
    job, kind, kind_detail = service.create_job_audited(ctx, kind_id, params)
    # The kind's audit detail (JobKind.audit_detail, bounded by the framework) goes in details; the
    # audit writer redacts and cuts each value.
    log_action(event, "jobCreate", jobId=job["jobId"], database_id=job.get("databaseId"),
               asset_id=job.get("assetId"),
               changes={"kind": kind.id, "params": job.get("params", {})},
               details=kind_detail or None)
    return success(status_code=202, body=job)


def _handle(event: Dict[str, Any], enforcer: CasbinEnforcer, ctx: JobContext, method: str, path: str
            ) -> APIGatewayProxyResponseV2:
    params = event.get("queryStringParameters") or {}
    path_params = event.get("pathParameters") or {}
    # Literal routes first: /jobs/kinds and /jobs/all-users are not job ids.
    if method == "GET" and API_JOBS_KINDS.matches(path):
        kinds = service.list_kinds(ctx)
        log_action(event, "jobKindList", item_count=len(kinds))
        return success(body={"Items": kinds})
    if method == "GET" and API_JOBS_ALL_USERS.matches(path):
        start = read_optional_token(params.get("startingToken"), PAGING_PURPOSE)
        items, key = service.list_all_users(
            ctx, _page_size(params), start, params.get("databaseId"), params.get("assetId"),
            kind=params.get("kind"), state=params.get("state"))
        log_action(event, "jobListAllUsers", database_id=params.get("databaseId"),
                   asset_id=params.get("assetId"), item_count=len(items))
        return success(body=_page_response(event, items, key))
    if method == "GET" and API_JOBS.matches(path):
        start = read_optional_token(params.get("startingToken"), PAGING_PURPOSE)
        items, key = service.list_jobs(
            ctx, _page_size(params), start, kind=params.get("kind"), state=params.get("state"),
            database_id=params.get("databaseId"), asset_id=params.get("assetId"))
        log_action(event, "jobList", item_count=len(items))
        return success(body=_page_response(event, items, key))
    if method == "POST" and API_JOBS.matches(path):
        body, refusal = _json_body(event)
        if refusal is not None:
            return refusal
        return _create(event, ctx, body.get("kind"), body.get("params"))
    if method == "POST":
        # A kind's own create route (common/jobs/createRoutes.py): the same create as POST /jobs, with the params put
        # together from the path and the body. Tier 1 was decided on this route's own path.
        for create_route in job_create_routes():
            if create_route.route.matches(path):
                body, refusal = _json_body(event)
                if refusal is not None:
                    return refusal
                return _create(event, ctx, create_route.kind_id, create_route.params(path_params, body))
    if method == "GET" and API_JOB_BY_ID.matches(path):
        job = service.get_job(ctx, path_params.get("jobId", ""))
        log_action(event, "jobGet", jobId=job["jobId"])
        return success(body=job)
    if method == "POST" and API_JOB_OUTPUT_URL.matches(path):
        link, audit_ids = service.output_url_audited(
            ctx, path_params.get("jobId", ""), path_params.get("outputId", ""))
        # The record names the job, its scope, its owner (a reader may fetch another user's output) and the
        # output, never the link; the owner and scope are not returned to the caller.
        log_action(event, "jobOutputUrl", jobId=link["jobId"], database_id=audit_ids.get("databaseId"),
                   asset_id=audit_ids.get("assetId"),
                   details={"outputId": link["outputId"], "ownerUserId": audit_ids.get("ownerUserId")})
        return success(body=link)
    if method == "POST" and API_JOB_CANCEL.matches(path):
        job, kind_detail = service.cancel_job_audited(ctx, path_params.get("jobId", ""))
        log_action(event, "jobCancel", jobId=job["jobId"], changes={"cancelRequested": True},
                   details=kind_detail or None)
        return success(body=job)
    return validation_error(body={'message': "Method not allowed"}, event=event)


@audited_handler
def lambda_handler(event, context: LambdaContext) -> APIGatewayProxyResponseV2:
    """Lambda handler for the Jobs APIs."""
    global claims_and_roles
    claims_and_roles = request_to_claims(event)

    try:
        method = event['requestContext']['http']['method']
        path = event['requestContext']['http']['path']

        # Tier 1: the route. An empty token list denies.
        enforcer = _tier1(event)
        if enforcer is None:
            return authorization_error()

        bind_request(event, claims_and_roles)
        # The claims go on the context only to build a create's LaunchContext (common/jobs/kinds.py).
        ctx = JobContext(user_id=claims_and_roles["tokens"][0], enforcer=enforcer, claims=claims_and_roles)
        return _handle(event, enforcer, ctx, method, path)

    except JobError as error:
        return _error(error, event)
    except InvalidPagingTokenError:
        return general_error(status_code=400, body={'message': "Invalid pagination token"}, event=event)
    except VAMSGeneralErrorResponse as v:
        return general_error(body={'message': str(v)}, event=event)
    except Exception:
        # The event, the params and any job content never reach the log.
        logger.exception("Internal error in the jobs service")
        return internal_error(event=event)
