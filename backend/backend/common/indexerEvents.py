#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Unwrapping of a file-indexer message into its S3 event records.

`sqsBucketSync.publish_to_file_indexer_sns` republishes the event it was invoked with, filtered to
the records it processed and stamped with `ASSET_BUCKET_NAME` / `ASSET_BUCKET_PREFIX`, so the SNS
`Message` on the file indexer topic keeps the shape of the bucket notification's delivery path. The
deployed path is S3 -> SNS -> SQS -> sqsBucketSync, which yields an SQS-wrapped message:

    {"Records": [{"eventSource": "aws:sqs",
                  "body": "{\\"Type\\": \\"Notification\\", \\"Message\\": \\"<S3 event JSON>\\"}"}],
     "ASSET_BUCKET_NAME": ..., "ASSET_BUCKET_PREFIX": ...}

where the S3 event is `{"Records": [{"eventSource": "aws:s3", "eventName": ..., "eventTime": ...,
"s3": {"bucket": {"name": ...}, "object": {"key": ..., "versionId": ...}}}]}`. A message queued
through a second SNS -> SQS hop wraps the same thing in one more `Notification` envelope, and a
bucket notified through a direct SNS or S3 subscription arrives as an SNS event
(`Records[].Sns.Message`) or as the flat S3 event itself.

`s3_records_from_indexer_message` flattens every one of those into the list of S3 event records,
so the file indexer and the compliance trigger read the same records from the same message without
each re-implementing the envelope walk. The bucket identity stamped on the outer message is the
caller's to read: it belongs to the message, not to a record.

The stamp also carries `ASSET_BUCKET_ID`, the `bucketId` of the registration the bucket sync function
serves (absent from a message published by an earlier release). Name and prefix stay for splitting a key
into its asset folder; a consumer that attributes a file passes the bucketId to
`fileAttribution.attribute_object(registration_bucket_id=...)`, which refuses an owner in another
registration. `stamped_bucket_id` reads it from the first envelope level that carries it.

A run-time registered bucket's message has the same shape: bucket sync rewrites the bucket's EventBridge
event into the SNS `Notification` of the configured path before it forwards anything
(`s3EventBridge.normalize_sqs_event`), so no consumer needs to know how a bucket was registered.

A body a consumer cannot read is never dropped silently. `UnreadableMessages` collects the ones one
invocation meets: each is logged once at WARNING with where it was found and its shape (`body_shape`:
the JSON type and top-level key names, never a value, an object key or user data), and the invocation's
total is written as one embedded-metric line (`UnreadableIndexerMessages`, namespace `VAMS/Indexing`,
dimensions `Deployment` and `Consumer`). `s3_records_from_indexer_message` reports the nested bodies it
skips to the collector it is given.
"""

import json
import os
import sys
import time
from typing import Any, List, Optional

# A record that carries an `s3` object is an S3 event record whatever envelope it arrived in.
S3_RECORD_KEY = "s3"

# The registration stamp bucket sync puts on every message it forwards.
BUCKET_NAME_STAMP_FIELD = "ASSET_BUCKET_NAME"
BUCKET_PREFIX_STAMP_FIELD = "ASSET_BUCKET_PREFIX"
BUCKET_ID_STAMP_FIELD = "ASSET_BUCKET_ID"


def stamped_bucket_id(*envelopes: Any) -> str:
    """The `ASSET_BUCKET_ID` of the first envelope (a dict) that carries a non-empty one, else ''."""
    for envelope in envelopes:
        if isinstance(envelope, dict):
            value = envelope.get(BUCKET_ID_STAMP_FIELD)
            if isinstance(value, str) and value:
                return value
    return ""


def carry_bucket_id_stamp(record: Any, *envelopes: Any) -> Any:
    """Copy the `ASSET_BUCKET_ID` of the innermost envelope that carries one onto an S3 record, as the
    consumers already copy name and prefix, so the code that attributes the record can read it there.
    `envelopes` are listed innermost first; a record that already carries one keeps it."""
    if isinstance(record, dict) and not stamped_bucket_id(record):
        bucket_id = stamped_bucket_id(*envelopes)
        if bucket_id:
            record[BUCKET_ID_STAMP_FIELD] = bucket_id
    return record

# The SNS envelope an SQS body carries after an SNS -> SQS hop.
SNS_NOTIFICATION_TYPE = "Notification"

# The count of the bodies a consumer of the indexer messages could not read, as an embedded-metric line.
UNREADABLE_METRIC = "UnreadableIndexerMessages"
METRIC_NAMESPACE = "VAMS/Indexing"
METRIC_DEPLOYMENT_DIMENSION = "Deployment"
METRIC_CONSUMER_DIMENSION = "Consumer"
METRIC_DIMENSIONS = (METRIC_DEPLOYMENT_DIMENSION, METRIC_CONSUMER_DIMENSION)
UNKNOWN_DEPLOYMENT = "unknown"

# Key names listed in one shape (more are counted), and the characters of one name kept.
MAX_SHAPE_KEYS = 10
MAX_SHAPE_KEY_LENGTH = 64
_SHAPE_KEY_CHARACTERS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.:-")


def _shape_key(key: Any) -> str:
    text = key if isinstance(key, str) else type(key).__name__
    kept = "".join(c if c in _SHAPE_KEY_CHARACTERS else "?" for c in text[:MAX_SHAPE_KEY_LENGTH])
    return kept + ("..." if len(text) > MAX_SHAPE_KEY_LENGTH else "")


def body_shape(value: Any) -> str:
    """A log-safe description of a message body by its shape alone: the JSON type, and for an object its
    top-level key names (sorted, at most MAX_SHAPE_KEYS, each cut and reduced to letters, digits and
    `_.:-`). Never a value, so never an object key, a file name or a metadata value. Text is described by
    what it parses to."""
    if isinstance(value, (bytes, bytearray)):
        value = value.decode("utf-8", errors="replace")
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return f"text that is not JSON ({len(value)} characters)"
        if isinstance(parsed, str):
            return f"JSON text ({len(value)} characters)"
        return "JSON " + body_shape(parsed)
    if isinstance(value, dict):
        keys = sorted(_shape_key(key) for key in value)
        listed = ", ".join(keys[:MAX_SHAPE_KEYS])
        more = f" +{len(keys) - MAX_SHAPE_KEYS} more" if len(keys) > MAX_SHAPE_KEYS else ""
        return f"object with keys [{listed}]{more}"
    if isinstance(value, list):
        return f"array of {len(value)} item(s)"
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    return type(value).__name__


def metric_deployment() -> str:
    """The deployment a datapoint belongs to: the first segment of the deployment's resource-name prefix
    (`VAMS_RESOURCE_PARAM_PREFIX`, `/{name}-{baseStackName}/resourceNames`), the rule of
    `vamsObjectTags.metric_deployment`; `unknown` without one."""
    prefix = os.environ.get("VAMS_RESOURCE_PARAM_PREFIX", "")
    return (prefix or "").strip("/").split("/")[0] or UNKNOWN_DEPLOYMENT


class UnreadableMessages:
    """The bodies one invocation of a consumer of the indexer messages could not read.

    `note` logs each one once at WARNING, naming the consumer, where in the message it was found and its
    shape (`body_shape`), and counts it; the body is then skipped, as before, rather than failed, since a
    body that cannot be read now cannot be read on a redelivery either. `report` writes the invocation's
    count as one embedded-metric line (`UnreadableIndexerMessages`, namespace `VAMS/Indexing`, dimensions
    `Deployment` and `Consumer`) and starts the count again. Neither ever raises."""

    def __init__(self, consumer: str, logger: Any):
        self.consumer = consumer
        self.logger = logger
        self.count = 0

    def note(self, where: str, body: Any) -> None:
        self.count += 1
        try:
            self.logger.warning(f"{self.consumer}: the {where} is not a message this consumer reads "
                                f"({body_shape(body)}); it is skipped and counted in {UNREADABLE_METRIC}")
        except Exception:  # nosec B110 - a log line must never fail the consumer
            pass

    def report(self) -> int:
        count, self.count = self.count, 0
        if count <= 0:
            return 0
        try:
            sys.stdout.write(json.dumps({
                "_aws": {
                    "Timestamp": int(time.time() * 1000),
                    "CloudWatchMetrics": [{
                        "Namespace": METRIC_NAMESPACE,
                        "Dimensions": [list(METRIC_DIMENSIONS)],
                        "Metrics": [{"Name": UNREADABLE_METRIC, "Unit": "Count"}],
                    }],
                },
                METRIC_DEPLOYMENT_DIMENSION: metric_deployment(),
                METRIC_CONSUMER_DIMENSION: self.consumer,
                UNREADABLE_METRIC: count,
            }) + "\n")
        except Exception:  # nosec B110 - a metric line is best-effort and must never fail the consumer
            pass
        return count


def s3_records_from_indexer_message(message: Any, unreadable: Optional[UnreadableMessages] = None) -> List[dict]:
    """The flat list of S3 event records a file-indexer message carries, in delivery order.

    `message` is the raw SNS `Message` payload (a dict or its JSON string form). Accepted shapes are
    the SQS-wrapped message (`Records[].body` -> `Notification.Message` -> S3 `Records[]`, including
    a further nested `Notification` layer), an SNS event (`Records[].Sns.Message`), an SNS envelope
    itself, a flat S3 event (`Records[]` of records carrying `s3`) and a single `{s3: ...}` record.
    Anything else -- a DynamoDB stream record, a compliance message, malformed JSON -- yields `[]`.

    With `unreadable`, each part of the message the walk cannot read (a nested body, an SNS `Message`, a
    record) is noted there, and a message that yields no record without any part noted is noted whole.
    """
    noted_before = unreadable.count if unreadable is not None else 0
    payload = _as_json_object(message)
    if payload is None:
        found: List[dict] = []
    else:
        found = _collect_s3_records(payload, unreadable, "message")
    if not found and unreadable is not None and unreadable.count == noted_before:
        unreadable.note("message", message)
    return found


def _as_json_object(value: Any) -> Optional[dict]:
    """`value` as a JSON object: the dict itself, or the dict its JSON string form parses to."""
    if isinstance(value, dict):
        return value
    if isinstance(value, (str, bytes, bytearray)):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


def _note(unreadable: Optional[UnreadableMessages], where: str, body: Any) -> None:
    if unreadable is not None:
        unreadable.note(where, body)


def _collect_s3_records(payload: dict, unreadable: Optional[UnreadableMessages] = None,
                        where: str = "message") -> List[dict]:
    """Walk one envelope level of `payload` and gather the S3 records beneath it."""
    if isinstance(payload.get(S3_RECORD_KEY), dict):
        return [payload]

    if payload.get("Type") == SNS_NOTIFICATION_TYPE and "Message" in payload:
        inner = _as_json_object(payload.get("Message"))
        if inner is None:
            _note(unreadable, f"SNS Message of the {where}", payload.get("Message"))
            return []
        return _collect_s3_records(inner, unreadable, f"SNS Message of the {where}")

    records = payload.get("Records")
    if not isinstance(records, list):
        _note(unreadable, where, payload)
        return []

    found: List[dict] = []
    for record in records:
        if not isinstance(record, dict):
            _note(unreadable, f"record of the {where}", record)
            continue
        if isinstance(record.get(S3_RECORD_KEY), dict):
            found.append(record)
        elif "body" in record:
            inner = _as_json_object(record.get("body"))
            if inner is None:
                _note(unreadable, f"SQS body in the {where}", record.get("body"))
                continue
            found.extend(_collect_s3_records(inner, unreadable, f"SQS body in the {where}"))
        elif isinstance(record.get("Sns"), dict):
            inner = _as_json_object(record["Sns"].get("Message"))
            if inner is None:
                _note(unreadable, f"SNS Message in the {where}", record["Sns"].get("Message"))
                continue
            found.extend(_collect_s3_records(inner, unreadable, f"SNS Message in the {where}"))
        else:
            _note(unreadable, f"record of the {where}", record)
    return found
