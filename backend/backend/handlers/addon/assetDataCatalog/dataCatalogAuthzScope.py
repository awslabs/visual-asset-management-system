# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Query scope and authorization for the Asset Data Catalog (spec 8.5, 9.4, 9.5, 9.7).

The API decides every scope with Casbin on every call. Nothing here is derived from the request: a handler
passes the claims its authorizer produced, the ids from the path and the stored query record, and this module
builds the one ``CompileScope`` the compiler accepts, or refuses.

- Asset scope: the caller's asset GET on the stored row (``authorize_asset``) and the live capability.
- Database scope: database GET, then the classification of the caller's asset GET lines (FULL, PARTIAL or NONE).
  Candidates come from the catalog-state GSI, their asset rows from ``batch_get_items``; a row is kept when it is
  live, not archived and carries ``dataCatalogued``. FULL keeps every such row without ``enforce``; PARTIAL also
  runs ``enforce(asset, GET)`` per row (memoised on the policy fields). While the compliance quarantine block is
  on, quarantined assets without an exception are left out.
- Fail closed: a key ``batch_get_items`` could not resolve, a quarantine state that could not be read, or a
  candidate denied while the caller's policy could not be read raises ``DataCatalogScopeUnavailable`` (503).
  An empty key list is never a scope: ``ScopeResult.scope`` is ``None`` when no asset is readable, and the handler
  answers an empty result before it compiles anything. The whole-database scope (``all_assets_in_database``) is
  built only for a FULL caller above the cap, and never as a fallback for a failure.
- No existence leak: a missing, archived, capability-less, moved or denied asset is dropped without a distinct
  answer. A quarantine warning is raised only for an asset the caller may read, so it never tells a caller about an
  asset they are denied.
- Logs carry counts and milliseconds, never an id or a key.
"""

import hashlib
import json
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Optional, Set, Tuple

from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from common.addonAssetCapabilities import DATA_CATALOG_INDEXABLE_CAPABILITY_ID
from common.assetScopeClassification import classify_database_asset_access
from common.compliance import quarantineGuard
from common.databaseAccess import DatabaseAccessManager
from common.dynamodb import asset_authorization_object, batch_get_items
from customLogging.auditLogging import deferred_authorization_audit
from customLogging.logger import safeLogger
from handlers.authz import CasbinEnforcer

from .dataCatalogKeys import asset_key, db_key
from .dataCatalogQueryCompiler import CompileScope, DataCatalogScopeTooLarge

logger = safeLogger(child=True)

# How long the enumeration may run, checked between GSI pages (spec 8.5).
ENUMERATION_BUDGET_SECONDS = 5.0
# One GSI page. It bounds the work between two budget checks, so the budget can be overshot by one page only.
ENUMERATION_PAGE_LIMIT = 500
# The compliance asset-state table's index on (complianceState, databaseId); the core quarantine list reads it too.
COMPLIANCE_STATE_INDEX = "ComplianceStateIndex"
CATALOGED_ASSETS_BY_DATABASE_INDEX = "CatalogedAssetsByDatabaseGSI"
QUARANTINE_EXCLUDED_WARNING = "excluded:quarantined"
TRUNCATED_ASSETS_WARNING = "truncated:assets"
QUARANTINE_QUERY_BLOCK_MESSAGE = "Asset is quarantined and cannot be queried"

SCOPE_ASSET = "asset"
SCOPE_FULL = "FULL"
SCOPE_PARTIAL = "PARTIAL"
SCOPE_NONE = "NONE"

MODE_AGGREGATE = "aggregate"
MODE_ROWS = "rows"
MODE_FILES = "files"
_MODES = (MODE_AGGREGATE, MODE_ROWS, MODE_FILES)

_ARCHIVED_STATUS = "archived"
_ARCHIVED_DATABASE_SUFFIX = "#deleted"


class DataCatalogScopeForbidden(Exception):
    """The caller may not query this scope (403 through ``authorization_error(event=event)``)."""


class DataCatalogScopeUnavailable(Exception):
    """The scope could not be decided in full (503 ``service_unavailable``): fail closed."""


@dataclass(frozen=True)
class ScopeResult:
    """``scope`` is ``None`` when no asset is readable: the handler answers an empty result and compiles nothing."""

    scope: Optional[CompileScope]
    scope_class: str
    asset_count: int
    candidate_count: int
    warnings: Tuple[str, ...]
    scope_digest: str
    metrics: Dict[str, float]


def scope_digest(scope: CompileScope) -> str:
    """sha256 of the newline-joined sorted keys of the scope, or of ``db_key`` for the whole-database scope."""
    if scope.kind == "asset":
        keys: List[str] = [scope.asset_key]
    elif scope.asset_keys:
        keys = sorted(scope.asset_keys)
    else:
        keys = [scope.db_key]
    return hashlib.sha256("\n".join(keys).encode("utf-8")).hexdigest()


def _empty_digest(database_id: str) -> str:
    return hashlib.sha256(("empty\n" + db_key(database_id)).encode("utf-8")).hexdigest()


def has_data_catalog_capability(asset_row: Optional[Dict[str, Any]]) -> bool:
    """Whether the asset row carries the Data Catalog capability. A missing row, or a malformed capability list,
    is false."""
    if not isinstance(asset_row, dict):
        return False
    capabilities = asset_row.get("assetCapabilities")
    return isinstance(capabilities, (list, tuple, set, frozenset)) and DATA_CATALOG_INDEXABLE_CAPABILITY_ID in capabilities


def _is_live_row(asset_row: Optional[Dict[str, Any]], database_id: str, asset_id: str) -> bool:
    """A row read under the live key that still names this asset, is not archived and carries the capability."""
    if not isinstance(asset_row, dict):
        return False
    if asset_row.get("databaseId") != database_id or asset_row.get("assetId") != asset_id:
        return False
    if str(asset_row.get("databaseId", "")).endswith(_ARCHIVED_DATABASE_SUFFIX):
        return False
    if asset_row.get("status") == _ARCHIVED_STATUS:
        return False
    return has_data_catalog_capability(asset_row)


def _make_enforcer(claims_and_roles: Dict[str, Any], enforcer):
    return enforcer if enforcer is not None else CasbinEnforcer(claims_and_roles)


def authorize_asset(asset_row: Optional[Dict[str, Any]], database_id: str, asset_id: str, action: str,
                    claims_and_roles: Dict[str, Any], *, enforcer=None) -> bool:
    """Tier 2 for one asset, with the semantics of ``authorize_single_asset``: no token is a denial, the object is
    the stored row (or the request's ids as a stand-in when there is none, so a missing and a denied asset answer
    alike), and ``enforce`` decides. The caller checks capability and archive state after this."""
    if not (claims_and_roles or {}).get("tokens"):
        return False
    authorization_object = asset_authorization_object(asset_row, database_id, asset_id)
    return bool(_make_enforcer(claims_and_roles, enforcer).enforce(authorization_object, action))


def build_asset_scope(database_id: str, asset_id: str, *, generation: Optional[int]) -> ScopeResult:
    """The scope of one asset. The caller has already authorised it (``authorize_asset``), checked the capability
    and, while the quarantine block is on, called ``quarantineGuard.check_quarantine_block``. Raises ``ValueError``
    for an id that cannot be keyed (a ``#`` in an id)."""
    scope = CompileScope(kind="asset", db_key=db_key(database_id),
                         asset_key=asset_key(database_id, asset_id), generation=generation)
    return ScopeResult(scope=scope, scope_class=SCOPE_ASSET, asset_count=1, candidate_count=1, warnings=(),
                       scope_digest=scope_digest(scope), metrics={})


# --------------------------------------------------------------------------------------------------------------
# Quarantine
# --------------------------------------------------------------------------------------------------------------

def quarantined_asset_ids(database_id: str) -> FrozenSet[str]:
    """The ids of the database's assets that are quarantined without a granted exception; ``frozenset()`` without a
    read while the quarantine block is off. A read that fails raises ``DataCatalogScopeUnavailable``: an unread
    quarantine state is never treated as none."""
    table = quarantineGuard.compliance_asset_state_table
    if not quarantineGuard.quarantine_blocks_download or table is None:
        return frozenset()
    ids: Set[str] = set()
    try:
        kwargs: Dict[str, Any] = {
            "IndexName": COMPLIANCE_STATE_INDEX,
            "KeyConditionExpression": Key("complianceState").eq("quarantined") & Key("databaseId").eq(database_id),
            "ProjectionExpression": "assetId, exceptionGranted",
        }
        while True:
            response = table.query(**kwargs)
            for item in response.get("Items", []):
                if not item.get("exceptionGranted"):
                    ids.add(item["assetId"])
            if "LastEvaluatedKey" not in response:
                break
            kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]
    except (ClientError, KeyError) as error:
        logger.warning("Quarantine state could not be read", extra={"errorType": type(error).__name__})
        raise DataCatalogScopeUnavailable("quarantine state unavailable") from error
    return frozenset(ids)


# --------------------------------------------------------------------------------------------------------------
# Rows
# --------------------------------------------------------------------------------------------------------------

def _read_rows(asset_table_name: str, dynamodb, database_id: str, asset_ids: Iterable[str]) -> Dict[str, Dict[str, Any]]:
    """The live-key rows of ``asset_ids`` by id. A missing key is absent (archived rows live under
    ``<databaseId>#deleted``); a key the read left unresolved raises ``DataCatalogScopeUnavailable``."""
    keys = [{"databaseId": database_id, "assetId": asset_id} for asset_id in dict.fromkeys(asset_ids)]
    if not keys:
        return {}
    try:
        rows, unresolved = batch_get_items(dynamodb, asset_table_name, keys)
    except ClientError as error:
        logger.warning("Asset rows could not be read", extra={"errorType": type(error).__name__})
        raise DataCatalogScopeUnavailable("asset rows unavailable") from error
    if unresolved:
        logger.warning("Asset rows left unresolved", extra={"unresolvedCount": len(unresolved)})
        raise DataCatalogScopeUnavailable("asset rows unresolved")
    return {row["assetId"]: row for row in rows if isinstance(row, dict) and "assetId" in row}


# --------------------------------------------------------------------------------------------------------------
# Per-candidate decision
# --------------------------------------------------------------------------------------------------------------

class _CandidateDecider:
    """``enforce(asset, GET)`` for PARTIAL candidates: memoised on the policy's fields, counted and timed, and
    fail-closed when a denial is not the policy's answer (``policy_unavailable``)."""

    def __init__(self, database_id: str, enforcer):
        self._database_id = database_id
        self._enforcer = enforcer
        self.enforce_count = 0
        self.casbin_seconds = 0.0
        self._memo: Dict[Any, bool] = {}
        self._unavailable_checked = False
        lines = enforcer.effective_object_policies("asset", "GET")
        self._fields = self._referenced_fields(lines)

    @staticmethod
    def _referenced_fields(lines) -> Optional[Tuple[str, ...]]:
        """The row fields the caller's asset GET lines read, or ``None`` when the lines cannot be given or a
        criterion names no field (then no decision is shared between assets)."""
        if lines is None:
            return None
        fields: Set[str] = set()
        try:
            for line in lines:
                for criterion in list(line.get("criteriaAnd") or []) + list(line.get("criteriaOr") or []):
                    name = criterion.get("field") if isinstance(criterion, dict) else None
                    if not isinstance(name, str) or not name:
                        return None
                    fields.add(name)
        except (AttributeError, TypeError):
            return None
        return tuple(sorted(fields))

    def _memo_key(self, row: Dict[str, Any], asset_id: str):
        if self._fields is None:
            return ("asset", asset_id)
        values = [json.dumps(row.get(name), sort_keys=True, default=str) for name in self._fields]
        return ("fields", self._database_id, tuple(values))

    def allowed(self, row: Dict[str, Any], asset_id: str) -> bool:
        memo_key = self._memo_key(row, asset_id)
        if memo_key in self._memo:
            return self._memo[memo_key]
        started = time.perf_counter()
        try:
            verdict = bool(self._enforcer.enforce({**row, "object__type": "asset"}, "GET"))
        finally:
            self.casbin_seconds += time.perf_counter() - started
        self.enforce_count += 1
        if not verdict and not self._unavailable_checked:
            self._unavailable_checked = True
            if self._enforcer.policy_unavailable():
                raise DataCatalogScopeUnavailable("caller policy unavailable")
        self._memo[memo_key] = verdict
        return verdict


# --------------------------------------------------------------------------------------------------------------
# Database scope
# --------------------------------------------------------------------------------------------------------------

def _catalog_candidate_pages(catalog_table, database_id: str):
    kwargs: Dict[str, Any] = {
        "IndexName": CATALOGED_ASSETS_BY_DATABASE_INDEX,
        "KeyConditionExpression": Key("catalogedDatabaseId").eq(database_id),
        "ProjectionExpression": "assetId",
        "Limit": ENUMERATION_PAGE_LIMIT,
    }
    while True:
        try:
            response = catalog_table.query(**kwargs)
        except ClientError as error:
            logger.warning("Catalog candidates could not be read", extra={"errorType": type(error).__name__})
            raise DataCatalogScopeUnavailable("catalog state unavailable") from error
        yield [item["assetId"] for item in response.get("Items", []) if "assetId" in item]
        if "LastEvaluatedKey" not in response:
            return
        kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]


def _authorize_database(claims_and_roles: Dict[str, Any], database_id: str, enforcer) -> str:
    """The class of the caller's asset GET on the database, or ``DataCatalogScopeForbidden``."""
    if not (claims_and_roles or {}).get("tokens"):
        raise DataCatalogScopeForbidden()
    if DatabaseAccessManager.get_accessible_database(database_id, claims_and_roles) is None:
        raise DataCatalogScopeForbidden()
    scope_class = classify_database_asset_access(enforcer, [database_id], act="GET").get(database_id, SCOPE_PARTIAL)
    if scope_class == SCOPE_NONE:
        raise DataCatalogScopeForbidden()
    if scope_class not in (SCOPE_FULL, SCOPE_PARTIAL):
        scope_class = SCOPE_PARTIAL
    return scope_class


def build_database_scope(claims_and_roles: Dict[str, Any], database_id: str, mode: str, *, max_assets: int,
                         catalog_table, asset_table_name: str, dynamodb, enforcer=None,
                         clock: Callable[[], float] = time.monotonic, exclude_quarantined: bool = True) -> ScopeResult:
    """The scope of a database query for this caller (spec 8.5). Raises ``DataCatalogScopeForbidden`` when the
    caller may not read the database or none of its assets, ``DataCatalogScopeTooLarge`` for an aggregate over the
    cap or the budget, and ``DataCatalogScopeUnavailable`` when the scope cannot be decided in full."""
    if mode not in _MODES:
        raise ValueError("mode must be aggregate, rows or files")
    if isinstance(max_assets, bool) or not isinstance(max_assets, int) or max_assets < 1:
        raise ValueError("max_assets must be a positive integer")
    enforcer = _make_enforcer(claims_and_roles, enforcer)
    scope_class = _authorize_database(claims_and_roles, database_id, enforcer)

    started = time.perf_counter()
    quarantined = quarantined_asset_ids(database_id) if exclude_quarantined else frozenset()
    decider = _CandidateDecider(database_id, enforcer) if scope_class == SCOPE_PARTIAL else None

    kept: List[str] = []
    seen: Set[str] = set()
    candidate_count = 0
    quarantine_dropped = False
    over_cap = False
    over_budget = False
    enumeration_start = clock()
    first_page = True

    with deferred_authorization_audit():
        for page in _catalog_candidate_pages(catalog_table, database_id):
            if not first_page and clock() - enumeration_start > ENUMERATION_BUDGET_SECONDS:
                over_budget = True
                break
            first_page = False
            ids = [asset_id for asset_id in page if asset_id not in seen]
            seen.update(ids)
            rows = _read_rows(asset_table_name, dynamodb, database_id, ids)
            for asset_id in ids:
                row = rows.get(asset_id)
                if not _is_live_row(row, database_id, asset_id):
                    continue
                if "#" in asset_id or "#" in database_id:
                    continue  # an id that cannot be keyed is never kept
                if decider is not None and not decider.allowed(row, asset_id):
                    continue
                # Quarantine last, so the warning tells a caller only about an asset they may read.
                if asset_id in quarantined:
                    quarantine_dropped = True
                    continue
                candidate_count += 1
                kept.append(asset_id)
                if len(kept) > max_assets:
                    over_cap = True
                    break
            if over_cap:
                break

    warnings: List[str] = []
    if quarantine_dropped:
        warnings.append(QUARANTINE_EXCLUDED_WARNING)

    if over_cap or over_budget:
        if mode == MODE_AGGREGATE:
            raise DataCatalogScopeTooLarge("the query scope exceeds the maximum number of assets")
        if scope_class == SCOPE_FULL:
            scope = CompileScope(kind="database", db_key=db_key(database_id), all_assets_in_database=True)
            result_count = candidate_count
        else:
            kept = kept[:max_assets]
            warnings.append(TRUNCATED_ASSETS_WARNING)
            if not kept:
                # The budget ran out before one readable asset was found: a smaller answer, never a wider one.
                return _result(None, scope_class, 0, candidate_count, warnings, decider, started,
                               database_id=database_id)
            scope = _database_scope(database_id, kept)
            result_count = len(kept)
        result = _result(scope, scope_class, result_count, candidate_count, warnings, decider, started)
        return result

    if not kept:
        return _result(None, scope_class, 0, candidate_count, warnings, decider, started, database_id=database_id)
    scope = _database_scope(database_id, kept)
    return _result(scope, scope_class, len(kept), candidate_count, warnings, decider, started)


def _database_scope(database_id: str, asset_ids: List[str]) -> CompileScope:
    keys = tuple(sorted({asset_key(database_id, asset_id) for asset_id in asset_ids}))
    return CompileScope(kind="database", db_key=db_key(database_id), asset_keys=keys)


def _result(scope: Optional[CompileScope], scope_class: str, asset_count: int, candidate_count: int,
            warnings: List[str], decider: Optional[_CandidateDecider], started: float,
            database_id: Optional[str] = None) -> ScopeResult:
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    casbin_ms = (decider.casbin_seconds * 1000.0) if decider is not None else 0.0
    metrics = {
        "enforceCount": float(decider.enforce_count if decider is not None else 0),
        "casbinMs": round(casbin_ms, 3),
        "enumerationMs": round(max(elapsed_ms - casbin_ms, 0.0), 3),
        "candidateCount": float(candidate_count),
        "keptCount": float(asset_count),
    }
    # Counts only: no database id, asset id or key is logged.
    logger.info("Built database query scope", extra=dict(metrics, scopeClass=scope_class))
    digest = scope_digest(scope) if scope is not None else _empty_digest(database_id or "")
    return ScopeResult(scope=scope, scope_class=scope_class, asset_count=asset_count, candidate_count=candidate_count,
                       warnings=tuple(warnings), scope_digest=digest, metrics=metrics)


# --------------------------------------------------------------------------------------------------------------
# Per page and stored scope
# --------------------------------------------------------------------------------------------------------------

def filter_page_assets(database_id: str, asset_ids: Iterable[str], scope_class: str, claims_and_roles: Dict[str, Any],
                       *, asset_table_name: str, dynamodb, enforcer=None) -> Tuple[Set[str], bool, bool]:
    """The ids of one page's assets the caller may still see: live, not archived, carrying the capability, allowed
    by ``enforce`` when ``scope_class`` is PARTIAL, and not quarantined. Returns ``(allowed, dropped, quarantined)``:
    whether any asset was dropped by the liveness, archive, capability or ``enforce`` checks, and whether an asset
    the caller may read was dropped because it is quarantined. A scope class other than FULL is decided as
    PARTIAL, so an unknown value never skips ``enforce``."""
    distinct = list(dict.fromkeys(asset_ids))
    if not distinct:
        return set(), False, False
    quarantined = quarantined_asset_ids(database_id)
    rows = _read_rows(asset_table_name, dynamodb, database_id, distinct)
    decider = None
    if scope_class != SCOPE_FULL:
        decider = _CandidateDecider(database_id, _make_enforcer(claims_and_roles, enforcer))
    allowed: Set[str] = set()
    dropped = False
    quarantine_dropped = False
    with deferred_authorization_audit():
        for asset_id in distinct:
            row = rows.get(asset_id)
            if not _is_live_row(row, database_id, asset_id) or (decider is not None and not decider.allowed(row, asset_id)):
                dropped = True
                continue
            if asset_id in quarantined:
                quarantine_dropped = True
                continue
            allowed.add(asset_id)
    return allowed, dropped, quarantine_dropped


def recheck_stored_scope(query_record: Dict[str, Any], claims_and_roles: Dict[str, Any], *, asset_table,
                         enforcer=None) -> bool:
    """Tier 2 again on a stored query's scope (A7 to A9): an asset scope re-reads the live row and needs the asset
    GET, a live row and the capability; a database scope needs the database GET and a class other than NONE. A
    refusal is ``False`` for every reason alike; a read that fails raises ``DataCatalogScopeUnavailable``."""
    database_id = query_record.get("databaseId")
    asset_id = query_record.get("assetId")
    if not isinstance(database_id, str) or not database_id:
        return False
    if not (claims_and_roles or {}).get("tokens"):
        return False
    if asset_id is not None:
        if not isinstance(asset_id, str):
            return False
        try:
            row = asset_table.get_item(Key={"databaseId": database_id, "assetId": asset_id},
                                       ConsistentRead=True).get("Item")
        except ClientError as error:
            logger.warning("Asset row could not be read", extra={"errorType": type(error).__name__})
            raise DataCatalogScopeUnavailable("asset row unavailable") from error
        if not authorize_asset(row, database_id, asset_id, "GET", claims_and_roles, enforcer=enforcer):
            return False
        return _is_live_row(row, database_id, asset_id)
    try:
        _authorize_database(claims_and_roles, database_id, _make_enforcer(claims_and_roles, enforcer))
    except DataCatalogScopeForbidden:
        return False
    return True
