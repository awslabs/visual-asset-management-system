# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""POST /search/nlp: natural-language search over the vector embeddings table.

The query is embedded with the index's model and matched with ``SearchVectors`` against the latest,
non-archived items of every database the caller may read: one unpartitioned call when the caller sees
every live database and named none, otherwise one call per target (at most MAX_TARGETS, on
SEARCH_WORKERS threads). Each target gets a *breadth* call over whole-file items and, with
``includeSegments``, a *depth* call over every item; only a full breadth window marks the answer
truncated because breadth windows hold one item per file. A target holding records the caller may not
open (``_databases_read_in_full``) is searched with the largest window whatever ``size``, and its window
is always reported as possibly incomplete instead of being checked for filling, so the answer's signals
do not depend on those records. The vector index answers ``SearchVectors``
with approximate nearest-neighbour (ANN) search, so every total that is not zero is reported as a
minimum (``gte``), truncated or not (see _total_relation). Candidates are merged by distance, collapsed
to one hit per (database, asset, path, version) with the file's matching segments counted and the best
one named, ranked by similarity plus a fixed bonus for the file types the query mentions, joined to
their asset rows and authorized per hit through Casbin. When an OpenSearch mode is enabled the
OpenSearch-only constraints are applied and ``_source`` enriched through the ``/search`` code, imported
lazily, by keyword search's API deadline (_api_deadline). The answer is the OpenSearch-style envelope the
web table, CLI formatters and MCP helpers read, with terms aggregations over the whole answer for the web filter panels; ``SearchVectors`` has no
cursor, so there is no pagination and ``size`` is the whole window.
"""

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from typing import Any, Dict, List, Optional, Set, Tuple

import boto3
from aws_lambda_powertools.utilities.parser import ValidationError, parse
from aws_lambda_powertools.utilities.typing import LambdaContext
from botocore.config import Config
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError, ConnectTimeoutError, EndpointConnectionError, ReadTimeoutError

from common.apiRoutes import API_SEARCH_NLP
from common.auditSearchText import search_text_parameters
from common.databaseAccess import DatabaseAccessManager
from common.indexing.geoLocation import build_geo_location
from common.indexing.metadataRecords import (
    METADATA_INDEX_NAME, METADATA_KEY_ATTRIBUTE, asset_metadata_key, file_metadata_key, metadata_from_records,
)
from common.resourceNames import ResourceKeys, get_table_name
from common.searchUsage import (
    FavoritesUnavailable, UsageUnavailable, attach_usage_to_hits, filter_hits_by_usage,
)
from common.usageMetrics import usage_metrics_enabled
from common.searchTerms import request_fields_sent, validate_query_clauses
from common.vectorsearch import fileClassIntent
from common.vectorsearch.embeddings import EmbeddingModelError, embed_text
from common.vectorsearch.vectorStore import MAX_TOP_K, DynamoDbVectorStore, VectorHit, VectorIndexNotReady
from customLogging.auditLogging import audited_handler, deferred_authorization_audit, log_action
from customLogging.logger import safeLogger
from handlers.auth import request_to_claims
from handlers.authz import CasbinEnforcer
from models.common import (
    APIGatewayProxyResponseV2,
    VAMSGeneralErrorResponse,
    authorization_error,
    general_error,
    internal_error,
    service_unavailable,
    success,
    validation_error,
    validation_error_message,
)
from models.vectorsearch import VECTOR_INDEX_LABEL, NlpSearchRequestModel

logger = safeLogger(service_name="VectorSearchService")
retry_config = Config(retries={"max_attempts": 5, "mode": "adaptive"})
dynamodb_client = boto3.client("dynamodb", config=retry_config)
dynamodb = boto3.resource("dynamodb", config=retry_config)
# The query embedding has to answer inside API Gateway's 29-second integration timeout, which also covers
# the database scan, the vector searches and the asset reads. Botocore's default read timeout (60 s) is
# longer than that limit, so the query client waits at most (connect + read) seconds per attempt, over
# at most three attempts: 21 seconds when every attempt hangs. A throttled call that outlasts the
# adaptive retries answers 503 with a try-again message (see lambda_handler).
BEDROCK_QUERY_CONFIG = Config(retries={"max_attempts": 3, "mode": "adaptive"}, connect_timeout=2, read_timeout=5)
bedrock_runtime_client = boto3.client("bedrock-runtime", config=BEDROCK_QUERY_CONFIG)

try:
    vector_table_name = get_table_name(ResourceKeys.VECTOR_EMBEDDINGS_STORAGE_TABLE)
    asset_storage_table_name = get_table_name(ResourceKeys.ASSET_STORAGE_TABLE)
    vector_index_name = os.environ["VECTOR_INDEX_NAME"]
    embedding_model_id = os.environ["EMBEDDING_MODEL_ID"]
    embedding_dimensions = int(os.environ["EMBEDDING_DIMENSIONS"])
except Exception as e:
    logger.exception("Failed loading environment variables or resolving resource names")
    raise e
opensearch_disabled = os.environ.get("OPENSEARCH_DISABLED", "true") == "true"

SEARCH_WORKERS = 16
MAX_TARGETS = 200
BATCH_GET_MAX_KEYS = 100
# Unprocessed asset-row keys are re-sent with exponential back-off (0.05 s doubling); after this many
# attempts the search answers 503 with a try-again message instead of looping.
BATCH_GET_MAX_ATTEMPTS = 6
BATCH_GET_BACKOFF_BASE_SECONDS = 0.05
# Document ids per OpenSearch query of the constrain/enrich step; each query is sized to its own window.
OPENSEARCH_ENRICH_WINDOW = 100
# What the web's Map view plots for a hit (extractLocationData in
# web/src/components/search/utils/locationUtils.ts): the geo_MD_location shape the indexers derive
# (common/indexing/geoLocation.py), else these keys of the MD_ object, matched in any letter case.
GEO_LOCATION_FIELD = "geo_MD_location"
LOCATION_METADATA_KEYS = ("location", "latitude", "lat", "longitude", "lon", "long")
# Where a file hit keeps its asset's location until _asset_hits copies it onto the asset hit
ASSET_LOCATION_KEY = "assetLocation"
# Keys of a hit the handler uses internally; never sent to the caller
_INTERNAL_HIT_KEYS = ("asset", ASSET_LOCATION_KEY)
DELETED_PARTITION_SUFFIX = "#deleted"
# The one asset field a policy line may constrain for the caller's access to cover a whole database: a
# decision made on the database id alone is the same for every asset of that database.
_DATABASE_ID_FIELD = "databaseId"
# The truncated:window message for an answer over a database the caller's access covers only in part
PARTIAL_ACCESS_WINDOW_MESSAGE = (
    "Only the files you may open among the closest matches are listed; more files may match"
)
INDEX_BUILDING_MESSAGE = "Vector index is being built"
ROUTE_NOT_SERVED_MESSAGE = "Route is not served by this function"
INVALID_BODY_MESSAGE = "Request body is not valid JSON"
# Without OpenSearch, a hit's location comes from the metadata table (_metadata_location_step): at most
# MAX_SIZE reads, all done within this many seconds of the step's start (OpenSearch's own API deadline does
# not exist in that mode), and a read that fails or runs out of time leaves its hit unlocated with a warning.
LOCATION_STEP_SECONDS = 8.0
LOCATION_UNAVAILABLE_MESSAGE = "Locations could not be loaded for some hits."
# Without OpenSearch-only constraints, a failed OpenSearch step costs only the extra file details: the
# hits are answered with this warning. With a constraint the step decides which hits qualify, so its
# failure answers 503 with CONSTRAINTS_FAILED_MESSAGE rather than hits the constraint was not applied to.
ENRICHMENT_FAILED_MESSAGE = "File details could not be loaded."
CONSTRAINTS_FAILED_MESSAGE = (
    "The search filters could not be applied. Try again; if it keeps failing, contact your administrator."
)
# The OpenSearch step ends by keyword search's API deadline (osSemanticSearch/search.py
# _api_check_deadline: API Gateway's 29-second floor less its 2.5-second reserve for the answer, from when
# API Gateway received the request), so a slow or cold index (a first answer of 10-28 s seen live) costs the
# file details, not the request: each OpenSearch query waits at most the time left, with no retry, and no
# query starts with less than this left. The step then fails as any OpenSearch failure does.
OPENSEARCH_STEP_MIN_SECONDS = 0.5
SEARCH_BUSY_MESSAGE = "Search is busy right now. Try again in a moment."
# Error codes of a dependency that is throttling the call or briefly unable to serve it.
BUSY_ERROR_CODES = (
    "ThrottlingException",
    "TooManyRequestsException",
    "ServiceUnavailableException",
    "ModelNotReadyException",
    "ProvisionedThroughputExceededException",
    "RequestLimitExceeded",
)
EMBEDDING_FAILED_MESSAGE = (
    "The query could not be prepared for search. Try again; if it keeps failing, contact your administrator."
)
# Added to the ranking value of a hit whose file class the query names, never to its returned _score. A
# relevant match scores far above unrelated files (0.40 or more apart in measured runs), so the bonus
# reorders near-equal hits without lifting a weak file of the named type above a strong match of another.
INTENT_SCORE_BONUS = 0.1
# Terms aggregations per entity type, named and keyed as the keyword search returns them for that index.
AGGREGATION_FIELDS = {
    "file": ("str_fileext", "str_databaseid", "list_tags"),
    "asset": ("str_assettype", "str_databaseid", "list_tags"),
}
# Buckets per aggregation; the keyword search's terms size.
AGGREGATION_BUCKET_LIMIT = 1000
_SEGMENT_FIELDS = ("segmentKey", "segmentKind", "segmentLabel", "segmentStartMs", "segmentEndMs")
_WHOLE_FILE_SEGMENT_KIND = "none"


class OpenSearchConstraintsFailed(Exception):
    """The OpenSearch step could not apply the request's OpenSearch-only constraints."""


class SearchBusy(Exception):
    """A dependency kept refusing the work past the handler's own retries."""


class OpenSearchStepOutOfTime(Exception):
    """The OpenSearch step reached the API deadline before its next query (OPENSEARCH_STEP_MIN_SECONDS)."""


# The OpenSearch step's manager, one per container once its client is up (_opensearch_manager)
_search_manager = None


def _opensearch_manager(search_module):
    """The OpenSearch step's manager: built once per container with a client that does not retry, so a query
    that times out at the time left ends the step instead of starting again. A manager whose client did not
    come up is not kept; its query fails and the step degrades, and the next request builds a new one."""
    global _search_manager
    if _search_manager is None:
        manager = search_module.DualIndexSearchManager(max_retries=0, retry_on_timeout=False)
        if not manager.is_available():
            return manager
        _search_manager = manager
    return _search_manager


def _opensearch_module():
    """The /search module (``handlers.osSemanticSearch.search``), imported here and nowhere else in the
    vector family: the one admitted crossing into the OpenSearch family
    (tests/common/test_indexer_families_import_boundary.py). Every caller has ruled out OPENSEARCH_DISABLED
    first, so a deployment without OpenSearch never loads it or opensearch-py."""
    from handlers.osSemanticSearch import search as opensearch_search

    return opensearch_search


def _api_deadline(event) -> Optional[float]:
    """This request's API deadline, in ``time.monotonic()`` seconds: keyword search's
    (osSemanticSearch/search.py _api_check_deadline), from when API Gateway received the request, or
    SEARCH_REQUEST_MAX_SECONDS from now without a receipt time. None without an OpenSearch mode, because it
    bounds only the OpenSearch step, and when the /search module does not load; the step then loads it
    again and, if that fails too, degrades as before."""
    if opensearch_disabled:
        return None
    try:
        return _opensearch_module()._api_check_deadline(event)
    except Exception:
        logger.exception("The /search module did not load; the OpenSearch step has no API deadline")
        return None


def _time_left(deadline: Optional[float]) -> float:
    """The ``request_timeout`` of the OpenSearch step's next query: the seconds left before ``deadline``.
    Raises OpenSearchStepOutOfTime when fewer than OPENSEARCH_STEP_MIN_SECONDS are left or there is no
    deadline.

    shortcut: the requests transport applies the timeout to the connect and to each read separately, so a
    query that connects slowly and then reads slowly can run past the deadline; the step keeps one pooled
    client per container, so most queries do not connect. Bound the total time per query if that is seen."""
    if deadline is None:
        raise OpenSearchStepOutOfTime("no API deadline")
    left = deadline - time.monotonic()
    if left < OPENSEARCH_STEP_MIN_SECONDS:
        raise OpenSearchStepOutOfTime(f"{max(left, 0.0):.2f} s left before the API deadline")
    return left


def _store() -> DynamoDbVectorStore:
    return DynamoDbVectorStore(vector_table_name, vector_index_name, embedding_model_id, embedding_dimensions, dynamodb_client)


def _warning(code: str, message: str) -> Dict[str, str]:
    return {"code": code, "message": message}


@dataclass
class SearchPlan:
    """Which ``SearchVectors`` calls answer a request."""

    targets: List[Optional[str]]  # None is the one unpartitioned call
    targets_cut: bool
    databases_searched: int
    top_k: int
    # Targets holding records the caller may not open: their window is MAX_TOP_K whatever ``size``, and
    # whether it filled is not reported (see handle_nlp_search)
    partial_access: List[Optional[str]] = dataclass_field(default_factory=list)

    def window(self, target: Optional[str]) -> int:
        return MAX_TOP_K if target in self.partial_access else self.top_k


def _databases_read_in_full(claims_and_roles, databases: List[str], include_archived: bool) -> Set[str]:
    """The databases of ``databases`` in which the caller may open every asset the search can reach: the
    live ones, and with ``include_archived`` the archived ones too.

    This holds only when every asset GET policy line of the caller (``effective_object_policies``)
    constrains the database id alone, so one decision covers every asset of a database; that decision
    is Casbin's own, on an asset object of the database with no name, type or tags, in the live form and
    with ``include_archived`` also the archived ``<databaseId>#deleted`` form. It is a question about
    the policy, not about a record, so it is asked of the user's enforcer directly and writes no denial
    audit entry. Any line on another field, policy lines that cannot be given, or a failure leaves every
    database out: the caller is then treated as reading part of each."""
    if not databases or len(claims_and_roles.get("tokens", [])) == 0:
        return set()
    try:
        enforcer = CasbinEnforcer(claims_and_roles)
        lines = enforcer.effective_object_policies("asset", "GET")
        if not isinstance(lines, list):
            return set()
        for line in lines:
            for criterion in list(line.get("criteriaAnd") or []) + list(line.get("criteriaOr") or []):
                if criterion.get("field") != _DATABASE_ID_FIELD:
                    return set()
        covered = set()
        for database_id in databases:
            forms = [database_id] + ([f"{database_id}{DELETED_PARTITION_SUFFIX}"] if include_archived else [])
            if all(enforcer.service_object.enforce(
                    {"databaseId": form, "assetName": "", "tags": [], "assetType": "", "object__type": "asset"},
                    "GET") is True for form in forms):
                covered.add(database_id)
        return covered
    except Exception:
        logger.exception("Could not decide which databases the caller reads in full; treating access as partial")
        return set()


def _plan(request: NlpSearchRequestModel, accessible: List[str], live_count: int,
          read_in_full: Optional[Set[str]] = None) -> SearchPlan:
    """One unpartitioned call when the caller sees every live database and named none; else one call per
    accessible target, the named ones first when the request names databases. A target is of partial
    access unless the caller reads it in full (``read_in_full``); the unpartitioned call is of partial
    access unless the caller reads every accessible database in full."""
    accessible_set = set(accessible)
    if request.databaseIds:
        targets: List[Optional[str]] = list(dict.fromkeys(d for d in request.databaseIds if d in accessible_set))
    elif accessible and len(accessible) == live_count:
        targets = [None]
    else:
        targets = list(accessible)
    cut = len(targets) > MAX_TARGETS
    targets = targets[:MAX_TARGETS]
    searched = live_count if targets == [None] else len(targets)
    full = read_in_full if read_in_full is not None else set()
    partial = [t for t in targets
               if (not accessible_set <= full if t is None else t not in full)]
    return SearchPlan(targets, cut, searched, min(MAX_TOP_K, request.size * 2), partial)


def _filters_for(request: NlpSearchRequestModel, database_id: Optional[str], segment_kind: Optional[str]) -> Dict[str, str]:
    """Equality filters in the index's attribute order; every key is one of INLINE_FILTER_ATTRIBUTES."""
    filters: Dict[str, str] = {}
    if database_id is not None:
        filters["databaseId"] = database_id
    filters["isLatest"] = "true"
    if not request.includeArchived:
        filters["isArchived"] = "false"
    if len(request.fileClasses) == 1:
        filters["fileClass"] = request.fileClasses[0]
    if len(request.fileExtensions) == 1:
        filters["fileExt"] = request.fileExtensions[0]
    filters["embeddingModelId"] = embedding_model_id
    if segment_kind is not None:
        filters["segmentKind"] = segment_kind
    return filters


def _run_searches(store, vector: List[float], request: NlpSearchRequestModel, plan: SearchPlan) -> Tuple[List[VectorHit], bool, bool]:
    """Every planned call; returns the hits and whether any breadth / any depth window of a target the
    caller reads in full came back full. A target of partial access is searched with its own window
    (SearchPlan.window) and never counted as full: its window holds records the caller may not open."""
    jobs: List[Tuple[str, Optional[str], Dict[str, str]]] = []
    for target in plan.targets:
        jobs.append(("breadth", target, _filters_for(request, target, _WHOLE_FILE_SEGMENT_KIND)))
        if request.includeSegments:
            jobs.append(("depth", target, _filters_for(request, target, None)))

    def run(job):
        kind, target, filters = job
        top_k = plan.window(target)
        hits = store.search(vector, top_k=top_k, filters=filters)
        return kind, hits, target not in plan.partial_access and len(hits) >= top_k

    with ThreadPoolExecutor(max_workers=min(SEARCH_WORKERS, len(jobs))) as pool:
        results = list(pool.map(run, jobs))
    breadth_full = any(full for kind, _, full in results if kind == "breadth")
    depth_full = any(full for kind, _, full in results if kind == "depth")
    return [hit for _, hits, _ in results for hit in hits], breadth_full, depth_full


def _item_key(item: Dict[str, Any]) -> Tuple[str, str, str, str, str]:
    return (item["databaseId"], item["assetId"], item["filePath"], item.get("versionId", "null"), item.get("segmentKey", ""))


def _merge(hits: List[VectorHit]) -> List[VectorHit]:
    """Distance-ascending, one entry per item."""
    seen = set()
    merged = []
    for hit in sorted(hits, key=lambda h: h.distance):
        key = _item_key(hit.item)
        if key not in seen:
            seen.add(key)
            merged.append(hit)
    return merged


def _post_filter(hits: List[VectorHit], request: NlpSearchRequestModel) -> List[VectorHit]:
    """The multi-valued class/extension constraints the equality-only index cannot push down."""
    if len(request.fileClasses) > 1:
        hits = [h for h in hits if h.item.get("fileClass") in request.fileClasses]
    if len(request.fileExtensions) > 1:
        hits = [h for h in hits if h.item.get("fileExt") in request.fileExtensions]
    return hits


def _segment_ref(item: Dict[str, Any]) -> Dict[str, Any]:
    return {name: item.get(name) for name in _SEGMENT_FIELDS}


def _collapse_hits(hits: List[VectorHit]) -> List[Dict[str, Any]]:
    """One entry per (database, asset, path, version): the best item, how many of the file's items and
    segment items were candidates, and the winning segment when a segment won. ``hits`` is
    distance-ascending."""
    groups: Dict[Tuple[str, str, str, str], Dict[str, Any]] = {}
    for hit in hits:
        item = hit.item
        is_segment = item.get("segmentKind", _WHOLE_FILE_SEGMENT_KIND) != _WHOLE_FILE_SEGMENT_KIND
        key = (item["databaseId"], item["assetId"], item["filePath"], item.get("versionId", "null"))
        group = groups.get(key)
        if group is None:
            group = {"item": item, "distance": hit.distance, "segmentHits": 0, "items": 0,
                     "bestSegment": _segment_ref(item) if is_segment else None}
            groups[key] = group
        group["items"] += 1
        if is_segment:
            group["segmentHits"] += 1
    return list(groups.values())


def _order_by_intent(hits: List[Dict[str, Any]], classes: List[str]) -> List[Dict[str, Any]]:
    """Highest ranking value first: the similarity score, plus INTENT_SCORE_BONUS for a hit of a named
    class. Stable, so equal values keep their distance order; each hit's distance is left as it is."""
    if not classes:
        return hits
    wanted = set(classes)

    def ranking_value(hit: Dict[str, Any]) -> float:
        bonus = INTENT_SCORE_BONUS if hit["item"].get("fileClass") in wanted else 0.0
        return _score(hit["distance"]) + bonus

    return sorted(hits, key=ranking_value, reverse=True)


def _batch_get(keys: List[Dict[str, str]]) -> List[Dict[str, Any]]:
    """The asset rows of ``keys``, BATCH_GET_MAX_KEYS per call. Unprocessed keys are re-sent after an
    exponential back-off; keys still unprocessed after BATCH_GET_MAX_ATTEMPTS calls raise SearchBusy."""
    rows: List[Dict[str, Any]] = []
    for start in range(0, len(keys), BATCH_GET_MAX_KEYS):
        request = {asset_storage_table_name: {"Keys": keys[start:start + BATCH_GET_MAX_KEYS]}}
        attempt = 0
        while request:
            if attempt:
                if attempt >= BATCH_GET_MAX_ATTEMPTS:
                    raise SearchBusy(f"asset rows still unprocessed after {attempt} BatchGetItem calls")
                time.sleep(BATCH_GET_BACKOFF_BASE_SECONDS * (2 ** (attempt - 1)))
            response = dynamodb.batch_get_item(RequestItems=request)
            attempt += 1
            rows.extend(response.get("Responses", {}).get(asset_storage_table_name, []))
            request = response.get("UnprocessedKeys") or {}
    return rows


def _load_asset_rows(collapsed: List[Dict[str, Any]], include_archived: bool) -> Dict[Tuple[str, str], Dict[str, Any]]:
    """Asset rows by (databaseId, assetId); a row missing from the live partition is looked up under
    ``{db}#deleted`` only when archived items were asked for."""
    wanted = list(dict.fromkeys((h["item"]["databaseId"], h["item"]["assetId"]) for h in collapsed))
    rows: Dict[Tuple[str, str], Dict[str, Any]] = {}
    if not wanted:
        return rows
    for row in _batch_get([{"databaseId": db, "assetId": a} for db, a in wanted]):
        rows[(row["databaseId"], row["assetId"])] = row
    if include_archived:
        missing = [k for k in wanted if k not in rows]
        if missing:
            for row in _batch_get([{"databaseId": f"{db}{DELETED_PARTITION_SUFFIX}", "assetId": a} for db, a in missing]):
                rows[(row["databaseId"][: -len(DELETED_PARTITION_SUFFIX)], row["assetId"])] = row
    return rows


def _authorize(collapsed: List[Dict[str, Any]], rows: Dict[Tuple[str, str], Dict[str, Any]], claims_and_roles) -> List[Dict[str, Any]]:
    """Casbin per hit on the asset object; a hit is kept only when enforce() passes, so an empty token
    list yields an empty answer.

    Each hit is decided on its asset row as stored: an archived asset's row carries
    ``{databaseId}#deleted``, which ``enforce()`` decides on both the stored id and the database id,
    as the asset listings and keyword search do. A file of a live asset is decided on the live row."""
    if len(claims_and_roles.get("tokens", [])) == 0:
        return []
    enforcer = CasbinEnforcer(claims_and_roles)
    allowed = []
    for hit in collapsed:
        item = hit["item"]
        row = rows.get((item["databaseId"], item["assetId"]))
        if row is None:
            continue
        asset_object = {
            "databaseId": row.get("databaseId") or item["databaseId"],
            "assetName": row.get("assetName", ""),
            "tags": row.get("tags", []),
            "assetType": row.get("assetType", ""),
            "object__type": "asset",
        }
        if enforcer.enforce(asset_object, "GET"):
            hit["asset"] = row
            allowed.append(hit)
    return allowed


def _score(distance: float) -> float:
    return max(0.0, min(1.0, 1.0 - distance))


def _file_hit(hit: Dict[str, Any]) -> Dict[str, Any]:
    item, row, distance = hit["item"], hit["asset"], float(hit["distance"])
    version = item.get("versionId", "null")
    ext = item.get("fileExt", "none")
    source = {
        "str_rectype": "file",
        "str_databaseid": item["databaseId"],
        "str_assetid": item["assetId"],
        "str_key": item["filePath"],
        "str_fileext": "" if ext == "none" else ext,
        "str_assetname": row.get("assetName", ""),
        "str_assettype": row.get("assetType", ""),
        "list_tags": row.get("tags", []),
        "bool_archived": item.get("isArchived") == "true",
        "str_s3_version_id": "" if version == "null" else version,
        "num_filesize": int(item.get("fileSize") or 0),
    }
    if item.get("previewFileKey"):
        source["str_previewfilekey"] = item["previewFileKey"]
    return {
        "_index": VECTOR_INDEX_LABEL,
        "_id": f"{item['databaseId']}#{item['assetId']}#{item['filePath']}#{version}",
        "_score": _score(distance),
        "_index_type": "file",
        "_source": source,
        "_vector": {
            "distance": distance,
            "embeddingModelId": item.get("embeddingModelId", ""),
            "sourceModalities": item.get("sourceModalities", []),
            "indexedAt": item.get("indexedAt", ""),
            "fileClass": item.get("fileClass", ""),
            "segmentHits": hit["segmentHits"],
            "bestSegment": hit["bestSegment"],
        },
        "asset": row,
    }


def _asset_hits(file_hits: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Each asset's first file hit in ranking order, presented as an asset record; the assets keep
    that order, so an asset ranks by the boosted value of its best file and reports that file's score."""
    out: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for hit in file_hits:
        src, row = hit["_source"], hit["asset"]
        key = (src["str_databaseid"], src["str_assetid"])
        if key in out:
            continue
        out[key] = {
            "_index": VECTOR_INDEX_LABEL,
            "_id": f"{key[0]}#{key[1]}",
            "_score": hit["_score"],
            "_index_type": "asset",
            "_source": {
                "str_rectype": "asset",
                "str_databaseid": key[0],
                "str_assetid": key[1],
                "str_assetname": row.get("assetName", ""),
                "str_assettype": row.get("assetType", ""),
                "list_tags": row.get("tags", []),
                "bool_archived": src["bool_archived"],
                # The asset's own location, when the enrichment read one (_asset_index_step)
                **hit.get(ASSET_LOCATION_KEY, {}),
            },
            "_vector": hit["_vector"],
            "asset": row,
        }
    return list(out.values())


def _strip(hits: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [{k: v for k, v in hit.items() if k not in _INTERNAL_HIT_KEYS} for hit in hits]


def _aggregations(hits: List[Dict[str, Any]], fields: Tuple[str, ...]) -> Dict[str, Any]:
    """OpenSearch-style terms aggregations over every hit of the answer, before the ``size`` cut, for each
    of ``fields`` the hits carry: ``{"key", "doc_count"}`` buckets by count, then key, at most
    AGGREGATION_BUCKET_LIMIT, the rest summed in ``sum_other_doc_count``. A list field counts each value
    once per hit; an empty value makes no bucket, as an unset field indexes no term."""
    aggregations: Dict[str, Any] = {}
    for field in fields:
        carried = [hit["_source"][field] for hit in hits if field in hit["_source"]]
        if not carried:
            continue
        counts: Dict[str, int] = {}
        for value in carried:
            values = value if isinstance(value, list) else [value]
            for key in dict.fromkeys(v for v in values if isinstance(v, str) and v):
                counts[key] = counts.get(key, 0) + 1
        ordered = sorted(counts.items(), key=lambda pair: (-pair[1], pair[0]))
        aggregations[field] = {
            "doc_count_error_upper_bound": 0,
            "sum_other_doc_count": sum(count for _, count in ordered[AGGREGATION_BUCKET_LIMIT:]),
            "buckets": [{"key": key, "doc_count": count} for key, count in ordered[:AGGREGATION_BUCKET_LIMIT]],
        }
    return aggregations


def _total_relation(total: int, truncated: bool) -> str:
    """``hits.total.relation`` of an answer that searched: ``gte`` (a minimum) or ``eq`` (exact).

    A truncated answer is a minimum: a breadth window filled, not every database was searched, or a
    searched database holds records the caller may not open. Every
    other answer that found a readable hit is a minimum too, because the vector index answers
    ``SearchVectors`` with approximate nearest-neighbour (ANN) search
    (https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/VectorSearch.html): a weak match
    can be left out of an answer whose windows did not fill, so identical searches can differ in their
    weakest matches. A total of zero from an answer that is not truncated stays exact: ANN returns the
    nearest items whenever any item passes the filters, so an empty answer means nothing matched.
    ``nlp.truncated`` keeps its own meaning (a window filled, a database was not searched, or a searched
    database holds records the caller may not open); this relation does not feed it."""
    return "gte" if truncated or total > 0 else "eq"


def _envelope(hits, total, request, databases_searched, candidates, collapsed, class_intent, truncated, warnings,
              started, *, total_relation: str, aggregations=None) -> Dict[str, Any]:
    hits = _strip(hits)
    return {
        "took": int((time.monotonic() - started) * 1000),
        "timed_out": False,
        "_shards": {"total": 1, "successful": 1, "skipped": 0, "failed": 0},
        "hits": {
            "total": {"value": total, "relation": total_relation},
            "max_score": max(hit["_score"] for hit in hits) if hits else None,
            "hits": hits,
        },
        "aggregations": aggregations or {},
        "aggregationTotal": total,
        "nlp": {
            "query": request.query,
            "embeddingModelId": embedding_model_id,
            "databasesSearched": databases_searched,
            "candidatesEvaluated": candidates,
            "itemsCollapsed": collapsed,
            "classIntent": class_intent,
            "truncated": truncated,
        },
        "warnings": warnings,
    }


def _opensearch_constraints(request: NlpSearchRequestModel, search_module, databases: List[str],
                            index_type: str = "file") -> List[Dict[str, Any]]:
    """The OpenSearch-only constraints as ``bool.filter`` clauses for the ``index_type`` index (``file`` or
    ``asset``), built by the /search query builder from a keyword request that carries them and no text
    query, as keyword search builds them for that index; ``tags`` become a should-of-terms clause."""
    from models.search import SearchRequestModel

    keyword_request = SearchRequestModel(
        query=None,
        filters=request.filters or [],
        metadataQuery=request.metadataQuery,
        metadataSearchMode=request.metadataSearchMode or "both",
        geoSearch=request.geoSearch,
        includeArchived=request.includeArchived,
        entityTypes=[index_type],
    )
    builder = search_module.DualIndexQueryBuilder(DatabaseAccessManager())
    clauses = [builder._build_query_clause(keyword_request, databases, index_type)]
    if request.tags:
        clauses.append({"bool": {"should": [{"term": {"list_tags.keyword": tag}} for tag in request.tags], "minimum_should_match": 1}})
    return clauses


def _check_constraints_budget(request: NlpSearchRequestModel, ignored: List[str]) -> None:
    """Answer 400 before any search when the request's OpenSearch-only constraints would build a query over
    the engine's clause limit (``common.searchTerms.MAX_QUERY_CLAUSES``), as keyword search does for its
    finished query, instead of failing after the vector search with OpenSearchConstraintsFailed (#2362)."""
    index_type = "asset" if request.entityTypes == ["asset"] else "file"
    try:
        clauses = _opensearch_constraints(request, _opensearch_module(), ["budget-check"], index_type)
    except Exception as e:
        # A constraint that cannot be built fails closed, as the step does
        logger.exception("OpenSearch constraints could not be built")
        raise OpenSearchConstraintsFailed() from e
    try:
        validate_query_clauses([{"query": {"bool": {"filter": clauses}}}], request_fields_sent(request, ignored))
    except ValueError as error:
        raise VAMSGeneralErrorResponse(str(error))


def _opensearch_step(request: NlpSearchRequestModel, file_hits: List[Dict[str, Any]], warnings: List[Dict[str, str]],
                     deadline: Optional[float]) -> List[Dict[str, Any]]:
    """Constrain by the OpenSearch-only fields and enrich, as keyword search does for the entity type: a
    file answer is constrained by, and merges ``_source`` from, the file index; an asset answer is
    constrained by the asset index, which holds the asset metadata, tags and location the file documents
    do not (``_asset_index_step``). Loads the /search module (_opensearch_module) only once
    OPENSEARCH_DISABLED has been ruled out, so an OpenSearch-less deployment never loads opensearch-py. The
    hits go to OpenSearch in windows of OPENSEARCH_ENRICH_WINDOW ids, each query sized to its own window,
    so every hit is answered: an ``ids`` filter scores every document the same, and one query over more
    ids than its size would keep an arbitrary subset. The file index's preview key wins over the one the vector item
    captured at embedding time, which may be older.

    Every query ends by ``deadline``, the request's API deadline (_api_deadline): it waits at most the time
    left (_time_left), on a client that does not retry (_opensearch_manager), and none starts once too little
    is left. Running out of time is a failure like any other.

    A failure with no OpenSearch-only constraint in the request degrades to a warning and the hits stay
    as they were. With a constraint, the failure raises OpenSearchConstraintsFailed: the step decides
    which hits satisfy the constraint, so the unconstrained hits are never answered in its place."""
    if not file_hits:
        return file_hits
    try:
        from common.indexing.documentIds import build_file_document_id

        opensearch_search = _opensearch_module()
        manager = _opensearch_manager(opensearch_search)
        if request.entityTypes == ["asset"]:
            return _asset_index_step(request, opensearch_search, manager, file_hits, deadline)
        ids = [build_file_document_id(h["_source"]["str_databaseid"], h["_source"]["str_assetid"], h["_source"]["str_key"]) for h in file_hits]
        constrained = bool(request.opensearch_only_fields())
        shared_clauses: List[Dict[str, Any]] = []
        if constrained:
            databases = list(dict.fromkeys(h["_source"]["str_databaseid"] for h in file_hits))
            shared_clauses.extend(_opensearch_constraints(request, opensearch_search, databases))
        if not request.includeArchived:
            shared_clauses.append({"term": {"bool_archived": False}})
        kept = []
        for start in range(0, len(file_hits), OPENSEARCH_ENRICH_WINDOW):
            window_ids = ids[start:start + OPENSEARCH_ENRICH_WINDOW]
            window_hits = file_hits[start:start + OPENSEARCH_ENRICH_WINDOW]
            clauses = [{"ids": {"values": window_ids}}] + shared_clauses
            response = manager.client.search(
                index=manager.file_index, body={"size": len(window_ids), "query": {"bool": {"filter": clauses}}},
                request_timeout=_time_left(deadline),
            )
            by_id = {hit["_id"]: hit.get("_source", {}) for hit in response.get("hits", {}).get("hits", [])}
            for doc_id, hit in zip(window_ids, window_hits):
                source = by_id.get(doc_id)
                if source is None:
                    if not constrained:
                        kept.append(hit)
                    continue
                merged = dict(source)
                merged.update(hit["_source"])
                if source.get("str_previewfilekey"):
                    merged["str_previewfilekey"] = source["str_previewfilekey"]
                hit["_source"] = merged
                kept.append(hit)
        return kept
    except Exception as e:
        if request.opensearch_only_fields():
            logger.exception("OpenSearch step failed; the request's constraints could not be applied")
            raise OpenSearchConstraintsFailed() from e
        if isinstance(e, OpenSearchStepOutOfTime):
            logger.warning(f"OpenSearch enrichment stopped at the API deadline: {e}")
        else:
            logger.exception("OpenSearch enrichment failed")
        warnings.append(_warning("opensearch:enrichment_failed", ENRICHMENT_FAILED_MESSAGE))
        return file_hits


def _location_fields(source: Dict[str, Any]) -> Dict[str, Any]:
    """The location an indexed document carries, as the Map view reads it: its ``geo_MD_location`` and
    the LOCATION_METADATA_KEYS of its ``MD_`` object, nothing else."""
    fields: Dict[str, Any] = {}
    geo = source.get(GEO_LOCATION_FIELD)
    if isinstance(geo, dict) and geo:
        fields[GEO_LOCATION_FIELD] = geo
    metadata = source.get("MD_")
    if isinstance(metadata, dict):
        picked = {key: value for key, value in metadata.items()
                  if isinstance(key, str) and key.lower() in LOCATION_METADATA_KEYS}
        if picked:
            fields["MD_"] = picked
    return fields


def _asset_index_step(request: NlpSearchRequestModel, search_module, manager,
                      file_hits: List[Dict[str, Any]], deadline: Optional[float]) -> List[Dict[str, Any]]:
    """The OpenSearch step of an asset answer, in one read of the asset index per window of
    OPENSEARCH_ENRICH_WINDOW assets. Keyword search applies an asset search's constraints to the asset
    index, where the asset metadata, tags and location are, so this does too: with an OpenSearch-only
    constraint, the documents of every asset the file hits rank are asked with the constraint clauses
    built for the asset index, and only the file hits of the assets whose document matches are kept.
    Without one, only the first ``size`` assets (those ``_asset_hits`` returns) are read, for their
    location.

    The location the Map view plots comes from the same documents (D83): a file document carries its own
    file's location, never its asset's. Each document is read by the id the asset indexer writes for the
    record the hit was authorized on (``_authorize``): ``{databaseId}#{assetId}``, with ``#deleted`` on
    the database id of an archived record, so the fields come from a record the caller may already open,
    and only assets of authorized hits are asked. ``manager`` is the one ``_opensearch_step`` uses (from the
    vector family's one admitted OpenSearch import, _opensearch_module), and each read ends by ``deadline``
    as there. A failure raises, and ``_opensearch_step`` answers it: 503 under a constraint, the
    ``opensearch:enrichment_failed`` warning otherwise."""
    from common.indexing.documentIds import build_asset_document_id

    constrained = bool(request.opensearch_only_fields())
    assets: Dict[Tuple[str, str], str] = {}
    for hit in file_hits:
        key = (hit["_source"]["str_databaseid"], hit["_source"]["str_assetid"])
        if key not in assets and (constrained or len(assets) < request.size):
            archived = str(hit["asset"].get("databaseId") or "").endswith(DELETED_PARTITION_SUFFIX)
            assets[key] = build_asset_document_id(key[0], key[1], archived)
    shared_clauses: List[Dict[str, Any]] = []
    if constrained:
        databases = list(dict.fromkeys(key[0] for key in assets))
        shared_clauses = _opensearch_constraints(request, search_module, databases, "asset")
    ids = list(assets.values())
    matched = set()
    located: Dict[str, Dict[str, Any]] = {}
    for start in range(0, len(ids), OPENSEARCH_ENRICH_WINDOW):
        window_ids = ids[start:start + OPENSEARCH_ENRICH_WINDOW]
        response = manager.client.search(
            index=manager.asset_index,
            body={
                "size": len(window_ids),
                "_source": [GEO_LOCATION_FIELD, "MD_"] if request.enrich else False,
                "query": {"bool": {"filter": [{"ids": {"values": window_ids}}] + shared_clauses}},
            },
            request_timeout=_time_left(deadline),
        )
        for hit in response.get("hits", {}).get("hits", []):
            matched.add(hit["_id"])
            fields = _location_fields(hit.get("_source") or {}) if request.enrich else {}
            if fields:
                located[hit["_id"]] = fields
    kept = []
    for hit in file_hits:
        doc_id = assets.get((hit["_source"]["str_databaseid"], hit["_source"]["str_assetid"]))
        if constrained and doc_id not in matched:
            continue
        if doc_id in located:
            hit[ASSET_LOCATION_KEY] = located[doc_id]
        kept.append(hit)
    return kept


def _read_location_fields(table, key: str, keep_empty: bool, deadline: float) -> Dict[str, Any]:
    """The location fields (``_location_fields``) of the metadata the table holds under ``key``: one paged
    Query of the metadata table's index, the indexers' read, then their rules for the metadata object and
    ``geo_MD_location``. Raises OpenSearchStepOutOfTime once ``deadline`` has passed, and any read error."""
    kwargs: Dict[str, Any] = {
        "IndexName": METADATA_INDEX_NAME,
        "KeyConditionExpression": Key(METADATA_KEY_ATTRIBUTE).eq(key),
    }
    items: List[Dict[str, Any]] = []
    while True:
        if time.monotonic() >= deadline:
            raise OpenSearchStepOutOfTime("the location reads ran out of time")
        response = table.query(**kwargs)
        items.extend(response.get("Items", []))
        if "LastEvaluatedKey" not in response:
            break
        kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]
    metadata = metadata_from_records(items, keep_empty)
    source: Dict[str, Any] = {"MD_": metadata}
    geo = build_geo_location(metadata, key)
    if geo is not None:
        source[GEO_LOCATION_FIELD] = geo
    return _location_fields(source)


def _metadata_location_step(request: NlpSearchRequestModel, file_hits: List[Dict[str, Any]],
                            warnings: List[Dict[str, str]]) -> List[Dict[str, Any]]:
    """The location of each hit of the answer page when no OpenSearch mode is enabled, read from the metadata
    table as the indexers read it (#1738). Runs after ``_authorize``, so only a record the caller may open is
    read, and only the location keys (``_location_fields``) reach the answer, the same as keyword search's
    ``geo_MD_location`` and location ``MD_`` keys.

    An asset answer reads the first ``size`` distinct assets (those ``_asset_hits`` returns) under the asset's
    own key, and puts the fields under ASSET_LOCATION_KEY as ``_asset_index_step`` does; a file answer reads
    the first ``size`` hits under the file's key and merges the fields into the hit's ``_source``. Reads run on
    SEARCH_WORKERS threads, at most MAX_SIZE of them, and all end by LOCATION_STEP_SECONDS from now. A read that
    fails, or does not finish in time, leaves its hit without a location and adds one
    ``location:unavailable`` warning; the hits are always answered."""
    if not file_hits:
        return file_hits
    asset_answer = request.entityTypes == ["asset"]
    targets: List[Tuple[Dict[str, Any], str]] = []
    seen = set()
    for hit in file_hits:
        source = hit["_source"]
        asset_key = (source["str_databaseid"], source["str_assetid"])
        if asset_answer:
            if asset_key in seen:
                continue
            seen.add(asset_key)
            key = asset_metadata_key(*asset_key)
        else:
            key = file_metadata_key(asset_key[0], asset_key[1], source["str_key"])
        targets.append((hit, key))
        if len(targets) >= request.size:
            break
    failed = False
    executor = ThreadPoolExecutor(max_workers=max(1, min(SEARCH_WORKERS, len(targets))))
    try:
        table = dynamodb.Table(get_table_name(ResourceKeys.ASSET_FILE_METADATA_STORAGE_TABLE))
        deadline = time.monotonic() + LOCATION_STEP_SECONDS
        futures = [executor.submit(_read_location_fields, table, key, not asset_answer, deadline)
                   for _, key in targets]
        wait(futures, timeout=LOCATION_STEP_SECONDS)
        for (hit, _), future in zip(targets, futures):
            fields = None
            if future.done() and not future.cancelled() and future.exception() is None:
                fields = future.result()
            else:
                failed = True
                if future.done() and not future.cancelled():
                    logger.warning(f"Location read failed: {type(future.exception()).__name__}")
                future.cancel()
            if not fields:
                continue
            if asset_answer:
                hit[ASSET_LOCATION_KEY] = fields
            else:
                hit["_source"].update(fields)
    except Exception:
        logger.exception("Location reads failed")
        failed = True
    finally:
        executor.shutdown(wait=False, cancel_futures=True)
    if failed:
        warnings.append(_warning("location:unavailable", LOCATION_UNAVAILABLE_MESSAGE))
    return file_hits


def _parse_request(event) -> NlpSearchRequestModel:
    try:
        body = json.loads(event.get("body") or "{}")
    except (TypeError, ValueError):
        raise VAMSGeneralErrorResponse(INVALID_BODY_MESSAGE)
    return parse(body, model=NlpSearchRequestModel)


# The request fields that hold text the caller typed. As keyword search records its own
# (osSemanticSearch/search.py _SEARCH_TEXT_FIELDS, #1544), they go under the redacted searchText key and each
# filter's query_string with them; the ids, options and paging of the request stay as they are.
_SEARCH_TEXT_FIELDS = ("query", "metadataQuery", "tags")


def _search_request_parameters(request: NlpSearchRequestModel) -> Dict[str, Any]:
    """The request a natural-language search asked, under its API field names, with every free-text field
    moved under the redacted searchText key (common.auditSearchText)."""
    parameters = request.dict(by_alias=True, exclude_none=True)
    text: Dict[str, Any] = {}
    for name in _SEARCH_TEXT_FIELDS:
        value = parameters.pop(name, None)
        if value:
            text[name] = value
    filters = parameters.pop("filters", None)
    if isinstance(filters, list):
        text["filters"] = [item.get("query_string") for item in filters if isinstance(item, dict)]
        if filters:
            parameters["filterCount"] = len(filters)
    return search_text_parameters(parameters, text)


def _log_search(event, request: NlpSearchRequestModel, hits_returned: int) -> None:
    """Record the search as keyword search does (osSemanticSearch/search.py ``_log_search``): the request as
    asked, under its API field names and with the typed text redacted, and the number of hits returned.
    Never the hits, the query vector or a score."""
    log_action(event, "search", item_count=hits_returned,
               request_parameters=_search_request_parameters(request))


def handle_nlp_search(event, claims_and_roles, api_deadline: Optional[float] = None) -> APIGatewayProxyResponseV2:
    """Answer POST /search/nlp. ``api_deadline`` is lambda_handler's _api_deadline; without one it is taken
    now."""
    if api_deadline is None:
        api_deadline = _api_deadline(event)
    started = time.monotonic()
    request = _parse_request(event)
    warnings: List[Dict[str, str]] = []
    # Favorites live behind the usage metrics switch, as on POST /search: off answers 404, before any work.
    if request.favoritesOnly and not usage_metrics_enabled():
        return general_error(status_code=404, body={"message": "Not found"}, event=event)
    ignored = request.opensearch_only_fields()
    if opensearch_disabled and ignored:
        warnings.append(_warning("opensearch:fields_ignored", f"OpenSearch is not enabled; ignored: {', '.join(ignored)}"))
    elif ignored:
        _check_constraints_budget(request, ignored)
    # Every database the scan refuses and every hit _authorize refuses records an audit entry; inside
    # this block they are written in batches when the search ends, as keyword search does, instead of
    # one CloudWatch call each.
    with deferred_authorization_audit():
        # includeArchived controls archived assets and files, not deleted databases: the scan is always
        # over the live database rows (show_deleted=True would return ONLY the `#deleted` rows), as
        # /search does. Archived items of a live database are reached through the isArchived filter and
        # the `#deleted` asset partition below.
        accessible, live_count = DatabaseAccessManager().get_accessible_databases_with_count(
            claims_and_roles, show_deleted=False
        )
        plan = _plan(request, accessible, live_count,
                     _databases_read_in_full(claims_and_roles, accessible, request.includeArchived))
        class_intent = fileClassIntent.detect(request.query) if not request.fileClasses else []
        if not plan.targets:
            # Nothing was searched, so there is nothing approximate to count: the empty answer is exact.
            warnings.append(_warning("databases:none_accessible", "No searchable database is accessible to the caller"))
            _log_search(event, request, 0)
            return success(body=_envelope([], 0, request, 0, 0, 0, class_intent, False, warnings, started,
                                          total_relation="eq"))
        vector = embed_text(request.query, model_id=embedding_model_id, dimensions=embedding_dimensions,
                            purpose="query", client=bedrock_runtime_client)
        raw, breadth_full, depth_full = _run_searches(_store(), vector, request, plan)
        merged = _post_filter(_merge(raw), request)
        collapsed = _order_by_intent(_collapse_hits(merged), class_intent)
        # The unpartitioned call carries no databaseId filter, so it also reaches the archived items of a
        # database deleted since; only the live databases the caller reads are answered, as the
        # per-target calls (which filter on them) and keyword search answer.
        accessible_set = set(accessible)
        collapsed = [hit for hit in collapsed if hit["item"]["databaseId"] in accessible_set]
        # The window signals only say that more may match; they name no count of anything. They never
        # depend on records the caller may not open: a target of partial access always reports its window
        # as possibly incomplete, which is true there (access is checked after the closest matches are
        # chosen), and only the windows of targets the caller reads in full are checked for filling.
        partial = bool(plan.partial_access)
        truncated = breadth_full or plan.targets_cut or partial
        if partial:
            warnings.append(_warning("truncated:window", PARTIAL_ACCESS_WINDOW_MESSAGE))
        elif breadth_full:
            warnings.append(_warning("truncated:window", f"A result window of {plan.top_k} filled; more files may match"))
        if plan.targets_cut:
            warnings.append(_warning("truncated:targets", f"Only the first {MAX_TARGETS} accessible databases were searched"))
        if depth_full and not breadth_full and not partial:
            warnings.append(_warning("segments:window_full", f"A segment window of {plan.top_k} filled; more segments may match"))
        authorized = _authorize(collapsed, _load_asset_rows(collapsed, request.includeArchived), claims_and_roles)
        # The diagnostics count the vector items of the files the caller may open, never one of a file
        # _authorize refused.
        candidates = sum(hit["items"] for hit in authorized)
        items_collapsed = candidates - len(authorized)
        file_hits = [_file_hit(h) for h in authorized]
        if not opensearch_disabled and (request.enrich or ignored):
            file_hits = _opensearch_step(request, file_hits, warnings, api_deadline)
        elif opensearch_disabled and request.enrich:
            file_hits = _metadata_location_step(request, file_hits, warnings)
    result = _asset_hits(file_hits) if request.entityTypes == ["asset"] else file_hits
    usage_on = usage_metrics_enabled()
    entity = request.entityTypes[0]
    user_id = claims_and_roles["tokens"][0]
    filtered_by_usage = request.favoritesOnly or request.totalDownloadsMin is not None \
        or request.totalDownloadsMax is not None or request.lastUploadFrom or request.lastUploadTo
    if filtered_by_usage:
        # Applied to the whole ranked answer (after the Tier 2 checks above), so the total and the facets
        # count what the filter keeps. With the switch off no counter exists: a counter filter keeps nothing
        # that has no activity (a lower bound above zero or an upload bound), as an index without the field.
        result = filter_hits_by_usage(
            result, entity, user_id, favorites_only=request.favoritesOnly,
            downloads_min=request.totalDownloadsMin, downloads_max=request.totalDownloadsMax,
            upload_from=request.lastUploadFrom, upload_to=request.lastUploadTo) if usage_on else \
            ([] if (request.favoritesOnly or request.lastUploadFrom or request.lastUploadTo
                    or (request.totalDownloadsMin or 0) > 0) else result)
    page = result[: request.size]
    if request.includeMetrics and usage_on:
        attach_usage_to_hits(page, entity, user_id)
    body = _envelope(
        page, len(result), request, plan.databases_searched, candidates,
        items_collapsed, class_intent, truncated, warnings, started,
        total_relation=_total_relation(len(result), truncated),
        aggregations=_aggregations(result, AGGREGATION_FIELDS[request.entityTypes[0]]),
    )
    _log_search(event, request, len(page))
    return success(body=body)


@audited_handler
def lambda_handler(event, context: LambdaContext) -> APIGatewayProxyResponseV2:
    # First, as in keyword search, so the deadline's fallback without a receipt time runs from the handler's
    # start
    api_deadline = _api_deadline(event)
    claims_and_roles = request_to_claims(event)
    try:
        path = event["requestContext"]["http"]["path"]
        method = event["requestContext"]["http"]["method"]
        method_allowed_on_api = False
        if len(claims_and_roles.get("tokens", [])) > 0:
            if CasbinEnforcer(claims_and_roles).enforceAPI(event):
                method_allowed_on_api = True
        if not method_allowed_on_api:
            return authorization_error()
        if method == "POST" and API_SEARCH_NLP.matches(path):
            return handle_nlp_search(event, claims_and_roles, api_deadline)
        return validation_error(body={"message": ROUTE_NOT_SERVED_MESSAGE}, event=event)
    except ValidationError as v:
        # A refused request is the caller's mistake, not a fault: WARNING, not ERROR, and no traceback.
        logger.warning(f"Request refused by validation: {v}")
        return validation_error(body={"message": validation_error_message(v)}, event=event)
    except VectorIndexNotReady:
        logger.warning("SearchVectors refused: the vector index is not ready")
        return service_unavailable(body={"message": INDEX_BUILDING_MESSAGE}, event=event)
    except OpenSearchConstraintsFailed:
        return service_unavailable(body={"message": CONSTRAINTS_FAILED_MESSAGE}, event=event)
    except SearchBusy as e:
        logger.warning(f"Search dependency busy: {e}")
        return service_unavailable(body={"message": SEARCH_BUSY_MESSAGE}, event=event)
    except (ReadTimeoutError, ConnectTimeoutError, EndpointConnectionError) as e:
        logger.warning(f"Search dependency did not answer in time: {type(e).__name__}")
        return service_unavailable(body={"message": SEARCH_BUSY_MESSAGE}, event=event)
    except ClientError as e:
        code = e.response.get("Error", {}).get("Code", "")
        if code in BUSY_ERROR_CODES:
            logger.warning(f"Search dependency throttled the request: {code}")
            return service_unavailable(body={"message": SEARCH_BUSY_MESSAGE}, event=event)
        logger.exception("Internal error")
        return internal_error(event=event)
    except (FavoritesUnavailable, UsageUnavailable) as e:
        # A favorites or counter read a filter needs failed: an error, never an empty or unfiltered answer.
        logger.error(f"Usage read failed for a natural-language search ({type(e).__name__})")
        return internal_error(event=event)
    except EmbeddingModelError as e:
        logger.exception(f"Query embedding failed: {e.code}")
        return general_error(body={"message": EMBEDDING_FAILED_MESSAGE}, event=event)
    except VAMSGeneralErrorResponse as v:
        return general_error(body={"message": str(v)}, event=event)
    except Exception:
        logger.exception("Internal error")
        return internal_error(event=event)
