#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Amazon S3 events delivered through Amazon EventBridge, in the record shape bucket sync reads.

A bucket registered at run time reports its object changes to EventBridge (the bucket's
`EventBridgeConfiguration`). The deployment's rules send the `Object Created` and `Object Deleted`
events of the registered buckets to the run-time bucket sync queues, and EventBridge delivers each event
itself as the SQS message body, with no SNS envelope:

    {"version": "0", "id": ..., "detail-type": "Object Created", "source": "aws.s3",
     "account": ..., "time": ..., "region": ..., "resources": [...],
     "detail": {"bucket": {"name": ...},
                "object": {"key": ..., "size": ..., "etag": ..., "version-id": ..., "sequencer": ...},
                "request-id": ..., "requester": ..., "reason": "PutObject",
                "deletion-type": "Delete Marker Created"}}

(Amazon S3 User Guide, "EventBridge event message structure".) Bucket sync and every consumer of what
it forwards (the file indexers, the compliance trigger, the add-ons, the workflow trigger dispatcher)
read the S3 event notification record (`{"Records": [{"eventName": ..., "s3": {...}}]}`), and a
configured bucket's queue receives it inside the SNS `Notification` of the bucket's topic.
`normalize_sqs_event` rewrites the body of each SQS record that carries such an event into that
envelope, `{"Type": "Notification", "Message": <{"Records": [<S3 record>]} as JSON text>}`
(`sns_notification`),
before anything else reads the batch. Bucket sync forwards each SQS record to the file indexer topic as
it received it, so a run-time bucket's message there is the configured path's message: every reader of
the body (`parse_event`, the receive counts, the redrive of batch item failures, the import-request
split, the filtered event forwarded to the indexers) and every consumer of the file indexer topic (the
search, vector and add-on file indexers, the compliance trigger) reads it unchanged and needs no
knowledge of run-time buckets. The consumers read only `Type` and `Message` of the envelope, so no other
SNS field (`TopicArn`, `MessageId`, `Timestamp`, the signature) is written; bucket sync's folder-import
pages use the same envelope.

Field mapping:

* `detail.bucket.name` -> `s3.bucket.name` (and `s3.bucket.arn` from the event's `resources`);
* `detail.object.key` -> `s3.object.key`, form-encoded as S3 event notifications encode keys
  (`urllib.parse.quote_plus(key, safe="/")`, as `sqsBucketSync.import_record` does). An S3 event
  notification URL-encodes the key ("`red flower.jpg` becomes `red+flower.jpg`", Amazon S3 User
  Guide, "Event message structure"); an EventBridge event carries it as stored, so the key is
  encoded here and `sqsBucketSync.decode_s3_event_key` gives back the stored key;
* `detail.object.version-id`, `sequencer`, `size`, `etag` -> `versionId`, `sequencer`, `size`,
  `eTag`;
* `time` -> `eventTime`, `region` -> `awsRegion`;
* `Object Created` with `detail.reason` `PutObject`, `POST Object`, `CopyObject`,
  `CompleteMultipartUpload` -> `ObjectCreated:Put`, `:Post`, `:Copy`, `:CompleteMultipartUpload`; a
  reason this module does not know (a word of letters) -> `ObjectCreated:<reason>`;
* `Object Deleted` with `detail.deletion-type` `Permanently Deleted` -> `ObjectRemoved:Delete`,
  `Delete Marker Created` -> `ObjectRemoved:DeleteMarkerCreated`, whatever the `reason`
  (`DeleteObject` or `Lifecycle Expiration`).

`detail.requester` is an account id or a service principal, not the `principalId` of an S3 event
notification's `userIdentity`, so no `userIdentity` is written.

An SQS body that is an EventBridge event this module cannot read (another source or detail type, a
missing or mistyped field) is dropped from the batch and counted: the message is then deleted rather
than returned to the queue, which could only fail on it again until it reached the dead-letter queue.
Every other body (an SNS notification, an S3 event, an import request of bucket sync's own) is left as
it is.

An `Object Deleted` event whose `detail.reason` is `Lifecycle Expiration` is dropped and counted too
(`DROP_LIFECYCLE_EXPIRATION`), so a run-time registration behaves as a registration of the deployment
configuration: the static path's bucket notification subscribes to `s3:ObjectRemoved:*`, which does
not include lifecycle expirations (`s3:LifecycleExpiration:*`), so bucket sync never sees them there.
Without this drop a location would change behaviour when it moves between the configuration and run
time (adoption, revive). `s3_record_from_eventbridge` still maps such an event; only the batch
normalization leaves it out.
"""

import json
import re
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple

EVENTBRIDGE_S3_SOURCE = "aws.s3"
DETAIL_TYPE_OBJECT_CREATED = "Object Created"
DETAIL_TYPE_OBJECT_DELETED = "Object Deleted"
DETAIL_TYPES = (DETAIL_TYPE_OBJECT_CREATED, DETAIL_TYPE_OBJECT_DELETED)

# S3 event notification names of the EventBridge `reason` of an Object Created event.
CREATED_EVENT_NAMES = {
    "PutObject": "ObjectCreated:Put",
    "POST Object": "ObjectCreated:Post",
    "CopyObject": "ObjectCreated:Copy",
    "CompleteMultipartUpload": "ObjectCreated:CompleteMultipartUpload",
}
# S3 event notification names of the EventBridge `deletion-type` of an Object Deleted event.
DELETED_EVENT_NAMES = {
    "Permanently Deleted": "ObjectRemoved:Delete",
    "Delete Marker Created": "ObjectRemoved:DeleteMarkerCreated",
}

# Marks a record this module built, so a reader can tell how the event arrived.
RECORD_ORIGIN_FIELD = "vamsEventOrigin"
RECORD_ORIGIN_EVENTBRIDGE = "eventbridge"

# The `Type` of the SNS envelope a bucket topic's SQS subscription delivers.
SNS_NOTIFICATION_TYPE = "Notification"

# Reasons a body is dropped, the dimension of the drop count.
DROP_UNREADABLE = "unreadableEvent"
DROP_UNSUPPORTED = "unsupportedEvent"
DROP_LIFECYCLE_EXPIRATION = "lifecycleExpiration"

# The `detail.reason` of an `Object Deleted` event that S3 Lifecycle sent.
LIFECYCLE_EXPIRATION_REASON = "Lifecycle Expiration"

_BUCKET_NAME = re.compile(r"^[a-z0-9][a-z0-9.\-]{1,61}[a-z0-9]$")
_REASON_WORD = re.compile(r"^[A-Za-z]{1,64}$")
_SHORT_TEXT_MAX = 1024
# S3 object keys are at most 1,024 bytes of UTF-8.
_KEY_MAX_BYTES = 1024


class UnreadableEvent(ValueError):
    """An EventBridge event this module cannot turn into an S3 record; `reason` is the drop reason."""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


def is_eventbridge_envelope(body: Any) -> bool:
    """Whether a parsed message body is an EventBridge event (any source)."""
    return isinstance(body, dict) and "detail-type" in body and "source" in body and "detail" in body


def is_lifecycle_expiration(event: Any) -> bool:
    """Whether an EventBridge event is an Amazon S3 `Object Deleted` event that S3 Lifecycle sent (the
    configuration path never receives these; see the module docstring)."""
    if not is_eventbridge_envelope(event) or event.get("source") != EVENTBRIDGE_S3_SOURCE:
        return False
    detail = event.get("detail")
    return (event.get("detail-type") == DETAIL_TYPE_OBJECT_DELETED and isinstance(detail, dict)
            and detail.get("reason") == LIFECYCLE_EXPIRATION_REASON)


def encode_event_key(key: str) -> str:
    """A stored object key in the form an S3 event notification carries it."""
    return urllib.parse.quote_plus(key, safe="/")


def _text(value: Any, field: str, required: bool = True) -> Optional[str]:
    if value is None and not required:
        return None
    if not isinstance(value, str) or (required and not value) or len(value) > _SHORT_TEXT_MAX:
        raise UnreadableEvent(DROP_UNREADABLE, f"{field} is missing or not text")
    return value


def _event_name(detail_type: str, detail: Dict[str, Any]) -> str:
    if detail_type == DETAIL_TYPE_OBJECT_CREATED:
        reason = _text(detail.get("reason"), "detail.reason")
        if reason in CREATED_EVENT_NAMES:
            return CREATED_EVENT_NAMES[reason]
        if _REASON_WORD.match(reason):
            return f"ObjectCreated:{reason}"
        raise UnreadableEvent(DROP_UNREADABLE, "detail.reason is not a known creation")
    deletion_type = _text(detail.get("deletion-type"), "detail.deletion-type")
    if deletion_type not in DELETED_EVENT_NAMES:
        raise UnreadableEvent(DROP_UNREADABLE, "detail.deletion-type is not a known deletion")
    return DELETED_EVENT_NAMES[deletion_type]


def s3_record_from_eventbridge(event: Any) -> Dict[str, Any]:
    """The S3 event notification record of an EventBridge `Object Created` or `Object Deleted` event of
    Amazon S3. Raises `UnreadableEvent` for any other event or a field that is missing or of the wrong
    type. Nothing but the fields named in the module docstring is copied."""
    if not is_eventbridge_envelope(event):
        raise UnreadableEvent(DROP_UNREADABLE, "not an EventBridge event")
    if event.get("source") != EVENTBRIDGE_S3_SOURCE or event.get("detail-type") not in DETAIL_TYPES:
        raise UnreadableEvent(DROP_UNSUPPORTED, "not an Amazon S3 object created or deleted event")
    detail = event.get("detail")
    if not isinstance(detail, dict):
        raise UnreadableEvent(DROP_UNREADABLE, "detail is not an object")
    bucket = detail.get("bucket") if isinstance(detail.get("bucket"), dict) else {}
    s3_object = detail.get("object") if isinstance(detail.get("object"), dict) else {}
    bucket_name = _text(bucket.get("name"), "detail.bucket.name")
    if not _BUCKET_NAME.match(bucket_name):
        raise UnreadableEvent(DROP_UNREADABLE, "detail.bucket.name is not a bucket name")
    key = s3_object.get("key")
    if not isinstance(key, str) or not key or len(key.encode("utf-8")) > _KEY_MAX_BYTES:
        raise UnreadableEvent(DROP_UNREADABLE, "detail.object.key is missing or not an object key")
    event_name = _event_name(event["detail-type"], detail)

    record_object: Dict[str, Any] = {"key": encode_event_key(key)}
    size = s3_object.get("size")
    if size is not None:
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            raise UnreadableEvent(DROP_UNREADABLE, "detail.object.size is not a size")
        record_object["size"] = size
    for source_field, target_field in (("etag", "eTag"), ("version-id", "versionId"), ("sequencer", "sequencer")):
        value = _text(s3_object.get(source_field), f"detail.object.{source_field}", required=False)
        if value is not None:
            record_object[target_field] = value

    region = _text(event.get("region"), "region", required=False) or ""
    event_time = _text(event.get("time"), "time", required=False) or ""
    record: Dict[str, Any] = {
        "eventVersion": "2.1",
        "eventSource": "aws:s3",
        "awsRegion": region,
        "eventTime": event_time,
        "eventName": event_name,
        "s3": {
            "s3SchemaVersion": "1.0",
            "bucket": {"name": bucket_name},
            "object": record_object,
        },
        RECORD_ORIGIN_FIELD: RECORD_ORIGIN_EVENTBRIDGE,
    }
    resources = event.get("resources")
    if isinstance(resources, list):
        arns = [arn for arn in resources if isinstance(arn, str) and arn.endswith(f":::{bucket_name}")]
        if arns:
            record["s3"]["bucket"]["arn"] = arns[0]
    request_id = _text(detail.get("request-id"), "detail.request-id", required=False)
    if request_id:
        record["responseElements"] = {"x-amz-request-id": request_id}
    return record


def sns_notification(message: Dict[str, Any]) -> Dict[str, str]:
    """The SNS `Notification` envelope a topic's SQS subscription delivers, carrying `message` (an S3
    event) as its JSON `Message`: the SQS body of a configured bucket's event."""
    return {"Type": SNS_NOTIFICATION_TYPE, "Message": json.dumps(message)}


def normalize_sqs_event(event: Any) -> Tuple[Any, Dict[str, int]]:
    """The event with the body of each SQS record that carries an EventBridge event rewritten to the
    configured path's body, `sns_notification({"Records": [<S3 event notification record>]})`, and the SQS
    records whose EventBridge event could not be read left out. Returns the event and the count of
    left-out records by drop reason. Any event that is not an SQS batch, and every other body, is
    returned as it is."""
    dropped: Dict[str, int] = {}
    records = event.get("Records") if isinstance(event, dict) else None
    if not isinstance(records, list) or not records or not isinstance(records[0], dict) \
            or records[0].get("eventSource") != "aws:sqs":
        return event, dropped
    kept: List[Dict[str, Any]] = []
    changed = False
    for sqs_record in records:
        body = None
        if isinstance(sqs_record, dict) and isinstance(sqs_record.get("body"), str):
            try:
                body = json.loads(sqs_record["body"])
            except ValueError:
                body = None
        if not is_eventbridge_envelope(body):
            kept.append(sqs_record)
            continue
        changed = True
        if is_lifecycle_expiration(body):
            dropped[DROP_LIFECYCLE_EXPIRATION] = dropped.get(DROP_LIFECYCLE_EXPIRATION, 0) + 1
            continue
        try:
            s3_record = s3_record_from_eventbridge(body)
        except UnreadableEvent as unreadable:
            dropped[unreadable.reason] = dropped.get(unreadable.reason, 0) + 1
            continue
        kept.append({**sqs_record, "body": json.dumps(sns_notification({"Records": [s3_record]}))})
    if not changed:
        return event, dropped
    return {**event, "Records": kept}, dropped
