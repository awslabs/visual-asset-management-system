# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Query scope and authorization for the Asset Data Catalog.

The API decides every scope with Casbin on every call. Nothing here is derived from the request: a handler
passes the claims its authorizer produced, the ids from the path and the stored query record, and this module
builds the one ``CompileScope`` the compiler accepts, or refuses.

- Asset scope: the caller's asset GET on the stored row (``authorize_asset``) and the live capability.
- Database scope: database GET, then the classification of the caller's asset GET lines (FULL, PARTIAL or NONE).
  Candidates come from the catalog-state GSI, their asset rows from ``batch_get_items`` (eventually consistent, so
  a capability removal or an archive reaches a database scope within seconds, not instantly); a row is kept when it
  is live, not archived and carries ``dataCatalogued``. FULL keeps every such row without ``enforce``; PARTIAL also
  runs ``enforce(asset, GET)`` per row (memoised on the policy fields). While the compliance quarantine block is
  on, quarantined assets without an exception are left out (one batch read of the compliance rows per page).
- Fail closed: a key ``batch_get_items`` could not resolve, a quarantine state that could not be read or whose
  setting is not configured, or a candidate denied while the caller's policy could not be read raises
  ``DataCatalogScopeUnavailable`` (503). The scope shrinks only with a warning (``truncated:assets``,
  ``excluded:quarantined``). An empty key list is never a scope: ``ScopeResult.scope`` is ``None`` when no asset is
  readable, and the handler answers an empty result before it compiles anything. The whole-database scope
  (``all_assets_in_database``) is built only for a FULL caller above the cap, and never as a fallback for a failure.
- No existence leak: a missing, archived, capability-less, moved or denied asset is dropped without a distinct
  answer. A quarantine warning is raised only for an asset the caller may read, so it never tells a caller about an
  asset they are denied.
- Logs carry counts and milliseconds, never an id or a key.

CONTRACT FOR THE QUERY HANDLERS:

1. A whole-database scope names no asset key, so its SQL can read quarantined, just-archived and capability-removed
   assets, and a key-list scope can go stale the same way. Every page of rows and every file resolution (results and file resolution)
   MUST go through ``authorize_page`` before a byte or a value leaves the API, and the handler returns only
   ``PageResult.rows``. It is the single entry point; the lower-level ``filter_page_assets`` and
   ``recheck_stored_scope`` are exported for it and for tests.
2. A stored ``scopeClass`` is never trusted. ``recheck_stored_scope`` returns the caller's CURRENT class and
   ``authorize_page`` uses it, with the stored class able only to tighten FULL to PARTIAL.
3. Aggregates cannot be post-filtered, so a database aggregate is refused above the cap (``DataCatalogScopeTooLarge``)
   and its scope always names keys.
4. The function must be configured with ``COMPLIANCE_QUARANTINE_BLOCKS_DOWNLOAD`` set to exactly "true" or "false"
   (never unset), and, when "true", the compliance asset-state table name and ``dynamodb:BatchGetItem`` on that
   table. An unset or invalid value answers 503 and logs the missing setting.
5. The audit of a denial is written once per denied candidate (batched by ``deferred_authorization_audit``): a known
   cost bounded by the cap, the 5 s budget and the page size.
"""

import hashlib
import json
import os
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Optional, Set, Tuple

from boto3.dynamodb.conditions import Key
from botocore.exceptions import BotoCoreError, ClientError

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

# How long the enumeration may run, checked between GSI pages.
ENUMERATION_BUDGET_SECONDS = 5.0
# One GSI page. It bounds the work between two budget checks, so the budget can be overshot by one page only.
ENUMERATION_PAGE_LIMIT = 500
# The setting the compliance quarantine block is read from (``app.compliance.quarantineBlocksDownload``). The
# function that builds or filters a scope must receive it as exactly "true" or "false"; anything else, an unset
# variable included, is a configuration error and the module fails closed (503) rather than reading it as off.
QUARANTINE_SETTING_ENV = "COMPLIANCE_QUARANTINE_BLOCKS_DOWNLOAD"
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
    # The ids of the assets the scope names, in enumeration order. Set by ``build_database_scope`` (a logical-table
    # union needs each asset's id, which a scope key does not give back); empty for an asset scope or no assets.
    asset_ids: Tuple[str, ...] = ()
    # The bucket registrations (bucketId) of the assets the scope names, for the session policy of the query start.
    bucket_ids: Tuple[str, ...] = ()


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


def is_distributable(asset_row: Optional[Dict[str, Any]]) -> bool:
    """Whether the asset may serve file content, read as the download routes read it: a missing flag is false."""
    return isinstance(asset_row, dict) and bool(asset_row.get("isDistributable", False))


def _is_live_row(asset_row: Optional[Dict[str, Any]], database_id: str, asset_id: str) -> bool:
    """A row read under the live key that still names this asset, is not archived, is distributable and carries the
    capability."""
    if not isinstance(asset_row, dict):
        return False
    if asset_row.get("databaseId") != database_id or asset_row.get("assetId") != asset_id:
        return False
    if str(asset_row.get("databaseId", "")).endswith(_ARCHIVED_DATABASE_SUFFIX):
        return False
    if asset_row.get("status") == _ARCHIVED_STATUS:
        return False
    # The core download rule: an asset that is not distributable serves no file content, so a query over it
    # returns none either (``common.downloadEligibility.require_distributable_asset``).
    if not is_distributable(asset_row):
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

def _quarantine_block_on() -> bool:
    """Whether the compliance quarantine block is on. The setting must be present: an unset or unreadable value
    raises ``DataCatalogScopeUnavailable`` (a 503 that names the missing configuration in the log), never a
    silent "off". The core download handlers read an unset variable as off because their infra sets it only when
    the block is on; the query functions are wired with an explicit "true" or "false"."""
    raw = os.environ.get(QUARANTINE_SETTING_ENV)
    value = raw.strip().lower() if isinstance(raw, str) else None
    if value not in ("true", "false"):
        logger.error("The compliance quarantine setting is not configured for this function",
                     extra={"setting": QUARANTINE_SETTING_ENV})
        raise DataCatalogScopeUnavailable("quarantine setting not configured")
    return value == "true"


def quarantined_among(database_id: str, asset_ids: Iterable[str]) -> FrozenSet[str]:
    """The ids among ``asset_ids`` that are quarantined without a granted exception: one ``batch_get_items`` on the
    compliance asset-state table for exactly these ids (the rows ``check_quarantine_block`` reads), so the cost is
    the size of the page or candidate batch and never the number of quarantined assets in the database.
    ``frozenset()`` without a read while the block is off or for no ids. A read that fails or leaves a key
    unresolved raises ``DataCatalogScopeUnavailable``: an unread quarantine state is never treated as none."""
    ids = list(dict.fromkeys(asset_ids))
    if not _quarantine_block_on() or not ids:
        return frozenset()
    table_name = quarantineGuard.compliance_asset_state_table_name
    if not table_name:
        logger.error("The compliance asset-state table is not resolved for this function")
        raise DataCatalogScopeUnavailable("compliance state table not configured")
    keys = [{"databaseId": database_id, "assetId": asset_id} for asset_id in ids]
    try:
        rows, unresolved = batch_get_items(quarantineGuard.dynamodb, table_name, keys)
    except (ClientError, BotoCoreError) as error:
        logger.warning("Quarantine state could not be read", extra={"errorType": type(error).__name__})
        raise DataCatalogScopeUnavailable("quarantine state unavailable") from error
    if unresolved:
        logger.warning("Quarantine state left unresolved", extra={"unresolvedCount": len(unresolved)})
        raise DataCatalogScopeUnavailable("quarantine state unresolved")
    return frozenset(row["assetId"] for row in rows
                     if isinstance(row, dict) and row.get("complianceState") == "quarantined"
                     and not row.get("exceptionGranted") and "assetId" in row)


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
    except (ClientError, BotoCoreError) as error:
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
        except (ClientError, BotoCoreError) as error:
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
                         clock: Callable[[], float] = time.monotonic, require_explicit: bool = False) -> ScopeResult:
    """The scope of a database query for this caller. Raises ``DataCatalogScopeForbidden`` when the
    caller may not read the database or none of its assets, ``DataCatalogScopeTooLarge`` for an aggregate over the
    cap or the budget, and ``DataCatalogScopeUnavailable`` when the scope cannot be decided in full.

    ``require_explicit`` is for a query that must name its assets (the logical-table union): a caller of any class
    then gets the first ``max_assets`` readable assets and ``truncated:assets`` over the cap, never the
    whole-database scope."""
    if mode not in _MODES:
        raise ValueError("mode must be aggregate, rows or files")
    if isinstance(max_assets, bool) or not isinstance(max_assets, int) or max_assets < 1:
        raise ValueError("max_assets must be a positive integer")
    if not (claims_and_roles or {}).get("tokens"):
        raise DataCatalogScopeForbidden()  # before an enforcer exists: the real one cannot be built without a token
    enforcer = _make_enforcer(claims_and_roles, enforcer)
    scope_class = _authorize_database(claims_and_roles, database_id, enforcer)

    started = time.perf_counter()
    decider = _CandidateDecider(database_id, enforcer) if scope_class == SCOPE_PARTIAL else None

    kept: List[str] = []
    bucket_of: Dict[str, str] = {}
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
            readable = []
            for asset_id in ids:
                row = rows.get(asset_id)
                if not _is_live_row(row, database_id, asset_id):
                    continue
                if "#" in asset_id or "#" in database_id:
                    continue  # an id that cannot be keyed is never kept
                if decider is not None and not decider.allowed(row, asset_id):
                    continue
                readable.append(asset_id)
            # Quarantine last, on the assets the caller may read, so the warning never tells a caller about an
            # asset they are denied. One batch read per page, inside the enumeration budget.
            quarantined = quarantined_among(database_id, readable)
            for asset_id in readable:
                if asset_id in quarantined:
                    quarantine_dropped = True
                    continue
                candidate_count += 1
                kept.append(asset_id)
                bucket_id = (rows.get(asset_id) or {}).get("bucketId")
                if isinstance(bucket_id, str) and bucket_id:
                    bucket_of[asset_id] = bucket_id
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
        if scope_class == SCOPE_FULL and not require_explicit:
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
        result = _result(scope, scope_class, result_count, candidate_count, warnings, decider, started,
                         asset_ids=tuple(kept) if scope.asset_keys else (), bucket_ids=_buckets(bucket_of, kept))
        return result

    if not kept:
        return _result(None, scope_class, 0, candidate_count, warnings, decider, started, database_id=database_id)
    scope = _database_scope(database_id, kept)
    return _result(scope, scope_class, len(kept), candidate_count, warnings, decider, started,
                   asset_ids=tuple(kept), bucket_ids=_buckets(bucket_of, kept))


def _buckets(bucket_of: Dict[str, str], kept: List[str]) -> Tuple[str, ...]:
    return tuple(sorted({bucket_of[asset_id] for asset_id in kept if asset_id in bucket_of}))


def _database_scope(database_id: str, asset_ids: List[str]) -> CompileScope:
    keys = tuple(sorted({asset_key(database_id, asset_id) for asset_id in asset_ids}))
    return CompileScope(kind="database", db_key=db_key(database_id), asset_keys=keys)


@dataclass(frozen=True)
class CountResult:
    """``count`` is the number of catalogued assets the caller may read that were seen; ``truncated`` is True when
    more than the cap exist (the count found one past it and reports the cap) or the time budget stopped the
    count, so ``count`` is then a lower bound. Exactly ``max_assets`` readable assets is not truncated."""

    count: int
    truncated: bool
    # The ids of the assets counted (at most ``max_assets``), for the database schema route's table counts. Never
    # returned to a caller and never a query scope.
    asset_ids: Tuple[str, ...] = ()


def count_readable_cataloged_assets(claims_and_roles: Dict[str, Any], database_id: str, *, max_assets: int,
                                    catalog_table, asset_table_name: str, dynamodb, enforcer=None,
                                    clock: Callable[[], float] = time.monotonic) -> CountResult:
    """How many catalogued assets of the database the caller may read (the schema count of the database schema route).

    This is a count and nothing else: it builds no compile scope, so no query can be started from it, and it
    is a separate function so the scope builder has no switch that a query handler could copy. It applies the
    same rules as ``build_database_scope`` to each candidate (database GET, classification, a live non-archived
    row that carries the capability, and ``enforce(asset, GET)`` for a PARTIAL caller) and so never counts an
    asset the caller may not read, whatever the class. It does not read the compliance state: a quarantined asset
    is catalogued, and quarantine applies to what a query returns. Raises
    ``DataCatalogScopeForbidden`` and ``DataCatalogScopeUnavailable`` as the builder does."""
    if isinstance(max_assets, bool) or not isinstance(max_assets, int) or max_assets < 1:
        raise ValueError("max_assets must be a positive integer")
    if not (claims_and_roles or {}).get("tokens"):
        raise DataCatalogScopeForbidden()
    enforcer = _make_enforcer(claims_and_roles, enforcer)
    scope_class = _authorize_database(claims_and_roles, database_id, enforcer)
    decider = _CandidateDecider(database_id, enforcer) if scope_class == SCOPE_PARTIAL else None

    seen: Set[str] = set()
    counted: List[str] = []
    count = 0
    truncated = False
    enumeration_start = clock()
    first_page = True
    with deferred_authorization_audit():
        for page in _catalog_candidate_pages(catalog_table, database_id):
            if not first_page and clock() - enumeration_start > ENUMERATION_BUDGET_SECONDS:
                truncated = True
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
                    continue
                if decider is not None and not decider.allowed(row, asset_id):
                    continue
                count += 1
                # One past the cap proves that more exist than a query accepts; exactly the cap is not cut.
                if count > max_assets:
                    count = max_assets
                    truncated = True
                    break
                counted.append(asset_id)
            if truncated:
                break
    logger.info("Counted readable catalogued assets", extra={"scopeClass": scope_class, "count": count,
                                                             "truncated": truncated})
    return CountResult(count=count, truncated=truncated, asset_ids=tuple(counted))


def _result(scope: Optional[CompileScope], scope_class: str, asset_count: int, candidate_count: int,
            warnings: List[str], decider: Optional[_CandidateDecider], started: float,
            database_id: Optional[str] = None, asset_ids: Tuple[str, ...] = (),
            bucket_ids: Tuple[str, ...] = ()) -> ScopeResult:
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
                       warnings=tuple(warnings), scope_digest=digest, metrics=metrics, asset_ids=asset_ids,
                       bucket_ids=bucket_ids)


# --------------------------------------------------------------------------------------------------------------
# Per page and stored scope
# --------------------------------------------------------------------------------------------------------------

def _filter_page(database_id: str, asset_ids: Iterable[str], live_class: str, claims_and_roles: Dict[str, Any],
                 stored_scope_class: Optional[str], *, asset_table_name: str, dynamodb,
                 enforcer) -> Tuple[Set[str], bool, bool]:
    distinct = list(dict.fromkeys(asset_ids))
    if not distinct:
        return set(), False, False
    # The stricter of the stored and the current class: a stored class can only tighten, never loosen.
    effective = SCOPE_FULL if (live_class == SCOPE_FULL and stored_scope_class in (None, SCOPE_FULL)) else SCOPE_PARTIAL
    rows = _read_rows(asset_table_name, dynamodb, database_id, distinct)
    decider = _CandidateDecider(database_id, enforcer) if effective != SCOPE_FULL else None
    readable: List[str] = []
    dropped = False
    with deferred_authorization_audit():
        for asset_id in distinct:
            row = rows.get(asset_id)
            if not _is_live_row(row, database_id, asset_id) or (decider is not None and not decider.allowed(row, asset_id)):
                dropped = True
                continue
            readable.append(asset_id)
    quarantined = quarantined_among(database_id, readable)
    allowed = {asset_id for asset_id in readable if asset_id not in quarantined}
    return allowed, dropped, len(allowed) != len(readable)


def filter_page_assets(database_id: str, asset_ids: Iterable[str], claims_and_roles: Dict[str, Any], *,
                       asset_table_name: str, dynamodb, enforcer=None,
                       stored_scope_class: Optional[str] = None) -> Tuple[Set[str], bool, bool]:
    """The ids of one page's assets the caller may see NOW: the caller's current class is computed here, on every
    call (a stored class is never trusted; ``stored_scope_class`` can only tighten FULL to PARTIAL). Live, not
    archived, carrying the capability, allowed by ``enforce`` unless the current class is FULL, and not quarantined.
    Returns ``(allowed, dropped, quarantined)``: whether any asset was dropped by the liveness, archive,
    capability or ``enforce`` checks, and whether an asset the caller may read was dropped because it is
    quarantined. Raises ``DataCatalogScopeForbidden`` when the current class is NONE or there is no token. Handlers
    call ``authorize_page``, which wraps this."""
    if not (claims_and_roles or {}).get("tokens"):
        raise DataCatalogScopeForbidden()
    enforcer = _make_enforcer(claims_and_roles, enforcer)
    live_class = classify_database_asset_access(enforcer, [database_id], act="GET").get(database_id, SCOPE_PARTIAL)
    if live_class == SCOPE_NONE:
        raise DataCatalogScopeForbidden()
    return _filter_page(database_id, asset_ids, live_class, claims_and_roles, stored_scope_class,
                        asset_table_name=asset_table_name, dynamodb=dynamodb, enforcer=enforcer)


def recheck_stored_scope(query_record: Dict[str, Any], claims_and_roles: Dict[str, Any], *, asset_table,
                         enforcer=None) -> Optional[str]:
    """Tier 2 again on a stored query's scope (status, results and file resolution). Returns ``None`` when the caller is refused (for every
    reason alike), else the CURRENT class: ``"asset"`` for an asset scope (live row, asset GET, capability) or
    FULL or PARTIAL for a database scope (database GET and the caller's classification now). Never read
    ``scopeClass`` from the query record instead of this result. A read that fails raises
    ``DataCatalogScopeUnavailable``."""
    database_id = query_record.get("databaseId")
    asset_id = query_record.get("assetId")
    if not isinstance(database_id, str) or not database_id:
        return None
    if not (claims_and_roles or {}).get("tokens"):
        return None
    if asset_id is not None:
        if not isinstance(asset_id, str):
            return None
        try:
            row = asset_table.get_item(Key={"databaseId": database_id, "assetId": asset_id},
                                       ConsistentRead=True).get("Item")
        except (ClientError, BotoCoreError) as error:
            logger.warning("Asset row could not be read", extra={"errorType": type(error).__name__})
            raise DataCatalogScopeUnavailable("asset row unavailable") from error
        if not authorize_asset(row, database_id, asset_id, "GET", claims_and_roles, enforcer=enforcer):
            return None
        return SCOPE_ASSET if _is_live_row(row, database_id, asset_id) else None
    try:
        return _authorize_database(claims_and_roles, database_id, _make_enforcer(claims_and_roles, enforcer))
    except DataCatalogScopeForbidden:
        return None


@dataclass(frozen=True)
class PageResult:
    rows: Tuple[Dict[str, Any], ...]
    scope_class: str
    dropped: bool
    quarantine_dropped: bool


HIDDEN_ASSET_ID_FIELD = "asset_id"
HIDDEN_DATABASE_ID_FIELD = "database_id"


def authorize_page(query_record: Dict[str, Any], rows: Iterable[Dict[str, Any]], claims_and_roles: Dict[str, Any], *,
                   asset_table, asset_table_name: str, dynamodb, enforcer=None,
                   strip_hidden: bool = True) -> PageResult:
    """THE ENTRY POINT for every result page and every file resolution. A handler must pass each page of
    rows (or of files) through this function before a byte or a value of it leaves the API, and return only
    ``PageResult.rows``. Nothing else makes a whole-database scope safe: its SQL names no key, so it can still read
    quarantined, just-archived and capability-removed assets, and a stored FULL class may be stale.

    It re-runs Tier 2 on the stored scope (``recheck_stored_scope``; ``DataCatalogScopeForbidden`` when refused),
    takes the caller's CURRENT class, and for a database scope keeps a row only when it carries the hidden
    ``asset_id`` and ``database_id`` (the compiler adds them to every rows and files query over a database scope),
    the database is the record's, and the asset passes the page filter. A row without them is dropped (fail
    closed), so an aggregate, which cannot be filtered, is never served through a database scope here. For an asset
    scope the rows belong to the one asset; they are returned only while it is readable and not quarantined.
    ``strip_hidden`` removes the two hidden fields from the rows returned."""
    current = recheck_stored_scope(query_record, claims_and_roles, asset_table=asset_table, enforcer=enforcer)
    if current is None:
        raise DataCatalogScopeForbidden()
    rows = list(rows)
    database_id = query_record["databaseId"]
    enforcer = _make_enforcer(claims_and_roles, enforcer)
    if current == SCOPE_ASSET:
        if not rows:
            return PageResult((), current, False, False)
        if quarantined_among(database_id, [query_record["assetId"]]):
            return PageResult((), current, False, True)
        return PageResult(tuple(_strip(row, strip_hidden) for row in rows), current, False, False)
    candidates = []
    for row in rows:
        asset_id = row.get(HIDDEN_ASSET_ID_FIELD) if isinstance(row, dict) else None
        if isinstance(asset_id, str) and row.get(HIDDEN_DATABASE_ID_FIELD) == database_id:
            candidates.append(asset_id)
    allowed, dropped, quarantine_dropped = _filter_page(
        database_id, candidates, current, claims_and_roles, query_record.get("scopeClass"),
        asset_table_name=asset_table_name, dynamodb=dynamodb, enforcer=enforcer)
    kept = tuple(_strip(row, strip_hidden) for row in rows
                 if isinstance(row, dict) and row.get(HIDDEN_DATABASE_ID_FIELD) == database_id
                 and row.get(HIDDEN_ASSET_ID_FIELD) in allowed)
    return PageResult(kept, current, dropped or len(candidates) != len(rows), quarantine_dropped)


def _strip(row: Dict[str, Any], strip_hidden: bool) -> Dict[str, Any]:
    if not strip_hidden:
        return row
    return {k: v for k, v in row.items() if k not in (HIDDEN_ASSET_ID_FIELD, HIDDEN_DATABASE_ID_FIELD)}
