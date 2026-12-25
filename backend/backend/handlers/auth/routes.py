# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Auth routes service handler for VAMS API.

Serves three endpoints:
  * ``POST /auth/routes`` -- checks a caller-supplied list of web routes
    against Casbin and returns the subset the user may access. This is the
    primary auth service the web frontend calls at login to filter pages and
    navigation, so it intentionally performs no Tier-1 (API-level) Casbin
    check on itself; each submitted route is still individually enforced.
  * ``GET /auth/routes/api`` -- returns the full list of VAMS API routes from
    the master route definitions (``common/apiRoutes.py``). Used by the web
    constraints editor to offer valid route values when authoring API
    constraints, and by the CLI.
  * ``GET /auth/routes/api/allowed`` -- returns the API routes (and the HTTP
    methods on each) that the requesting user is authorized to call, by
    feeding every route/method pair through the user's Casbin policy.

Both route checks evaluate many route/method pairs within one request, so the
authorization-denial audit records they produce are collected and written to
CloudWatch in batches (one event per denial) rather than one write per denial.
"""

import json
import os
import urllib.parse
from typing import NamedTuple, Optional

from aws_lambda_powertools.utilities.typing import LambdaContext
from aws_lambda_powertools.utilities.parser import parse, ValidationError
from common.apiRoutes import API_AUTH_ROUTES, API_AUTH_ROUTES_API, API_AUTH_ROUTES_API_ALLOWED, get_public_api_routes
from common.constants import get_constraint_fields_for_object_type
from common.resourceNames import ResourceKeys, get_log_group_name
from common.validators import validate
from customLogging import auditLogging
from handlers.auth import request_to_claims, CLAIMS_CHECK_FAILED
from common.auth.scopedListingChecks import (
    ARCHIVED_DATABASE_ID_SUFFIX, RECORD_ARCHIVED, RECORD_LIVE, RECORD_LIVE_AND_ARCHIVED, RECORD_UNKNOWN,
    SCOPED_BODY_DATABASE_CHECKS, SCOPED_TIER_TWO_CHECKS, WHEN_GLOBAL_DATABASE, WHEN_NOT_GLOBAL_DATABASE,
    WHEN_POLICY_HAS_ASSET_LINES, ScopedCheck,
)
from handlers.authz import CasbinEnforcer
from customLogging.logger import safeLogger
from customLogging.auditLogging import audited_handler
from models.common import (
    validation_error_message,
    APIGatewayProxyResponseV2, internal_error, success,
    validation_error, general_error, authorization_error,
    VAMSGeneralErrorResponse
)
from models.authRoutes import (
    CheckWebRoutesRequestModel, CheckWebRoutesResponseModel, AllowedWebRouteModel,
    GetApiRoutesResponseModel, ApiRouteModel,
    GetAllowedApiRoutesResponseModel, AllowedApiRouteModel,
    GetScopedAllowedApiRoutesResponseModel, AllowedApiRoutesScopeModel,
)

logger = safeLogger(service_name="Routes")

# Global variables for claims and roles
claims_and_roles = {}

# Path segment substituted for each ``{param}`` of a route template when the template is
# probed against a user's policy. ':' is outside the VAMS identifier character set, so the
# token cannot collide with a real resource id.
API_ROUTE_PROBE_SEGMENT = "vams:any"

# Optional query parameters of GET /auth/routes/api/allowed that evaluate the listing for one
# database, or one asset in it, instead of for any value of those path segments.
SCOPE_DATABASE_PARAM = "databaseId"
SCOPE_ASSET_PARAM = "assetId"

# CloudWatch PutLogEvents accepts at most 10,000 events and 1,048,576 bytes per call,
# counting 26 bytes of overhead per event, and rejects the whole batch past either limit.
AUDIT_BATCH_MAX_EVENTS = 10000
AUDIT_BATCH_MAX_BYTES = 1048576
AUDIT_EVENT_OVERHEAD_BYTES = 26

# The endpoints whose bulk checks _DenialAuditBatch records. Each denial record carries its
# endpoint as a fixed '[probe: ...]' segment straight after the record prefix; the server sets
# it and no request field can set or clear it. Handlers outside this module name their own:
# handlers/audit/auditLogService.py (PROBE_ENDPOINT_LOG_GROUPS, PROBE_ENDPOINT_START) and
# common/bucketRegistrations.py (PROBE_ENDPOINT_BUCKETS and the other bucket answers).
PROBE_ENDPOINT_WEB_ROUTES = "POST /auth/routes"
PROBE_ENDPOINT_ALLOWED_API_ROUTES = "GET /auth/routes/api/allowed"


def _use_local_mocks() -> bool:
    """True when local-mock mode is enabled (all route checks auto-approve).

    Local-mock mode belongs to the local development server (``localDev_api_server.py``),
    which serves the frontend without a deployment. It is refused wherever
    ``VAMS_RESOURCE_PARAM_PREFIX`` is set -- that is the SSM prefix a deployed handler
    resolves its resource names from, so its presence marks a real deployment and route
    checks are enforced there however the switch was set.
    """
    if os.environ.get('USE_LOCAL_MOCKS', '').lower() != 'true':
        return False
    if os.environ.get('VAMS_RESOURCE_PARAM_PREFIX'):
        logger.error(
            "USE_LOCAL_MOCKS is set alongside VAMS_RESOURCE_PARAM_PREFIX, which is only set on a "
            "deployment; local-mock mode stays disabled and route checks are enforced normally"
        )
        return False
    return True


class ListingScope(NamedTuple):
    """The database, and optionally the asset, a scoped route listing is evaluated for.

    ``database_id`` and ``asset_id`` are the validated query parameter values. They are used
    only as the values of the matching path segments and object fields of the caller's own
    checks; no record is read for them.
    """
    database_id: str
    asset_id: Optional[str] = None


class ListingScopeError(Exception):
    """An invalid ``databaseId`` / ``assetId`` on ``GET /auth/routes/api/allowed``; the message is
    the validator's and is returned with the 400."""


def _listing_scope(event) -> Optional[ListingScope]:
    """The scope a ``GET /auth/routes/api/allowed`` request asks for, or None for the full listing.

    ``databaseId`` alone scopes the listing to one database and may be ``GLOBAL`` (the database
    of the shipped pipelines and workflows). ``assetId`` scopes it to one asset and needs
    ``databaseId``, which is then validated as an asset route's database id (``GLOBAL`` holds no
    assets). Each value is validated with the validator the API applies to the same path
    parameter. Raises ``ListingScopeError`` with a message for the 400 response.
    """
    params = event.get('queryStringParameters') or {}
    database_id = params.get(SCOPE_DATABASE_PARAM)
    asset_id = params.get(SCOPE_ASSET_PARAM)
    if database_id is None and asset_id is None:
        return None
    if database_id is None:
        raise ListingScopeError(f"{SCOPE_ASSET_PARAM} requires {SCOPE_DATABASE_PARAM}")
    checks = {SCOPE_DATABASE_PARAM: {
        'value': database_id, 'validator': 'ID', 'allowGlobalKeyword': asset_id is None}}
    if asset_id is not None:
        checks[SCOPE_ASSET_PARAM] = {'value': asset_id, 'validator': 'ASSET_ID'}
    (valid, message) = validate(checks)
    if not valid:
        raise ListingScopeError(message)
    return ListingScope(database_id, asset_id)


# The characters a browser leaves as they are in a URL path, besides letters, digits and "-._~"
# (the WHATWG path percent-encode set as Chromium applies it). The web's apiClient sends an id this
# way: it builds the path with the raw id and lets the URL parser encode it.
_URL_PATH_SAFE = "!$&'()*+,:;=@[]"
# The characters encodeURIComponent leaves as they are, besides letters, digits and "-._~".
_URI_COMPONENT_SAFE = "!'()*"
# The routes whose {assetId} segment the web encodes with encodeURIComponent: the comment and zip
# download paths (APIService) and the viewers' stream URLs. Every other route carries the raw id.
_URI_COMPONENT_ASSET_ROUTES = (
    "/comments/database/{databaseId}/assets/{assetId}",
    "/database/{databaseId}/assets/{assetId}/download/zip",
    "/database/{databaseId}/assets/{assetId}/download/stream/",
    "/database/{databaseId}/assets/{assetId}/auxiliaryPreviewAssets/stream/",
)


def _scope_path_segment(value: str, path_template: str) -> str:
    """A scope id as it appears in the request path the API authorization check reads.

    That path is not percent-decoded (``enforceAPI`` reads it as the gateway passed it), so an
    id is written in the form the web sends it in on that route: encoded with
    ``encodeURIComponent`` on the routes in ``_URI_COMPONENT_ASSET_ROUTES``, and otherwise as a
    browser encodes a raw id in a URL path. A database id (``[-_a-zA-Z0-9]``) is the same either
    way. vamscli sends the id in the path form on every route, so on the comment, zip and stream
    routes a character ``encodeURIComponent`` encodes (a comma, for example) reaches the API
    differently from vamscli than from the web.
    """
    if path_template.startswith(_URI_COMPONENT_ASSET_ROUTES):
        return urllib.parse.quote(value, safe=_URI_COMPONENT_SAFE)
    return urllib.parse.quote(value, safe=_URL_PATH_SAFE)


def _route_probe_path(path_template: str, scope: Optional[ListingScope] = None) -> str:
    """Return the concrete request path a route template is probed with.

    ``{param}`` and ``{param+}`` segments are replaced with a single placeholder segment,
    so the ``route__path`` handed to Casbin has the shape of the concrete request path the
    API authorization check evaluates on a real call. With a scope, ``{databaseId}`` (and
    ``{assetId}`` when the scope names an asset) take the scope's ids instead.
    """
    if "{" not in path_template:
        return path_template
    segments = []
    for segment in path_template.split("/"):
        if not (segment.startswith("{") and segment.endswith("}")):
            segments.append(segment)
        elif scope is not None and segment == "{databaseId}":
            segments.append(_scope_path_segment(scope.database_id, path_template))
        elif scope is not None and scope.asset_id is not None and segment == "{assetId}":
            segments.append(_scope_path_segment(scope.asset_id, path_template))
        else:
            segments.append(API_ROUTE_PROBE_SEGMENT)
    return "/".join(segments)


class _ScopedRouteDecider:
    """Decides, for a scoped listing, each route whose template names the scope's database.

    A method is listed when Tier 1 allows the route's path with the scope's ids filled in AND every
    Tier 2 check the route's handler runs on the scoped object (``SCOPED_TIER_TWO_CHECKS``) allows
    an object built from the scope alone. No record is read, so a check is decided only when every
    policy line that can decide it reads no field but those the scope supplies (``databaseId``, and
    a field the handler fixes). When a check cannot be decided that way -- a rule on an asset's name,
    type or tags, or a check on an object a stored record names -- the route is listed only when
    both the scoped Tier 1 path check and the unscoped listing allow it: the scope never offers a
    method the unscoped listing withholds, and withdraws one on a check it cannot decide only when
    the scoped path check refuses it. A check that is decided and refused withdraws the method. Denials are recorded through the listing's batched probe audit.

    A route whose path names no database is decided here only for the methods
    ``SCOPED_BODY_DATABASE_CHECKS`` lists, whose handler takes the database from the request body: as a
    request for the scope's database (``_body_database_allows``). Its other methods keep their
    unscoped answer.
    """

    def __init__(self, scope, casbin_enforcer, denial_audit):
        self._scope = scope
        self._casbin_enforcer = casbin_enforcer
        self._denial_audit = denial_audit
        self._check_results = {}
        self._determinable = {}

    @staticmethod
    def _names_database(route) -> bool:
        return "{databaseId}" in route.path.split("/")

    @classmethod
    def applies_to(cls, route) -> bool:
        return cls._names_database(route) or any(
            (route.path, method) in SCOPED_BODY_DATABASE_CHECKS for method in route.methods)

    def allowed_methods(self, route):
        if not self._names_database(route):
            return [method for method in route.methods if self._body_database_allows(route, method)]
        scoped_request = {"object__type": "api", "route__path": _route_probe_path(route.path, self._scope)}
        allowed = []
        for method in route.methods:
            if not self._denial_audit.enforce(scoped_request, method):
                continue
            checks = SCOPED_TIER_TWO_CHECKS.get((route.path, method))
            decisions = ([self._decide(check) for check in checks if self._applies(check)]
                         if checks is not None else [None])
            if False in decisions:
                continue
            if None in decisions:
                unscoped_request = {"object__type": "api", "route__path": _route_probe_path(route.path)}
                if not self._denial_audit.enforce(unscoped_request, method):
                    continue
            allowed.append(method)
        return allowed

    def _body_database_allows(self, route, method) -> bool:
        """Whether a method of a route whose path names no database is listed. Tier 1 on the route as
        it is; then, for a method ``SCOPED_BODY_DATABASE_CHECKS`` lists, a scope database the handler's
        request model refuses is not listed, and each of the handler's checks runs on an object built
        from the scope's database. A check the scope cannot decide keeps the Tier 1 answer, which is
        the unscoped one."""
        request = {"object__type": "api", "route__path": _route_probe_path(route.path)}
        if not self._denial_audit.enforce(request, method):
            return False
        entry = SCOPED_BODY_DATABASE_CHECKS.get((route.path, method))
        if entry is None:
            return True
        database_id = self._scope.database_id
        if (database_id == "GLOBAL" and not entry.accepts_global) or \
                len(database_id) < entry.min_database_id_length:
            return False
        return False not in [self._decide(check) for check in entry.checks if self._applies(check)]

    def _applies(self, check: ScopedCheck) -> bool:
        if check.when == WHEN_GLOBAL_DATABASE:
            return self._scope.database_id == "GLOBAL"
        if check.when == WHEN_NOT_GLOBAL_DATABASE:
            return self._scope.database_id != "GLOBAL"
        if check.when == WHEN_POLICY_HAS_ASSET_LINES:
            return self._casbin_enforcer.policy_has_object_type("asset")
        return True

    def _decide(self, check: ScopedCheck) -> Optional[bool]:
        """True or False when the check can be decided from the scope; None when it cannot."""
        if check.record == RECORD_UNKNOWN:
            return None
        known_fields = {"databaseId"}
        if check.fixed_field is not None:
            known_fields.add(check.fixed_field[0])
        if not self._reads_only(check.object_type, check.action, frozenset(known_fields)):
            return None
        database_ids = {
            RECORD_LIVE: (self._scope.database_id,),
            RECORD_ARCHIVED: (self._scope.database_id + ARCHIVED_DATABASE_ID_SUFFIX,),
            RECORD_LIVE_AND_ARCHIVED: (self._scope.database_id,
                                       self._scope.database_id + ARCHIVED_DATABASE_ID_SUFFIX),
        }[check.record]
        for database_id in database_ids:
            obj = {"object__type": check.object_type, "databaseId": database_id}
            if check.fixed_field is not None:
                obj[check.fixed_field[0]] = check.fixed_field[1]
            key = (check.action, tuple(sorted(obj.items())))
            if key not in self._check_results:
                self._check_results[key] = self._denial_audit.enforce(obj, check.action)
            if not self._check_results[key]:
                return False
        return True

    def _reads_only(self, object_type, action, known_fields) -> bool:
        """Whether every policy line that can decide ``action`` on ``object_type`` reads only
        ``known_fields``. Conservative (False) whenever the lines cannot be read as data."""
        key = (object_type, action, known_fields)
        if key not in self._determinable:
            lines = self._casbin_enforcer.effective_object_policies(object_type, action)
            if lines is None:
                other_fields = set(get_constraint_fields_for_object_type(object_type)) - known_fields
                answer = not self._casbin_enforcer.policy_object_fields(other_fields)
            else:
                answer = all(
                    criterion.get("field") in known_fields
                    for line in lines
                    for criterion in (line.get("criteriaAnd") or []) + (line.get("criteriaOr") or []))
            self._determinable[key] = answer
        return self._determinable[key]


class _DenialAuditBatch:
    """Runs the Casbin checks of a bulk route check and batches the denial audit records.

    ``CasbinEnforcer.enforce`` writes one CloudWatch audit record per denial, so evaluating
    every route/method pair costs one synchronous write per denied pair. Checks run here
    against the enforcer's service object and each denial is kept; :meth:`flush` writes them
    through ``_write_batch_to_cloudwatch`` -- the same records, in the same authorization log
    group, one event per denial, each marked with the probe endpoint that made the check.
    """

    def __init__(self, claims, casbin_enforcer, probe_endpoint):
        tokens = claims.get("tokens") or []
        self._claims = claims
        self._user = tokens[0] if tokens else "UNKNOWN"
        self._casbin_enforcer = casbin_enforcer
        self._probe_endpoint = probe_endpoint
        self._denials = []

    def enforce(self, obj, act):
        """Return the Casbin verdict for ``obj``/``act``, keeping a denial for the batch."""
        allowed = self._casbin_enforcer.service_object.enforce(obj, act)
        if not allowed:
            self._denials.append((dict(obj), act))
        return allowed

    def add_denial(self, obj, act):
        """Keep one denial found by a check made elsewhere (a summary of several denied checks)."""
        self._denials.append((dict(obj), act))

    def _denial_record(self, obj, act):
        """One denial record, in the format ``log_authorization`` writes plus the probe marker."""
        return auditLogging.format_authorization_denial_record(
            self._claims, self._probe_endpoint, {"action": act, "obj": obj})

    def flush(self):
        """Write every kept denial, chunked to stay inside the PutLogEvents batch limits."""
        denials, self._denials = self._denials, []
        if not denials:
            return
        # Records not yet handed to the writer; the writer reports the ones it cannot deliver.
        pending = [None] * len(denials)
        try:
            pending = [self._denial_record(obj, act) for obj, act in denials]
            try:
                log_group_name = get_log_group_name(ResourceKeys.AUDIT_LOG_AUTHORIZATION)
            except Exception as e:
                logger.error(f"AUDIT_LOG_AUTHORIZATION resource name not resolved: {e}")
                log_group_name = None
            if not log_group_name:
                auditLogging.report_undelivered_audit_records(
                    ResourceKeys.AUDIT_LOG_AUTHORIZATION, "logGroupUnresolved", pending)
                return
            audit_event = {
                'requestContext': {'authorizer': {'jwt': {'claims': {'sub': self._user}}}}
            }
            # The writer appends the audit event echo to every entry, so it counts against
            # the batch byte budget once per event.
            event_overhead = AUDIT_EVENT_OVERHEAD_BYTES + len(
                f" --- [event: {json.dumps(audit_event)}]".encode('utf-8')
            )
            batches = []
            batch = []
            batch_bytes = 0
            for record in pending:
                record_bytes = len(record.encode('utf-8')) + event_overhead
                if batch and (len(batch) >= AUDIT_BATCH_MAX_EVENTS
                              or batch_bytes + record_bytes > AUDIT_BATCH_MAX_BYTES):
                    batches.append(batch)
                    batch = []
                    batch_bytes = 0
                batch.append(record)
                batch_bytes += record_bytes
            if batch:
                batches.append(batch)
            for batch in batches:
                auditLogging._write_batch_to_cloudwatch(log_group_name, batch, audit_event)
                pending = pending[len(batch):]
        except Exception as e:
            logger.exception(f"Failed to write authorization denial audit records: {e}")
            auditLogging.report_undelivered_audit_records(
                ResourceKeys.AUDIT_LOG_AUTHORIZATION, "unexpectedError", pending)


def check_web_routes(event):
    """Check a list of web routes against the user's Casbin policy.

    Returns the subset of submitted routes the user may access. Performs no
    Tier-1 API check by design (this endpoint is the primary auth service the
    frontend uses to verify other routes); each route is enforced individually.
    """
    body = event.get('body')
    if not body:
        return validation_error(body={'message': "Request body is required"}, event=event)

    if isinstance(body, str):
        body = json.loads(body)

    request_model = parse(body, model=CheckWebRoutesRequestModel)

    allowed_routes = []
    use_local_mocks = _use_local_mocks()
    denial_audit = None
    if not use_local_mocks and len(claims_and_roles["tokens"]) > 0:
        denial_audit = _DenialAuditBatch(
            claims_and_roles, CasbinEnforcer(claims_and_roles), PROBE_ENDPOINT_WEB_ROUTES
        )

    try:
        for route in request_model.routes:
            route_obj = {
                "method": route.method,
                "route__path": route.route__path,
                "object__type": "web",
            }
            if use_local_mocks:
                allowed_routes.append(AllowedWebRouteModel(**route_obj))
            elif denial_audit and denial_audit.enforce(route_obj, route.method):
                allowed_routes.append(AllowedWebRouteModel(**route_obj))
    finally:
        if denial_audit is not None:
            denial_audit.flush()

    user_id = claims_and_roles["tokens"][0] if claims_and_roles["tokens"] else ""
    response_model = CheckWebRoutesResponseModel(
        allowedRoutes=allowed_routes,
        email=user_id,
        userId=user_id,
    )
    return success(body=response_model.dict())


def get_api_routes(event):
    """Return the full list of VAMS API routes from the master definitions."""
    routes = [
        ApiRouteModel(
            path=route.path,
            methods=list(route.methods),
            category=route.category,
            unauthenticated=route.unauthenticated,
        )
        for route in get_public_api_routes()
    ]
    response_model = GetApiRoutesResponseModel(routes=routes)
    return success(body=response_model.dict())


def get_allowed_api_routes(event, scope: Optional[ListingScope] = None):
    """Return the API routes and methods the requesting user may call.

    Every public route/method pair is fed through the user's Casbin policy
    (object__type ``api``, route__path = the route's probe path, which is the
    template with each ``{param}`` segment replaced -- the vocabulary the API
    authorization check uses on a real request). Routes served without the
    authorizer (``unauthenticated=True``) are always included. Routes with no
    allowed methods are omitted. The ``path`` returned is the route template.

    With a ``scope``, a route whose template names the scope's database (and asset), and a method
    whose request body names the database (``SCOPED_BODY_DATABASE_CHECKS``), is decided for those ids
    instead (``_ScopedRouteDecider``); every other route is decided as without one.
    """
    casbin_enforcer = CasbinEnforcer(claims_and_roles)
    denial_audit = _DenialAuditBatch(
        claims_and_roles, casbin_enforcer, PROBE_ENDPOINT_ALLOWED_API_ROUTES
    )
    scoped_decider = (_ScopedRouteDecider(scope, casbin_enforcer, denial_audit)
                      if scope is not None else None)
    allowed_routes = []

    try:
        for route in get_public_api_routes():
            if route.unauthenticated:
                allowed_methods = list(route.methods)
            elif scoped_decider is not None and scoped_decider.applies_to(route):
                allowed_methods = scoped_decider.allowed_methods(route)
            else:
                request_object = {
                    "object__type": "api",
                    "route__path": _route_probe_path(route.path),
                }
                allowed_methods = [
                    method for method in route.methods
                    if denial_audit.enforce(request_object, method)
                ]
            if allowed_methods:
                allowed_routes.append(
                    AllowedApiRouteModel(
                        path=route.path,
                        methods=allowed_methods,
                        category=route.category,
                    )
                )
    finally:
        denial_audit.flush()

    user_id = claims_and_roles["tokens"][0] if claims_and_roles["tokens"] else ""
    if scope is None:
        response_model = GetAllowedApiRoutesResponseModel(routes=allowed_routes, userId=user_id)
        return success(body=response_model.dict())
    scoped_model = GetScopedAllowedApiRoutesResponseModel(
        routes=allowed_routes,
        userId=user_id,
        scope=AllowedApiRoutesScopeModel(databaseId=scope.database_id, assetId=scope.asset_id),
    )
    return success(body=scoped_model.dict(exclude_none=True))


@audited_handler
def lambda_handler(event, context: LambdaContext) -> APIGatewayProxyResponseV2:
    """Lambda handler for auth routes APIs"""
    global claims_and_roles
    claims_and_roles = request_to_claims(event)

    try:
        path = event['requestContext']['http']['path']
        method = event['requestContext']['http']['method']

        # No identity, or a failed custom claims check (request_to_claims), is refused here: POST
        # /auth/routes has no Tier-1 check of its own to refuse it.
        if (len(claims_and_roles["tokens"]) == 0 or claims_and_roles.get(CLAIMS_CHECK_FAILED)) \
                and not _use_local_mocks():
            return authorization_error()

        # POST /auth/routes intentionally has no Tier-1 API Casbin check on
        # itself (it is the primary auth service used to verify other routes).
        if method == 'POST' and API_AUTH_ROUTES.matches(path):
            return check_web_routes(event)

        # The API route listing endpoints enforce standard Tier-1 API authorization.
        if method == 'GET' and API_AUTH_ROUTES_API_ALLOWED.matches(path):
            casbin_enforcer = CasbinEnforcer(claims_and_roles)
            if not casbin_enforcer.enforceAPI(event):
                return authorization_error()
            try:
                scope = _listing_scope(event)
            except ListingScopeError as v:
                return validation_error(body={'message': str(v)}, event=event)
            return get_allowed_api_routes(event, scope)

        if method == 'GET' and API_AUTH_ROUTES_API.matches(path):
            casbin_enforcer = CasbinEnforcer(claims_and_roles)
            if not casbin_enforcer.enforceAPI(event):
                return authorization_error()
            return get_api_routes(event)

        return validation_error(body={'message': "Invalid API path or method"}, event=event)

    except json.JSONDecodeError as e:
        logger.exception(f"Invalid JSON in request body: {e}")
        return validation_error(body={'message': "Invalid JSON in request body"}, event=event)
    except ValidationError as v:
        logger.exception(f"Validation error: {v}")
        return validation_error(body={'message': validation_error_message(v)}, event=event)
    except VAMSGeneralErrorResponse as v:
        logger.exception(f"VAMS error: {v}")
        return general_error(body={'message': str(v)}, event=event)
    except Exception as e:
        logger.exception(f"Internal error: {e}")
        return internal_error(event=event)
