#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""One walk over the SQS batch an indexing consumer receives, yielding each unit of work it carries.

Event contract. Each SQS record (`eventSource` `aws:sqs`) carries one of:

* an SNS `Notification` whose `Message` holds S3 event records (`Records[]` with `eventSource` `aws:s3`);
* the bucket-sync shape: an SNS `Notification` whose `Message.Records[]` holds `aws:sqs` records, each
  wrapping a further SNS `Notification` of S3 event records;
* an SNS `Notification` whose `Message` is a DynamoDB stream record (`eventSource` `aws:dynamodb`, or an
  `eventName` of `INSERT` / `MODIFY` / `REMOVE`);
* a raw `vams:reconcile` body: a JSON object with `eventSource` `vams:reconcile` at its top level and no SNS
  envelope, which a reconcile sender puts on the queue directly.

`iter_units` yields `(sqs_record, kind, payload)` with `kind` one of `s3`, `dynamodb`, `reconcile` or
`decodeFailure` (a body or message that is not JSON, or a body that is not an object; payload `None`).

Registration stamp. Bucket sync stamps the message it forwards, not its records, with `ASSET_BUCKET_ID`, the
`bucketId` of the registration the record belongs to. Before an `s3` unit is yielded the innermost stamp is
copied onto the S3 record (`common.indexerEvents.carry_bucket_id_stamp`), so a consumer reads it with
`stamped_bucket_id(payload)` and passes it to `fileAttribution.attribute_object(registration_bucket_id=...)`.
A message from an earlier release carries no stamp, and its units get none.

`walk_with_failures` calls one handler per kind and reports each failed SQS record once, by its identifier.

Differences from `common/indexerEvents.s3_records_from_indexer_message`, the reader for a consumer that needs
only the S3 records: (1) a malformed `Message` is a `decodeFailure` unit here and `[]` there; (2) a stream
message is a `dynamodb` unit here and `[]` there; (3) an SNS-event message (`Records[].Sns.Message`) and a
bare `{"s3": ...}` message give that reader its S3 record and give no `s3` unit here; (4) an inner record that
carries `s3` but whose `eventSource` is not `aws:s3` is read there and skipped here.

Logging: only the unit's kind, the record's identifier, counts and `exception_log_summary` of a raised error
are rendered; never a record, payload, body or message.

A queue body that is not an SNS `Notification`, and a nested SQS body that is not one, carry no unit. A consumer
that passes `unreadable` (`common.indexerEvents.UnreadableMessages`) has each such body noted there (logged once
with its shape, never its values, and counted in `UnreadableIndexerMessages`); it is still skipped, as a body that
cannot be read now cannot be read on a redelivery either (#1735).
"""

import json
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Tuple

from common.batchItemFailures import batch_item_identifier
from common.eventLogSummary import exception_log_summary
from common.indexerEvents import UnreadableMessages, carry_bucket_id_stamp
from customLogging.logger import safeLogger

logger = safeLogger(child=True)

RECONCILE_EVENT_SOURCE = "vams:reconcile"

KIND_S3 = "s3"
KIND_DYNAMODB = "dynamodb"
KIND_RECONCILE = "reconcile"
KIND_DECODE_FAILURE = "decodeFailure"

_STREAM_EVENT_NAMES = ("INSERT", "MODIFY", "REMOVE")

Unit = Tuple[Dict[str, Any], str, Optional[Dict[str, Any]]]


class _DecodeError(Exception):
    pass


def _decode(value: Any) -> Any:
    """`value` parsed when it is a JSON string; raises _DecodeError for text that is not JSON."""
    if isinstance(value, (str, bytes, bytearray)):
        try:
            return json.loads(value)
        except (ValueError, TypeError) as error:
            raise _DecodeError() from error
    return value


def _notification_message(body: Any) -> Optional[Any]:
    """The `Message` of an SNS `Notification`, or None for any other body."""
    if not isinstance(body, dict) or body.get("Type") != "Notification" or not body.get("Message"):
        return None
    return body["Message"]


def _is_stream_record(message: Dict[str, Any]) -> bool:
    return message.get("eventSource") == "aws:dynamodb" or message.get("eventName") in _STREAM_EVENT_NAMES


def _units_of_record(record: Dict[str, Any], unreadable: Optional[UnreadableMessages] = None) -> Iterator[Unit]:
    try:
        body = _decode(record.get("body", ""))
    except _DecodeError:
        yield record, KIND_DECODE_FAILURE, None
        return
    if not isinstance(body, dict):
        yield record, KIND_DECODE_FAILURE, None
        return
    if body.get("eventSource") == RECONCILE_EVENT_SOURCE:
        yield record, KIND_RECONCILE, body
        return
    raw_message = _notification_message(body)
    if raw_message is None:
        if unreadable is not None:
            unreadable.note("queue body", body)
        return
    try:
        message = _decode(raw_message)
    except _DecodeError:
        yield record, KIND_DECODE_FAILURE, None
        return
    if not isinstance(message, dict):
        yield record, KIND_DECODE_FAILURE, None
        return
    if _is_stream_record(message):
        yield record, KIND_DYNAMODB, message
        return
    for inner in message.get("Records") or []:
        if not isinstance(inner, dict):
            continue
        source = inner.get("eventSource", "")
        if source == "aws:s3":
            yield record, KIND_S3, carry_bucket_id_stamp(inner, message)
        elif source == "aws:sqs":
            try:
                nested_body = _decode(inner.get("body", ""))
                nested = _notification_message(nested_body)
                if nested is None:
                    if unreadable is not None:
                        unreadable.note("nested SQS body", nested_body)
                    continue
                nested = _decode(nested)
            except _DecodeError:
                yield record, KIND_DECODE_FAILURE, None
                continue
            if not isinstance(nested, dict):
                yield record, KIND_DECODE_FAILURE, None
                continue
            for s3_record in nested.get("Records") or []:
                if isinstance(s3_record, dict) and s3_record.get("eventSource") == "aws:s3":
                    yield record, KIND_S3, carry_bucket_id_stamp(s3_record, nested, message)


def iter_units(event: Dict[str, Any], unreadable: Optional[UnreadableMessages] = None) -> Iterator[Unit]:
    """Every unit of work in the batch, in delivery order, as `(sqs_record, kind, payload)`; a body that carries
    none is noted on `unreadable` when one is given."""
    if not isinstance(event, dict):
        return
    for record in event.get("Records") or []:
        if not isinstance(record, dict) or record.get("eventSource") != "aws:sqs":
            continue
        yield from _units_of_record(record, unreadable)


def walk_with_failures(
    event: Dict[str, Any], handlers: Mapping[str, Callable[[Dict[str, Any]], bool]]
) -> Tuple[int, List[Dict[str, str]]]:
    """Run `handlers[kind](payload)` for each unit; returns `(successes, batch_item_failures)`.

    A kind with no handler is skipped. A falsy return, a raised exception or a `decodeFailure` fails the unit's
    SQS record, which is reported once. A failed record without an identifier is logged, not reported: a blank
    `itemIdentifier` would fail the whole batch.
    """
    successful = 0
    failures: List[Dict[str, str]] = []
    reported = set()

    def fail(sqs_record: Dict[str, Any], kind: str) -> None:
        identifier = batch_item_identifier(sqs_record)
        if not identifier:
            logger.error(f"A {kind} unit failed on a record without an identifier; it cannot be reported for redrive")
            return
        if identifier not in reported:
            reported.add(identifier)
            failures.append({"itemIdentifier": identifier})

    for sqs_record, kind, payload in iter_units(event):
        if kind == KIND_DECODE_FAILURE:
            identifier = batch_item_identifier(sqs_record)
            logger.warning(f"Record {identifier or '(no identifier)'} could not be decoded")
            fail(sqs_record, kind)
            continue
        handler = handlers.get(kind)
        if handler is None:
            continue
        try:
            ok = handler(payload)
        except Exception as error:
            identifier = batch_item_identifier(sqs_record)
            logger.error(
                f"A {kind} unit of record {identifier or '(no identifier)'} raised {exception_log_summary(error)}")
            ok = False
        if ok:
            successful += 1
        else:
            fail(sqs_record, kind)
    return successful, failures
