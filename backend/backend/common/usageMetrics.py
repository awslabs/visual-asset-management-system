#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Producer side of the usage metrics: table keys and the best-effort event sender.

`record_event` is what a handler calls after an action succeeded. It builds one or more queue
messages (models/usageMetrics.py), sends them with a short client timeout and at most one retry, and
never raises into the caller and never blocks it past that bound: metric loss never fails or slows a
download, upload or workflow launch. With the switch off (`USAGE_METRICS_ENABLED` is not `true`) or no
queue URL it returns at once.

The aggregator (`handlers/usageMetrics/usageMetricsAggregator.py`) sums the events and writes the
counters; the table keys it writes come from the helpers here so a producer, a reader and the
aggregator never disagree about a key.
"""

import hashlib
import json
import os
import uuid
from datetime import datetime, timezone
from typing import List, Optional, Tuple

import boto3
from botocore.config import Config

from common.resourceNames import ResourceKeys, get_resource_name
from common.s3MetadataKeys import normalize_history_file_path
from common.usageMetricsRegistry import PRODUCER_QUEUE, get_metric
from customLogging.logger import safeLogger
from models.usageMetrics import MESSAGE_VERSION, format_event_time

logger = safeLogger(service_name="UsageMetrics")

ENV_ENABLED = "USAGE_METRICS_ENABLED"
ENV_MAX_FILE_ROWS = "USAGE_METRICS_MAX_FILE_ROWS_PER_ACTION"

# `app.usageMetrics.maxFileRowsPerAction` default; the producer keeps at most this many file paths
# in an action's events and sends the true file count beside them.
DEFAULT_MAX_FILE_ROWS_PER_ACTION = 1000

# A message is split before its file list passes this many bytes (the queue accepts far more; the
# bound keeps every message well inside the aggregator's batch memory and the queue's limit).
MAX_MESSAGE_BYTES = 200000

# DynamoDB limits a sort key to 1,024 bytes. A file sort key longer than this uses a hash of the path.
MAX_FILE_SORT_KEY_BYTES = 1000

# One send, one retry, short timeouts: the bound a producer can add to a request.
_sqs_config = Config(connect_timeout=1, read_timeout=1, retries={"max_attempts": 2, "mode": "standard"})
_sqs_client = None
_queue_url = None


# ---------------------------------------------------------------------------
# Table keys
# ---------------------------------------------------------------------------

def database_key(database_id: str) -> Tuple[str, str]:
    """(pk, sk) of a database row."""
    return f"D#{database_id}", "#D"


def asset_key(database_id: str, asset_id: str) -> Tuple[str, str]:
    """(pk, sk) of an asset row."""
    return f"A#{database_id}#{asset_id}", "#A"


def file_key(database_id: str, asset_id: str, file_path: str) -> Tuple[str, str]:
    """(pk, sk) of a file row. The path is normalized with one leading slash; a composed sort key past
    `MAX_FILE_SORT_KEY_BYTES` carries a SHA-256 of the path in place of the path."""
    path = normalize_history_file_path(file_path)
    sort_key = f"F#{path}"
    if len(sort_key.encode("utf-8")) > MAX_FILE_SORT_KEY_BYTES:
        sort_key = "F#sha256:" + hashlib.sha256(path.encode("utf-8")).hexdigest()
    return f"A#{database_id}#{asset_id}", sort_key


# ---------------------------------------------------------------------------
# Producer
# ---------------------------------------------------------------------------

def usage_metrics_enabled() -> bool:
    return os.environ.get(ENV_ENABLED, "").strip().lower() == "true"


def _max_file_rows() -> int:
    try:
        value = int(os.environ.get(ENV_MAX_FILE_ROWS, DEFAULT_MAX_FILE_ROWS_PER_ACTION))
    except (TypeError, ValueError):
        return DEFAULT_MAX_FILE_ROWS_PER_ACTION
    return value if value >= 0 else DEFAULT_MAX_FILE_ROWS_PER_ACTION


def _get_client_and_queue():
    global _sqs_client, _queue_url
    if _sqs_client is None:
        _sqs_client = boto3.client("sqs", config=_sqs_config)
    if not _queue_url:
        _queue_url = get_resource_name(ResourceKeys.USAGE_METRICS_QUEUE)
    return _sqs_client, _queue_url


def _chunk_paths(paths: List[str]) -> List[List[str]]:
    """Split a file list so each chunk's JSON stays under `MAX_MESSAGE_BYTES`."""
    chunks: List[List[str]] = []
    current: List[str] = []
    size = 0
    for path in paths:
        cost = len(path.encode("utf-8")) + 6
        if current and size + cost > MAX_MESSAGE_BYTES:
            chunks.append(current)
            current, size = [], 0
        current.append(path)
        size += cost
    if current or not chunks:
        chunks.append(current)
    return chunks


def build_messages(metric_id: str, database_id: str, asset_id: str, user_id: str,
                   file_paths: Optional[List[str]] = None, file_count: Optional[int] = None,
                   delta: int = 1, variant: Optional[str] = None,
                   event_time: Optional[datetime] = None, max_file_rows: Optional[int] = None) -> List[str]:
    """The queue message bodies of one action. The first message carries the action count (`delta`),
    later chunks of a long file list carry 0 so the action is counted once. At most `max_file_rows`
    paths are sent; `fileCount` carries the true number of files."""
    cap = _max_file_rows() if max_file_rows is None else max_file_rows
    when = format_event_time(event_time or datetime.now(timezone.utc))
    paths = [p for p in (file_paths or []) if isinstance(p, str) and p]
    total_files = file_count if file_count is not None else len(paths)
    total_files = max(total_files, len(paths))
    paths = paths[:cap]
    bodies = []
    for index, chunk in enumerate(_chunk_paths(paths) if paths else [[]]):
        event = {
            "eventId": uuid.uuid4().hex,
            "metricId": metric_id,
            "time": when,
            "userId": str(user_id)[:256],
            "delta": delta if index == 0 else 0,
            "databaseId": database_id,
            "assetId": asset_id,
        }
        if chunk:
            event["filePaths"] = chunk
        if index == 0 and total_files:
            event["fileCount"] = total_files
        if variant:
            event["variant"] = variant
        bodies.append(json.dumps({"version": MESSAGE_VERSION, "events": [event]}, separators=(",", ":")))
    return bodies


def record_event(metric_id: str, database_id: str, asset_id: str, user_id: str,
                 file_paths: Optional[List[str]] = None, file_count: Optional[int] = None,
                 delta: int = 1, variant: Optional[str] = None,
                 event_time: Optional[datetime] = None) -> bool:
    """Send the usage event of a completed action. Best effort: returns True when every message was
    sent and False when nothing was sent or a send failed; it never raises. The user id is a label
    for the last-actor fields, never an access decision."""
    try:
        if not usage_metrics_enabled():
            return False
        metric = get_metric(metric_id)
        if metric is None or metric.producer != PRODUCER_QUEUE:
            logger.warning("Usage metric event skipped: not a queued metric")
            return False
        if not database_id or not asset_id or not user_id:
            return False
        bodies = build_messages(metric_id, database_id, asset_id, user_id, file_paths, file_count,
                                delta, variant, event_time)
        client, queue_url = _get_client_and_queue()
        for body in bodies:
            client.send_message(QueueUrl=queue_url, MessageBody=body)
        return True
    except Exception as error:
        # Only the type is logged: the error text of a failed send can name the queue.
        logger.warning(f"Usage metric event not sent ({type(error).__name__})")
        return False
