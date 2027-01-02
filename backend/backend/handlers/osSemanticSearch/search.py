"""
Enhanced search handler for VAMS dual-index OpenSearch system.
Supports searching across separate asset and file indexes with advanced metadata capabilities.

Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: Apache-2.0
"""

import os
import boto3
import json
import math
import re
import time
from datetime import datetime
from typing import Dict, List, Optional, Any, Tuple, Set
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError
from botocore.config import Config
from aws_lambda_powertools.utilities.typing import LambdaContext
from aws_lambda_powertools.utilities.parser import parse, ValidationError
from common.resourceNames import get_table_name, ResourceKeys
from common.deployTimeValues import DeployTimeKeys, resolve_together
from common.databaseAccess import DatabaseAccessManager  # noqa: F401 -- the search routes' pre-filter, also addressed as handlers.osSemanticSearch.search.DatabaseAccessManager
from common.apiRoutes import API_SEARCH, API_SEARCH_SIMPLE
from common.validators import validate
from common.usageMetrics import usage_metrics_enabled
from common.usageMetricsIndex import field_names as usage_field_names, all_field_names as all_usage_field_names
from common.usageMetricsRegistry import ENTITY_ASSET, ENTITY_FILE
from common.searchUsage import (
    FavoritesUnavailable,
    add_filter,
    caller_favorite_assets,
    favorites_filter_clause,
    mark_favorite_hits,
)
from common.searchTerms import (
    MAX_SEARCH_TERMS, TOO_MANY_TERMS_MESSAGE, distinct_words, request_fields_sent, validate_query_clauses, keyword_contains_clauses, parse_search_terms,
    value_copy_contains_clause,
)
from common.indexing.valueCopies import ATTRIBUTE_VALUES_FIELD, METADATA_VALUES_FIELD

# What the explanations call the lower-cased value copy fields
VALUE_COPY_LABELS = {METADATA_VALUES_FIELD: "metadata value", ATTRIBUTE_VALUES_FIELD: "attribute value"}
from common.dynamodb import validate_pagination_info, batch_get_items
from common.searchAuthzFilter import (
    ASSET_INDEX, FILE_INDEX, MATCH_ALL, MATCH_NONE, SearchAuthzFilter, build_asset_search_authz_filters,
)
from handlers.authz import CasbinEnforcer
from handlers.auth import request_to_claims
from customLogging.logger import safeLogger
from customLogging.auditLogging import deferred_authorization_audit, audited_handler, log_action
from common.auditSearchText import search_text_parameters
from common.eventLogSummary import exception_log_summary, query_clause_log_summary
from models.common import APIGatewayProxyResponseV2, internal_error, success, validation_error, general_error, authorization_error, service_unavailable, VAMSGeneralErrorResponse, validation_error_message
from models.search import (
    SearchRequestModel, SimpleSearchRequestModel, SearchResponseModel, SearchHitModel, SearchHitExplanationModel,
    AggregationModel, IndexMappingResponseModel
)

# Configure AWS clients with retry configuration
retry_config = Config(
    retries={
        'max_attempts': 5,
        'mode': 'adaptive'
    }
)

dynamodb = boto3.resource('dynamodb', config=retry_config)
logger = safeLogger(service_name="DualIndexSearch")

# Global variables for claims and roles
claims_and_roles = {}

# Both search endpoints fetch from offset 0 and page in Python, because the requested
# page is cut only after per-hit Casbin filtering and after the two indexes' hits are
# merged into one order. Asking for (from + size) * multiplier records leaves enough
# behind the filter to fill the page. OpenSearch refuses from + size beyond its default
# max_result_window, which is also the ceiling the request models validate against.
AUTH_FILTER_BUFFER_MULTIPLIER = 2.0
OPENSEARCH_MAX_RESULT_WINDOW = 10000

# Hits of a role whose rules the index cannot decide are checked one by one after the query, so a
# window can hold fewer readable hits than the requested page needs. The search then fetches a window
# up to SEARCH_FILL_GROWTH_FACTOR times larger, until the page is full, the indexes have no more
# candidates, or a bound is reached: OPENSEARCH_MAX_RESULT_WINDOW per index, and SEARCH_FILL_MAX_SECONDS
# for the fetches and every per-hit check together. The number of windows is not a bound: each
# window is at least twice the last and none exceeds OPENSEARCH_MAX_RESULT_WINDOW, so the loop ends
# after a few fetches anyway. The next window is sized so its fetch and its new checks, predicted from
# the time each has taken so far, end inside the bound; the checks stop at the bound, and the answer is
# then the hits checked so far, in order. The hits an earlier window checked count as checked in every
# larger window, so a larger window whose fetch ends past the bound still answers them (#1773). A search
# stopped by a bound reports its total as a minimum, and one whose checks the time bound cut short also
# carries SEARCH_TIME_BOUND_WARNING_CODE.
#
# The checks stop at one of two deadlines (_check_deadlines). The fill deadline, SEARCH_FILL_MAX_SECONDS
# after the search started, bounds every larger window's fetch and checks, and the first window's checks
# past the requested page. The first window's checks until the requested page is full stop at the page
# deadline instead: the fill deadline, or SEARCH_FIRST_WINDOW_CHECK_SHARE of the bound after the first
# fetch answered when that is later. So a first fetch that ends late (a cold index after idle time:
# 10-28 s seen live, #1590, #1763) still has the hits it fetched for the requested page checked rather
# than dropped unchecked, and a warm search, whose first fetch ends inside the first half of the bound,
# keeps the fill deadline throughout. Neither deadline passes the API deadline (_api_check_deadline).
# One fetch started inside the bound can still run past it.
SEARCH_FILL_GROWTH_FACTOR = 4
SEARCH_FILL_MAX_SECONDS = 10.0
SEARCH_FIRST_WINDOW_CHECK_SHARE = 0.5

# The API deadline (#1763): when the checks stop so that the answer still reaches API Gateway before its
# integration timeout ends the request with a 504. getConfig() enforces API_GATEWAY_TIMEOUT_FLOOR_SECONDS
# as the FLOOR of app.api.apiGatewayRest.apiGatewayTimeoutTime (API_GATEWAY_DEFAULT_TIMEOUT_SECONDS in
# infra/config/config.ts), so the arithmetic holds for every deployment. It runs from
# requestContext.requestTimeEpoch, when API Gateway received the request, so this function's cold start
# and the authorizer count against it; the integration timeout starts after the authorizer, so the
# deadline is never later than the API's. This Lambda's own timeout is not the API's, so
# context.get_remaining_time_in_millis() is deliberately not used.
#
#   after the checks stop : ~0.1 s one decision past the deadline (a SEARCH_DECISION_CHUNK parent-row read)
#                           + ~0.5 s response processing, the batched refused-hit audit writes and
#                           serialisation (0.5-0.7 s measured from the bound to the end of the function on
#                           cold first searches, 2026-11) + ~0.2 s the request's audit flush (at most
#                           AUDIT_FLUSH_DEADLINE_SECONDS, 1.5 s, when CloudWatch Logs is slow) + ~0.2 s API
#                           Gateway overhead and the transfer = ~1.0 s, ~2.3 s with a slow audit flush
#   reserve               : SEARCH_RESPONSE_RESERVE_SECONDS = 2.5 s, so the checks stop 26.5 s after API
#                           Gateway received the request
#
# Without a usable receipt time (a direct invoke, a test) the time spent before the handler is unknown, and
# the checks stop SEARCH_REQUEST_MAX_SECONDS after the handler started, as they stopped after the search
# started before #1763: that leaves 9 s of the floor for an unmeasured cold start (~2 s measured, ~4 s
# worst) and the reserve.
API_GATEWAY_TIMEOUT_FLOOR_SECONDS = 29
SEARCH_RESPONSE_RESERVE_SECONDS = 2.5
SEARCH_REQUEST_MAX_SECONDS = 20.0
# A receipt time up to this far ahead of this function's clock is read as now (clock skew); one further
# ahead, or older than API_GATEWAY_TIMEOUT_FLOOR_SECONDS, is not a live request's and is not used.
REQUEST_TIME_SKEW_TOLERANCE_SECONDS = 1.0
# File hits' parent rows are read in groups of this many while the hits are checked, so the bound is
# checked between reads rather than after one read of a whole window
SEARCH_DECISION_CHUNK = 100
# The warning a search answer carries when the time bound stopped the per-hit checks before the hits of
# the requested page were all checked: the page lists fewer records than match, and the total is a minimum.
# The same {code, message} shape as the natural-language search's warnings.
SEARCH_TIME_BOUND_WARNING_CODE = "truncated:time"
SEARCH_TIME_BOUND_WARNING_MESSAGE = ("The search reached its time limit before every match on this page was "
                                     "checked, so the page may list fewer records than match and the total is "
                                     "a minimum. Try again, or narrow the search.")

# Load environment variables with error handling. The OpenSearch parameter names are optional: a
# deployment without an OpenSearch mode sets OPENSEARCH_DISABLED and this module still imports.
try:
    asset_storage_table_name = get_table_name(ResourceKeys.ASSET_STORAGE_TABLE)
    opensearch_asset_index_ssm_param = os.environ.get("OPENSEARCH_ASSET_INDEX_SSM_PARAM", "")
    opensearch_file_index_ssm_param = os.environ.get("OPENSEARCH_FILE_INDEX_SSM_PARAM", "")
    opensearch_endpoint_ssm_param = os.environ.get("OPENSEARCH_ENDPOINT_SSM_PARAM", "")
    opensearch_type = os.environ.get("OPENSEARCH_TYPE", "serverless")
    # 'true' on a deployment built without OpenSearch, which has no index or endpoint parameters
    opensearch_disabled = os.environ.get("OPENSEARCH_DISABLED", "false").lower() == "true"
except Exception as e:
    logger.exception("Failed loading environment variables or resolving resource names")
    raise e

class SearchServiceUnavailable(Exception):
    """OpenSearch is enabled but cannot serve the request now: a setting could not be read or the client
    could not be created. Answered 503 with SEARCH_UNAVAILABLE_MESSAGE; the cause stays in the log."""


def opensearch_settings() -> Dict[str, str]:
    """The OpenSearch endpoint and the two index names, on first OpenSearch use (so a deployment
    without OpenSearch imports, and init makes no read). They come from the resource names the
    import-time table lookup already loaded (common.deployTimeValues), with no Parameter Store call;
    while a deployment is still adding them, all three are read from aos/* through
    common.ssmParameters, which bounds each read, caches the value per container and backs off after
    a throttled read. A value that cannot be resolved raises SearchServiceUnavailable; the parameter
    name is logged, never returned to the caller."""
    try:
        endpoint, asset_index, file_index = resolve_together(
            (DeployTimeKeys.OPENSEARCH_ENDPOINT, DeployTimeKeys.OPENSEARCH_ASSET_INDEX_NAME,
             DeployTimeKeys.OPENSEARCH_FILE_INDEX_NAME),
            (opensearch_endpoint_ssm_param, opensearch_asset_index_ssm_param, opensearch_file_index_ssm_param))
        return {"asset_index": asset_index, "file_index": file_index, "endpoint": endpoint}
    except Exception as e:
        logger.warning(f"OpenSearch settings could not be read from Parameter Store: {type(e).__name__}")
        raise SearchServiceUnavailable() from e


SEARCH_NOT_AVAILABLE_MESSAGE = "Search is not available when OpenSearch feature is not enabled"
# The answer when OpenSearch is enabled but cannot serve the request now (see SearchServiceUnavailable).
SEARCH_UNAVAILABLE_MESSAGE = "Search is temporarily unavailable. Try again in a moment."


def _not_available() -> APIGatewayProxyResponseV2:
    """404: the deployment was built without OpenSearch."""
    return general_error(body={"message": SEARCH_NOT_AVAILABLE_MESSAGE}, status_code=404)


def _search_unavailable(event: Optional[Dict[str, Any]] = None) -> APIGatewayProxyResponseV2:
    """503: OpenSearch is enabled, but its client could not be created or its settings read."""
    return service_unavailable(body={"message": SEARCH_UNAVAILABLE_MESSAGE}, event=event)

# Initialize DynamoDB tables
asset_storage_table = dynamodb.Table(asset_storage_table_name)

#######################
# OpenSearch Client Management
#######################

class DualIndexSearchManager:
    """Manages OpenSearch search operations across dual indexes"""
    
    def __init__(self, max_retries: int = 3, retry_on_timeout: bool = True):
        """``max_retries`` and ``retry_on_timeout`` go to the OpenSearch client. Natural-language search's
        OpenSearch step passes 0 and False, so a query that times out at the time its deadline leaves is not
        started again."""
        self.client = None
        self.asset_index = None
        self.file_index = None
        if not opensearch_disabled:
            settings = opensearch_settings()
            self.asset_index = settings["asset_index"]
            self.file_index = settings["file_index"]
            self._initialize_client(settings["endpoint"], max_retries, retry_on_timeout)
    
    def _initialize_client(self, endpoint: str, max_retries: int = 3, retry_on_timeout: bool = True):
        """Initialize OpenSearch client; on failure the manager stays unavailable."""
        try:
            from opensearchpy import OpenSearch, RequestsHttpConnection, AWSV4SignerAuth
            
            # Create OpenSearch client
            host = endpoint.replace('https://', '').replace('http://', '')
            region = os.environ.get('AWS_REGION', 'us-east-1')
            service = 'aoss' if opensearch_type == 'serverless' else 'es'
            
            # Use AWSV4SignerAuth which uses boto3 credentials automatically
            credentials = boto3.Session().get_credentials()
            awsauth = AWSV4SignerAuth(credentials, region, service)
            
            self.client = OpenSearch(
                hosts=[{'host': host, 'port': 443}],
                http_auth=awsauth,
                use_ssl=True,
                verify_certs=True,
                connection_class=RequestsHttpConnection,
                pool_maxsize=20,
                timeout=30,
                max_retries=max_retries,
                retry_on_timeout=retry_on_timeout
            )
            
            logger.info(f"Initialized dual-index OpenSearch client - Asset: {self.asset_index}, File: {self.file_index}")
        except Exception as e:
            logger.exception(f"Failed to initialize OpenSearch client: {e}")
            self.client = None
    
    def is_available(self) -> bool:
        """Check if OpenSearch is available"""
        return self.client is not None
    
    @staticmethod
    def _sort_entry(sort_item: Any) -> Tuple[Optional[str], bool]:
        """Resolve one OpenSearch sort entry to (source field name, descending).

        Mirrors OpenSearch's own defaults: `_score` sorts descending, a bare field name
        ascending, and an explicit `{"order": "desc"}` wins. The `.keyword` subfield the
        query builder appends exists only in the index mapping, so it is stripped to
        reach the value stored in `_source`.
        """
        field = None
        order = None
        if isinstance(sort_item, str):
            field = sort_item
        elif isinstance(sort_item, dict) and sort_item:
            field = next(iter(sort_item))
            config = sort_item[field]
            if isinstance(config, dict):
                order = config.get("order")
            elif isinstance(config, str):
                order = config
        if not isinstance(field, str) or not field:
            return None, False

        if order in ("asc", "desc"):
            descending = order == "desc"
        else:
            descending = field == "_score"

        if field.endswith(".keyword"):
            field = field[: -len(".keyword")]
        return field, descending

    @staticmethod
    def _sort_value(value: Any) -> Tuple[int, Any]:
        """Map a hit value onto a totally ordered key.

        Hits merged from two indexes can carry different types (or nothing) for the same
        sort field, and comparing those directly raises TypeError, which would discard the
        ordering entirely. The leading rank groups missing / numeric / textual values so
        every pair is comparable. A string compares by code point, which is the order of its
        UTF-8 bytes, the order OpenSearch sorts a keyword in.
        """
        if value is None:
            return (0, "")
        if isinstance(value, bool):
            return (1, int(value))
        if isinstance(value, (int, float)):
            return (1, value)
        if isinstance(value, (list, tuple)):
            return DualIndexSearchManager._sort_value(value[0]) if value else (0, "")
        return (2, str(value))

    @staticmethod
    def _merge_sort_key(value: Any, descending: bool) -> Tuple[int, Tuple[int, Any]]:
        """The key one sort pass of the merge orders a hit by, as OpenSearch orders the same value.

        OpenSearch puts a document without a value last in either direction, and sorts a document
        with several values by its smallest value ascending and its largest descending. The merge
        must order two hits of the same index exactly as that index did, or the merged list stops
        being in true order (see ``_ordered_prefix_length``) and pages repeat or skip records.
        """
        values = [v for v in (value if isinstance(value, (list, tuple)) else [value]) if v is not None]
        if not values:
            # Last in either direction: after every value ascending, and, because the pass runs
            # with reverse=True, still after every value descending.
            return (0 if descending else 1, (0, ""))
        keys = [DualIndexSearchManager._sort_value(v) for v in values]
        return (1 if descending else 0, max(keys) if descending else min(keys))

    def _sort_combined_results(self, hits: List[Dict], sort_config: List) -> List[Dict]:
        """Order hits merged from the asset and file indexes into one sequence.

        Each index answers its own query already sorted, so a plain concatenation leaves
        every asset hit ahead of every file hit -- and the caller's page, sliced off the
        head, then contains asset hits only. Sorting is applied least-significant key
        first; Python's sort is stable, so the passes compose into the multi-key order
        while letting each key keep its own direction.

        Args:
            hits: List of search hits to sort
            sort_config: Sort configuration from OpenSearch query

        Returns:
            Sorted list of hits
        """
        if not sort_config or not hits:
            return hits

        logger.info(f"[Sort] Sorting {len(hits)} combined results with config: {sort_config}")

        try:
            ordered = list(hits)
            applied = 0
            for sort_item in reversed(list(sort_config)):
                field, descending = self._sort_entry(sort_item)
                if field is None:
                    continue
                if field == "_score":
                    ordered.sort(key=lambda hit: self._sort_value(hit.get("_score", 0)),
                                 reverse=descending)
                else:
                    ordered.sort(
                        key=lambda hit: self._merge_sort_key(hit.get("_source", {}).get(field), descending),
                        reverse=descending,
                    )
                applied += 1
            logger.info(f"[Sort] Applied {applied} sort keys to {len(ordered)} hits")
            return ordered
        except Exception as e:
            logger.warning(f"[Sort] Error sorting combined results: {e}, returning unsorted")
            return hits

    def get_index_mappings(self) -> Dict[str, Any]:
        """Get mappings for both indexes"""
        if not self.is_available():
            raise VAMSGeneralErrorResponse("Search service is not available")
        
        try:
            asset_mapping = self.client.indices.get_mapping(self.asset_index)
            file_mapping = self.client.indices.get_mapping(self.file_index)
            
            return {
                "asset_index": asset_mapping.get(self.asset_index, {}),
                "file_index": file_mapping.get(self.file_index, {})
            }
        except Exception as e:
            logger.exception(f"Error getting index mappings: {e}")
            raise VAMSGeneralErrorResponse("Error retrieving search index mappings")
    
    def search_dual_index(self, asset_query: Dict[str, Any], file_query: Dict[str, Any], 
                         entity_types: List[str]) -> Dict[str, Any]:
        """Execute search across both indexes based on entity types"""
        if not self.is_available():
            raise VAMSGeneralErrorResponse("Search service is not available")
        
        try:
            results = {
                "took": 0,
                "timed_out": False,
                "_shards": {"total": 0, "successful": 0, "skipped": 0, "failed": 0},
                "hits": {"hits": [], "total": {"value": 0, "relation": "eq"}},
                "aggregations": {}
            }
            
            # Tracks whether both indexes contributed hits, which is what makes the merge
            # sort below necessary; a single index answers already sorted.
            indexes_with_hits = 0

            # Search asset index if requested
            if not entity_types or "asset" in entity_types:
                logger.info("Searching asset index")
                asset_response = self.client.search(body=asset_query, index=self.asset_index)

                # Update timing and shard info
                results["took"] += asset_response.get("took", 0)
                results["timed_out"] = results["timed_out"] or asset_response.get("timed_out", False)
                asset_shards = asset_response.get("_shards", {})
                results["_shards"]["total"] += asset_shards.get("total", 0)
                results["_shards"]["successful"] += asset_shards.get("successful", 0)
                results["_shards"]["skipped"] += asset_shards.get("skipped", 0)
                results["_shards"]["failed"] += asset_shards.get("failed", 0)
                
                # Add hits with index identifier
                asset_hits = asset_response.get("hits", {}).get("hits", [])
                if asset_hits:
                    indexes_with_hits += 1
                for hit in asset_hits:
                    hit["_index_type"] = "asset"
                    results["hits"]["hits"].append(hit)

                # Merge aggregations
                if "aggregations" in asset_response:
                    results["aggregations"].update(asset_response["aggregations"])
                
                # Update total count
                asset_total = asset_response.get("hits", {}).get("total", {}).get("value", 0)
                results["hits"]["total"]["value"] += asset_total
            
            # Search file index if requested
            if not entity_types or "file" in entity_types:
                logger.info("Searching file index")
                file_response = self.client.search(body=file_query, index=self.file_index)
                
                # Update timing and shard info
                results["took"] += file_response.get("took", 0)
                results["timed_out"] = results["timed_out"] or file_response.get("timed_out", False)
                file_shards = file_response.get("_shards", {})
                results["_shards"]["total"] += file_shards.get("total", 0)
                results["_shards"]["successful"] += file_shards.get("successful", 0)
                results["_shards"]["skipped"] += file_shards.get("skipped", 0)
                results["_shards"]["failed"] += file_shards.get("failed", 0)
                
                # Add hits with index identifier
                file_hits = file_response.get("hits", {}).get("hits", [])
                if file_hits:
                    indexes_with_hits += 1
                for hit in file_hits:
                    hit["_index_type"] = "file"
                    results["hits"]["hits"].append(hit)

                # Merge aggregations (combine with asset aggregations)
                if "aggregations" in file_response:
                    for agg_name, agg_data in file_response["aggregations"].items():
                        if agg_name in results["aggregations"]:
                            results["aggregations"][agg_name] = self._merge_aggregation(
                                results["aggregations"][agg_name], agg_data
                            )
                        else:
                            results["aggregations"][agg_name] = agg_data
                
                # Update total count
                file_total = file_response.get("hits", {}).get("total", {}).get("value", 0)
                results["hits"]["total"]["value"] += file_total
            
            # Merge-sort the two indexes' hits into one global order. Appending the file
            # hits after the asset hits puts every asset ahead of every file, so the page
            # the response processor slices off the head would carry asset hits only.
            # The file query's sort comes first: its tiebreaker keys extend the asset
            # query's (SORT_TIEBREAKER_FIELDS), so the merge orders two hits of either
            # index exactly as that index did.
            sort_config = file_query.get("sort") or asset_query.get("sort") or ["_score"]
            if indexes_with_hits > 1:
                results["hits"]["hits"] = self._sort_combined_results(
                    results["hits"]["hits"], sort_config
                )

            return results
            
        except Exception as e:
            # The engine's error text can quote a fragment of the query (a parse error names the
            # typed text), and logger.exception adds it again in the traceback: log class and status.
            logger.error(f"Error executing dual-index search: {exception_log_summary(e)}")
            raise VAMSGeneralErrorResponse("Error executing search query")

    @classmethod
    def _merge_aggregation(cls, existing: Dict[str, Any], incoming: Dict[str, Any]) -> Dict[str, Any]:
        """One index's aggregation combined with the other's under the same name.

        Facets are filter aggregations wrapping a terms aggregation, so the buckets sit in the
        nested ``filtered_*`` sub-aggregation; sub-aggregations both sides carry are merged at
        every level. Bucket counts are summed per key and kept in terms order (count descending,
        then key); document counts are summed.
        """
        merged = dict(existing)
        for name, value in incoming.items():
            current = merged.get(name)
            if name == "buckets" and isinstance(value, list) and isinstance(current, list):
                counts: Dict[Any, int] = {}
                for bucket in current + value:
                    key = bucket.get("key")
                    counts[key] = counts.get(key, 0) + int(bucket.get("doc_count", 0) or 0)
                merged[name] = sorted(
                    ({"key": key, "doc_count": count} for key, count in counts.items()),
                    key=lambda bucket: (-bucket["doc_count"], str(bucket["key"])),
                )
            elif name in ("doc_count", "sum_other_doc_count", "doc_count_error_upper_bound") \
                    and isinstance(value, int) and isinstance(current, int):
                merged[name] = current + value
            elif isinstance(value, dict) and isinstance(current, dict):
                merged[name] = cls._merge_aggregation(current, value)
            elif name not in merged:
                merged[name] = value
        return merged

#######################
# Field Classification
#######################

class FieldClassifier:
    """Classifies fields as core, metadata, attribute, or excluded for dual-index system"""
    
    # Core fields for asset index
    ASSET_CORE_FIELDS = {
        'str_assetname', 'str_description', 'str_assettype', 'str_databaseid',
        'str_assetid', 'str_bucketid', 'str_bucketname', 'str_bucketprefix',
        'bool_isdistributable', 'list_tags', 'str_asset_version_id',
        'date_asset_version_createdate', 'str_asset_version_comment',
        'bool_has_asset_children', 'bool_has_asset_parents', 'bool_has_assets_related',
        'bool_archived', 'str_rectype', '_id', '_score'
    } | set(usage_field_names(ENTITY_ASSET))
    
    # Core fields for file index
    FILE_CORE_FIELDS = {
        'str_key', 'str_databaseid', 'str_assetid', 'str_bucketid', 'str_assetname',
        'str_bucketname', 'str_bucketprefix', 'str_fileext', 'date_lastmodified',
        'num_filesize', 'str_etag', 'str_s3_version_id', 'bool_archived',
        'list_tags', 'str_rectype', '_id', '_score'
    } | set(usage_field_names(ENTITY_FILE))
    
    EXCLUDED_PREFIXES = ['VAMS_', '_']  # Skip these entirely
    METADATA_PREFIX = 'MD_'  # Metadata fields prefix (both asset and file)
    ATTRIBUTE_PREFIX = 'AB_'  # Attribute fields prefix (FILE ONLY)
    
    @staticmethod
    def is_metadata_field(field_name: str) -> bool:
        """Check if field is a metadata field"""
        return field_name.startswith(FieldClassifier.METADATA_PREFIX)
    
    @staticmethod
    def is_attribute_field(field_name: str) -> bool:
        """Check if field is an attribute field (FILE ONLY)"""
        return field_name.startswith(FieldClassifier.ATTRIBUTE_PREFIX)
    
    @staticmethod
    def is_core_field(field_name: str, index_type: str = "asset") -> bool:
        """Check if field is a core field for the specified index"""
        if index_type == "asset":
            return field_name in FieldClassifier.ASSET_CORE_FIELDS
        elif index_type == "file":
            return field_name in FieldClassifier.FILE_CORE_FIELDS
        return False
    
    @staticmethod
    def is_excluded_field(field_name: str) -> bool:
        """Check if field should be excluded from search"""
        return any(field_name.startswith(prefix) for prefix in FieldClassifier.EXCLUDED_PREFIXES)
    
    @staticmethod
    def get_searchable_core_fields(index_type: str = "asset") -> List[str]:
        """Get list of core fields that should be included in general text search.
        """
        if index_type == "asset":
            return [
                "str_assetname", "str_description", "str_assettype",
                "list_tags", "str_asset_version_comment",
                "str_assetid", "str_databaseid",
                "str_bucketid", "str_bucketname", "str_bucketprefix"
            ]
        elif index_type == "file":
            return [
                "str_key", "str_assetname", "str_fileext", "str_etag", "list_tags",
                "str_assetid", "str_databaseid",
                "str_bucketid", "str_bucketname", "str_bucketprefix"
            ]
        return []
    
    @staticmethod
    def escape_opensearch_query_string(query: str, preserve_wildcards: bool = False) -> str:
        """Escape special characters for OpenSearch query_string
        
        Args:
            query: The query string to escape
            preserve_wildcards: If True, don't escape * and ? wildcards
        """
        if not query:
            return query
        
        # Characters that need escaping in OpenSearch query_string
        # NOTE: Hyphen (-) is NOT escaped as it's commonly used in identifiers and should match literally
        # The backslash MUST be escaped first; otherwise the backslashes inserted for the
        # other special characters would themselves be re-escaped, doubling them and
        # corrupting the query.
        if preserve_wildcards:
            # Don't escape * and ? if user wants wildcards
            special_chars = r'\+=&|><!(){}[]^"~:/'
        else:
            special_chars = r'\+=&|><!(){}[]^"~*?:/'

        escaped = query
        for char in special_chars:
            escaped = escaped.replace(char, f'\\{char}')
        return escaped

    # query_string reads these words as operators wherever they stand; the escaping cannot make a word
    # literal, so such a word is quoted
    OPERATOR_WORDS = ("AND", "OR", "NOT")

    # A field filter or metadata value is one value to narrow the results by, so a value of several
    # words asks for every word (#1282). query_string splits its text at unescaped whitespace and, with
    # default_operator OR, a record matched when ANY word did; a word after the first even lost the
    # field it was scoped to and was searched in every field. The three forms below keep the words in
    # the field and require them all.

    @staticmethod
    def every_word_in_field_query(field_name: str, value: str) -> str:
        """query_string text for a value with the caller's `*`/`?` wildcards on an analyzed text field:
        ``field:(w1 AND w2 ...)``, so the field must hold every word, each word keeping its own
        wildcards. The explicit AND joins the words only; a word the analyzer splits further keeps
        default_operator OR inside itself, as before. One word stays ``field:w``."""
        words = []
        for word in dict.fromkeys(value.split()):
            escaped = FieldClassifier.escape_opensearch_query_string(word, preserve_wildcards=True)
            words.append(f'"{escaped}"' if escaped in FieldClassifier.OPERATOR_WORDS else escaped)
        if len(words) == 1:
            return f"{field_name}:{words[0]}"
        if not words:
            return f"{field_name}:*"
        return f"{field_name}:({' AND '.join(words)})"

    @staticmethod
    def flat_value_contains_clauses(flat_field: str, term: str) -> List[Dict[str, Any]]:
        """Clauses that match when the flat_object value field ``flat_field`` (``MD_._value`` or ``AB_._value``)
        holds a value containing ``term``, ignoring case (#1302), either of which is enough.

        * the lower-cased copy the indexers write (``common/indexing/valueCopies.py``), matched with the
          lower-cased term: the one form that works on every engine, but only in documents indexed since the
          copy was added;
        * the original ``query_string`` ``*term*`` on ``flat_field``, case-sensitive, which works on every engine
          and matches every document, so a deployment whose documents have not all been re-indexed yet loses no
          match it had (the ``searchValueCopies`` migration step re-indexes them).
        A case-insensitive ``wildcard`` or ``regexp`` on ``flat_field`` itself matches nothing on OpenSearch 3.x."""
        root = flat_field.split(".", 1)[0]
        copy_field = ATTRIBUTE_VALUES_FIELD if root == FieldClassifier.ATTRIBUTE_PREFIX else METADATA_VALUES_FIELD
        escaped = re.sub(r'(\s)', r'\\\1', FieldClassifier.escape_opensearch_query_string(term))
        return [
            value_copy_contains_clause(copy_field, term),
            {"query_string": {"query": f"*{escaped}*", "fields": [flat_field], "default_operator": "OR",
                              "analyze_wildcard": True, "lenient": True}},
        ]

    @staticmethod
    def keyword_search_clause(query: str, searchable_fields: List[str]) -> Dict[str, Any]:
        """The bool clause for a keyword search text over ``searchable_fields``: a record matches when any
        term of the text (``parse_search_terms``) is found in any field, ignoring case (#1302, #1309).

        * An analyzed text field (lower-cased on both sides) takes one query_string: each word as ``*w*``
          and each quoted phrase as a phrase query, all escaped, so the query syntax stays literal.
        * A keyword-typed field (every `.keyword` subfield and the flat_object `<root>._value` fields)
          holds a whole value as one case-sensitive term, so each term, a phrase with its spaces included,
          gets a case-insensitive "contains" clause per field (``common.searchTerms.keyword_contains_clause``).
        """
        flat_value_fields = [f for f in searchable_fields if f.endswith("._value")]
        text_fields = [f for f in searchable_fields if f not in flat_value_fields]
        keyword_fields = [f"{f}.keyword" for f in text_fields if f.startswith(("str_", "list_"))]

        terms = parse_search_terms(query)
        if not terms:
            # A blank text matched any value, as the wrapped blank text did
            return {"query_string": {"query": "*", "fields": text_fields, "default_operator": "OR",
                                     "analyze_wildcard": True, "lenient": True}}

        text_terms = []
        for text, is_phrase in terms:
            if is_phrase:
                text_terms.append(FieldClassifier.exact_phrase(text))
            else:
                text_terms.append(f"*{FieldClassifier.escape_opensearch_query_string(text)}*")

        should_clauses: List[Dict[str, Any]] = [{
            "query_string": {
                "query": " ".join(text_terms),
                "fields": text_fields,
                "default_operator": "OR",
                "analyze_wildcard": True,
                "lenient": True,
            }
        }]
        for text, _is_phrase in terms:
            should_clauses.extend(keyword_contains_clauses(keyword_fields, text))
            for flat_field in flat_value_fields:
                should_clauses.extend(FieldClassifier.flat_value_contains_clauses(flat_field, text))
        return {"bool": {"should": should_clauses, "minimum_should_match": 1}}

    @staticmethod
    def every_word_anywhere_in_values_clause(value: str, fields: List[str]) -> Dict[str, Any]:
        """Clause for a contains search of the metadata or attribute values (no wildcards of the caller's):
        a record whose values contain every word of ``value``, each anywhere inside a value and ignoring
        case (#1302). The `_value` fields collect all of a record's values, so the words may sit in
        different keys. A blank value is any value, as before. Raises VAMSGeneralErrorResponse (400)
        above MAX_SEARCH_TERMS distinct words."""
        words = distinct_words(value)
        if len(words) > MAX_SEARCH_TERMS:
            raise VAMSGeneralErrorResponse(TOO_MANY_TERMS_MESSAGE)
        if not words:
            return {"query_string": {"query": "*", "fields": fields, "default_operator": "OR",
                                     "analyze_wildcard": True, "lenient": True}}
        per_word = []
        for word in words:
            clauses = [clause for field in fields
                       for clause in FieldClassifier.flat_value_contains_clauses(field, word)]
            per_word.append(clauses[0] if len(clauses) == 1 else {"bool": {"should": clauses, "minimum_should_match": 1}})
        return per_word[0] if len(per_word) == 1 else {"bool": {"must": per_word}}

    @staticmethod
    def whole_value_pattern(value: str) -> str:
        """``value`` with the caller's `*`/`?` wildcards as ONE query_string term for a keyword-typed
        field (metadata and attribute values, a metadata key path): the inner whitespace is escaped, so
        the pattern is matched against each whole value, as a one-word pattern always was. ``Line 3*``
        matches a value starting with "Line 3". A keyword value holds a sentence as one term, so
        requiring each word as its own term would match no value that has a space in it."""
        escaped = FieldClassifier.escape_opensearch_query_string(value.strip(), preserve_wildcards=True)
        return re.sub(r'(\s)', r'\\\1', escaped)

    @staticmethod
    def quoted_exact_value(value: str) -> Optional[str]:
        """The text inside ``value`` when the caller wrapped it in exactly one pair of double quotes,
        else None (#1299).

        A quoted value is searched as that exact value: `*` and `?` inside it are literal, and a value
        of several words matches the whole value. Escaping the caller's quotes made them literal
        characters of the searched value, which no record holds. An unbalanced quote, a quote inside
        the value and empty quotes return None, so they stay literal characters."""
        stripped = value.strip()
        if len(stripped) < 2 or stripped[0] != '"' or stripped[-1] != '"':
            return None
        inner = stripped[1:-1]
        if '"' in inner or not inner.strip():
            return None
        return inner

    @staticmethod
    def exact_phrase(value: str) -> str:
        """``value`` as one exact query_string phrase: every special character escaped, `*` and `?`
        included, so the phrase holds them as literal characters."""
        return f'"{FieldClassifier.escape_opensearch_query_string(value, preserve_wildcards=False)}"'

    # A quoted metadataQuery value: its opening quote starts the query or follows an ' AND ' / ' OR '
    # separator (in 'both' mode also a `key:` there), and its closing quote ends the query or precedes a
    # separator (#1299)
    _QUOTED_VALUE_AFTER = re.compile(r'\s*(?:$| AND | OR )')

    @staticmethod
    def _opens_quoted_value(text: str, opening: int, allow_key: bool) -> bool:
        """Whether only whitespace, or with ``allow_key`` a ``key:`` and whitespace, stands between the
        quote at ``opening`` and the query start or the separator before it. Linear in the text."""
        start = 0
        for separator in (' AND ', ' OR '):
            at = text.rfind(separator, 0, opening)
            if at != -1:
                start = max(start, at + len(separator))
        segment = text[start:opening]
        if not segment.strip():
            return True
        key, colon, rest = segment.partition(':')
        return allow_key and bool(colon) and '"' not in key and not rest.strip()

    @staticmethod
    def split_metadata_query(text: str, search_mode: str) -> Tuple[Optional[str], List[str]]:
        """(operator, terms) of a metadataQuery: split at every ' AND ', or else at every ' OR ', except
        that a separator inside a value wholly wrapped in one pair of double quotes belongs to that value
        (#1299): a quoted term in 'value' and 'both' mode, and the quoted value of a ``key:value`` term in
        'both' mode. 'key' mode, and a text without such a value, are split exactly as ``str.split``
        splits them."""
        spans = []
        allow_key = search_mode not in ("key", "value")
        opening = text.find('"') if search_mode != "key" else -1
        while opening != -1:
            closing = text.find('"', opening + 1)
            if closing == -1:
                break
            if (FieldClassifier._QUOTED_VALUE_AFTER.match(text, closing + 1)
                    and FieldClassifier._opens_quoted_value(text, opening, allow_key)):
                spans.append((opening, closing))
                opening = text.find('"', closing + 1)
            else:
                opening = closing

        def split(separator: str) -> List[str]:
            parts, start, at = [], 0, text.find(separator)
            while at != -1:
                if any(first < at < last for first, last in spans):
                    at = text.find(separator, at + 1)
                    continue
                parts.append(text[start:at])
                start = at + len(separator)
                at = text.find(separator, start)
            parts.append(text[start:])
            return parts

        for operator in ('AND', 'OR'):
            parts = split(f' {operator} ')
            if len(parts) > 1:
                return operator, parts
        return None, [text]

    # The metadata (MD_) and attribute (AB_, file index only) objects are mapped `flat_object`. OpenSearch
    # indexes three Lucene fields for one: `<root>._value` (each leaf value), `<root>._valueAndPath`
    # (`<root>.<key>=<value>`) and `<root>` itself (the key paths, `<root>.<key>`). The field a query must
    # name depends on the kind of query, and the rule is the same on both engines (#1285):
    #
    # * Exact (term, phrase) and prefix queries are rewritten: on the root they match the values, on a
    #   key (`<root>.<key>`) that key's value. A name such as `MD_._value` is read as a key called
    #   `_value`, which no record has, so an exact or prefix query on it matches nothing.
    # * Other wildcard queries (a leading `*`, a `?`, an inner `*`) are not rewritten: on the root they
    #   match the key paths and on a key nothing. They match the values on `<root>._value`, and one key's
    #   value on `<root>._valueAndPath` (`<root>.<key>=<pattern>`).
    #
    # Both points were confirmed by querying seeded records on Amazon OpenSearch Serverless (a test
    # collection) and on a provisioned OpenSearch 3.5 domain (OPENSEARCH_VERSION), so the helpers below
    # do not look at OPENSEARCH_TYPE or the engine version. OpenSearch 2.19, which provisioned domains in
    # the EU Sovereign Cloud run, has not been checked.

    @staticmethod
    def flat_object_roots(index_type: str) -> List[str]:
        """The flat_object fields a value search of ``index_type`` covers."""
        return ["MD_", "AB_"] if index_type == "file" else ["MD_"]

    @staticmethod
    def is_prefix_pattern(value: str) -> bool:
        """Whether the caller's ``value`` is a prefix pattern: its only wildcard one trailing ``*``.
        query_string turns such a term into a prefix query, which both engines rewrite."""
        stripped = value.strip()
        return stripped.endswith("*") and "*" not in stripped[:-1] and "?" not in stripped

    @staticmethod
    def flat_object_value_fields(index_type: str, wildcard: bool) -> List[str]:
        """The fields a query_string over every metadata (and attribute) value names: the flat_object
        roots for an exact or prefix term, and for any other wildcard term (``wildcard``) the `._value`
        subfields, because no engine rewrites such a term on the root. Both engines alike."""
        roots = FieldClassifier.flat_object_roots(index_type)
        if wildcard:
            return [f"{root}._value" for root in roots]
        return roots

    @staticmethod
    def flat_object_key_pattern_query(prefix: str, escaped_key: str, value: str) -> str:
        """query_string text matching the caller's wildcard ``value`` against one key's whole value.
        A prefix pattern names the key (`MD_.Plant:Line*`). Any other pattern names the `path=value`
        field, anchored on the key (`MD_._valueAndPath:MD_.Plant\\=*3`), because no engine rewrites it on
        the key. Both engines alike."""
        pattern = FieldClassifier.whole_value_pattern(value)
        if not FieldClassifier.is_prefix_pattern(value):
            return f"{prefix}._valueAndPath:{prefix}.{escaped_key}\\={pattern}"
        return f"{prefix}.{escaped_key}:{pattern}"

#######################
# Geo Filter Helper
#######################

GEO_LOCATION_FIELD = "geo_MD_location"


def build_geo_filter_clause(geo_search: Any) -> Optional[Dict[str, Any]]:
    """
    Translate a GeoSearchModel (or equivalent dict) into an OpenSearch
    geo_shape filter clause against the geo_MD_location field.

    Returns None if geo_search is empty or invalid.
    """
    if geo_search is None:
        return None

    geo_dict = geo_search.dict() if hasattr(geo_search, 'dict') else dict(geo_search)
    relation = geo_dict.get("relation") or "intersects"
    point = geo_dict.get("point")
    bbox = geo_dict.get("bbox")
    geo_json = geo_dict.get("geoJson")

    shape: Optional[Dict[str, Any]] = None

    if point:
        lat = point.get("lat")
        lon = point.get("lon")
        radius = point.get("radiusMeters")
        if lat is None or lon is None:
            return None
        if radius and radius > 0:
            # Circle is supported by OpenSearch geo_shape via the "circle" type.
            shape = {
                "type": "circle",
                "coordinates": [lon, lat],
                "radius": f"{radius}m",
            }
        else:
            shape = {"type": "point", "coordinates": [lon, lat]}
    elif bbox:
        top_left = bbox.get("topLeft") or {}
        bottom_right = bbox.get("bottomRight") or {}
        if not top_left or not bottom_right:
            return None
        shape = {
            "type": "envelope",
            "coordinates": [
                [top_left.get("lon"), top_left.get("lat")],
                [bottom_right.get("lon"), bottom_right.get("lat")],
            ],
        }
    elif geo_json:
        # Accept Geometry, Feature, or FeatureCollection; unwrap to a Geometry.
        shape = _unwrap_geojson_geometry(geo_json)

    if shape is None:
        return None

    return {
        "geo_shape": {
            GEO_LOCATION_FIELD: {
                "shape": shape,
                "relation": relation,
            }
        }
    }


def _unwrap_geojson_geometry(value: Any) -> Optional[Dict[str, Any]]:
    """Reduce a GeoJSON value to a single Geometry dict suitable for geo_shape."""
    if not isinstance(value, dict):
        return None
    geo_type = value.get("type")
    if geo_type == "Feature":
        return _unwrap_geojson_geometry(value.get("geometry"))
    if geo_type == "FeatureCollection":
        features = value.get("features") or []
        if not features:
            return None
        return _unwrap_geojson_geometry(features[0])
    if geo_type and value.get("coordinates") is not None:
        return {"type": geo_type, "coordinates": value["coordinates"]}
    return None


#######################
# Database Access Filter
#######################

def build_database_access_filter_clause(accessible_databases: List[str]) -> Dict[str, Any]:
    """
    Bool-filter clause restricting an index query to the caller's accessible databases.

    str_databaseid is mapped as analyzed text with a keyword subfield. The standard analyzer
    lowercases and splits on hyphens, so a phrase on the text field matches every id that holds
    the same adjacent tokens ("smoke-db" also matches "smoke-db-2"). A terms query on the
    keyword subfield matches each id exactly. An empty list admits no document.
    """
    if not accessible_databases:
        return {"match_none": {}}
    return {"terms": {"str_databaseid.keyword": list(accessible_databases)}}


#######################
# Asset permission filters
#######################

# Filter aggregation, per index, counting the documents the caller may certainly read. Added only
# when an index's filter is not exact, and removed from the response before it is returned.
AUTHZ_LOWER_COUNT_AGGREGATION = "vams_authz_readable_count_{index_type}"

# The facet aggregations each index answers (DualIndexQueryBuilder._build_aggregations), each named
# after the source field it groups, and their bucket limit.
AGGREGATED_FIELDS = {
    ASSET_INDEX: ("str_assettype", "str_databaseid", "list_tags"),
    FILE_INDEX: ("str_fileext", "str_databaseid", "str_assetid", "list_tags"),
}
AGGREGATION_BUCKET_LIMIT = 1000

# Sort keys appended, ascending, after every keyword search sort (/search, /search/simple and each
# larger window of the page fill). Documents equal on every requested key (every hit of a query
# without text scores the same; every file of one asset has the same asset name) otherwise have no
# defined order: OpenSearch can return them in another order on the next request, after a document
# is rewritten or from another shard copy, and pages cut from separate requests then repeat some
# records and skip others. Together the keys are unique per document of each index, because they are
# what its document id is built from (common.indexing.documentIds): an asset document's database,
# asset and archive state, a file document's database, asset and asset-relative path. They are the
# keyword subfields and the boolean the index schema maps explicitly (deployschema.ts) and every
# document carries, sorted from doc values on OpenSearch Serverless and provisioned domains alike, so
# existing indexes need no mapping change or reindex. `_id` is not used: sorting on it needs field
# data for the id field, which OpenSearch documents as discouraged and a domain can turn off. The
# file keys extend the asset keys, so the merge of a search over both indexes, which applies the
# file query's sort, orders two hits of either index exactly as that index did.
SORT_TIEBREAKER_FIELDS = {
    ASSET_INDEX: ("str_databaseid.keyword", "str_assetid.keyword", "bool_archived"),
    FILE_INDEX: ("str_databaseid.keyword", "str_assetid.keyword", "bool_archived", "str_key.keyword"),
}


_USAGE_FIELDS = frozenset(all_usage_field_names())


def usage_sort_entry(item: Any) -> Any:
    """A sort entry on a usage field with `missing: _last` and an `unmapped_type`; any other entry unchanged."""
    if isinstance(item, str):
        if item not in _USAGE_FIELDS:
            return item
        field, config = item, {"order": "asc"}
    elif isinstance(item, dict) and len(item) == 1:
        field, config = next(iter(item.items()))
        if field not in _USAGE_FIELDS:
            return item
        config = dict(config) if isinstance(config, dict) else {"order": str(config)}
    else:
        return item
    config.setdefault("missing", "_last")
    config.setdefault("unmapped_type", "date" if field.startswith("date_") else "long")
    return {field: config}


def with_unique_tiebreaker(sort: List[Any], index_type: str) -> List[Any]:
    """``sort`` followed by each SORT_TIEBREAKER_FIELDS key of ``index_type`` it does not already
    name, ascending, so the order is total. A key ``sort`` names keeps the caller's direction."""
    named = set()
    for entry in sort:
        field, _ = DualIndexSearchManager._sort_entry(entry)
        if field:
            named.add(field)
    tiebreakers = [{field: {"order": "asc"}} for field in SORT_TIEBREAKER_FIELDS.get(index_type, ())]
    return list(sort) + [
        entry for entry in tiebreakers
        if DualIndexSearchManager._sort_entry(entry)[0] not in named
    ]


def build_search_authz_filters(claims_and_roles: Dict[str, Any]) -> Optional[Dict[str, SearchAuthzFilter]]:
    """The caller's asset GET permissions as filters for the asset and file indexes
    (common.searchAuthzFilter), or None when they cannot be built.

    None means the search must not report anything OpenSearch counts: the hits are still decided one
    by one, but no aggregation is requested and the total is the number of hits that passed.
    """
    if len(claims_and_roles.get("tokens", [])) == 0:
        return None
    try:
        lines = CasbinEnforcer(claims_and_roles).effective_object_policies("asset", "GET")
        if not isinstance(lines, list):
            return None
        return build_asset_search_authz_filters(lines)
    except Exception as e:
        logger.exception(f"Could not build search permission filters: {e}")
        return None


def apply_search_authz_filter(query: Dict[str, Any], authz_filter: Optional[SearchAuthzFilter],
                              index_type: str) -> Dict[str, Any]:
    """``query`` restricted to the documents ``authz_filter`` admits, as a new dict.

    The query clause gets the filter's upper bound, so every readable document is still fetched. When
    the filter is exact, OpenSearch's totals and aggregations are the caller's; otherwise every
    aggregation is narrowed to the lower bound and a count of the lower bound is added. Without a
    filter no aggregation is requested.
    """
    query = dict(query)
    if authz_filter is None:
        query.pop("aggs", None)
        return query

    upper = authz_filter.upper
    clause = query.get("query", {"match_all": {}})
    if upper != MATCH_ALL and clause != MATCH_NONE:
        if set(clause) == {"bool"} and "filter" in clause["bool"]:
            # The builders' bool queries always carry the database filter, so one more filter
            # leaves their must/should semantics as they are.
            clause = {"bool": {**clause["bool"], "filter": list(clause["bool"]["filter"]) + [upper]}}
        else:
            clause = {"bool": {"must": [clause], "filter": [upper]}}
        query["query"] = clause

    if not authz_filter.exact:
        lower = authz_filter.lower
        aggs = {}
        for name, aggregation in (query.get("aggs") or {}).items():
            aggregation = dict(aggregation)
            aggregation["filter"] = {"bool": {"filter": [aggregation.get("filter", {"match_all": {}}), lower]}}
            aggs[name] = aggregation
        aggs[AUTHZ_LOWER_COUNT_AGGREGATION.format(index_type=index_type)] = {"filter": lower}
        query["aggs"] = aggs
    return query


def apply_search_authz_filters(asset_query: Dict[str, Any], file_query: Dict[str, Any],
                               claims_and_roles: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any], Optional[Dict[str, SearchAuthzFilter]], Optional[Tuple[Dict[str, Any], Dict[str, Any]]]]:
    """Both index queries with the caller's permission filters applied.

    Returns ``(asset_query, file_query, filters, fallback)``. ``fallback`` is the pair to run when
    OpenSearch refuses the filtered queries (a cluster with expensive queries disabled refuses the
    wildcard and regexp clauses): the plain queries with no aggregations, answered as when ``filters``
    is None. It is None when the filters add nothing to the query clause.
    """
    filters = build_search_authz_filters(claims_and_roles)
    if filters is None:
        return (apply_search_authz_filter(asset_query, None, ASSET_INDEX),
                apply_search_authz_filter(file_query, None, FILE_INDEX), None, None)
    filtered_asset = apply_search_authz_filter(asset_query, filters[ASSET_INDEX], ASSET_INDEX)
    filtered_file = apply_search_authz_filter(file_query, filters[FILE_INDEX], FILE_INDEX)
    fallback = None
    if not all(f.unrestricted for f in filters.values()):
        fallback = (apply_search_authz_filter(asset_query, None, ASSET_INDEX),
                    apply_search_authz_filter(file_query, None, FILE_INDEX))
    return filtered_asset, filtered_file, filters, fallback


#######################
# Query clause budget
#######################

SIMPLE_SEARCH_SENT_FIELDS = ("query", "metadataKey", "metadataValue", "assetName", "assetId", "assetType",
                             "fileKey", "fileExtension", "databaseId", "tags")
SEARCH_SENT_FIELDS = ("query", "metadataQuery", "filters")


def enforce_clause_budget(request: Any, queries: Tuple[Dict[str, Any], ...], field_names: Tuple[str, ...]) -> None:
    """Answer 400 when a finished index query holds more clauses than OpenSearch accepts (``max_clause_count``),
    naming the request fields sent, instead of letting the engine fail the search with a 500 (#2362)."""
    try:
        validate_query_clauses(queries, request_fields_sent(request, field_names))
    except ValueError as error:
        raise VAMSGeneralErrorResponse(str(error))


#######################
# Simple Search Query Building
#######################

class SimpleSearchQueryBuilder:
    """Builds OpenSearch queries for simple search requests"""

    # The criteria a simple-search request can carry, mirroring the set
    # SimpleSearchRequestModel.validate_simple_search_request checks for. geoSearch is
    # deliberately absent: it filters on geo_MD_location, which both indexes carry, so it
    # is never foreign to either one.
    SIMPLE_SEARCH_CRITERIA = (
        'query', 'assetName', 'assetId', 'assetType', 'fileKey', 'fileExtension',
        'databaseId', 'tags', 'metadataKey', 'metadataValue',
    )

    # Criteria that only one of the two indexes can answer. An asset document carries no
    # str_key or str_fileext; a file document carries no str_assettype.
    ASSET_ONLY_CRITERIA = ('assetType',)
    FILE_ONLY_CRITERIA = ('fileKey', 'fileExtension')

    # Criteria applied as a bool filter rather than as a search clause. Both indexes carry
    # str_databaseid, so this is native to neither and foreign to neither -- but a filter can
    # only narrow a selection, never make one, so supplying one contributes no match to either
    # index. Kept separate from the two ONLY lists for that reason.
    FILTER_ONLY_CRITERIA = ('databaseId',)

    def __init__(self, database_access_manager: DatabaseAccessManager):
        self.database_access_manager = database_access_manager
        self.field_classifier = FieldClassifier()
        # Set by each build: the caller's permission filters, and the unfiltered queries to fall
        # back on (apply_search_authz_filters)
        self.authz_filters: Optional[Dict[str, SearchAuthzFilter]] = None
        self.fallback_queries: Optional[Tuple[Dict[str, Any], Dict[str, Any]]] = None

    def _matching_criteria_for_index(self, index_type: str) -> tuple:
        """The criteria that can produce a match clause on `index_type`."""
        foreign = self.FILE_ONLY_CRITERIA if index_type == "asset" else self.ASSET_ONLY_CRITERIA
        return tuple(
            name for name in self.SIMPLE_SEARCH_CRITERIA
            if name not in foreign and name not in self.FILTER_ONLY_CRITERIA
        )

    def _only_foreign_criteria(self, request: SimpleSearchRequestModel, index_type: str) -> bool:
        """True when nothing the caller supplied can MATCH on `index_type`.

        A criterion reaches an index in one of two ways: as a search clause that selects
        records (`fileKey` -> str_key) or as a bool filter that narrows a selection already
        made (`databaseId` -> str_databaseid). Only a search clause can select, so the
        question is not whether a criterion was supplied, it is whether any criterion
        supplied can produce a match on the index being built. When none can, the builder is
        left with filters alone and falls back to match_all -- so a {fileKey, databaseId}
        lookup answers with every accessible asset in that database, which is the case a
        "was any shared criterion supplied?" test lets through. Reporting it here keeps the
        caller's page to records that match what they asked for.

        A request whose only criteria are filter-only ones (`databaseId` by itself) is a
        browse within that database and legitimately matches everything, so it is foreign to
        neither index.
        """
        supplied = [name for name in self.SIMPLE_SEARCH_CRITERIA if getattr(request, name, None)]
        selecting = [name for name in supplied if name not in self.FILTER_ONLY_CRITERIA]
        if not selecting:
            # No criteria at all, or filters only: the browse case, which legitimately
            # matches everything the filters admit.
            return False
        native = self._matching_criteria_for_index(index_type)
        return not any(name in native for name in selecting)

    def _extract_metadata_field_name(self, field_with_prefix: str) -> tuple[str, str]:
        """
        Extract field name and determine if it's MD_ or AB_.
        Supports backward compatibility for all these formats:
        - MD_str_product -> (MD_, product)
        - MD_product -> (MD_, product)
        - AB_str_field -> (AB_, field)
        - AB_field -> (AB_, field)
        - product -> (MD_, product)  # Defaults to MD_ if no prefix
        
        Returns:
            tuple: (prefix, field_name) where prefix is 'MD_' or 'AB_'
        """
        # Check for MD_ or AB_ prefix
        if field_with_prefix.startswith('MD_'):
            field_without_prefix = field_with_prefix[3:]  # Remove 'MD_'
            prefix = 'MD_'
        elif field_with_prefix.startswith('AB_'):
            field_without_prefix = field_with_prefix[3:]  # Remove 'AB_'
            prefix = 'AB_'
        else:
            # No prefix, assume MD_ for backward compatibility
            field_without_prefix = field_with_prefix
            prefix = 'MD_'
        
        # Now check if there's a type prefix to remove
        # Type prefixes: str_, num_, bool_, date_, list_, gp_, gs_
        type_prefixes = ['str_', 'num_', 'bool_', 'date_', 'list_', 'gp_', 'gs_']
        for type_prefix in type_prefixes:
            if field_without_prefix.startswith(type_prefix):
                # Remove the type prefix and return
                return prefix, field_without_prefix[len(type_prefix):]
        
        # No type prefix found, return field name as-is
        return prefix, field_without_prefix
    
    def _build_field_query(self, field_name: str, value: str, use_keyword: bool = True) -> Dict[str, Any]:
        """Build a query for a specific field with proper wildcard handling
        
        Args:
            field_name: The field name to search (e.g., 'str_assetname')
            value: The search value
            use_keyword: Whether to use .keyword subfield for exact matching
            
        Returns:
            OpenSearch query dict
        """
        # A value in one pair of double quotes is that exact value, its `*` and `?` literal (#1299)
        quoted = self.field_classifier.quoted_exact_value(value)
        if quoted is not None:
            if use_keyword:
                return {"term": {f"{field_name}.keyword": quoted}}
            return {
                "query_string": {
                    "query": field_name + ":" + self.field_classifier.exact_phrase(quoted),
                    "default_operator": "OR",
                    "lenient": True
                }
            }

        # Check if user provided wildcards
        has_wildcards = '*' in value or '?' in value
        
        if has_wildcards:
            # User wants wildcard search - use query_string with their wildcards; a value of several
            # words asks for every word in this field (FieldClassifier.every_word_in_field_query)
            return {
                "query_string": {
                    "query": self.field_classifier.every_word_in_field_query(field_name, value),
                    "default_operator": "OR",
                    "analyze_wildcard": True,
                    "lenient": True
                }
            }
        else:
            # User wants exact match - use term query on .keyword field
            if use_keyword:
                return {
                    "term": {
                        f"{field_name}.keyword": value
                    }
                }
            else:
                # For fields that don't have .keyword subfield
                escaped_value = self.field_classifier.escape_opensearch_query_string(value, preserve_wildcards=False)
                return {
                    "query_string": {
                        "query": f'{field_name}:"{escaped_value}"',
                        "default_operator": "OR",
                        "lenient": True
                    }
                }
    
    def build_simple_dual_index_queries(self, request: SimpleSearchRequestModel, claims_and_roles: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        """Build simple queries for both asset and file indexes"""
        
        # Get accessible databases
        # Note: includeArchived controls archived assets/files, not deleted databases
        # Always pass False for show_deleted to exclude deleted databases
        accessible_databases = self.database_access_manager.get_accessible_databases(
            claims_and_roles, show_deleted=False
        )
        
        # Build asset query
        asset_query = self._build_simple_index_query(request, accessible_databases, "asset")
        
        # Build file query
        file_query = self._build_simple_index_query(request, accessible_databases, "file")

        # Restrict both to the caller's asset permissions (read by the handler and the processor)
        asset_query, file_query, self.authz_filters, self.fallback_queries = apply_search_authz_filters(
            asset_query, file_query, claims_and_roles
        )
        enforce_clause_budget(request, (asset_query, file_query), SIMPLE_SEARCH_SENT_FIELDS)

        return asset_query, file_query
    
    def _build_simple_index_query(self, request: SimpleSearchRequestModel, accessible_databases: List[str], index_type: str) -> Dict[str, Any]:
        """Build simple query for specific index type"""
        try:
            # Build base query structure
            query_clause = self._build_simple_query_clause(request, accessible_databases, index_type)
            
            # Log the shape of the generated query, never its values: they are typed search text.
            logger.info(f"[SimpleSearch] Generated {index_type} query clause: {query_clause_log_summary(query_clause)}")

            # Fetch from offset 0 with a buffer and page in Python, matching the complex
            # path. Applying the offset here as well would skip the requested page twice.
            requested_from = request.from_ or 0
            requested_size = request.size or 100
            opensearch_size = min(
                int((requested_from + requested_size) * AUTH_FILTER_BUFFER_MULTIPLIER),
                OPENSEARCH_MAX_RESULT_WINDOW,
            )

            query = {
                "from": 0,
                "size": opensearch_size,
                "sort": with_unique_tiebreaker(["_score"], index_type),
                "query": query_clause,
                "highlight": self._build_simple_highlight_config(index_type),
                "_source": True,
                "track_total_hits": True,
            }
            
            return query
        except VAMSGeneralErrorResponse:
            raise
        except Exception as e:
            logger.exception(f"Error building simple {index_type} query: {e}")
            raise VAMSGeneralErrorResponse(f"Error building simple {index_type} search query")
    
    def _build_simple_query_clause(self, request: SimpleSearchRequestModel, accessible_databases: List[str], index_type: str) -> Dict[str, Any]:
        """Build the main query clause for simple search"""
        if self._only_foreign_criteria(request, index_type):
            logger.info(
                f"[SimpleSearch] every supplied criterion is foreign to the {index_type} "
                "index; it contributes no hits"
            )
            return {"match_none": {}}

        must_clauses = []
        must_not_clauses = []
        should_clauses = []
        filter_clauses = []

        # Add database access restrictions
        filter_clauses.append(build_database_access_filter_clause(accessible_databases))

        # Add archive exclusions (unless explicitly included)
        if not request.includeArchived:
            must_not_clauses.append({"term": {"bool_archived": True}})

        # Apply geospatial filter on geo_MD_location if provided
        geo_filter = build_geo_filter_clause(getattr(request, 'geoSearch', None))
        if geo_filter:
            filter_clauses.append(geo_filter)

        # Build search queries based on parameters
        search_queries = []

        # General keyword search with hyphen support (ALWAYS uses wildcards for discovery):
        # any word of the query, anywhere inside a value
        if request.query:
            searchable_fields = self._get_simple_searchable_fields(index_type)
            search_queries.append(self.field_classifier.keyword_search_clause(request.query, searchable_fields))
        
        # Asset-specific searches
        # These use exact matching unless user provides wildcards
        # Note: assetName and assetId exist in both asset and file indexes
        if index_type == "asset":
            if request.assetName:
                search_queries.append(self._build_field_query("str_assetname", request.assetName))
            
            if request.assetId:
                search_queries.append(self._build_field_query("str_assetid", request.assetId))
            
            if request.assetType:
                search_queries.append(self._build_field_query("str_assettype", request.assetType))
        
        # File-specific searches
        # Note: assetName and assetId also exist in file index (files belong to assets)
        if index_type == "file":
            # Apply assetName/assetId filters to file index as well
            if request.assetName:
                search_queries.append(self._build_field_query("str_assetname", request.assetName))
            
            if request.assetId:
                search_queries.append(self._build_field_query("str_assetid", request.assetId))
            
            if request.fileKey:
                search_queries.append(self._build_field_query("str_key", request.fileKey))
            
            if request.fileExtension:
                # Exact match for file extension (no wildcards)
                search_queries.append({
                    "term": {
                        "str_fileext.keyword": request.fileExtension
                    }
                })
        
        # Common searches (apply to both indexes)
        if request.databaseId:
            # Exact match for database ID - add to filters, not search queries
            # This ensures it's a hard requirement, not just a scoring factor
            filter_clauses.append({
                "term": {
                    "str_databaseid.keyword": request.databaseId
                }
            })
        
        if request.tags:
            # Search for any of the specified tags (exact match unless wildcards provided)
            tag_queries = []
            for tag in request.tags:
                tag_queries.append(self._build_field_query("list_tags", tag))
            
            if tag_queries:
                search_queries.append({
                    "bool": {
                        "should": tag_queries,
                        "minimum_should_match": 1
                    }
                })
        
        # Metadata searches with backward compatibility for MD_/AB_ prefixes
        if request.metadataKey:
            # Extract field name with backward compatibility
            prefix, field_name = self._extract_metadata_field_name(request.metadataKey)
            
            # Check if user provided wildcards
            has_wildcards = '*' in field_name or '?' in field_name
            
            if has_wildcards:
                escaped_key = self.field_classifier.escape_opensearch_query_string(field_name, preserve_wildcards=True)
                # For wildcards, use wildcard query on the flat object field path
                search_queries.append({
                    "wildcard": {
                        f"{prefix}.{escaped_key}": {
                            "value": "*"
                        }
                    }
                })
            else:
                # Exact field name - use exists query on the flat object field path
                search_queries.append({
                    "exists": {
                        "field": f"{prefix}.{field_name}"
                    }
                })
        
        if request.metadataValue:
            # A value in one pair of double quotes is that exact whole value, its `*` and `?` literal (#1299)
            quoted_value = self.field_classifier.quoted_exact_value(request.metadataValue)

            # Check if user provided wildcards
            has_wildcards = quoted_value is None and ('*' in request.metadataValue or '?' in request.metadataValue)
            
            # Search across all values in flat objects; the fields depend on the query kind (#1285)
            prefix_only = has_wildcards and self.field_classifier.is_prefix_pattern(request.metadataValue)

            if quoted_value is not None:
                # An exact phrase: the roots, which both engines rewrite onto the values
                search_queries.append({
                    "query_string": {
                        "query": self.field_classifier.exact_phrase(quoted_value),
                        "fields": self.field_classifier.flat_object_value_fields(index_type, wildcard=False),
                        "default_operator": "OR",
                        "analyze_wildcard": True,
                        "lenient": True
                    }
                })
            elif has_wildcards:
                # The caller's pattern, matched against each whole value
                search_queries.append({
                    "query_string": {
                        "query": self.field_classifier.whole_value_pattern(request.metadataValue),
                        "fields": self.field_classifier.flat_object_value_fields(index_type, wildcard=not prefix_only),
                        "default_operator": "OR",
                        "analyze_wildcard": True,
                        "lenient": True
                    }
                })
            else:
                # Contains search across all metadata/attribute values: every word, each anywhere
                # (ignoring case, #1302)
                search_queries.append(self.field_classifier.every_word_anywhere_in_values_clause(
                    request.metadataValue,
                    self.field_classifier.flat_object_value_fields(index_type, wildcard=True),
                ))
        
        # Combine search queries with proper logic
        # Specific field queries should be required (must match), not optional
        if search_queries:
            # Separate general query from specific field queries
            general_query = None
            specific_queries = []
            
            for query in search_queries:
                # Check if this is the general query (has nested bool with should clauses for multiple fields)
                if isinstance(query, dict) and "bool" in query and "should" in query["bool"]:
                    # Check if it's searching multiple fields (general query pattern)
                    should_clauses_in_query = query["bool"]["should"]
                    if len(should_clauses_in_query) > 0:
                        first_clause = should_clauses_in_query[0]
                        if isinstance(first_clause, dict) and "query_string" in first_clause:
                            query_string_fields = first_clause["query_string"].get("fields", [])
                            # If searching multiple fields, it's the general query
                            if len(query_string_fields) > 1 or any("*" in f for f in query_string_fields):
                                general_query = query
                                continue
                
                # Otherwise, it's a specific field query
                specific_queries.append(query)
            
            # Build the final query structure
            # IMPORTANT: Specific field queries are REQUIREMENTS (must match)
            # Only the general query field is optional (should match)
            if specific_queries:
                # Add all specific queries to must_clauses (they are requirements)
                must_clauses.extend(specific_queries)
            
            if general_query:
                # General query is required (AND) with other filters
                must_clauses.append(general_query)
        
        # Build final bool query
        bool_query = {}
        if must_clauses:
            bool_query["must"] = must_clauses
        if must_not_clauses:
            bool_query["must_not"] = must_not_clauses
        if should_clauses:
            bool_query["should"] = should_clauses
        if filter_clauses:
            bool_query["filter"] = filter_clauses
        
        # If no search criteria provided, return match_all for browsing
        if not bool_query.get("should") and not bool_query.get("must"):
            if bool_query.get("filter") or bool_query.get("must_not"):
                # We have filters but no search terms - use match_all with filters
                bool_query["must"] = [{"match_all": {}}]
            else:
                return {"match_all": {}}
        
        return {"bool": bool_query}
    
    def _build_simple_highlight_config(self, index_type: str) -> Dict[str, Any]:
        """Build simple highlight configuration"""
        fields = {
            "str_*": {},
            "MD_*": {},
            "list_*": {},
            # A metadata value is matched on its lower-cased copy (common/indexing/valueCopies.py), so the
            # copy is highlighted too; the explanations name it a metadata or attribute value
            METADATA_VALUES_FIELD: {},
        }
        
        # Add AB_* only for file index
        if index_type == "file":
            fields["AB_*"] = {}
            fields[ATTRIBUTE_VALUES_FIELD] = {}
        
        return {
            "pre_tags": ["@opensearch-dashboards-highlighted-field@"],
            "post_tags": ["@/opensearch-dashboards-highlighted-field@"],
            "fields": fields,
            "fragment_size": 2147483647
        }
    
    def _get_simple_searchable_fields(self, index_type: str) -> List[str]:
        """Get searchable fields for simple search - includes flat object _value fields.
        """
        if index_type == "asset":
            return [
                "str_assetname", "str_description", "str_assettype",
                "list_tags", "str_asset_version_comment",
                "str_assetid", "str_databaseid",
                "str_bucketid", "str_bucketname", "str_bucketprefix",
            ] + self.field_classifier.flat_object_value_fields("asset", wildcard=True)
        elif index_type == "file":
            # The general query's *word* terms are wildcards (FieldClassifier.flat_object_value_fields)
            return [
                "str_key", "str_assetname", "str_fileext", "str_etag",
                "list_tags",
                "str_assetid", "str_databaseid",
                "str_bucketid", "str_bucketname", "str_bucketprefix",
            ] + self.field_classifier.flat_object_value_fields("file", wildcard=True)
        return []

#######################
# Query Building
#######################

# Matches a bare `_rectype` field reference in a query_string. Anchored so that the live
# `str_rectype` field, which contains the same substring, is not matched.
LEGACY_RECTYPE_FIELD = re.compile(r'(?<![A-Za-z0-9_])_rectype\s*:')

class DualIndexQueryBuilder:
    """Builds OpenSearch queries for dual-index system"""
    
    def __init__(self, database_access_manager: DatabaseAccessManager):
        self.database_access_manager = database_access_manager
        self.field_classifier = FieldClassifier()
        # Set by each build: the caller's permission filters, and the unfiltered queries to fall
        # back on (apply_search_authz_filters)
        self.authz_filters: Optional[Dict[str, SearchAuthzFilter]] = None
        self.fallback_queries: Optional[Tuple[Dict[str, Any], Dict[str, Any]]] = None
    
    def _extract_metadata_field_name(self, field_with_prefix: str) -> tuple[str, str]:
        """
        Extract field name and determine if it's MD_ or AB_.
        Supports backward compatibility for all these formats:
        - MD_str_product -> (MD_, product)
        - MD_product -> (MD_, product)
        - AB_str_field -> (AB_, field)
        - AB_field -> (AB_, field)
        - product -> (MD_, product)  # Defaults to MD_ if no prefix
        
        Returns:
            tuple: (prefix, field_name) where prefix is 'MD_' or 'AB_'
        """
        # Check for MD_ or AB_ prefix
        if field_with_prefix.startswith('MD_'):
            field_without_prefix = field_with_prefix[3:]  # Remove 'MD_'
            prefix = 'MD_'
        elif field_with_prefix.startswith('AB_'):
            field_without_prefix = field_with_prefix[3:]  # Remove 'AB_'
            prefix = 'AB_'
        else:
            # No prefix, assume MD_ for backward compatibility
            field_without_prefix = field_with_prefix
            prefix = 'MD_'
        
        # Now check if there's a type prefix to remove
        # Type prefixes: str_, num_, bool_, date_, list_, gp_, gs_
        type_prefixes = ['str_', 'num_', 'bool_', 'date_', 'list_', 'gp_', 'gs_']
        for type_prefix in type_prefixes:
            if field_without_prefix.startswith(type_prefix):
                # Remove the type prefix and return
                return prefix, field_without_prefix[len(type_prefix):]
        
        # No type prefix found, return field name as-is
        return prefix, field_without_prefix
    
    def build_dual_index_queries(self, request: SearchRequestModel, claims_and_roles: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        """Build queries for both asset and file indexes"""
        
        # Build base query components
        # Note: includeArchived controls archived assets/files, not deleted databases
        # Always pass False for show_deleted to exclude deleted databases
        accessible_databases = self.database_access_manager.get_accessible_databases(
            claims_and_roles, show_deleted=False
        )
        
        # Build asset query
        asset_query = self._build_index_query(request, accessible_databases, "asset")
        
        # Build file query
        file_query = self._build_index_query(request, accessible_databases, "file")

        # Only the caller's own favorites (#3103), read now from the favorites table; never stored per user
        # in the index. The authorization filters below still apply on top.
        if getattr(request, "favoritesOnly", False):
            pairs = caller_favorite_assets(claims_and_roles["tokens"][0])
            clause = favorites_filter_clause(pairs)
            asset_query = add_filter(asset_query, clause)
            file_query = add_filter(file_query, clause)

        # Restrict both to the caller's asset permissions (read by the handler and the processor)
        asset_query, file_query, self.authz_filters, self.fallback_queries = apply_search_authz_filters(
            asset_query, file_query, claims_and_roles
        )
        enforce_clause_budget(request, (asset_query, file_query), SEARCH_SENT_FIELDS)

        return asset_query, file_query
    
    def _build_index_query(self, request: SearchRequestModel, accessible_databases: List[str], index_type: str) -> Dict[str, Any]:
        """Build query for specific index type"""
        try:
            # Calculate buffer size for authorization filtering
            # Must fetch enough records to cover the requested offset + page size,
            # with a buffer multiplier to account for records removed by auth filtering.
            requested_from = request.from_ or 0
            requested_size = request.size or 100
            opensearch_size = min(
                int((requested_from + requested_size) * AUTH_FILTER_BUFFER_MULTIPLIER),
                OPENSEARCH_MAX_RESULT_WINDOW,
            )

            # Build base query structure
            query = {
                "from": 0,
                "size": opensearch_size,
                "sort": self._build_sort_config(request.sort, index_type),
                "query": self._build_query_clause(request, accessible_databases, index_type),
                "highlight": self._build_highlight_config(index_type),
                "_source": True,
                "track_total_hits": True,
            }
            
            # Add aggregations if requested
            if request.aggregations:
                query["aggs"] = self._build_aggregations(index_type, bool(request.includeArchived))
            
            # Add minimum score for text searches
            if request.query or request.metadataQuery:
                query["min_score"] = 0.01

            # Match explanations are built from the highlights
            if request.includeHighlights is False and not request.explainResults:
                query.pop("highlight")
            
            return query
        except VAMSGeneralErrorResponse:
            raise
        except Exception as e:
            logger.exception(f"Error building {index_type} query: {e}")
            raise VAMSGeneralErrorResponse(f"Error building {index_type} search query")
    
    def _build_query_clause(self, request: SearchRequestModel, accessible_databases: List[str], index_type: str) -> Dict[str, Any]:
        """Build the main query clause for specific index"""
        must_clauses = []
        must_not_clauses = []
        should_clauses = []
        filter_clauses = []
        
        # Add filters from request (e.g., boolean relationship filters)
        if request.filters:
            for filter_item in request.filters:
                # Convert Pydantic model to dict if needed
                filter_dict = None
                if hasattr(filter_item, 'dict'):
                    filter_dict = filter_item.dict()
                elif isinstance(filter_item, dict):
                    filter_dict = filter_item
                else:
                    filter_dict = dict(filter_item)
                
                # Drop a legacy `_rectype` field filter - no document carries that key and
                # the record type is selected by entityTypes
                if filter_dict and 'query_string' in filter_dict:
                    query_str = filter_dict['query_string'].get('query', '')
                    if not LEGACY_RECTYPE_FIELD.search(query_str):
                        filter_clauses.append(filter_dict)
        
        # Add general text search (AND with other filters)
        if request.query:
            general_search_query = self._build_general_search_query(request.query, request.includeMetadataInSearch, index_type)
            if general_search_query:
                must_clauses.append(general_search_query)
        
        # Add dedicated metadata search (AND with other filters)
        if request.metadataQuery:
            metadata_search_query = self._build_metadata_search_query(request.metadataQuery, request.metadataSearchMode, index_type)
            if metadata_search_query:
                must_clauses.append(metadata_search_query)

        # Add database access restrictions
        filter_clauses.append(build_database_access_filter_clause(accessible_databases))

        # Add archive exclusions (unless explicitly included)
        if not request.includeArchived:
            must_not_clauses.append({"term": {"bool_archived": True}})

        # Apply geospatial filter on geo_MD_location if provided
        geo_filter = build_geo_filter_clause(getattr(request, 'geoSearch', None))
        if geo_filter:
            filter_clauses.append(geo_filter)

        # Build final bool query
        bool_query = {}
        if must_clauses:
            bool_query["must"] = must_clauses
        if must_not_clauses:
            bool_query["must_not"] = must_not_clauses
        if should_clauses:
            bool_query["should"] = should_clauses
        if filter_clauses:
            bool_query["filter"] = filter_clauses

        return {"bool": bool_query} if bool_query else {"match_all": {}}

    def _build_general_search_query(self, query: str, include_metadata: bool, index_type: str) -> Dict[str, Any]:
        """Build general text search query for specific index with hyphen support"""
        if not query:
            return {}
        
        # Get searchable fields based on index type and metadata inclusion
        searchable_fields = self._get_searchable_fields(include_metadata, index_type)
        
        # Any term of the query (a word, or a quoted phrase), anywhere inside a value, ignoring case
        # (FieldClassifier.keyword_search_clause)
        return self.field_classifier.keyword_search_clause(query, searchable_fields)
    
    def _build_metadata_search_query(self, metadata_query: str, search_mode: str, index_type: str = "asset") -> Dict[str, Any]:
        """Build dedicated metadata search query with backward compatibility for flat objects

        The query is split on ' AND ' or ' OR ' into terms. In 'both' mode a term holding
        ':' is a field:value pair; in 'key' and 'value' mode every term is a key or a value.
        
        Args:
            metadata_query: The metadata query string
            search_mode: Search mode (key, value, or both)
            index_type: Type of index being searched (asset or file)
            
        Returns:
            OpenSearch query dict

        Raises:
            VAMSGeneralErrorResponse: when a non-empty query yields no search clause
        """
        if not metadata_query:
            return {}
        
        # Check if query contains AND or OR operator for multiple terms. An operator inside a term wholly
        # in one pair of double quotes belongs to the quoted value (#1299).
        operator, terms = self.field_classifier.split_metadata_query(metadata_query, search_mode)
        terms = [term.strip() for term in terms if term.strip()]

        term_queries = []
        for term in terms:
            # A term wholly in one pair of quotes is one value, even with a ':' inside (#1299)
            quoted_term = self.field_classifier.quoted_exact_value(term) is not None
            if search_mode not in ("key", "value") and ':' in term and not quoted_term:
                field_part, value_part = term.split(':', 1)
                term_query = self._build_metadata_pair_query(field_part.strip(), value_part.strip())
            else:
                term_query = self._build_metadata_term_query(term, search_mode, index_type)
            if term_query:
                term_queries.append(term_query)

        if not term_queries:
            raise VAMSGeneralErrorResponse("metadataQuery contains no metadata key, value or field:value term to search for")

        # Return bool query with appropriate logic
        if len(term_queries) == 1:
            return term_queries[0]
        if operator == 'AND':
            # All must match
            return {
                "bool": {
                    "must": term_queries
                }
            }
        # OR: any can match
        return {
            "bool": {
                "should": term_queries,
                "minimum_should_match": 1
            }
        }

    def _build_metadata_pair_query(self, field_part: str, value_part: str) -> Dict[str, Any]:
        """query_string clause matching one metadata field:value pair."""
        # Extract field name with backward compatibility
        prefix, field_name = self._extract_metadata_field_name(field_part)

        # Escape the field name too -- it is user-controlled and interpolated
        # into the query_string text, so an unescaped special character could
        # otherwise alter the parsed query. Wildcards are never meaningful in a
        # field name, so do not preserve them here.
        escaped_field_name = self.field_classifier.escape_opensearch_query_string(field_name, preserve_wildcards=False)
        # Whitespace ends a field name in query_string syntax, so escape it in the name only
        escaped_field_name = re.sub(r'(\s)', r'\\\1', escaped_field_name)

        # A value in one pair of double quotes is that exact value, its `*` and `?` literal (#1299)
        quoted_value = self.field_classifier.quoted_exact_value(value_part)
        if quoted_value is not None:
            value_part = quoted_value

        # Check if user provided wildcards
        has_wildcards = quoted_value is None and ('*' in value_part or '?' in value_part)

        # Escape the value part (preserve wildcards if user provided them)
        escaped_value = self.field_classifier.escape_opensearch_query_string(value_part, preserve_wildcards=has_wildcards)

        # Build flat object query
        if has_wildcards:
            # The caller's pattern, matched against the key's whole value (#1282): unescaped, the
            # space ended the term and every word after it was searched in every field. A pattern
            # that is not a prefix names the path=value field, on both engines (#1285).
            query_str = self.field_classifier.flat_object_key_pattern_query(prefix, escaped_field_name, value_part)
        else:
            # Exact match - quote the value for phrase matching
            query_str = f'{prefix}.{escaped_field_name}:"{escaped_value}"'

        return {
            "query_string": {
                "query": query_str,
                "analyze_wildcard": True,
                "lenient": True
            }
        }

    def _build_metadata_term_query(self, term: str, search_mode: str, index_type: str) -> Dict[str, Any]:
        """Clause for one metadata term that is a key ('key' mode) or a value ('value' and 'both')."""
        # A value in one pair of double quotes is that exact whole value, its `*` and `?` literal, in
        # 'value' and 'both' mode alike (#1299). Exact phrases name the roots, which both engines rewrite
        # onto the values (#1285).
        quoted_value = self.field_classifier.quoted_exact_value(term) if search_mode != "key" else None
        if quoted_value is not None:
            return {
                "query_string": {
                    "query": self.field_classifier.exact_phrase(quoted_value),
                    "fields": self.field_classifier.flat_object_value_fields(index_type, wildcard=False),
                    "default_operator": "OR",
                    "analyze_wildcard": True,
                    "lenient": True
                }
            }

        # Check if user provided wildcards
        has_wildcards = '*' in term or '?' in term
        escaped_query = self.field_classifier.escape_opensearch_query_string(term, preserve_wildcards=has_wildcards)
        
        if search_mode == "key":
            # Search for documents that have metadata fields matching the pattern
            # Extract field name with backward compatibility
            prefix, field_name = self._extract_metadata_field_name(term)
            if not field_name:
                return {}
            
            if has_wildcards:
                escaped_key = self.field_classifier.escape_opensearch_query_string(field_name, preserve_wildcards=True)
                # For wildcards, use wildcard query on the flat object field path
                return {
                    "wildcard": {
                        f"{prefix}.{escaped_key}": {
                            "value": "*"
                        }
                    }
                }
            else:
                # Exact field name - use exists query on the flat object field path
                return {
                    "exists": {
                        "field": f"{prefix}.{field_name}"
                    }
                }
        
        elif search_mode == "value":
            # Search only metadata field values across all values in flat objects
            if not has_wildcards:
                # For value-only search, find partial matches: every word, anywhere, ignoring case
                # (#1282, #1302)
                return self.field_classifier.every_word_anywhere_in_values_clause(
                    term, self.field_classifier.flat_object_value_fields(index_type, wildcard=True)
                )

            # The caller's pattern, matched against each whole value (#1282)
            query_str = self.field_classifier.whole_value_pattern(term)
            wildcard = not self.field_classifier.is_prefix_pattern(term)
            
            # Search across all values in flat objects; the fields depend on the query kind (#1285)
            fields = self.field_classifier.flat_object_value_fields(index_type, wildcard=wildcard)
            
            return {
                "query_string": {
                    "query": query_str,
                    "fields": fields,
                    "default_operator": "OR",
                    "analyze_wildcard": True,
                    "lenient": True
                }
            }
        
        else:  # search_mode == "both"
            # Search both field names and values in flat objects
            if has_wildcards:
                # The caller's pattern, matched against each whole value (#1282)
                query_str = self.field_classifier.whole_value_pattern(term)
                wildcard = not self.field_classifier.is_prefix_pattern(term)
            else:
                # Exact match for "both" mode
                query_str = f'"{escaped_query}"'
                wildcard = False
            
            # Search across all values in flat objects; the fields depend on the query kind (#1285)
            fields = self.field_classifier.flat_object_value_fields(index_type, wildcard=wildcard)
            
            return {
                "query_string": {
                    "query": query_str,
                    "fields": fields,
                    "default_operator": "OR",
                    "analyze_wildcard": True,
                    "lenient": True
                }
            }
    
    def _build_sort_config(self, sort_config: List[Any], index_type: str) -> List[Any]:
        """Build sort configuration for specific index"""
        logger.info(f"[Sort] Building sort config for {index_type} index with input: {sort_config}")
        
        if not sort_config:
            logger.info(f"[Sort] No sort config provided, using default _score")
            return with_unique_tiebreaker(["_score"], index_type)
        
        sanitized_sort = []
        
        # Helper function to add .keyword suffix for text fields that need it
        def add_keyword_suffix_if_needed(field_name: str) -> str:
            """Add .keyword suffix to text fields for proper sorting in OpenSearch"""
            # Skip special fields that don't need .keyword
            if field_name in ["_score", "_id"]:
                return field_name
            
            # Skip if already has .keyword suffix
            if field_name.endswith(".keyword"):
                return field_name
            
            # Text fields (str_*) need .keyword suffix for sorting
            # List fields (list_*) also need .keyword suffix
            if field_name.startswith(("str_", "list_")):
                logger.info(f"[Sort] Adding .keyword suffix to text field: {field_name}")
                return f"{field_name}.keyword"
            
            # Numeric, boolean, and date fields don't need .keyword
            # (num_*, bool_*, date_*)
            return field_name
        
        for sort_item in sort_config:
            if isinstance(sort_item, str):
                # Simple string sort field
                field_with_keyword = add_keyword_suffix_if_needed(sort_item)
                sanitized_sort.append(field_with_keyword)
            elif hasattr(sort_item, 'field') and hasattr(sort_item, 'order'):
                # Handle Pydantic SearchSortModel objects
                field_name = sort_item.field
                order = sort_item.order
                field_with_keyword = add_keyword_suffix_if_needed(field_name)
                logger.info(f"[Sort] Transforming Pydantic SearchSortModel: field={field_name} -> {field_with_keyword}, order={order}")
                sanitized_sort.append({field_with_keyword: {"order": order}})
            elif isinstance(sort_item, dict):
                # Check if this is the frontend format: {"field": "fieldname", "order": "asc|desc"}
                if "field" in sort_item and "order" in sort_item:
                    # Transform to OpenSearch format with .keyword suffix if needed
                    field_name = sort_item["field"]
                    order = sort_item["order"]
                    field_with_keyword = add_keyword_suffix_if_needed(field_name)
                    logger.info(f"[Sort] Transforming frontend format: field={field_name} -> {field_with_keyword}, order={order}")
                    sanitized_sort.append({field_with_keyword: {"order": order}})
                else:
                    # Already in OpenSearch format - check if fields need .keyword suffix
                    transformed_item = {}
                    for field_name, field_config in sort_item.items():
                        field_with_keyword = add_keyword_suffix_if_needed(field_name)
                        transformed_item[field_with_keyword] = field_config
                    sanitized_sort.append(transformed_item)
        
        # Ensure we always have at least one sort field
        if not sanitized_sort:
            logger.info(f"[Sort] No valid sort items, using default _score")
            sanitized_sort = ["_score"]

        # A usage counter (#3103) sorts assets without activity last, and an asset-only field (num_um_fav_count)
        # sorts the file index as if absent instead of failing it.
        sanitized_sort = [usage_sort_entry(item) for item in sanitized_sort]

        # A unique last key, so pages cut from separate requests neither repeat nor skip a record
        sanitized_sort = with_unique_tiebreaker(sanitized_sort, index_type)
        
        logger.info(f"[Sort] Final sort config for {index_type}: {sanitized_sort}")
        return sanitized_sort
    
    def _build_highlight_config(self, index_type: str) -> Dict[str, Any]:
        """Build highlight configuration for specific index"""
        fields = {
            "str_*": {},
            "MD_*": {},
            "list_*": {},
            # A metadata value is matched on its lower-cased copy (common/indexing/valueCopies.py), so the
            # copy is highlighted too; the explanations name it a metadata or attribute value
            METADATA_VALUES_FIELD: {},
        }
        
        # Add AB_* only for file index
        if index_type == "file":
            fields["AB_*"] = {}
            fields[ATTRIBUTE_VALUES_FIELD] = {}
        
        return {
            "pre_tags": ["@opensearch-dashboards-highlighted-field@"],
            "post_tags": ["@/opensearch-dashboards-highlighted-field@"],
            "fields": fields,
            "fragment_size": 2147483647
        }
    
    def _build_aggregations(self, index_type: str, include_archived: bool = False) -> Dict[str, Any]:
        """Build aggregations for specific index, over the same archived scope as the hits"""
        if include_archived:
            base_filter = {"match_all": {}}
        else:
            base_filter = {
                "bool": {
                    "must_not": [
                        {"term": {"bool_archived": True}}
                    ]
                }
            }
        
        if index_type == "asset":
            return {
                "str_assettype": {
                    "filter": base_filter,
                    "aggs": {
                        "filtered_assettype": {
                            "terms": {
                                "field": "str_assettype.keyword",
                                "size": 1000
                            }
                        }
                    }
                },
                "str_databaseid": {
                    "filter": base_filter,
                    "aggs": {
                        "filtered_databaseid": {
                            "terms": {
                                "field": "str_databaseid.keyword",
                                "size": 1000
                            }
                        }
                    }
                },
                "list_tags": {
                    "filter": base_filter,
                    "aggs": {
                        "filtered_tags": {
                            "terms": {
                                "field": "list_tags.keyword",
                                "size": 1000
                            }
                        }
                    }
                }
            }
        elif index_type == "file":
            return {
                "str_fileext": {
                    "filter": base_filter,
                    "aggs": {
                        "filtered_fileext": {
                            "terms": {
                                "field": "str_fileext.keyword",
                                "size": 1000
                            }
                        }
                    }
                },
                "str_databaseid": {
                    "filter": base_filter,
                    "aggs": {
                        "filtered_databaseid": {
                            "terms": {
                                "field": "str_databaseid.keyword",
                                "size": 1000
                            }
                        }
                    }
                },
                "str_assetid": {
                    "filter": base_filter,
                    "aggs": {
                        "filtered_assetid": {
                            "terms": {
                                "field": "str_assetid.keyword",
                                "size": 1000
                            }
                        }
                    }
                },
                "list_tags": {
                    "filter": base_filter,
                    "aggs": {
                        "filtered_tags": {
                            "terms": {
                                "field": "list_tags.keyword",
                                "size": 1000
                            }
                        }
                    }
                }
            }
        
        return {}
    
    def _get_searchable_fields(self, include_metadata: bool, index_type: str) -> List[str]:
        """Get list of fields that should be included in general text search - uses flat object _value fields"""
        # Get core searchable fields for the index type
        core_fields = self.field_classifier.get_searchable_core_fields(index_type)
        
        if include_metadata:
            # Add the fields that search all metadata/attribute values (files have MD_ and AB_, assets
            # MD_ only). The general query's *word* terms are wildcards, so these are the `._value`
            # subfields on both engines (FieldClassifier.flat_object_value_fields, #1285).
            return core_fields + self.field_classifier.flat_object_value_fields(index_type, wildcard=True)
        else:
            return core_fields

#######################
# Response Processing
#######################

class DualIndexResponseProcessor:
    """Processes OpenSearch responses from dual indexes"""
    
    def __init__(self, database_access_manager: DatabaseAccessManager):
        self.database_access_manager = database_access_manager
        self.field_classifier = FieldClassifier()
        # Parent asset rows of file hits for this request, keyed (databaseId, assetId);
        # None records a parent that exists in neither the live nor the archived partition.
        self._parent_assets: Dict[Tuple[str, str], Optional[Dict[str, Any]]] = {}
        # Per-hit decisions for this request, keyed (index type, document id), so a hit fetched again
        # in a larger window is not decided twice
        self._decisions: Dict[Tuple[str, str], Tuple[bool, bool]] = {}

    def _decision_key(self, hit: Dict[str, Any]) -> Optional[Tuple[str, str]]:
        """The key ``hit``'s decision is remembered under, or None for a hit without a document id."""
        doc_id = hit.get("_id")
        if not doc_id:
            return None
        return ("file" if self._is_file_hit(hit) else "asset", doc_id)

    def _decide(self, hit: Dict[str, Any], claims_and_roles: Dict[str, Any]) -> Tuple[bool, bool]:
        """``_hit_decision`` for ``hit``, remembered for the rest of the request."""
        key = self._decision_key(hit)
        if key is None:
            return self._hit_decision(hit, claims_and_roles)
        if key not in self._decisions:
            self._decisions[key] = self._hit_decision(hit, claims_and_roles)
        return self._decisions[key]

    @property
    def decision_count(self) -> int:
        """How many hits this request has decided and remembered."""
        return len(self._decisions)

    def decide_in_order(self, hits: List[Dict[str, Any]], claims_and_roles: Dict[str, Any],
                        deadline: float, page_deadline: Optional[float] = None,
                        page_readable: int = 0) -> Tuple[int, int]:
        """Decide ``hits`` in order until all are decided or ``time.monotonic()`` reaches the deadline:
        ``page_deadline`` while fewer than ``page_readable`` of them have passed (the requested page is
        not full yet), ``deadline`` once that many have, and ``deadline`` throughout without a page
        deadline.

        Returns ``(decided, readable)``: how many leading hits were decided and how many of those
        passed. File hits' parent rows are read SEARCH_DECISION_CHUNK hits at a time, so the deadline
        is checked between reads as well as between decisions.

        A hit already decided in this request (in a smaller window) is counted from its remembered
        decision without a deadline check, because it costs neither a read nor a check: a larger window
        whose fetch ended past the deadline still keeps, in order, the hits the earlier windows checked
        (#1773). The first hit not yet decided is where a late window stops, so no hit is counted
        without its decision.
        """
        decided = readable = 0

        def out_of_time() -> bool:
            page_open = page_deadline is not None and readable < page_readable
            return time.monotonic() >= (page_deadline if page_open else deadline)

        for start in range(0, len(hits), SEARCH_DECISION_CHUNK):
            chunk = hits[start:start + SEARCH_DECISION_CHUNK]
            parents_loaded = False
            for position, hit in enumerate(chunk):
                key = self._decision_key(hit)
                if key is None or key not in self._decisions:
                    if out_of_time():
                        return decided, readable
                    if not parents_loaded:
                        # The rest of the chunk's parent rows, read once the first undecided hit needs them
                        self._load_parent_assets(chunk[position:])
                        parents_loaded = True
                        if out_of_time():
                            return decided, readable
                if self._decide(hit, claims_and_roles)[0]:
                    readable += 1
                decided += 1
        return decided, readable
    
    def process_dual_search_response(self, opensearch_response: Dict[str, Any],
                                     request: SearchRequestModel, claims_and_roles: Dict[str, Any],
                                     authz_filters: Optional[Dict[str, SearchAuthzFilter]] = None,
                                     checks_cut_short: bool = False) -> SearchResponseModel:
        """Process dual-index search response with authorization filtering.

        `authz_filters` are the permission filters the queries were built with
        (apply_search_authz_filters). Without them OpenSearch's totals and aggregations are not the
        caller's, so the response carries no aggregations and its total is the number of hits that
        passed the per-hit check.

        `checks_cut_short` (from _search_until_page_full) says the time bound stopped the per-hit checks
        before the requested page was full: the total is then reported as a minimum whatever the filters,
        and the answer carries SEARCH_TIME_BOUND_WARNING_CODE.
        """
        try:
            raw_hits = opensearch_response.get("hits", {}).get("hits", [])
            # Log the raw response for debugging
            logger.info(f"Processing response with {len(raw_hits)} hits")

            # File documents carry no assetType, so each file hit is checked against its
            # parent asset's row; read those rows once, before the per-hit checks
            self._load_parent_assets(raw_hits)
            
            # Apply Casbin filtering to hits
            filtered_hits = []
            # A hit the policy itself refused, as opposed to one with no record behind it
            policy_refusals = 0
            for hit in raw_hits:
                # Log hit structure for debugging
                logger.debug(f"Processing hit with keys: {hit.keys()}")
                
                allowed, decided_by_policy = self._decide(hit, claims_and_roles)
                if allowed:
                    # Add explanation if requested
                    if request.explainResults:
                        hit = self._add_search_explanation(hit, request)
                    filtered_hits.append(hit)
                elif decided_by_policy:
                    policy_refusals += 1
            
            logger.info(f"After authorization filtering: {len(filtered_hits)} hits remain")
            
            # Re-sort filtered hits to maintain sort order after authorization filtering
            # Authorization filtering may have disrupted the original sort order
            # sort_config = opensearch_response.get("_sort_config", ["_score"])
            # if sort_config and filtered_hits:
            #     filtered_hits = self._sort_filtered_hits(filtered_hits, sort_config, request.sort)
            
            # Apply pagination to filtered results
            paginated_hits = self._apply_pagination(filtered_hits, request)
            
            logger.info(f"After pagination: {len(paginated_hits)} hits")
            
            # Update response structure
            response_data = opensearch_response.copy()
            response_data["hits"]["hits"] = paginated_hits
            total, relation, counts_usable = self._caller_total(
                opensearch_response, request, authz_filters, len(raw_hits), len(filtered_hits), policy_refusals
            )
            warnings = []
            if checks_cut_short:
                # The page lists fewer records than match: never an exact total (#1590).
                relation = "gte"
                warnings.append({"code": SEARCH_TIME_BOUND_WARNING_CODE,
                                 "message": SEARCH_TIME_BOUND_WARNING_MESSAGE})
            response_data["hits"]["total"] = {"value": total, "relation": relation}
            response_data["warnings"] = warnings

            aggregations = response_data.get("aggregations")
            if isinstance(aggregations, dict):
                aggregations = {name: data for name, data in aggregations.items()
                                if not self._is_authz_count_aggregation(name)}
                response_data["aggregations"] = aggregations if counts_usable else {}

            # Fix aggregation structure
            if "aggregations" in response_data:
                response_data["aggregations"] = self._fix_aggregation_structure(response_data["aggregations"])
                if counts_usable and not self._filters_exact(request, authz_filters):
                    response_data["aggregations"] = self._raise_buckets_to_passed_hits(
                        response_data["aggregations"], filtered_hits
                    )

            # Compute true total from aggregation bucket counts
            aggregation_total = None
            if "aggregations" in response_data and counts_usable:
                aggregation_total = self._compute_aggregation_total(response_data["aggregations"])
            response_data["aggregationTotal"] = aggregation_total

            # Parse into response model
            return parse(response_data, model=SearchResponseModel)
            
        except Exception as e:
            logger.exception(f"Error processing dual search response: {e}")
            raise VAMSGeneralErrorResponse("Error processing search results")
    
    def _add_search_explanation(self, hit: Dict[str, Any], request: SearchRequestModel) -> Dict[str, Any]:
        """Add explanation for why this result matched the search"""
        try:
            source = hit.get("_source", {})
            highlight = hit.get("highlight", {})
            index_type = hit.get("_index_type", "unknown")
            
            # Determine query type
            query_type = "none"
            if request.query and request.metadataQuery:
                query_type = "combined"
            elif request.query:
                query_type = "general"
            elif request.metadataQuery:
                query_type = "metadata"
            
            # Extract matched fields from highlights
            # (a value copy field is named for what it holds: a metadata or attribute value)
            matched_fields = list(dict.fromkeys(
                VALUE_COPY_LABELS.get(field, field) for field in highlight)) if highlight else []
            
            # Build match reasons
            match_reasons = {}
            
            # Process highlights to build match reasons
            for field, highlights in highlight.items():
                if highlights:
                    if field in VALUE_COPY_LABELS:
                        label = VALUE_COPY_LABELS[field]
                        match_reasons[label] = f"Matched {'an' if label[0] in 'aeiou' else 'a'} {label}"
                    elif self.field_classifier.is_core_field(field, index_type):
                        match_reasons[field] = f"Matched core {index_type} field '{field}'"
                    elif self.field_classifier.is_metadata_field(field):
                        match_reasons[field] = f"Matched metadata field '{field}'"
                    else:
                        match_reasons[field] = f"Matched field '{field}'"
            
            # Create explanation object
            explanation = {
                "matched_fields": matched_fields,
                "match_reasons": match_reasons,
                "query_type": query_type,
                "index_type": index_type,
                "score_breakdown": {
                    "total_score": hit.get("_score", 0.0),
                    "field_matches": len(matched_fields),
                    "highlight_matches": len(highlight) if highlight else 0
                }
            }
            
            # Add explanation to hit
            hit["explanation"] = explanation
            
            return hit
            
        except Exception as e:
            logger.warning(f"Error adding search explanation: {e}")
            return hit
    
    def _sort_filtered_hits(self, hits: List[Dict[str, Any]], sort_config: List, request_sort: List) -> List[Dict[str, Any]]:
        """Sort filtered hits after authorization filtering
        
        Args:
            hits: List of filtered hits
            sort_config: Sort configuration from OpenSearch response
            request_sort: Original sort configuration from request
            
        Returns:
            Sorted list of hits
        """
        if not hits:
            return hits
        
        # Use request sort if available, otherwise use response sort config
        active_sort = request_sort if request_sort else sort_config
        if not active_sort:
            logger.warning("[Sort] No sort configuration available, returning unsorted hits")
            return hits
        
        logger.info(f"[Sort] Re-sorting {len(hits)} filtered hits")
        logger.info(f"[Sort] Request sort: {request_sort}")
        logger.info(f"[Sort] Response sort config: {sort_config}")
        logger.info(f"[Sort] Active sort: {active_sort}")
        
        # Log first few hits before sorting for debugging
        if hits:
            logger.info(f"[Sort] First hit before sort - fileext: {hits[0].get('_source', {}).get('str_fileext', 'N/A')}")
        
        # Build sort key function
        def get_sort_key(hit):
            keys = []
            for sort_item in active_sort:
                if isinstance(sort_item, str):
                    if sort_item == "_score":
                        keys.append(hit.get("_score", 0))
                    else:
                        # Remove .keyword suffix if present (OpenSearch mapping convention)
                        field_name = sort_item.replace('.keyword', '')
                        keys.append(hit.get("_source", {}).get(field_name, ""))
                elif isinstance(sort_item, dict):
                    for field, config in sort_item.items():
                        # Remove .keyword suffix if present
                        field_name = field.replace('.keyword', '')
                        value = hit.get("_source", {}).get(field_name, "")
                        if value is None:
                            value = ""
                        keys.append(value)
                elif hasattr(sort_item, 'field'):
                    # Handle Pydantic SearchSortModel objects
                    # Remove .keyword suffix if present
                    field_name = sort_item.field.replace('.keyword', '')
                    value = hit.get("_source", {}).get(field_name, "")
                    if value is None:
                        value = ""
                    keys.append(value)
            return tuple(keys) if len(keys) > 1 else (keys[0] if keys else "")
        
        # Determine sort order - handle both dict and Pydantic model
        reverse = False
        if active_sort:
            first_sort = active_sort[0]
            if isinstance(first_sort, dict):
                for field, config in first_sort.items():
                    if isinstance(config, dict) and config.get("order") == "desc":
                        reverse = True
                        break
            elif hasattr(first_sort, 'order'):
                # Handle Pydantic SearchSortModel
                reverse = first_sort.order == "desc"
        
        logger.info(f"[Sort] Determined reverse={reverse} from active_sort")
        
        try:
            sorted_hits = sorted(hits, key=get_sort_key, reverse=reverse)
            logger.info(f"[Sort] Successfully re-sorted {len(sorted_hits)} filtered hits (reverse={reverse})")
            
            # Log first few hits after sorting for debugging
            if sorted_hits:
                for i, hit in enumerate(sorted_hits[:5]):
                    fileext = hit.get('_source', {}).get('str_fileext', 'N/A')
                    logger.info(f"[Sort] Hit {i} after sort - fileext: {fileext}")
            
            return sorted_hits
        except Exception as e:
            logger.warning(f"[Sort] Error re-sorting filtered hits: {e}, returning unsorted")
            return hits
    
    @staticmethod
    def _is_file_hit(hit: Dict[str, Any]) -> bool:
        """Whether a hit came from the file index."""
        return hit.get("_index_type") == "file" or hit.get("_source", {}).get("str_rectype") == "file"

    @staticmethod
    def _parent_asset_key(hit: Dict[str, Any]) -> Optional[Tuple[str, str]]:
        """(databaseId, assetId) of a file hit's parent asset, or None when either is empty."""
        source = hit.get("_source", {})
        database_id = source.get("str_databaseid") or ""
        asset_id = source.get("str_assetid") or ""
        if not database_id or not asset_id or database_id.endswith("#deleted"):
            return None
        return database_id, asset_id

    @staticmethod
    def _read_asset_rows(keys: List[Dict[str, str]]) -> Dict[Tuple[str, str], Dict[str, Any]]:
        """Asset rows for `keys`, keyed (databaseId, assetId) as stored.

        Keys the batch read leaves unresolved are read one at a time, so a throttled read
        neither drops a row nor reports it missing. A failed call propagates.
        """
        rows, unresolved = batch_get_items(dynamodb, asset_storage_table_name, keys)
        for key in unresolved:
            item = asset_storage_table.get_item(Key=key).get("Item")
            if item:
                rows.append(item)
        return {(row.get("databaseId"), row.get("assetId")): row for row in rows}

    def _load_parent_assets(self, hits: List[Dict[str, Any]]) -> None:
        """Read the parent asset row of every file hit not yet in the request's memo.

        A file document keeps its asset's live databaseId after the asset is archived, so
        the live key is read first and the '{databaseId}#deleted' key only for parents with
        no live row. Hits with an empty databaseId or assetId are not read: one empty key
        attribute fails a whole BatchGetItem chunk.
        """
        wanted = []
        for hit in hits:
            if not self._is_file_hit(hit):
                continue
            key = self._parent_asset_key(hit)
            if key and key not in self._parent_assets and key not in wanted:
                wanted.append(key)
        if not wanted:
            return

        live = self._read_asset_rows(
            [{"databaseId": database_id, "assetId": asset_id} for database_id, asset_id in wanted]
        )
        missing = [key for key in wanted if key not in live]
        archived = {}
        if missing:
            archived = self._read_asset_rows(
                [{"databaseId": f"{database_id}#deleted", "assetId": asset_id} for database_id, asset_id in missing]
            )
        for database_id, asset_id in wanted:
            self._parent_assets[(database_id, asset_id)] = (
                live.get((database_id, asset_id)) or archived.get((f"{database_id}#deleted", asset_id))
            )

    @staticmethod
    def _filters_exact(request: SearchRequestModel,
                       authz_filters: Optional[Dict[str, SearchAuthzFilter]]) -> bool:
        """Whether every searched index's permission filter is exact."""
        if not isinstance(authz_filters, dict):
            return False
        searched = [t for t in (ASSET_INDEX, FILE_INDEX) if not request.entityTypes or t in request.entityTypes]
        return all(t in authz_filters and authz_filters[t].exact for t in searched)

    @staticmethod
    def _raise_buckets_to_passed_hits(aggregations: Dict[str, Any],
                                      passed_hits: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Aggregations computed under the lower-bound filter, each bucket raised to the number of hits
        that passed the per-hit check with that value.

        Both numbers count only records the caller may read, so their larger is one too; when OpenSearch
        returned every candidate, the hit counts are the exact buckets.
        """
        raised = {}
        for name, aggregation in aggregations.items():
            if not isinstance(aggregation, dict) or "buckets" not in aggregation:
                raised[name] = aggregation
                continue
            hit_counts: Dict[Any, int] = {}
            for hit in passed_hits:
                index_type = FILE_INDEX if DualIndexResponseProcessor._is_file_hit(hit) else ASSET_INDEX
                if name not in AGGREGATED_FIELDS[index_type]:
                    continue
                value = hit.get("_source", {}).get(name)
                for key in (value if isinstance(value, list) else [value]):
                    if key is not None:
                        hit_counts[key] = hit_counts.get(key, 0) + 1
            counts: Dict[Any, int] = {}
            for bucket in aggregation.get("buckets") or []:
                key = bucket.get("key")
                counts[key] = max(hit_counts.pop(key, 0), int(bucket.get("doc_count", 0) or 0))
            # Documents of values OpenSearch did not return as buckets (#770)
            other = int(aggregation.get("sum_other_doc_count", 0) or 0)
            if other == 0:
                # OpenSearch returned every value it counted, so a value only the passed hits carry
                # had no certain document and is a bucket of its own
                counts.update(hit_counts)
            else:
                # Past the returned buckets OpenSearch counted `other` documents without naming their
                # values; the passed hits of those values are counted there too, so they are counted
                # once, in the larger of the two numbers, and not as buckets as well
                other = max(other, sum(hit_counts.values()))
            ordered = sorted(
                ({"key": key, "doc_count": count} for key, count in counts.items() if count > 0),
                key=lambda b: (-b["doc_count"], str(b["key"])),
            )
            other += sum(b["doc_count"] for b in ordered[AGGREGATION_BUCKET_LIMIT:])
            raised[name] = {**aggregation, "buckets": ordered[:AGGREGATION_BUCKET_LIMIT],
                            "sum_other_doc_count": other}
        return raised

    @staticmethod
    def _is_authz_count_aggregation(name: str) -> bool:
        return name in {AUTHZ_LOWER_COUNT_AGGREGATION.format(index_type=t) for t in (ASSET_INDEX, FILE_INDEX)}

    def _caller_total(self, opensearch_response: Dict[str, Any], request: SearchRequestModel,
                      authz_filters: Optional[Dict[str, SearchAuthzFilter]], fetched: int, passed: int,
                      policy_refusals: int) -> Tuple[int, str, bool]:
        """``(total, relation, aggregations usable)`` for the caller.

        * Exact filters: OpenSearch's total is the caller's ("eq") and so are its aggregations. Should
          the per-hit check still refuse a hit, the filters and the policy disagree; the response then
          reports only the hits that passed and no aggregations.
        * Inexact filters: the hits that passed are exact when OpenSearch had no more candidates than it
          returned ("eq"); otherwise the total is the larger of that number and the lower-bound count
          ("gte"). The aggregations were narrowed to the lower bound.
        * No filters: the hits that passed, and no aggregations.
        """
        upper_total = opensearch_response.get("hits", {}).get("total", {}).get("value", 0) or 0
        complete = upper_total <= fetched
        searched = [t for t in (ASSET_INDEX, FILE_INDEX) if not request.entityTypes or t in request.entityTypes]
        if not isinstance(authz_filters, dict) or any(t not in authz_filters for t in searched):
            return passed, "eq" if complete else "gte", False

        if all(authz_filters[t].exact for t in searched):
            if policy_refusals == 0:
                return upper_total, "eq", True
            logger.error(
                f"Search permission filters admitted {policy_refusals} hit(s) the per-hit check refused; "
                "reporting only the hits that passed, without aggregations"
            )
            return passed, "eq" if complete else "gte", False

        if complete:
            return passed, "eq", True
        aggregations = opensearch_response.get("aggregations") or {}
        lower_total = 0
        for index_type in searched:
            count = aggregations.get(AUTHZ_LOWER_COUNT_AGGREGATION.format(index_type=index_type)) or {}
            lower_total += int(count.get("doc_count", 0) or 0)
        return max(lower_total, passed), "gte", True

    def _is_hit_authorized(self, hit: Dict[str, Any], claims_and_roles: Dict[str, Any]) -> bool:
        """Check if user is authorized to see this search hit"""
        return self._hit_decision(hit, claims_and_roles)[0]

    def _hit_decision(self, hit: Dict[str, Any], claims_and_roles: Dict[str, Any]) -> Tuple[bool, bool]:
        """``(allowed, decided by the policy)`` for one hit. The second is False when the hit was
        withheld before any policy check: no record behind it (a deleted database's id, a file whose
        parent asset row is gone) or no caller identity."""
        try:
            source = hit.get("_source", {})
            
            # Skip deleted items (additional safety check)
            if source.get("str_databaseid", "").endswith("#deleted"):
                return False, False
            
            # Build document for Casbin check. Each hit is decided on the databaseId of the asset
            # record it stands for, as stored: an archived asset is stored under
            # '{databaseId}#deleted', which CasbinEnforcer decides on both the stored id and the
            # database id, the same as the asset listings. Search documents carry the database id
            # without the suffix, so the stored form is rebuilt here.
            if self._is_file_hit(hit):
                # A file hit is checked as its parent asset: assetName, tags, assetType and the
                # stored databaseId come from the asset row, so a file of an archived asset is
                # decided on the archived record and any file of a live asset on the live one, as
                # the asset's file listing decides it. No parent row, no access.
                parent_key = self._parent_asset_key(hit)
                parent = self._parent_assets.get(parent_key) if parent_key else None
                if not parent:
                    return False, False
                hit_document = {
                    "databaseId": parent.get("databaseId", ""),
                    "assetName": parent.get("assetName", ""),
                    "tags": parent.get("tags", []),
                    "assetType": parent.get("assetType", ""),
                    "object__type": "asset"
                }
            else:
                database_id = source.get("str_databaseid", "")
                if source.get("bool_archived"):
                    database_id = f"{database_id}#deleted"
                hit_document = {
                    "databaseId": database_id,
                    "assetName": source.get("str_assetname", ""),
                    "tags": source.get("list_tags", []),
                    "assetType": source.get("str_assettype", ""),
                    "object__type": "asset"  # For ABAC purposes, treat all as assets
                }
            
            # Apply Casbin enforcement
            if len(claims_and_roles.get("tokens", [])) > 0:
                casbin_enforcer = CasbinEnforcer(claims_and_roles)
                return bool(casbin_enforcer.enforce(hit_document, "GET")), True
            
            return False, False
        except Exception as e:
            logger.warning(f"Error checking hit authorization: {e}")
            return False, True
    
    def _apply_pagination(self, hits: List[Dict[str, Any]], request: SearchRequestModel) -> List[Dict[str, Any]]:
        """Apply pagination to filtered hits"""
        from_index = request.from_ or 0
        size = request.size or 100
        
        if from_index >= len(hits):
            return []
        
        end_index = min(from_index + size, len(hits))
        return hits[from_index:end_index]

    def _compute_aggregation_total(self, aggregations: Dict[str, Any]) -> Optional[int]:
        """Compute total accessible record count from aggregation bucket sums.

        Uses str_databaseid aggregation as the authoritative total since it
        groups all records by database (which aligns with access control).
        Falls back to str_assetid if str_databaseid is not present.

        The terms aggregation returns at most AGGREGATION_BUCKET_LIMIT buckets and counts the
        documents of every further value in ``sum_other_doc_count``, which is added, so a search whose
        hits span more databases than that is counted whole (#770).
        """
        for agg_key in ["str_databaseid", "str_assetid"]:
            agg_data = aggregations.get(agg_key, {})
            buckets = agg_data.get("buckets", [])
            if buckets:
                other = int(agg_data.get("sum_other_doc_count", 0) or 0)
                return sum(bucket.get("doc_count", 0) for bucket in buckets) + other
        return None

    def _fix_aggregation_structure(self, aggregations: Dict[str, Any]) -> Dict[str, Any]:
        """Fix nested aggregation structure to match expected format"""
        fixed_aggregations = {}
        
        # Extract nested aggregations
        for agg_name, agg_data in aggregations.items():
            if isinstance(agg_data, dict) and f"filtered_{agg_name.replace('str_', '').replace('list_', '')}" in agg_data:
                nested_key = f"filtered_{agg_name.replace('str_', '').replace('list_', '')}"
                fixed_aggregations[agg_name] = agg_data[nested_key]
            else:
                fixed_aggregations[agg_name] = agg_data
        
        return fixed_aggregations

#######################
# Request Handlers
#######################

def _search_with_authz_fallback(search_manager: "DualIndexSearchManager", query_builder: Any,
                                asset_query: Dict[str, Any], file_query: Dict[str, Any],
                                entity_types: List[str]) -> Tuple[Dict[str, Any], Optional[Dict[str, SearchAuthzFilter]], Tuple[Dict[str, Any], Dict[str, Any]]]:
    """Run the permission-filtered queries; when OpenSearch refuses them, run the builder's fallback
    queries instead. Returns the response, the filters it was produced with (None for the
    fallback, which the processor answers without OpenSearch counts) and the pair of queries that
    answered."""
    authz_filters = getattr(query_builder, "authz_filters", None)
    if not isinstance(authz_filters, dict):
        authz_filters = None
    fallback = getattr(query_builder, "fallback_queries", None)
    try:
        response = search_manager.search_dual_index(asset_query, file_query, entity_types)
        return response, authz_filters, (asset_query, file_query)
    except VAMSGeneralErrorResponse:
        if not (isinstance(fallback, tuple) and len(fallback) == 2):
            raise
        logger.warning("Permission-filtered search was refused; searching without it and without counts")
        response = search_manager.search_dual_index(fallback[0], fallback[1], entity_types)
        return response, None, (fallback[0], fallback[1])


def _seconds_since_api_received(event: Any) -> Optional[float]:
    """How long ago API Gateway received the request, read from ``requestContext.requestTimeEpoch`` (epoch
    milliseconds), or None when the event carries no such time or one no live request can carry: not a
    finite number, an integer too large for a float, more than REQUEST_TIME_SKEW_TOLERANCE_SECONDS ahead of
    this function's clock, or older than API_GATEWAY_TIMEOUT_FLOOR_SECONDS."""
    request_context = event.get("requestContext") if isinstance(event, dict) else None
    received_ms = request_context.get("requestTimeEpoch") if isinstance(request_context, dict) else None
    if isinstance(received_ms, bool) or not isinstance(received_ms, (int, float)):
        return None
    try:
        received_seconds = float(received_ms) / 1000.0
    except OverflowError:
        # JSON integers have no length limit, so a direct invoke can send one no float can hold.
        return None
    if not math.isfinite(received_seconds):
        return None
    waited = time.time() - received_seconds
    if waited < -REQUEST_TIME_SKEW_TOLERANCE_SECONDS or waited > API_GATEWAY_TIMEOUT_FLOOR_SECONDS:
        return None
    return max(waited, 0.0)


def _api_check_deadline(event: Any) -> float:
    """The ``time.monotonic()`` by which a search's per-hit checks stop so the API can still answer (#1763):
    API_GATEWAY_TIMEOUT_FLOOR_SECONDS after API Gateway received the request, less
    SEARCH_RESPONSE_RESERVE_SECONDS. Without a usable receipt time it is SEARCH_REQUEST_MAX_SECONDS from
    now, so call it when the handler starts."""
    now = time.monotonic()
    waited = _seconds_since_api_received(event)
    if waited is None:
        return now + SEARCH_REQUEST_MAX_SECONDS
    return now - waited + API_GATEWAY_TIMEOUT_FLOOR_SECONDS - SEARCH_RESPONSE_RESERVE_SECONDS


def _check_deadlines(started: float, first_fetch_done: float, api_deadline: float) -> Tuple[float, float]:
    """``(page, fill)``: when the fill loop's checks stop, in ``time.monotonic()`` seconds.

    The fill deadline, SEARCH_FILL_MAX_SECONDS after the search started, bounds every larger window and
    the first window's checks past the requested page. The page deadline bounds the first window's
    checks until the requested page is full: the fill deadline, or SEARCH_FIRST_WINDOW_CHECK_SHARE of
    the bound after the first fetch answered when that is later (#1590). Neither passes ``api_deadline``
    (_api_check_deadline, #1763)."""
    fill = started + SEARCH_FILL_MAX_SECONDS
    page = max(fill, first_fetch_done + SEARCH_FILL_MAX_SECONDS * SEARCH_FIRST_WINDOW_CHECK_SHARE)
    return min(page, api_deadline), min(fill, api_deadline)


def _search_until_page_full(search_manager: "DualIndexSearchManager", query_builder: Any,
                            response_processor: "DualIndexResponseProcessor", asset_query: Dict[str, Any],
                            file_query: Dict[str, Any], entity_types: List[str], requested: int,
                            claims_and_roles: Dict[str, Any], api_deadline: float
                            ) -> Tuple[Dict[str, Any], Optional[Dict[str, SearchAuthzFilter]], bool]:
    """Search, then fetch larger windows while fewer than ``requested`` (from + size) hits pass the
    per-hit check and the indexes hold more candidates, within the SEARCH_FILL_* bounds and before
    ``api_deadline`` (_check_deadlines).

    The answer is the last window's hits with the first window's aggregations, which do not depend on
    the window size; later windows request none. Its hits are only those in their true order (see
    ``_ordered_prefix_length``) and, when the time bound stops the checks, only those checked, so
    every page sliced from it lists the same records in the same order as a request for one larger
    page would. A larger window OpenSearch refuses ends the search with the last answer it gave.

    Returns ``(response, authz_filters, checks_cut_short)``: the last is True when the time bound left the
    requested page short, by stopping the checks or by leaving no time for a larger window below the
    per-index cap (the answer then reports a minimum total and SEARCH_TIME_BOUND_WARNING_CODE).
    """
    started = time.monotonic()
    response, authz_filters, (asset_q, file_q) = _search_with_authz_fallback(
        search_manager, query_builder, asset_query, file_query, entity_types
    )
    first_fetch_done = time.monotonic()
    fetch_seconds = first_fetch_done - started
    page_deadline, fill_deadline = _check_deadlines(started, first_fetch_done, api_deadline)
    logger.info(f"The first search window answered in {fetch_seconds:.1f} s; the checks of its requested page "
                f"may run {max(page_deadline - first_fetch_done, 0.0):.1f} s more")
    checks_cut_short = False
    fetch_hits = len(response.get("hits", {}).get("hits", []))
    decide_seconds = 0.0
    decisions = 0
    aggregations = response.get("aggregations")
    took = response.get("took", 0) or 0
    windows = 1
    searched = len(_searched_indexes(entity_types))

    while True:
        hits = response.get("hits", {})
        raw_hits = hits.get("hits", [])
        fetched = len(raw_hits)
        exhausted = (hits.get("total", {}).get("value", 0) or 0) <= fetched
        ordered = fetched if exhausted else _ordered_prefix_length(raw_hits, asset_q, file_q, entity_types)

        decide_started = time.monotonic()
        decided_before = response_processor.decision_count
        # Only the first window's checks of the requested page may run to the page deadline
        checked, readable = response_processor.decide_in_order(
            raw_hits[:ordered], claims_and_roles, fill_deadline,
            page_deadline=page_deadline if windows == 1 else None, page_readable=requested,
        )
        decide_seconds += time.monotonic() - decide_started
        decisions += response_processor.decision_count - decided_before
        if checked < ordered:
            hits["hits"] = raw_hits[:checked]
            # The page is short only when the check stopped before the requested page's hits were all
            # decided; a stop past them leaves the page whole, and its total as the filters give it.
            checks_cut_short = readable < requested
            logger.info(f"Search stopped at the time bound after {windows} window(s), with {checked} of "
                        f"{fetched} hits checked and {readable} of {requested} readable, "
                        f"{time.monotonic() - started:.1f} s after the search started; the total is "
                        "reported as a minimum")
            break
        if ordered < fetched:
            hits["hits"] = raw_hits[:ordered]
        if exhausted or readable >= requested:
            break

        window = max(int(q.get("size", 0) or 0) for q in (asset_q, file_q))
        larger_window = None
        if window < OPENSEARCH_MAX_RESULT_WINDOW:
            larger_window = _affordable_window(
                window, searched, fill_deadline - time.monotonic(),
                fetch_seconds / max(fetch_hits, 1), decide_seconds / max(decisions, 1),
            )
        if larger_window is None:
            # Below the per-index cap, no window fits only because the time left is too short: the time
            # bound cut a page that is not full short, as when it stops the checks.
            checks_cut_short = window < OPENSEARCH_MAX_RESULT_WINDOW and readable < requested
            logger.info(f"Search stopped after {windows} window(s) of up to {window} hits with {readable} "
                        f"of {requested} readable; the total is reported as a minimum")
            break

        asset_q = {k: v for k, v in asset_q.items() if k != "aggs"}
        file_q = {k: v for k, v in file_q.items() if k != "aggs"}
        asset_q["size"] = larger_window
        file_q["size"] = larger_window
        window_started = time.monotonic()
        try:
            larger = search_manager.search_dual_index(asset_q, file_q, entity_types)
        except VAMSGeneralErrorResponse:
            logger.warning(f"A search window of {larger_window} hits was refused; answering from the last one")
            break
        fetch_seconds = time.monotonic() - window_started
        fetch_hits = len(larger.get("hits", {}).get("hits", []))
        windows += 1
        took += larger.get("took", 0) or 0
        response = larger

    if windows > 1:
        response["aggregations"] = aggregations if aggregations is not None else {}
        response["took"] = took
    return response, authz_filters, checks_cut_short


def _searched_indexes(entity_types: List[str]) -> List[str]:
    """The index types a search over ``entity_types`` queries."""
    return [t for t in (ASSET_INDEX, FILE_INDEX) if not entity_types or t in entity_types]


def _ordered_prefix_length(hits: List[Dict[str, Any]], asset_query: Dict[str, Any], file_query: Dict[str, Any],
                           entity_types: List[str]) -> int:
    """How many leading hits of a merged two-index answer are in their true global order.

    Each index answers its own top ``size`` hits and the two are merge-sorted. Past the last hit of an
    index whose window was full, that index may hold unfetched hits ranked above the hits that follow,
    so the merged list is in true order only up to the earliest such last hit. A single index's answer
    is in order throughout.
    """
    if len(_searched_indexes(entity_types)) < 2:
        return len(hits)
    cut = len(hits)
    for index_type, query in ((ASSET_INDEX, asset_query), (FILE_INDEX, file_query)):
        window = int(query.get("size", 0) or 0)
        positions = [i for i, hit in enumerate(hits) if hit.get("_index_type") == index_type]
        if window and len(positions) >= window:
            cut = min(cut, positions[-1] + 1)
    return cut


def _affordable_window(window: int, indexes: int, remaining_seconds: float, fetch_seconds_per_hit: float,
                       decide_seconds_per_hit: float) -> Optional[int]:
    """The next window size per index, or None when no worthwhile window fits the time left.

    A window of ``w`` hits per index is predicted to cost its fetch (``w`` hits from each index at the
    last fetch's time per hit) and the checks of its new hits (``w - window`` from each index at the
    time per check so far). The window grows SEARCH_FILL_GROWTH_FACTOR times when that fits, else to
    the largest size that fits, and not at all when that is less than twice the current window.
    """
    def cost(size: int) -> float:
        return indexes * (fetch_seconds_per_hit * size + decide_seconds_per_hit * (size - window))

    grown = min(window * SEARCH_FILL_GROWTH_FACTOR, OPENSEARCH_MAX_RESULT_WINDOW)
    if cost(grown) <= remaining_seconds:
        return grown
    per_hit = indexes * (fetch_seconds_per_hit + decide_seconds_per_hit)
    if per_hit <= 0 or remaining_seconds <= 0:
        return None
    fits = int((remaining_seconds + indexes * decide_seconds_per_hit * window) / per_hit)
    return fits if fits >= 2 * window else None

def handle_get_request(event: Dict[str, Any], search_manager: DualIndexSearchManager) -> APIGatewayProxyResponseV2:
    """Handle GET request for index mappings"""
    try:
        if not search_manager.is_available():
            # lambda_handler answers a deployment without OpenSearch before this; here the client failed.
            return _search_unavailable(event)
        
        # Get index mappings
        mappings = search_manager.get_index_mappings()
        
        return success(body={"mappings": mappings})
        
    except VAMSGeneralErrorResponse as e:
        return general_error(body={"message": str(e)}, event=event)
    except Exception as e:
        logger.exception(f"Error handling GET request: {e}")
        return internal_error(event=event)


# The request fields that hold text the caller typed. They are recorded under the redacted searchText
# key; the ids, options and paging of the request stay as they are.
_SEARCH_TEXT_FIELDS = ("query", "metadataQuery", "metadataKey", "metadataValue", "assetName", "fileKey", "tags")


def _search_request_parameters(request_model: Any) -> Dict[str, Any]:
    """The request a search asked, with every free-text field moved under the redacted searchText key:
    the text fields above, each token's value and each filter's query_string options."""
    parameters = request_model.dict(by_alias=True, exclude_none=True)
    text: Dict[str, Any] = {}
    for field in _SEARCH_TEXT_FIELDS:
        value = parameters.pop(field, None)
        if value:
            text[field] = value
    tokens = parameters.get("tokens")
    if isinstance(tokens, list):
        text["tokens"] = [token.get("value") for token in tokens if isinstance(token, dict)]
        parameters["tokens"] = [{key: value for key, value in token.items() if key != "value"}
                                for token in tokens if isinstance(token, dict)]
    filters = parameters.pop("filters", None)
    if isinstance(filters, list):
        text["filters"] = [item.get("query_string") for item in filters if isinstance(item, dict)]
        if filters:
            parameters["filterCount"] = len(filters)
    return search_text_parameters(parameters, text)


def _log_search(event: Dict[str, Any], request_model: Any, processed_response: Any) -> None:
    """Record a search: the request it asked (its text redacted) and the number of hits returned,
    never the hits."""
    hits = getattr(getattr(processed_response, "hits", None), "hits", None)
    log_action(event, "search", item_count=len(hits) if isinstance(hits, list) else None,
               request_parameters=_search_request_parameters(request_model))


def attach_favorite_flags(processed_response: Any, user_id: str) -> None:
    """Set `isFavorite` on the asset hits of a processed search page (includeMetrics, #3103)."""
    hit_models = list(getattr(getattr(processed_response, "hits", None), "hits", None) or [])
    hit_dicts = [model.dict(by_alias=True) for model in hit_models]
    mark_favorite_hits(hit_dicts, user_id)
    for model, hit in zip(hit_models, hit_dicts):
        if "isFavorite" in hit:
            setattr(model, "isFavorite", hit["isFavorite"])


def handle_post_request(event: Dict[str, Any], search_manager: DualIndexSearchManager, 
                       query_builder: DualIndexQueryBuilder, response_processor: DualIndexResponseProcessor,
                       claims_and_roles: Dict[str, Any],
                       api_deadline: Optional[float] = None) -> APIGatewayProxyResponseV2:
    """Handle POST request for search operations. ``api_deadline`` is lambda_handler's
    _api_check_deadline; without one it is taken now."""
    if api_deadline is None:
        api_deadline = _api_check_deadline(event)
    try:
        if not search_manager.is_available():
            # lambda_handler answers a deployment without OpenSearch before this; here the client failed.
            return _search_unavailable(event)
        
        # Parse request body
        body = event.get('body')
        if not body:
            return validation_error(body={'message': "Request body is required"}, event=event)
        
        # Parse JSON body safely
        if isinstance(body, str):
            try:
                body = json.loads(body)
            except json.JSONDecodeError as e:
                logger.exception(f"Invalid JSON in request body: {e}")
                return validation_error(body={'message': "Invalid JSON in request body"}, event=event)
        elif isinstance(body, dict):
            body = body
        else:
            logger.error("Request body is not a string or dict")
            return validation_error(body={'message': "Request body cannot be parsed"}, event=event)
        
        # Parse and validate request model
        request_model = parse(body, model=SearchRequestModel)

        # Favorites live behind the usage metrics switch (#3103), as the favorites routes do.
        if request_model.favoritesOnly and not usage_metrics_enabled():
            return general_error(status_code=404, body={'message': 'Not found'}, event=event)
        
        # The per-hit checks record an audit entry for each refused hit; they are written together
        # when the search ends rather than one CloudWatch call per hit
        with deferred_authorization_audit():
            # Build dual-index queries
            asset_query, file_query = query_builder.build_dual_index_queries(request_model, claims_and_roles)

            # Execute dual-index search
            opensearch_response, authz_filters, checks_cut_short = _search_until_page_full(
                search_manager, query_builder, response_processor, asset_query, file_query,
                request_model.entityTypes or ["asset", "file"],
                (request_model.from_ or 0) + (request_model.size or 100), claims_and_roles, api_deadline
            )

            # Process response with authorization filtering
            processed_response = response_processor.process_dual_search_response(
                opensearch_response, request_model, claims_and_roles, authz_filters=authz_filters,
                checks_cut_short=checks_cut_short
            )

        if request_model.includeMetrics and usage_metrics_enabled():
            attach_favorite_flags(processed_response, claims_and_roles["tokens"][0])

        _log_search(event, request_model, processed_response)
        # by_alias so `_shards` serializes under the OpenSearch key rather than the
        # pydantic-legal field name it has to be declared with.
        return success(body=processed_response.dict(by_alias=True))
        
    except ValidationError as v:
        logger.exception(f"Validation error: {v}")
        return validation_error(body={'message': validation_error_message(v)}, event=event)
    except VAMSGeneralErrorResponse as v:
        logger.exception(f"VAMS error: {v}")
        return general_error(body={'message': str(v)}, event=event)
    except FavoritesUnavailable as e:
        # The caller's favorites could not be read: an error, never an empty favorites result.
        logger.exception(f"Favorites read failed for a favoritesOnly search ({e})")
        return internal_error(event=event)
    except Exception as e:
        logger.exception(f"Error handling POST request: {e}")
        return internal_error(event=event)

def handle_simple_post_request(event: Dict[str, Any], search_manager: DualIndexSearchManager, 
                              simple_query_builder: SimpleSearchQueryBuilder, response_processor: DualIndexResponseProcessor,
                              claims_and_roles: Dict[str, Any],
                              api_deadline: Optional[float] = None) -> APIGatewayProxyResponseV2:
    """Handle POST request for simple search operations. ``api_deadline`` as for handle_post_request."""
    if api_deadline is None:
        api_deadline = _api_check_deadline(event)
    try:
        if not search_manager.is_available():
            # lambda_handler answers a deployment without OpenSearch before this; here the client failed.
            return _search_unavailable(event)
        
        # Parse request body
        body = event.get('body')
        if not body:
            return validation_error(body={'message': "Request body is required"}, event=event)
        
        # Parse JSON body safely
        if isinstance(body, str):
            try:
                body = json.loads(body)
            except json.JSONDecodeError as e:
                logger.exception(f"Invalid JSON in request body: {e}")
                return validation_error(body={'message': "Invalid JSON in request body"}, event=event)
        elif isinstance(body, dict):
            body = body
        else:
            logger.error("Request body is not a string or dict")
            return validation_error(body={'message': "Request body cannot be parsed"}, event=event)
        
        # Parse and validate simple search request model
        request_model = parse(body, model=SimpleSearchRequestModel)
        
        # Refused-hit audit entries are written together when the block ends (see handle_post_request)
        with deferred_authorization_audit():
            # Build simple dual-index queries
            asset_query, file_query = simple_query_builder.build_simple_dual_index_queries(request_model, claims_and_roles)

            # Execute dual-index search
            opensearch_response, authz_filters, checks_cut_short = _search_until_page_full(
                search_manager, simple_query_builder, response_processor, asset_query, file_query,
                request_model.entityTypes or ["asset", "file"],
                (request_model.from_ or 0) + (request_model.size or 100), claims_and_roles, api_deadline
            )

            # Create a compatible SearchRequestModel for response processing
            # This allows us to reuse the existing response processor.
            # `from_` carries alias "from" and must be populated under that alias -- passing
            # from_= drops the offset silently, and the page is then always sliced off the head.
            compatible_request = SearchRequestModel(**{
                'from': request_model.from_,
                'size': request_model.size,
                'entityTypes': request_model.entityTypes,
                'includeArchived': request_model.includeArchived,
                'explainResults': False,  # Simple search doesn't include explanations
                'aggregations': False,    # Simple search doesn't include aggregations
            })

            # Process response with authorization filtering
            processed_response = response_processor.process_dual_search_response(
                opensearch_response, compatible_request, claims_and_roles, authz_filters=authz_filters,
                checks_cut_short=checks_cut_short
            )

        _log_search(event, request_model, processed_response)
        # by_alias so `_shards` serializes under the OpenSearch key rather than the
        # pydantic-legal field name it has to be declared with.
        return success(body=processed_response.dict(by_alias=True))
        
    except ValidationError as v:
        logger.exception(f"Validation error: {v}")
        return validation_error(body={'message': validation_error_message(v)}, event=event)
    except VAMSGeneralErrorResponse as v:
        logger.exception(f"VAMS error: {v}")
        return general_error(body={'message': str(v)}, event=event)
    except Exception as e:
        logger.exception(f"Error handling simple POST request: {e}")
        return internal_error(event=event)

#######################
# Lambda Handler
#######################


@audited_handler
def lambda_handler(event, context: LambdaContext) -> APIGatewayProxyResponseV2:
    """Lambda handler for dual-index search API"""
    # First, so that the fallback without a receipt time runs from the handler's start
    api_deadline = _api_check_deadline(event)
    global claims_and_roles
    claims_and_roles = request_to_claims(event)
    
    try:
        # Parse request
        path = event['requestContext']['http']['path']
        method = event['requestContext']['http']['method']
        
        logger.info(f"Processing {method} request to {path}")
        
        # Check API authorization
        method_allowed_on_api = False
        if len(claims_and_roles.get("tokens", [])) > 0:
            casbin_enforcer = CasbinEnforcer(claims_and_roles)
            if casbin_enforcer.enforceAPI(event):
                method_allowed_on_api = True
        
        if not method_allowed_on_api:
            return authorization_error()

        if opensearch_disabled:
            return _not_available()
        
        # Initialize components
        search_manager = DualIndexSearchManager()
        database_access_manager = DatabaseAccessManager()
        response_processor = DualIndexResponseProcessor(database_access_manager)
        
        # Route based on the master API route definitions
        if method == 'GET':
            # GET requests are only supported on the main /search endpoint for mappings
            if API_SEARCH.matches(path):
                return handle_get_request(event, search_manager)
            else:
                return validation_error(body={'message': "GET method only supported on /search endpoint"}, event=event)

        elif method == 'POST':
            if API_SEARCH.matches(path):
                # Regular complex search
                query_builder = DualIndexQueryBuilder(database_access_manager)
                return handle_post_request(event, search_manager, query_builder, response_processor, claims_and_roles,
                                           api_deadline=api_deadline)

            elif API_SEARCH_SIMPLE.matches(path):
                # Simple search
                simple_query_builder = SimpleSearchQueryBuilder(database_access_manager)
                return handle_simple_post_request(event, search_manager, simple_query_builder, response_processor,
                                                  claims_and_roles, api_deadline=api_deadline)

            else:
                return validation_error(body={'message': "POST method not supported on this path"}, event=event)
        
        else:
            return validation_error(body={'message': f"Method {method} not allowed"}, event=event)
    
    except ValidationError as v:
        logger.exception(f"Validation error: {v}")
        return validation_error(body={'message': validation_error_message(v)}, event=event)
    except SearchServiceUnavailable:
        return _search_unavailable(event)
    except VAMSGeneralErrorResponse as v:
        logger.exception(f"VAMS error: {v}")
        return general_error(body={'message': str(v)}, event=event)
    except Exception as e:
        logger.exception(f"Internal error: {e}")
        return internal_error(event=event)