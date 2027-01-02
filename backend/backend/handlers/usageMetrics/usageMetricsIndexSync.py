#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Usage metrics index sync (#3103, slice 4): counter changes reach the search indexes.

Reads the usage metrics table's stream (new images) through an event source mapping with a batching window, so
a burst of downloads becomes one document update per asset or file per batch, never a full reindex. For each
changed row it keeps the newest image (`common.usageMetricsIndex.newest_images`) and sends one bulk request of
`update` actions with a partial document (`doc`, the `num_um_*` and `date_um_*` fields) per index:

- an asset row (`A#<db>#<asset>`, `#A`) updates the asset document; when the live document does not exist the
  archived one (`<db>#deleted#<asset>`) is tried; when neither exists the update is dropped, because the asset
  indexer reads the counters when it next writes the document;
- a file row (`F#<path>`) updates the file document; a row keyed by a path hash, a redirect marker, a database
  row and a removed row are skipped (no document carries them, or the file indexer handles the delete).

A throttled or failed item fails the batch item it came from (partial batch response), so the stream retries it;
a retried update writes the same newest values again, so a retry never double counts. The last actor is never
written (D5). With usage metrics off nothing is sent. Freshness: the batching window (60 seconds) plus the
consumer's backlog; the values the API returns come from the table, not the index.

Bulk `update` is supported on a provisioned domain and on OpenSearch Serverless collections of type SEARCH,
which is the type VAMS creates (`opensearch-serverless.ts`); the request path holds only the index name
(`POST /<index>/_bulk`), like the indexers' writes.

System Lambda, no API route: audit-exempt like the search indexers (`AUDIT_SYSTEM_EXEMPT`, search index upkeep
derived from a recorded change).
"""

import os
from typing import Any, Dict, List, Optional, Tuple

import boto3

from common.deployTimeValues import DeployTimeKeys, resolve_together
from common.indexing.documentIds import build_asset_document_id, build_file_document_id
from common.usageMetrics import usage_metrics_enabled
from common.usageMetricsIndex import document_fields, document_target, newest_images
from common.usageMetricsRegistry import ENTITY_ASSET
from customLogging.auditLogging import audited_handler
from customLogging.logger import safeLogger

logger = safeLogger(service_name="UsageMetricsIndexSync")

BULK_CHUNK = 500
_state: Dict[str, Any] = {"client": None, "settings": None}


def _settings() -> Tuple[str, str, str]:
    """(endpoint, asset index, file index), read once per container from the deploy-time parameters."""
    if _state["settings"] is None:
        endpoint, asset_index, file_index = resolve_together(
            (DeployTimeKeys.OPENSEARCH_ENDPOINT, DeployTimeKeys.OPENSEARCH_ASSET_INDEX_NAME,
             DeployTimeKeys.OPENSEARCH_FILE_INDEX_NAME),
            (os.environ["OPENSEARCH_ENDPOINT_SSM_PARAM"], os.environ["OPENSEARCH_ASSET_INDEX_SSM_PARAM"],
             os.environ["OPENSEARCH_FILE_INDEX_SSM_PARAM"]))
        _state["settings"] = (endpoint, asset_index, file_index)
    return _state["settings"]


def _client():
    if _state["client"] is None:
        from opensearchpy import AWSV4SignerAuth, OpenSearch, RequestsHttpConnection

        endpoint, _, _ = _settings()
        host = endpoint.replace("https://", "").replace("http://", "")
        service = "aoss" if os.environ.get("OPENSEARCH_TYPE") == "serverless" else "es"
        auth = AWSV4SignerAuth(boto3.Session().get_credentials(), os.environ.get("AWS_REGION", "us-east-1"),
                               service)
        _state["client"] = OpenSearch(hosts=[{"host": host, "port": 443}], http_auth=auth, use_ssl=True,
                                      verify_certs=True, connection_class=RequestsHttpConnection, timeout=30,
                                      max_retries=3, retry_on_timeout=True)
    return _state["client"]


class _Update:
    """One document update and the stream records it stands for."""

    def __init__(self, index: str, ids: List[str], fields: Dict[str, Any], sequence_numbers: List[str]):
        self.index = index
        self.ids = ids  # candidate document ids, tried in order (live, then archived)
        self.fields = fields
        self.sequence_numbers = sequence_numbers


def plan_updates(records: List[Dict[str, Any]], asset_index: str, file_index: str) -> List[_Update]:
    """The document updates a batch of stream records asks for, one per changed row."""
    from boto3.dynamodb.types import TypeDeserializer

    deserializer = TypeDeserializer()
    sequences: Dict[Tuple[str, str], List[str]] = {}
    for record in records:
        keys = (record.get("dynamodb") or {}).get("Keys") or {}
        try:
            key = (deserializer.deserialize(keys["pk"]), deserializer.deserialize(keys["sk"]))
        except (KeyError, TypeError):
            continue
        sequence = (record.get("dynamodb") or {}).get("SequenceNumber")
        if sequence:
            sequences.setdefault(key, []).append(sequence)

    updates: List[_Update] = []
    for (pk, sk), image in newest_images(records).items():
        if image is None:
            continue  # a removed row: the document goes with its asset or file
        target = document_target(pk, sk)
        if target is None:
            continue
        entity, database_id, asset_id, file_path = target
        fields = document_fields(image, entity)
        if not fields:
            continue
        if entity == ENTITY_ASSET:
            ids = [build_asset_document_id(database_id, asset_id, False),
                   build_asset_document_id(database_id, asset_id, True)]
            updates.append(_Update(asset_index, ids, fields, sequences.get((pk, sk), [])))
        else:
            updates.append(_Update(file_index, [build_file_document_id(database_id, asset_id, file_path)], fields,
                                   sequences.get((pk, sk), [])))
    return updates


def _send(client, index: str, pending: List[Tuple[_Update, str]]) -> Tuple[List[_Update], List[_Update]]:
    """Send `update` actions; returns (updates whose document was missing, updates that failed)."""
    missing: List[_Update] = []
    failed: List[_Update] = []
    for start in range(0, len(pending), BULK_CHUNK):
        chunk = pending[start:start + BULK_CHUNK]
        body: List[Dict[str, Any]] = []
        for update, doc_id in chunk:
            body.append({"update": {"_id": doc_id}})
            body.append({"doc": update.fields})
        try:
            response = client.bulk(body=body, index=index)
        except Exception as error:
            logger.warning(f"Usage metrics index sync bulk request failed ({type(error).__name__})")
            failed.extend(update for update, _ in chunk)
            continue
        items = response.get("items") if isinstance(response, dict) else None
        if not isinstance(items, list) or len(items) != len(chunk):
            failed.extend(update for update, _ in chunk)
            continue
        for (update, _), item in zip(chunk, items):
            status = ((item or {}).get("update") or {}).get("status")
            if isinstance(status, int) and status < 300:
                continue
            if status == 404:
                missing.append(update)
            else:
                failed.append(update)
    return missing, failed


def sync(records: List[Dict[str, Any]]) -> List[str]:
    """Apply a batch; returns the sequence numbers of the records whose update failed."""
    if not usage_metrics_enabled() or not records:
        return []
    _, asset_index, file_index = _settings()
    updates = plan_updates(records, asset_index, file_index)
    if not updates:
        return []
    client = _client()
    failed: List[_Update] = []
    attempt = 0
    pending = updates
    while pending:
        by_index: Dict[str, List[Tuple[_Update, str]]] = {}
        for update in pending:
            by_index.setdefault(update.index, []).append((update, update.ids[attempt]))
        retry: List[_Update] = []
        for index, items in by_index.items():
            missing, errors = _send(client, index, items)
            failed.extend(errors)
            # A missing document: try the next candidate id (the archived asset), else drop it.
            retry.extend(update for update in missing if attempt + 1 < len(update.ids))
        attempt += 1
        pending = retry
    sequences: List[str] = []
    for update in failed:
        sequences.extend(update.sequence_numbers)
    return sequences


@audited_handler
def lambda_handler(event, context) -> Dict[str, Any]:
    records = (event or {}).get("Records") or []
    try:
        failed = sync(records)
    except Exception as error:
        logger.exception(f"Usage metrics index sync failed ({type(error).__name__})")
        failed = [((r.get("dynamodb") or {}).get("SequenceNumber")) for r in records]
        failed = [s for s in failed if s]
    if failed:
        logger.warning(f"Usage metrics index sync: {len(failed)} record(s) left for retry")
    return {"batchItemFailures": [{"itemIdentifier": sequence} for sequence in failed]}
