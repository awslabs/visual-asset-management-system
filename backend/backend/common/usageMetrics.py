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
import time
import uuid
from datetime import datetime, timezone
from typing import List, Optional, Tuple

import boto3
from botocore.config import Config
from botocore.exceptions import ConnectionError as BotocoreConnectionError
from botocore.exceptions import ConnectTimeoutError, ReadTimeoutError

from common.constants import SYSTEM_USER_ID
from common.resourceNames import ResourceKeys, get_resource_name
from common.s3MetadataKeys import normalize_history_file_path
from common.s3PathPatterns import PREVIEW_FILE_PATTERN
from common.usageMetricsRegistry import PRODUCER_QUEUE, get_metric
from customLogging.logger import safeLogger
from models.usageMetrics import MAX_EVENTS_PER_MESSAGE, MESSAGE_VERSION, ROLLUP_VARIANT, format_event_time

logger = safeLogger()

ENV_ENABLED = "USAGE_METRICS_ENABLED"
ENV_MAX_FILE_ROWS = "USAGE_METRICS_MAX_FILE_ROWS_PER_ACTION"

# `app.usageMetrics.maxFileRowsPerAction` default; the producer keeps at most this many file paths
# in an action's events and sends the true file count beside them.
DEFAULT_MAX_FILE_ROWS_PER_ACTION = 1000

# A file list is split across messages before its serialized size passes this many bytes. SQS accepts
# 256 KiB (262,144 bytes) per message; the bound leaves room for the event's other fields (a user id
# is at most 256 characters) and the JSON envelope. Sizes are measured on the serialized UTF-8 text.
MAX_MESSAGE_BYTES = 200000

# DynamoDB limits a sort key to 1,024 bytes. A file sort key longer than this uses a hash of the path.
MAX_FILE_SORT_KEY_BYTES = 1000

# The latency a producer can add to the action it counts. One send waits at most
# SEND_CONNECT_TIMEOUT_SECONDS + SEND_READ_TIMEOUT_SECONDS (1.5 s) because the client makes ONE attempt
# (max_attempts counts retries, so 0 means none: a lost event costs one count, never a user action), a send that fails to reach the queue
# ends the sending, and no further message is started once SEND_BUDGET_SECONDS have passed, so a
# multi-message action adds at most SEND_BUDGET_SECONDS + 1.5 s (3 s). A queue that answers is one
# round trip (a few ms to tens of ms) per message.
SEND_CONNECT_TIMEOUT_SECONDS = 0.5
SEND_READ_TIMEOUT_SECONDS = 1.0
SEND_BUDGET_SECONDS = 1.5
# A roll-up event that lowers the database's favorite total (a favorite removed, or the favorites of a
# permanently deleted asset cleaned up) is delivered this long after it is sent. The queue is a standard
# queue, so two events sent seconds apart can reach the aggregator in either order, and a decrement applied
# before the favorite's own increment finds a row without the count: the floor then holds it at zero and the
# increment that follows leaves a total of 1 for a favorite that no longer exists (L9-D4). The delay is
# several times the queue's batching window, so the increment, sent when the favorite was added, is applied
# first. The only cost is that a lowered total shows this much later.
ROLLUP_DECREMENT_DELAY_SECONDS = 60
_sqs_config = Config(
    connect_timeout=SEND_CONNECT_TIMEOUT_SECONDS,
    read_timeout=SEND_READ_TIMEOUT_SECONDS,
    retries={"max_attempts": 0, "mode": "standard"},
)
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


# A moved file leaves a redirect marker at its old path (see common/usageMetricsLifecycle.py): a row with
# no counters that names the new sort key (same partition) and expires. The aggregator follows it so a
# count still queued for the old path lands on the file's new path.
MOVED_TO_ATTRIBUTE = "movedTo"
MOVED_AT_ATTRIBUTE = "movedAt"
# DynamoDB TTL attribute of the table (epoch seconds). Only redirect markers carry it.
EXPIRES_AT_ATTRIBUTE = "expiresAt"
# How long a marker lives. The queue alarm fires at 15 minutes of message age and a message is retried
# for at most a few visibility timeouts, so a count older than a day is an incident, not a redirect case.
REDIRECT_TTL_SECONDS = 24 * 3600
# Most markers one count follows before it is dropped (logged, the reconcile tool repairs).
MAX_REDIRECT_HOPS = 5


def is_file_row_key(pk: str, sk: str) -> bool:
    """True for the key of a per-file row (`A#...` partition, `F#...` sort key)."""
    return isinstance(pk, str) and isinstance(sk, str) and pk.startswith("A#") and sk.startswith("F#")


def is_redirect_row(row) -> bool:
    """True for a redirect marker row (it carries no counters and is never a file's metrics)."""
    return isinstance(row, dict) and bool(row.get(MOVED_TO_ATTRIBUTE))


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


def _encoded_size(value) -> int:
    """Bytes of a value's JSON text as it is sent (UTF-8, not ASCII-escaped)."""
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _chunk_paths(paths: List[str]) -> List[List[str]]:
    """Split a file list so each chunk's serialized size stays under `MAX_MESSAGE_BYTES`."""
    chunks: List[List[str]] = []
    current: List[str] = []
    size = 0
    for path in paths:
        cost = _encoded_size(path) + 1
        if current and size + cost > MAX_MESSAGE_BYTES:
            chunks.append(current)
            current, size = [], 0
        current.append(path)
        size += cost
    if current:
        chunks.append(current)
    return chunks


def _body(events: list) -> str:
    return json.dumps({"version": MESSAGE_VERSION, "events": events}, ensure_ascii=False,
                      separators=(",", ":"))


def build_messages(metric_id: str, database_id: str, asset_id: str, user_id: str,
                   file_paths: Optional[List[str]] = None, file_count: Optional[int] = None,
                   delta: int = 1, variant: Optional[str] = None,
                   event_time: Optional[datetime] = None, max_file_rows: Optional[int] = None) -> List[str]:
    """The queue message bodies of one action. When the file list fits one message, the action is one
    message. When it does not, the first message carries only the action count (`delta`) and the true
    `fileCount`, so the count never depends on how large the file list is, and each following message
    carries a chunk of paths with `delta` 0. At most `max_file_rows` paths are sent."""
    cap = _max_file_rows() if max_file_rows is None else max_file_rows
    when = format_event_time(event_time or datetime.now(timezone.utc))
    paths = [p for p in (file_paths or []) if isinstance(p, str) and p]
    total_files = file_count if file_count is not None else len(paths)
    total_files = max(total_files, len(paths))
    paths = paths[:cap]

    def event(delta_value: int, chunk: List[str], count: Optional[int]) -> dict:
        body = {
            "eventId": uuid.uuid4().hex,
            "metricId": metric_id,
            "time": when,
            "userId": str(user_id)[:256],
            "delta": delta_value,
            "databaseId": database_id,
            "assetId": asset_id,
        }
        if chunk:
            body["filePaths"] = chunk
        if count:
            body["fileCount"] = count
        if variant:
            body["variant"] = variant
        return body

    chunks = _chunk_paths(paths)
    if len(chunks) <= 1:
        return [_body([event(delta, chunks[0] if chunks else [], total_files)])]
    bodies = [_body([event(delta, [], total_files)])]
    bodies.extend(_body([event(0, chunk, None)]) for chunk in chunks)
    return bodies


_UNREACHABLE = (BotocoreConnectionError, ConnectTimeoutError, ReadTimeoutError)


def _send_bodies(bodies: List[str]) -> bool:
    """Send queue message bodies within the latency bound. True when every one was sent."""
    client, queue_url = _get_client_and_queue()
    started = time.monotonic()
    sent_all = True
    for body in bodies:
        if time.monotonic() - started > SEND_BUDGET_SECONDS:
            sent_all = False
            break
        try:
            client.send_message(QueueUrl=queue_url, MessageBody=body)
        except _UNREACHABLE as error:
            logger.warning(f"Usage metric event not sent ({type(error).__name__})")
            return False
        except Exception as error:
            sent_all = False
            logger.warning(f"Usage metric message not sent ({type(error).__name__})")
    return sent_all


def record_favorite_rollup(database_id: str, asset_id: str, user_id: str, delta: int) -> bool:
    """Send the database roll-up of a favorite added (+1) or removed (-1), or of `abs(delta)` favorites
    removed by a cleanup (negative). The aggregator adds it to the database row in its batch, one write per
    key per batch, so the favorites transaction never touches that hot row. Best effort like every event:
    returns False when nothing was sent and never raises; a lost event leaves the database count off by
    that much until the reconcile tool recomputes it."""
    try:
        if not usage_metrics_enabled() or not delta or not database_id or not asset_id or not user_id:
            return False
        bodies = build_messages("fav", database_id, asset_id, user_id, delta=delta, variant=ROLLUP_VARIANT)
        client, queue_url = _get_client_and_queue()
        extra = {"DelaySeconds": ROLLUP_DECREMENT_DELAY_SECONDS} if delta < 0 else {}
        for body in bodies:
            client.send_message(QueueUrl=queue_url, MessageBody=body, **extra)
        return True
    except Exception as error:
        logger.warning(f"Favorite roll-up event not sent ({type(error).__name__})")
        return False


def record_event(metric_id: str, database_id: str, asset_id: str, user_id: str,
                 file_paths: Optional[List[str]] = None, file_count: Optional[int] = None,
                 delta: int = 1, variant: Optional[str] = None,
                 event_time: Optional[datetime] = None) -> bool:
    """Send the usage event of a completed action. Best effort: returns True when every message was
    sent and False when nothing was sent or a send failed; it never raises and adds at most the
    latency bound documented at `SEND_CONNECT_TIMEOUT_SECONDS`. A send that cannot reach the queue
    ends the sending; another failure (a message the queue refuses) is skipped and the rest are sent.
    The user id is a label for the last-actor fields, never an access decision."""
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
        return _send_bodies(bodies)
    except Exception as error:
        # Only the type is logged: the error text of a failed send can name the queue.
        logger.warning(f"Usage metric event not sent ({type(error).__name__})")
        return False


# ---------------------------------------------------------------------------
# Upload and workflow-run hooks
# ---------------------------------------------------------------------------

# The last-actor label of a file written straight into a registered bucket (bucket sync): no VAMS user
# made that write. It is a label for the editors' last-actor field and never an access decision.
EXTERNAL_WRITE_ACTOR = "bucket-sync"

METRIC_UPLOAD = "ul"
METRIC_WORKFLOW_RUN = "wf"


def _is_live_database(database_id) -> bool:
    return isinstance(database_id, str) and bool(database_id) and not database_id.endswith("#deleted")


def record_upload(database_id: str, asset_id: str, user_id: str, workflow_execution_id: Optional[str] = None,
                  workflow_id: Optional[str] = None, upload_type: str = "assetFile",
                  relative_key: Optional[str] = None) -> bool:
    """Count one completed user upload action on an asset (and its database). Call it once, at the
    point a stored file succeeded. One call is one action, however many files the request carried.

    Never counted: a workflow output (a workflow or execution id is present), a write made as
    `SYSTEM_USER`, a preview upload (`upload_type` other than `assetFile`, or a `relative_key` that
    carries the preview marker `.previewFile.`, the rule the download side uses), or an id in the archived
    `<databaseId>#deleted` partition. Best effort: never raises (see `record_event`)."""
    try:
        if workflow_execution_id or workflow_id:
            return False
        if upload_type != "assetFile":
            return False
        if isinstance(relative_key, str) and PREVIEW_FILE_PATTERN in relative_key:
            return False
        if not user_id or user_id == SYSTEM_USER_ID:
            return False
        if not _is_live_database(database_id) or not asset_id:
            return False
        return record_event(METRIC_UPLOAD, database_id, asset_id, user_id)
    except Exception as error:
        logger.warning(f"Usage metric upload not recorded ({type(error).__name__})")
        return False


def record_workflow_run(asset_keys, user_id: str) -> bool:
    """Count one launched workflow run once on each asset in `asset_keys` (distinct
    `(databaseId, assetId)` pairs; a run on several assets is one run of each). The events of all
    assets travel in as few messages as the queue allows (up to `MAX_EVENTS_PER_MESSAGE` per message),
    so a run on many assets adds one send, not one per asset. The caller decides which launches count
    (user and file-upload trigger launches, never a system pipeline). Best effort: never raises;
    returns True when every message was sent."""
    try:
        if not usage_metrics_enabled():
            return False
        metric = get_metric(METRIC_WORKFLOW_RUN)
        if metric is None or metric.producer != PRODUCER_QUEUE:
            return False
        events = []
        seen = set()
        for database_id, asset_id in asset_keys or []:
            if (database_id, asset_id) in seen or not _is_live_database(database_id) or not asset_id:
                continue
            seen.add((database_id, asset_id))
            for body in build_messages(METRIC_WORKFLOW_RUN, database_id, asset_id, user_id or SYSTEM_USER_ID):
                events.extend(json.loads(body)["events"])
        if not events:
            return False
        bodies = [_body(events[start:start + MAX_EVENTS_PER_MESSAGE])
                  for start in range(0, len(events), MAX_EVENTS_PER_MESSAGE)]
        return _send_bodies(bodies)
    except Exception as error:
        logger.warning(f"Usage metric workflow run not recorded ({type(error).__name__})")
        return False
