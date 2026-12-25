#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Compliance Trigger handler (SQS-invoked).

Consumes the asset and file indexer SNS topics through its own SQS queue (`ComplianceTriggerQueue`,
one subscription per topic, each with a message-body filter policy). Every SQS record carries one
SNS `Notification` whose `Message` is an indexer-topic message. For each asset created or updated in
a database with `complianceAutoEval` on, the trigger resolves the asset's bound schema (the asset
override, else the database binding — auto-registering the asset under it) and runs an evaluation
through `complianceEvaluationStore.run_evaluation`. After an evaluation of an asset that has children
it opens a cascade awaiting approval so the downstream assets can be re-evaluated.

A batch is processed as a whole (`TriggerBatch`): the database row, the asset row and the
evaluation target of an asset are read once per batch, and an asset is evaluated at most once per
batch however many of its messages the batch carries — an evaluation started now reads the asset as
it is now, so it covers every change the batch reports. Only an infrastructure error (an AWS call
that failed, `is_infrastructure_error`) fails the queue record it belongs to, which SQS redelivers
and, after the queue's receive limit, moves to the dead-letter queue; a schema or rule error is a
recorded `error` evaluation, and a malformed message is logged and dropped.

A file indexer message is unwrapped with `common.indexerEvents.s3_records_from_indexer_message`
(the same walk the file indexer performs) and every S3 record it carries is processed. A configured
bucket's and a run-time registered bucket's messages have the same envelope. A queue record, message
or nested body the trigger cannot read is logged once with its shape and counted
(`indexerEvents.UnreadableMessages`, `TriggerBatch.unreadable`), never dropped silently.

Metadata and link changes are stamped here, not on the request that made them: every stream record
of the asset-file-metadata (asset and file metadata), file-attribute, asset-link and
asset-link-metadata tables is mapped to the asset(s) it changes — both ends of a link and of a
link's metadata — and recorded on the asset row as `metadataEdit` / `linkChange`
(`common.assetProvenance.record_indexed_change`), in every database, bound or not and whatever
auto-evaluation says, so when evaluation is enabled later the row already records its last change.
The stamp carries the change's own instant (the stream record's `ApproximateCreationDateTime`,
`indexed_change_time`) and is conditional, so a late event never moves it backwards. A record that
only stamps evaluates nothing itself: the stamp's asset-table MODIFY is the one input the coverage
decision reads. The stream relay flags that MODIFY (`vamsProvenanceOnly`) so the search and Garnet
asset indexers skip it; this trigger still receives and acts on it. A row a workflow execution's metadata write-back wrote (or deleted) carries the
execution's id (`METADATA_ROW_WORKFLOW_EXECUTION_ATTRIBUTE`, `METADATA_ROW_DELETED_BY_WORKFLOW_ATTRIBUTE`)
and is stamped `workflowExecution`, which starts no evaluation. In an unbound database a stamp costs
one conditional UpdateItem (a link's metadata one GetItem more, for the link's two ends).

Three guards keep the trigger from multiplying evaluations or relaunching a pipeline rule's own
workflow:

  - a file event for an object a workflow execution wrote (`vams-changesource` object metadata of
    `workflowExecution`, read with a HEAD on the object once the asset has passed the
    auto-evaluation and binding gate) is skipped, so a pipeline rule whose workflow writes its
    outputs into the asset does not re-enter the trigger and relaunch itself; an object the upgrade
    step that moves a single-file asset's file into its own folder wrote (`fileRelocate`, a version the
    file already held at a new key, with its records moved) is skipped too, since nothing the verdict
    reads changed;
  - a stream MODIFY whose new image records `lastChangeSource` of `workflowExecution` (the
    provenance `uploadFile` writes onto the asset row when a workflow execution's outputs are
    completed into the asset, and the metadata service writes when a workflow execution's metadata
    output is written back) is skipped for the same reason. A MODIFY recording `assetVersion`
    (an asset version was created or reverted to), `assetEdit` (the asset's name, description or
    tags were edited), `metadataEdit` (the asset's metadata, a file's metadata or attributes, or a
    link's metadata were written) or `linkChange` (a link of the asset was created or deleted) is a
    user change and is evaluated, judged by its `lastChangeAt` like an upload's, so a
    version-coverage, asset-attribute, metadata or relationship verdict follows the change;
  - a change the asset's last evaluation already covers (`change_covered_by_last_evaluation`: the
    evaluation started at or after the change, whatever its status — a `pending_pipeline`
    evaluation covers the changes it read too) is not evaluated again, so an N-file upload yields
    one evaluation rather than N concurrent pipeline launches; a change after that evaluation's
    start is new and starts another evaluation, and the older evaluation's callback never
    overwrites the newer state. An evaluation claims the state row (`lastEvaluatedAt` its start)
    before it evaluates or launches anything, and the trigger reads the row strongly consistent, so
    an invocation for the same change that overlaps a running evaluation — a file event arriving
    while a cold workflow launch is still under way — finds the change covered. The file path
    judges an object against the latest recorded user-change
    completion on the row (`file_event_completion_time`): the later of its `lastUploadAt` (an upload
    completion) and its `lastAssetVersionAt` (an asset-version create or revert, which a revert writes
    after copying the target version's objects), whatever `lastChangeSource` says now, so a revert
    yields one evaluation as an upload does even after a pipeline rule's output write re-stamps the
    row.

Each coverage decision logs one INFO line (`coverage_log_line`) naming the asset by id only, never an
object key; wrapped here, one line at runtime:

    Compliance coverage asset=<assetId> path=<stream|file|direct> stamp=<attribute|none>
    stampAt=<instant|none> eventTime=<instant|none> lastEvaluationId=<id|none>
    lastEvaluatedAt=<instant|none> outcome=<covered|evaluating|deferred|archived|removed>

Whether an asset is archived is decided when its evaluation would start, from the asset table read
strongly consistent (`automatic_evaluation_target`, which Evaluate All and the schema sweeps use
too), not from the message that queued it: an asset unarchived and archived again before its
evaluation runs is skipped (`outcome=archived`) and nothing is written, and an asset gone from the
table has its record removed (`outcome=removed`) as its permanent delete removes it.

A cascade awaiting approval is opened once per trigger asset: while one is pending for the asset,
a further evaluation does not open another.

The compliance jobs (a deleted database's move and a database binding change applied in the
background) run in the compliance job Lambda from its own queue (`complianceJobs`); a binding
change's evaluations come here like any other evaluation message, and run with Lambda's
recursive-loop detection on, since nothing this function does queues a message on its own queue. A
job's message found on this queue is logged with one WARNING naming its action and database and
dropped: nothing runs for it, and the record is not failed (`drop_job_message`). Only a test stack
that ran an earlier, unreleased build of the compliance feature could hold one; the feature
carries no migration path for those builds.
"""

import json
import math
import os
import urllib.parse
import uuid
from datetime import datetime, timedelta, timezone

import boto3
from boto3.dynamodb.conditions import Attr, Key
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from common.assetProvenance import (
    ASSET_CHANGE_SOURCE_LINK_CHANGE,
    ASSET_CHANGE_SOURCE_METADATA_EDIT,
    ASSET_VERSION_REVERT_STARTED_ATTRIBUTE,
    ASYNC_STAMPED_SOURCES,
    METADATA_ROW_DELETED_BY_WORKFLOW_ATTRIBUTE,
    METADATA_ROW_WORKFLOW_EXECUTION_ATTRIBUTE,
    record_indexed_change,
    revert_in_progress,
)
from common.compliance import databaseRetirement
from common.compliance import evaluationEngine as engine
from common.compliance import listing
from common.compliance.assetAccess import asset_is_archived, names_an_asset
from common.compliance.cascadeAuditSummary import opened_details
from models.compliance import EvaluationVerdict
from common.dynamodb import query_all_items
from common.fileAttribution import (
    AMBIGUOUS,
    RegistrationUnavailableError,
    attribute_object,
    binding_of,
    read_asset_row,
)
from common.indexerEvents import UnreadableMessages, s3_records_from_indexer_message, stamped_bucket_id
from common.resourceNames import ResourceKeys, get_table_name
from common.s3 import region_routing_s3_client
from common.s3MetadataKeys import (
    VAMS_CHANGE_SOURCE_METADATA_KEY,
    VAMS_CHANGE_SOURCE_RELOCATION_VALUES,
    VAMS_CHANGE_SOURCE_UPLOAD,
    VAMS_CHANGE_SOURCE_WORKFLOW_EXECUTION,
)
from customLogging.auditLogging import audited_handler, current_audit_context, log_action
from customLogging.logger import safeLogger
from handlers.compliance import complianceBindingApply as binding_apply
from handlers.compliance import complianceEvaluationStore as store

retry_config = Config(retries={"max_attempts": 5, "mode": "adaptive"})
dynamodb = boto3.resource("dynamodb", config=retry_config)
# Reads the change-provenance metadata of the object a file event names (HeadObject only), signed
# for the Region of the event's bucket.
s3_client = region_routing_s3_client()
# Defers an upload completion's queue record (ChangeMessageVisibility on the trigger's own queue,
# `TriggerBatch.defer`); the queue's URL is set by complianceFunctions.ts.
sqs_client = boto3.client("sqs", config=retry_config)
trigger_queue_url = os.environ.get("COMPLIANCE_TRIGGER_QUEUE_URL", "")
logger = safeLogger(service_name="ComplianceTrigger")
# The Consumer dimension of the count of the bodies this function cannot read.
UNREADABLE_CONSUMER = "complianceTrigger"

SCHEMA_SOURCE_DATABASE = "database"
SCHEMA_SOURCE_ASSET = "asset"
CASCADE_STATE_PENDING_APPROVAL = "pending_approval"
CASCADE_STATE_INDEX = "StateIndex"

# The asset-row attributes `common.assetProvenance` writes with the source and instant of the last
# change (`upload` or `workflowExecution` from an upload completion or a workflow execution's
# metadata write-back, `assetVersion` from an asset version create or revert, `assetEdit` from an
# edit of the asset's name, description or tags, `metadataEdit` from a metadata write, `linkChange`
# from a link create or delete); a stream image carries them in DynamoDB's typed form.
LAST_CHANGE_SOURCE_ATTRIBUTE = "lastChangeSource"
LAST_CHANGE_AT_ATTRIBUTE = "lastChangeAt"
# The instant of the asset's last user-upload completion; a workflow execution's output write moves
# `lastChangeAt` but not this, so an uploaded object is judged against the upload that completed it.
LAST_UPLOAD_AT_ATTRIBUTE = "lastUploadAt"
# The instant of the asset's last asset-version create or revert, its analogue for the objects a revert
# copies: neither a workflow execution's output write nor an asset edit moves it.
LAST_ASSET_VERSION_AT_ATTRIBUTE = "lastAssetVersionAt"
# The asset-row stamps of the user changes that write objects into the asset before stamping the row;
# `file_event_completion_time` judges a file event's object by the latest of them.
FILE_EVENT_COMPLETION_STAMPS = (LAST_UPLOAD_AT_ATTRIBUTE, LAST_ASSET_VERSION_AT_ATTRIBUTE)

# Path names the coverage log line records: the asset table's stream, the file indexer, or a direct
# `{databaseId, assetId}` message.
COVERAGE_PATH_STREAM = "stream"
COVERAGE_PATH_FILE = "file"
COVERAGE_PATH_DIRECT = "direct"

# Skew margin for the one coverage comparison whose two instants come from unrelated clocks: an S3
# object's `eventTime` against an evaluation start, used only for an object written after the latest
# recorded completion (or under an asset that records none). A change older than the last evaluation
# start by at least this margin is covered.
# The margin keeps S3-vs-Lambda clock skew from marking an evaluation as covering a change it in fact
# started before; a duplicate evaluation is the safe failure, a missed one is not, so it errs toward
# evaluating. An upload whose completion the asset row records (`lastUploadAt`) needs no margin: the
# stamp is written after every object of the upload was copied, so the ordering is causal. The same
# holds for the objects an asset-version revert copies and the `lastAssetVersionAt` written after them.
EVALUATION_COVERS_CHANGE_MARGIN = timedelta(seconds=2)

# How long an upload completion settles before it is evaluated. A client sends an upload of more
# than 50 files as several upload requests (`vamscli` and the web uploader both cap a request at 50
# files and run the requests in parallel), and each request's completion stamps the asset row. The
# completion's stream record is therefore held back (`TriggerBatch.defer`) until the completion is
# this old, and then evaluated only when no later completion has been recorded on the row by then
# (`upload_completion_superseded`): consecutive completions of one upload coalesce into one
# evaluation over the final file set, by the last one. A client's requests complete as their parts
# finish uploading, so the gap between two completions is about one request's transfer time — a
# few seconds for small files (6 s measured for a 100-file upload), up to a minute for about a
# gigabyte per request at 20 MB/s. Requests completing further apart are evaluated each, as before.
# The cost is this much added latency between an upload's completion and its evaluation; other
# changes are not held back.
UPLOAD_COMPLETION_SETTLE_SECONDS = 60

# Audit event of a permanently deleted asset whose compliance record the trigger removed.
AUDIT_EVENT_ASSET_DELETED = "asset_deleted"

# A cascade awaiting approval expires after this many hours.
CASCADE_APPROVAL_TIMEOUT_HOURS = 24
# Attempts at the marker-and-cascade transaction of one automatic open: a refused attempt is
# retried only after a marker that no longer stands for an approvable cascade was released, or
# after a conflict with another opener's transaction in flight.
CASCADE_OPEN_ATTEMPTS = 3

# Suffix on the partition key of an archived asset row.
ARCHIVED_DATABASE_SUFFIX = "#deleted"

# Kinds of DynamoDB stream record the asset and file indexer topics carry, told apart by their keys
# (`stream_record_kind`).
RECORD_KIND_ASSET = "asset"
RECORD_KIND_METADATA = "metadata"
RECORD_KIND_FILE_ATTRIBUTE = "fileAttribute"
RECORD_KIND_LINK = "link"
RECORD_KIND_LINK_METADATA = "linkMetadata"

# The composite key a metadata or file-attribute row carries: `databaseId:assetId:filePath`.
METADATA_COMPOSITE_KEY = "databaseId:assetId:filePath"

# The DynamoDB error a conditional write raises when its condition does not hold. It answers the
# write, it does not fail the AWS call, so it is never an infrastructure error.
CONDITIONAL_CHECK_FAILED = "ConditionalCheckFailedException"

try:
    database_table_name = get_table_name(ResourceKeys.DATABASE_STORAGE_TABLE)
    cascade_table_name = get_table_name(ResourceKeys.COMPLIANCE_CASCADE_STORAGE_TABLE)
except Exception as e:
    logger.exception("Failed loading resource names")
    raise e

database_table = dynamodb.Table(database_table_name)
cascade_table = dynamodb.Table(cascade_table_name)

# Tables the shared store resolved at import.
asset_state_table = store.asset_state_table
asset_table = store.asset_table
asset_links_table = store.asset_links_table


def is_infrastructure_error(error):
    """Whether `error` is an AWS call that failed — a service error (throttling, access, an
    unavailable endpoint) or a client-side transport error — rather than a condition the code
    answered or a fault in the data. Only these fail a queue record for redelivery: a retry can
    succeed where the call failed, while a malformed message or a schema error fails the same way
    every time and would only ride the record into the dead-letter queue. A conditional write whose
    condition did not hold is an answer, not a failure."""
    if isinstance(error, ClientError):
        return (error.response or {}).get("Error", {}).get("Code") != CONDITIONAL_CHECK_FAILED
    # A bucket registration the file event's attribution depends on could not be read.
    return isinstance(error, (BotoCoreError, RegistrationUnavailableError))


def message_from_queue_record(record):
    """The indexer-topic message one SQS record carries: the record's body is the SNS `Notification`
    the topic subscription delivered, and its `Message` is the message the indexer topic was given
    (a DynamoDB stream record, a file-indexer S3 message, or a direct `{databaseId, assetId}`
    message). A body that is not an SNS envelope is read as the message itself (raw delivery). None
    when the body is not a JSON object."""
    body = record.get("body") if isinstance(record, dict) else None
    try:
        payload = json.loads(body) if isinstance(body, str) else body
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("Type") == "Notification" and "Message" in payload:
        try:
            message = json.loads(payload["Message"]) if isinstance(payload["Message"], str) \
                else payload["Message"]
        except (TypeError, ValueError):
            return None
        return message if isinstance(message, dict) else None
    return payload


class TriggerBatch:
    """The state of one SQS batch: the evaluation candidates its messages report, in arrival order,
    and the reads shared between them.

    `collect` reads a message into candidates without evaluating anything; `evaluate_all` then
    judges them in order. A database row (`database_item`), an asset's row (`asset_row`)
    and an asset's evaluation target (`evaluation_target`) are read once per batch, and an asset
    evaluated once (`evaluated`) is not evaluated again in the batch. `run` runs one step for one
    queue record and records the record as failed when the step raised an infrastructure error."""

    def __init__(self):
        self.candidates = []
        self.evaluated = set()
        self.stamps = {}
        self._failed = []
        self._database_items = {}
        self._binding_applies = {}
        self._targets = {}
        self._asset_rows = {}
        self._asset_queries = {}
        self._link_endpoints = {}
        # Per queue record: (receipt handle, ApproximateReceiveCount), for `defer`.
        self._receipts = {}
        # Per queue record carrying a binding change's evaluation: (databaseId, applyId), for
        # `count_binding_evaluations`.
        self._binding_evaluations = {}
        # The bodies of the batch the trigger cannot read (logged once each and counted).
        self.unreadable = UnreadableMessages(UNREADABLE_CONSUMER, logger)

    def run(self, record_id, step, *args, **kwargs):
        """Run `step` for the queue record `record_id`; an exception is logged, and an
        infrastructure error also fails the record so SQS redelivers it."""
        try:
            return step(*args, **kwargs)
        except Exception as e:
            if is_infrastructure_error(e):
                logger.exception(f"Infrastructure error processing a queue record; it is retried: {e}")
                self.fail(record_id)
            else:
                logger.exception(f"Error processing a queue record; it is not retried: {e}")
            return None

    def fail(self, message_id):
        if message_id and message_id not in self._failed:
            self._failed.append(message_id)

    def note_receipt(self, message_id, record):
        """Remember the receipt handle and receive count of the queue record `message_id`."""
        if not message_id or not isinstance(record, dict):
            return
        try:
            count = int((record.get("attributes") or {}).get("ApproximateReceiveCount", "1"))
        except (TypeError, ValueError):
            count = 1
        self._receipts[message_id] = (record.get("receiptHandle") or "", count)

    def defer(self, message_id, seconds):
        """Hold the queue record `message_id` back for `seconds`: its visibility timeout is set to
        that, and it is reported failed, so SQS delivers it again then. Only a record on its first
        delivery is deferred, so a deferral costs one of the queue's receives and the record keeps
        two for infrastructure retries. Returns False, and the caller processes the record now, when
        it cannot be deferred (no receipt, a redelivery, no queue URL, or the call failed)."""
        handle, count = self._receipts.get(message_id, ("", 0))
        if not handle or count != 1 or not trigger_queue_url:
            return False
        try:
            sqs_client.change_message_visibility(
                QueueUrl=trigger_queue_url, ReceiptHandle=handle,
                VisibilityTimeout=max(1, int(math.ceil(seconds))))
        except Exception as e:
            logger.warning(f"Could not defer a queue record; processing it now: {e}")
            return False
        self.fail(message_id)
        return True

    def note_binding_evaluation(self, message_id, database_id, apply_id):
        """Remember that the queue record `message_id` carries an evaluation the binding change
        `apply_id` queued (`count_binding_evaluations`)."""
        if message_id and database_id and apply_id:
            self._binding_evaluations[message_id] = (database_id, apply_id)

    def _last_delivery(self, message_id):
        receives = self._receipts.get(message_id, ("", 1))[1]
        return receives >= binding_apply.TRIGGER_QUEUE_MAX_RECEIVE_COUNT

    def count_binding_evaluations(self):
        """Count, on each binding change's apply record, the change's evaluations this batch is
        done with (`complianceBindingApply.count_taken`, one write per change), so the change's
        evaluations phase keeps no more than its bound of them on this queue (D164). A record
        reported failed is counted when it is delivered again, unless this was its last delivery:
        SQS then moves it to the dead-letter queue. When the count cannot be written, the change's
        records are reported failed (unless on their last delivery), so they are delivered again,
        skipped as already evaluated, and counted then."""
        failed = set(self._failed)
        groups = {}
        for message_id, key in self._binding_evaluations.items():
            if message_id in failed and not self._last_delivery(message_id):
                continue
            groups.setdefault(key, []).append(message_id)
        for (database_id, apply_id), message_ids in groups.items():
            try:
                binding_apply.count_taken(database_id, apply_id, len(message_ids))
            except Exception as e:
                logger.exception(f"Could not count {len(message_ids)} evaluations of binding "
                                 f"change {apply_id} of {database_id} as taken: {e}")
                if not is_infrastructure_error(e):
                    continue
                for message_id in message_ids:
                    if not self._last_delivery(message_id):
                        self.fail(message_id)

    def failures(self):
        """The `batchItemFailures` an SQS event source with `ReportBatchItemFailures` reads."""
        return [{"itemIdentifier": message_id} for message_id in self._failed]

    def add_candidate(self, message_id, step, *args, **kwargs):
        self.candidates.append((message_id, step, args, kwargs))

    def evaluate_all(self):
        for message_id, step, args, kwargs in self.candidates:
            self.run(message_id, step, *args, batch=self, **kwargs)

    def add_stamp(self, message_id, database_id, asset_id, source, change_at,
                  workflow_execution_id=None):
        """Merge one indexed change into the asset's stamp for this batch: the latest instant of all
        its changes, with the source of the latest user change if the batch reports one (so the
        stamp evaluates), else `workflowExecution` with the latest workflow change's execution."""
        stamp = self.stamps.setdefault((database_id, asset_id), {
            "ids": [], "at": None, "source": None, "userAt": None,
            "workflowExecutionId": None, "workflowAt": None})
        if message_id not in stamp["ids"]:
            stamp["ids"].append(message_id)
        if stamp["at"] is None or change_at > stamp["at"]:
            stamp["at"] = change_at
        if workflow_execution_id:
            if stamp["workflowAt"] is None or change_at >= stamp["workflowAt"]:
                stamp["workflowAt"] = change_at
                stamp["workflowExecutionId"] = workflow_execution_id
        elif stamp["userAt"] is None or change_at >= stamp["userAt"]:
            stamp["userAt"] = change_at
            stamp["source"] = source

    def write_stamps(self):
        """One conditional UpdateItem per asset the batch stamps. An infrastructure error fails
        every record that contributed to the asset's stamp; a condition that did not hold (the
        asset is gone, or its row records a later change) is not an error."""
        for (database_id, asset_id), stamp in self.stamps.items():
            user_change = stamp["source"] is not None
            try:
                stamped = record_indexed_change(
                    asset_table, database_id, asset_id,
                    stamp["source"] if user_change else None,
                    stamp["at"].isoformat(timespec="microseconds"),
                    workflow_execution_id=None if user_change else stamp["workflowExecutionId"])
            except Exception as e:
                if is_infrastructure_error(e):
                    logger.exception(f"Infrastructure error stamping asset {database_id}:{asset_id}; "
                                     f"its records are retried: {e}")
                    for message_id in stamp["ids"]:
                        self.fail(message_id)
                else:
                    logger.exception(f"Error stamping asset {database_id}:{asset_id}: {e}")
                continue
            source = stamp["source"] if user_change else VAMS_CHANGE_SOURCE_WORKFLOW_EXECUTION
            logger.info(f"Compliance change stamp asset={asset_id} source={source} "
                        f"at={stamp['at'].isoformat()} outcome={'stamped' if stamped else 'not-newer'}")

    def link_endpoints(self, asset_link_id):
        if asset_link_id not in self._link_endpoints:
            self._link_endpoints[asset_link_id] = _link_endpoints_from_table(asset_link_id)
        return self._link_endpoints[asset_link_id]

    def binding_apply(self, database_id):
        """The database's current binding change (`complianceBindingApply.current_record`)."""
        if database_id not in self._binding_applies:
            self._binding_applies[database_id] = binding_apply.current_record(database_id)
        return self._binding_applies[database_id]

    def database_item(self, database_id):
        if database_id not in self._database_items:
            self._database_items[database_id] = _database_item(database_id)
        return self._database_items[database_id]

    def evaluation_target(self, database_id, asset_id):
        key = (database_id, asset_id)
        if key not in self._targets:
            self._targets[key] = _evaluation_target(database_id, asset_id, batch=self)
        return self._targets[key]

    def asset_index(self):
        """The asset table, with each query answered once per batch: the records of an N-file
        upload attribute through the same asset-id index page."""
        return _BatchQueries(asset_table, self._asset_queries)

    def asset_row(self, database_id, asset_id, include_archived):
        """`(row, archived)` of an asset, read strongly consistent once per batch
        (`fileAttribution.read_asset_row`); the attribution of a file event checks the asset its
        `vamsBinding` names with it."""
        key = (database_id, asset_id, include_archived)
        if key not in self._asset_rows:
            self._asset_rows[key] = read_asset_row(asset_table, database_id, asset_id, include_archived)
        return self._asset_rows[key]


def _query_key(value):
    """A comparable form of a query argument; boto3 condition objects compare by identity."""
    if hasattr(value, "get_expression"):
        expression = value.get_expression()
        return (expression["operator"], tuple(_query_key(v) for v in expression["values"]))
    if type(value).__module__ == "boto3.dynamodb.conditions" and hasattr(value, "name"):
        return ("attribute", value.name)
    return repr(value)


class _BatchQueries:
    """A table whose `query` answers repeat once per batch (`TriggerBatch.asset_index`); every other
    attribute is the table's own."""

    def __init__(self, table, answers):
        self._table = table
        self._answers = answers

    def __getattr__(self, name):
        return getattr(self._table, name)

    def query(self, **kwargs):
        key = tuple(sorted((name, _query_key(value)) for name, value in kwargs.items()))
        if key not in self._answers:
            self._answers[key] = self._table.query(**kwargs)
        return self._answers[key]


@audited_handler
def lambda_handler(event, context):
    """Process one SQS batch of indexer-topic messages and report the records an infrastructure
    error failed (`batchItemFailures`), so only those are redelivered. A compliance job's message
    on this queue is logged and dropped (`drop_job_message`). The binding changes' evaluations the
    batch is done with are counted on their apply records (`count_binding_evaluations`, D164)."""
    batch = TriggerBatch()
    for record in event.get("Records", []) or []:
        message_id = record.get("messageId", "") if isinstance(record, dict) else ""
        if drop_job_message(record):
            continue
        batch.note_receipt(message_id, record)
        message = message_from_queue_record(record)
        if message is None:
            batch.unreadable.note("SQS body", record.get("body") if isinstance(record, dict) else record)
            continue
        batch.run(message_id, _dispatch_event, message, batch=batch, message_id=message_id)
    batch.write_stamps()
    batch.evaluate_all()
    batch.count_binding_evaluations()
    batch.unreadable.report()
    return {"batchItemFailures": batch.failures()}


def _record(action, **fields):
    """Record one compliance system action of this handler (`common/auditActions.py`) with
    `log_action`, on the event of the request's audit context (the queue batch this Lambda serves,
    or the API request a sweep or an evaluation runs in), so it is delivered with the request's
    other records. Silent on failure, as every audit write is."""
    ctx = current_audit_context()
    log_action(getattr(ctx, "event", None) or {}, action, **fields)


def drop_job_message(record) -> bool:
    """Whether a queue record carries a compliance job's message (a deleted database's move,
    `databaseRetirement.MOVE_ACTION`, or a database binding change's run,
    `complianceBindingApply.APPLY_ACTION`) as its raw body. The job Lambda runs those from its own
    queue, so one found here is logged with one WARNING naming its action and database, and
    dropped: nothing runs for it and the record is not failed, so SQS deletes it."""
    move_database = databaseRetirement.move_message_database(record)
    if move_database is not None:
        action, database_id = databaseRetirement.MOVE_ACTION, move_database
    else:
        target = binding_apply.message_target(record)
        if target is None:
            return False
        action, database_id = binding_apply.APPLY_ACTION, target[0]
    logger.warning(f"Compliance job message {action} for database {database_id} on the trigger "
                   "queue dropped: compliance jobs run from the compliance job queue")
    return True


def _dispatch_event(message, batch=None, message_id=""):
    """Route one indexer-topic message by its shape into the batch's candidates."""
    batch = batch if batch is not None else TriggerBatch()
    if message.get("eventName") in ("INSERT", "MODIFY", "REMOVE"):
        kind = stream_record_kind(message.get("dynamodb") or {})
        if kind == RECORD_KIND_ASSET:
            _process_stream_record(message, batch, message_id)
        else:
            _process_indexed_change(message, kind, batch, message_id)
    elif message.get("s3") or message.get("Records"):
        _process_file_event(message, batch, message_id)
    elif message.get("databaseId") and message.get("assetId") and \
            message.get(binding_apply.APPLY_STAMP_FIELD):
        batch.note_binding_evaluation(message_id, message.get("databaseId"),
                                      message.get(binding_apply.APPLY_STAMP_FIELD))
        batch.add_candidate(message_id, _process_binding_evaluation, message.get("databaseId"),
                            message.get("assetId"), message.get(binding_apply.APPLY_STAMP_FIELD))
    elif message.get("databaseId") and message.get("assetId"):
        batch.add_candidate(message_id, _process_compliance_event,
                            message.get("databaseId"), message.get("assetId"))
    else:
        _unreadable_of(batch).note("indexer message", message)


def _unreadable_of(batch):
    """The batch's collector of unreadable bodies, or one that only logs for a call made without one."""
    unreadable = getattr(batch, "unreadable", None)
    return unreadable if isinstance(unreadable, UnreadableMessages) else UnreadableMessages(UNREADABLE_CONSUMER, logger)


def _process_stream_record(message, batch, message_id=""):
    """A DynamoDB stream record of the asset table relayed by the asset indexer topic. A REMOVE is
    an archive, an unarchive or a permanent delete (`_process_asset_removal`)."""
    dynamodb_data = message.get("dynamodb", {})
    new_image = dynamodb_data.get("NewImage", {})
    keys = dynamodb_data.get("Keys", {})

    database_id = (new_image.get("databaseId", {}).get("S")
                   or keys.get("databaseId", {}).get("S"))
    asset_id = (new_image.get("assetId", {}).get("S")
                or keys.get("assetId", {}).get("S"))

    if not database_id or not asset_id:
        logger.info("Stream record missing databaseId or assetId, skipping")
        return
    if message.get("eventName") == "REMOVE":
        batch.add_candidate(message_id, _process_asset_removal, database_id, asset_id)
        return
    if database_id.endswith(ARCHIVED_DATABASE_SUFFIX):
        return
    asset_name = _image_string(new_image, "assetName")
    if message.get("eventName") == "INSERT":
        batch.add_candidate(message_id, _register_new_asset, database_id, asset_id,
                            asset_name=asset_name)
    else:
        # Keep the compliance record's name current (one conditional write that changes nothing
        # for an asset without a record or whose name did not change).
        batch.add_candidate(message_id, _refresh_state_name, database_id, asset_id, asset_name)

    is_modify = message.get("eventName") == "MODIFY"
    if is_modify and revert_in_progress(
            parse_event_time(_image_string(new_image, ASSET_VERSION_REVERT_STARTED_ATTRIBUTE)),
            parse_event_time(_image_string(new_image, LAST_ASSET_VERSION_AT_ATTRIBUTE)), _now()):
        logger.info(f"Asset {database_id}:{asset_id} is being reverted to an earlier version; the "
                    "evaluation is left to the revert's closing stamp")
        return
    if is_modify and _image_change_source(new_image) == VAMS_CHANGE_SOURCE_WORKFLOW_EXECUTION:
        logger.info(f"Asset {database_id}:{asset_id} row was last changed by a workflow execution; "
                    "skipping compliance evaluation")
        return

    # An INSERT's image carries whatever `lastChangeAt` the row had when it was written (an
    # unarchived asset keeps its old stamp), which says nothing about this change; only a MODIFY's
    # stamp is the completion that raised the event.
    stamp_time = (parse_event_time(_image_string(new_image, LAST_CHANGE_AT_ATTRIBUTE))
                  if is_modify else None)
    if is_modify and _image_change_source(new_image) == VAMS_CHANGE_SOURCE_UPLOAD:
        # An upload completion settles first, and the last of consecutive completions evaluates.
        completion = (parse_event_time(_image_string(new_image, LAST_UPLOAD_AT_ATTRIBUTE))
                      or stamp_time)
        wait = upload_completion_wait_seconds(completion)
        if wait > 0 and batch.defer(message_id, wait):
            logger.info(f"Upload completion of asset {asset_id} at "
                        f"{completion.isoformat() if completion else 'none'} settles for "
                        f"{math.ceil(wait)} s before it is evaluated")
            return
        batch.add_candidate(message_id, _process_upload_completion, database_id, asset_id,
                            completion=completion, stamp_time=stamp_time)
        return
    if is_modify and _image_change_source(new_image) in ASYNC_STAMPED_SOURCES:
        # A stamp this trigger wrote from an indexer event carries the DynamoDB stream's instant of
        # the change (`indexed_change_time`), not the evaluating Lambda's clock, so it is compared
        # with the evaluation start across the skew margin, as an S3 `eventTime` is.
        batch.add_candidate(message_id, _process_compliance_event, database_id, asset_id,
                            change_time=stamp_time, path=COVERAGE_PATH_STREAM,
                            stamp_attribute=LAST_CHANGE_AT_ATTRIBUTE)
        return
    batch.add_candidate(message_id, _process_compliance_event, database_id, asset_id,
                        completion_time=stamp_time, path=COVERAGE_PATH_STREAM,
                        stamp_attribute=LAST_CHANGE_AT_ATTRIBUTE)


def _now():
    return datetime.now(timezone.utc)


def upload_completion_wait_seconds(completion):
    """How much longer an upload completion recorded at `completion` settles before it is evaluated
    (`UPLOAD_COMPLETION_SETTLE_SECONDS`); 0 when it is old enough or its instant is unknown."""
    if completion is None:
        return 0
    remaining = (completion + timedelta(seconds=UPLOAD_COMPLETION_SETTLE_SECONDS) - _now())
    return max(0.0, remaining.total_seconds())


def upload_completion_superseded(asset_row, completion):
    """Whether the asset row records a completion later than the upload completion at `completion`:
    a later upload request of the same upload (or an asset-version create or revert) completed
    since. That completion raised its own stream record, which evaluates the asset with every file
    in place, so this one is not evaluated. A row that cannot be read or records nothing later is
    not superseded."""
    if completion is None or not isinstance(asset_row, dict):
        return False
    latest = file_event_completion_time(asset_row)
    return latest is not None and latest > completion


def _process_binding_evaluation(database_id, asset_id, apply_id, batch=None):
    """An evaluation a database binding change queued in its evaluations phase
    (`complianceBindingApply`). Run only while that change is the database's current one (a later
    change, or automatic evaluation turned off, queues or skips its own), and for a bind or a
    change only for a record the change reached (its stamp). It is judged as a change made when
    the binding reached the record (`bindingAppliedAt`), or, for automatic evaluation turned on,
    when that was saved: an evaluation that started since, a duplicate of this message included,
    covers it and nothing more is evaluated. Only the ids come from the message."""
    batch = batch if batch is not None else TriggerBatch()
    if (database_id, asset_id) in batch.evaluated:
        return
    change = batch.binding_apply(database_id)
    if not change or change.get("applyId") != apply_id:
        logger.info(f"Evaluation of {database_id}:{asset_id} queued by binding change {apply_id} "
                    "skipped: another change is the database's now")
        return
    target = batch.evaluation_target(database_id, asset_id)
    if target is None:
        return
    record = target[0]
    if change.get("operation") == binding_apply.OPERATION_EVALUATE_PENDING:
        changed_at = parse_event_time(change.get("startedAt"))
    elif record.get(binding_apply.APPLY_STAMP_FIELD) == apply_id:
        changed_at = parse_event_time(record.get(binding_apply.APPLIED_AT_FIELD))
    else:
        logger.info(f"Evaluation of {database_id}:{asset_id} queued by binding change {apply_id} "
                    "skipped: the change no longer holds its record")
        return
    _evaluate_if_uncovered(database_id, asset_id, target, completion_time=changed_at,
                           path=COVERAGE_PATH_DIRECT,
                           stamp_attribute=binding_apply.APPLIED_AT_FIELD, batch=batch)


def _process_upload_completion(database_id, asset_id, completion=None, stamp_time=None, batch=None):
    """An upload completion's stream MODIFY, once it has settled: skipped when a later completion
    superseded it (`upload_completion_superseded`, read from the row strongly consistent), else
    evaluated like any other completion."""
    batch = batch if batch is not None else TriggerBatch()
    if (database_id, asset_id) in batch.evaluated:
        return
    asset_row = asset_table.get_item(Key={"databaseId": database_id, "assetId": asset_id},
                                     ConsistentRead=True).get("Item")
    if upload_completion_superseded(asset_row, completion):
        logger.info(f"Upload completion of asset {asset_id} at {completion.isoformat()} was "
                    f"followed by a later completion "
                    f"({file_event_completion_time(asset_row).isoformat()}); that one evaluates")
        return
    _process_compliance_event(database_id, asset_id, completion_time=stamp_time,
                              path=COVERAGE_PATH_STREAM, stamp_attribute=LAST_CHANGE_AT_ATTRIBUTE,
                              batch=batch)


def _refresh_state_name(database_id, asset_id, asset_name, batch=None):
    """Record the asset's current name on its compliance record (`store.refresh_asset_state_name`)."""
    store.refresh_asset_state_name(database_id, asset_id, asset_name)


def _register_new_asset(database_id, asset_id, batch=None, asset_name=None):
    """A new asset of a bound database whose auto-evaluation is off: register it under the
    database binding without evaluating it, so `evaluate`, the sweep and the database overview reach
    it (the binding governs every asset of the database whatever auto-evaluation says). With
    auto-evaluation on, the evaluation that follows registers it (`check_default_schema`). An asset
    whose row is gone (an INSERT handled after the asset's permanent delete) is not registered, as
    `check_default_schema` does not register one. A database without a binding, or an asset already
    recorded, costs the database read only, or one consistent read more."""
    batch = batch if batch is not None else TriggerBatch()
    db_item = batch.database_item(database_id)
    if not db_item or db_item.get("complianceAutoEval") is True:
        return
    schema_name = db_item.get("complianceSchemaName")
    if not schema_name:
        return
    if store.get_compliance_record(database_id, asset_id, consistent_read=True):
        return
    if not asset_row_exists(database_id, asset_id):
        logger.info(f"Asset {database_id}:{asset_id} no longer exists; not registering it")
        return
    store.register_under_database_binding(database_id, asset_id, schema_name,
                                          asset_name=asset_name)
    logger.info(f"Registered asset {database_id}:{asset_id} under the database schema "
                f"'{schema_name}' (auto-evaluation off; not evaluated)")


def live_database_id(database_id):
    """The database an asset row belongs to: its partition key without the archived suffix."""
    if database_id.endswith(ARCHIVED_DATABASE_SUFFIX):
        return database_id[:-len(ARCHIVED_DATABASE_SUFFIX)]
    return database_id


def asset_row_exists(database_id, asset_id):
    """Whether the asset table holds the row, read strongly consistent (an archive writes the
    archived row before it deletes the live one, so a consistent read sees the move)."""
    response = asset_table.get_item(Key={"databaseId": database_id, "assetId": asset_id},
                                    ConsistentRead=True, ProjectionExpression="assetId")
    return bool(response.get("Item"))


def asset_is_gone(database_id, asset_id):
    """Whether the asset has no row left under its database, live or archived: a permanent
    delete, as opposed to an archive or unarchive, which move the row between the two."""
    live = live_database_id(database_id)
    return not (asset_row_exists(live, asset_id)
                or asset_row_exists(f"{live}{ARCHIVED_DATABASE_SUFFIX}", asset_id))


def _process_asset_removal(database_id, asset_id, batch=None):
    """An asset-table REMOVE: when the asset was permanently deleted, delete its compliance
    asset-state row (its state, schema binding or override, and quarantine) and audit it once as
    `asset_deleted`; the evaluation records and the audit trail are history and are kept.

    An archive moves the row to `<databaseId>#deleted` and an unarchive moves it back, each a
    REMOVE of the old partition key; the asset still has a row then, and its compliance record is
    left as it is (an archived asset keeps its record, as before). Two consistent reads tell them
    apart, in any database, bound or not. A REMOVE of each partition (a permanent delete of an asset
    that had both) deletes and audits once: the second finds no row."""
    batch = batch if batch is not None else TriggerBatch()
    live = live_database_id(database_id)
    if asset_row_exists(live, asset_id):
        # An unarchive (or the row is back): nothing to close.
        return
    archived = asset_row_exists(f"{live}{ARCHIVED_DATABASE_SUFFIX}", asset_id)
    # The asset can no longer be measured: its open evaluations close with no verdict.
    store.close_open_evaluations_of_asset(
        live, asset_id,
        engine.CLOSED_ASSET_ARCHIVED if archived else engine.CLOSED_ASSET_DELETED)
    if archived:
        return
    batch.evaluated.add((live, asset_id))
    _delete_record_of_deleted_asset(live, asset_id)


def remove_record_if_asset_gone(database_id, asset_id, detected_by="sweep"):
    """For a sweep that reached a compliance record: when the record's asset was permanently
    deleted (no asset row in the database or its archive), remove the record as the asset-table
    REMOVE does (`_process_asset_removal`: the record with its state, binding and quarantine, and
    one `asset_deleted` audit entry) instead of evaluating an asset that is gone. Returns whether
    the asset is gone (its record is then absent, removed here or already); an archived asset
    keeps its record."""
    if not asset_is_gone(database_id, asset_id):
        return False
    live = live_database_id(database_id)
    store.close_open_evaluations_of_asset(live, asset_id, engine.CLOSED_ASSET_DELETED)
    _delete_record_of_deleted_asset(live, asset_id, detected_by)
    return True


# What an automatic evaluation finds when it is about to start (`automatic_evaluation_target`).
EVALUATION_TARGET_LIVE = "live"
EVALUATION_TARGET_ARCHIVED = "archived"
EVALUATION_TARGET_REMOVED = "removed"


def automatic_evaluation_target(database_id, asset_id, detected_by=None):
    """What an automatic evaluation (this trigger's, Evaluate All's, a schema sweep's or a cascade's)
    does with an asset it is about to start on: evaluate it (`live`); skip it (`archived`: its row
    sits in the archive, so an evaluation could only record an error; its compliance record is left
    as it is, as an archive leaves it); or nothing more, because the asset is gone and its record was
    removed as its permanent delete removes it (`removed`; `detected_by` names the remover on the
    audit entry).

    Decided from the asset table as it stands when the evaluation would start, never from the
    event or the record that reported the asset, and read strongly consistent: an asset unarchived
    and archived again before its queued evaluation runs is seen archived. One read of the live row
    decides the usual case; only a missing row is looked up in the archive. An evaluation requested
    on demand does not come here: it is decided on the asset's stored id and then refused as "Asset
    not found" (`complianceEvaluateService.evaluate_asset`)."""
    if asset_row_exists(database_id, asset_id):
        return EVALUATION_TARGET_LIVE
    if asset_is_archived(asset_table, database_id, asset_id):
        return EVALUATION_TARGET_ARCHIVED
    if remove_record_if_asset_gone(database_id, asset_id, detected_by=detected_by):
        return EVALUATION_TARGET_REMOVED
    # The row came back between the reads (an unarchive): evaluate it.
    return EVALUATION_TARGET_LIVE


def _delete_record_of_deleted_asset(live, asset_id, detected_by=None):
    """Delete the compliance record of a permanently deleted asset and audit it once; returns
    whether there was a record to delete."""
    removed = asset_state_table.delete_item(
        Key={"databaseId": live, "assetId": asset_id}, ReturnValues="ALL_OLD").get("Attributes")
    if not removed:
        return False
    logger.info(f"Asset {live}:{asset_id} was permanently deleted; removed its compliance record")
    details = {"reason": "asset_permanently_deleted", "schemaSource": removed.get("schemaSource")}
    if detected_by:
        details["detectedBy"] = detected_by
    _record("complianceRecordRemove", database_id=live, asset_id=asset_id, details=details,
            previous={"complianceState": removed.get("complianceState"),
                      "schemaName": removed.get("schemaName")})
    store.write_audit(
        live, asset_id,
        event_type=AUDIT_EVENT_ASSET_DELETED,
        actor=store.SYSTEM_ACTOR,
        details=details,
        previous_state=removed.get("complianceState"),
        schema_name=removed.get("schemaName"),
    )
    return True


def stream_record_kind(dynamodb_data):
    """Which table a stream record comes from, by the keys its table defines: the asset-link table
    (`assetLinkId`), the asset-link-metadata table (`assetLinkId` + `metadataKey`), the
    file-attribute table (`attributeKey`), the asset-file-metadata table (`metadataKey` + the
    composite key; asset metadata is the row whose file path is `/`), else the asset table."""
    keys = dynamodb_data.get("Keys") or {}
    if "assetLinkId" in keys:
        return RECORD_KIND_LINK_METADATA if "metadataKey" in keys else RECORD_KIND_LINK
    if "attributeKey" in keys:
        return RECORD_KIND_FILE_ATTRIBUTE
    if "metadataKey" in keys:
        return RECORD_KIND_METADATA
    return RECORD_KIND_ASSET


def indexed_change_time(dynamodb_data):
    """The instant a stream record's change was made, as late as it can have been: DynamoDB reports
    `ApproximateCreationDateTime` in epoch seconds rounded down, so the change happened within the
    second after it, and the next whole second is returned. Erring late means an evaluation that
    started within that second is not counted as covering the change, so the safe failure — a
    second evaluation — is the only one. A record without the field (never the case for a stream
    record) is stamped now."""
    value = dynamodb_data.get("ApproximateCreationDateTime")
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        parsed = parse_event_time(value) if isinstance(value, str) else None
        return parsed if parsed is not None else datetime.now(timezone.utc)
    return datetime.fromtimestamp(math.floor(seconds) + 1, tz=timezone.utc)


def change_attribution(kind, event_name, image):
    """`(source, workflow execution id)` of an indexed change. A link change is always a user's
    (`linkChange`). A metadata or file-attribute row, or a link's metadata row, is a workflow
    execution's when its image names the execution: an INSERT or MODIFY whose new image carries
    `METADATA_ROW_WORKFLOW_EXECUTION_ATTRIBUTE` (the write-back wrote it) or
    `METADATA_ROW_DELETED_BY_WORKFLOW_ATTRIBUTE` (it marked the row before deleting it), and a REMOVE
    whose old image carries the latter. A user deleting a row a workflow wrote is a user change:
    only the delete marker, written by the deleting execution itself, attributes a REMOVE."""
    if kind == RECORD_KIND_LINK:
        return ASSET_CHANGE_SOURCE_LINK_CHANGE, None
    deleted_by = _image_string(image, METADATA_ROW_DELETED_BY_WORKFLOW_ATTRIBUTE)
    if deleted_by:
        return None, deleted_by
    if event_name != "REMOVE":
        written_by = _image_string(image, METADATA_ROW_WORKFLOW_EXECUTION_ATTRIBUTE)
        if written_by:
            return None, written_by
    return ASSET_CHANGE_SOURCE_METADATA_EDIT, None


def _process_indexed_change(message, kind, batch, message_id=""):
    """A metadata, file-attribute, asset-link or asset-link-metadata stream record: stamp the
    asset(s) it changes (`TriggerBatch.add_stamp`). Nothing is evaluated here."""
    event_name = message.get("eventName")
    dynamodb_data = message.get("dynamodb") or {}
    keys = dynamodb_data.get("Keys") or {}
    image = (dynamodb_data.get("OldImage") if event_name == "REMOVE"
             else dynamodb_data.get("NewImage")) or {}

    if kind in (RECORD_KIND_METADATA, RECORD_KIND_FILE_ATTRIBUTE):
        endpoints = _composite_key_asset(_image_string(keys, METADATA_COMPOSITE_KEY))
    elif kind == RECORD_KIND_LINK:
        endpoints = link_image_endpoints(image)
        if not endpoints:
            logger.info(f"Asset link {_image_string(keys, 'assetLinkId')} {event_name} record "
                        "carries no image naming its assets; nothing to stamp")
    else:
        endpoints = batch.link_endpoints(_image_string(keys, "assetLinkId"))
        if not endpoints:
            # The link itself is gone; its own REMOVE stamps both of its assets.
            logger.info(f"Asset link {_image_string(keys, 'assetLinkId')} of a link metadata "
                        "record no longer exists; nothing to stamp")

    source, workflow_execution_id = change_attribution(kind, event_name, image)
    change_at = indexed_change_time(dynamodb_data)
    for database_id, asset_id in endpoints:
        if database_id.endswith(ARCHIVED_DATABASE_SUFFIX):
            continue
        batch.add_stamp(message_id, database_id, asset_id, source, change_at,
                        workflow_execution_id=workflow_execution_id)


def _composite_key_asset(composite_key):
    """`[(databaseId, assetId)]` of a metadata row's `databaseId:assetId:filePath` key (database and
    asset ids carry no ':'; a file path may), or [] when the key does not name both."""
    parts = (composite_key or "").split(":", 2)
    if len(parts) < 2 or not parts[0] or not parts[1]:
        return []
    return [(parts[0], parts[1])]


def link_image_endpoints(image):
    """The `(databaseId, assetId)` of both assets an asset-link row joins (one when they are the
    same), read from a stream image; [] when the image does not name them."""
    endpoints = []
    for db_key, asset_key in (("fromAssetDatabaseId", "fromAssetId"),
                              ("toAssetDatabaseId", "toAssetId")):
        database_id, asset_id = _image_string(image, db_key), _image_string(image, asset_key)
        if database_id and asset_id and (database_id, asset_id) not in endpoints:
            endpoints.append((database_id, asset_id))
    return endpoints


def _link_endpoints_from_table(asset_link_id):
    """Both ends of an asset link, read from the links table (one GetItem; a link's metadata row
    does not carry them); [] when the link no longer exists. A failed read is raised, so the record
    is retried."""
    if not asset_link_id:
        return []
    link = asset_links_table.get_item(Key={"assetLinkId": asset_link_id}).get("Item") or {}
    endpoints = []
    for db_key, asset_key in (("fromAssetDatabaseId", "fromAssetId"),
                              ("toAssetDatabaseId", "toAssetId")):
        database_id, asset_id = link.get(db_key), link.get(asset_key)
        if database_id and asset_id and (database_id, asset_id) not in endpoints:
            endpoints.append((database_id, asset_id))
    return endpoints


def _image_string(new_image, attribute):
    """A string attribute of a stream image (DynamoDB's typed form), or "" when absent."""
    value = new_image.get(attribute)
    return value.get("S", "") or "" if isinstance(value, dict) else ""


def _image_change_source(new_image):
    """The `lastChangeSource` a stream image carries, or "" when the row records none."""
    return _image_string(new_image, LAST_CHANGE_SOURCE_ATTRIBUTE)


def parse_event_time(value):
    """An S3 `eventTime` (`Z` suffix) or a stored ISO-8601 instant (`+00:00`) as an aware datetime;
    None when absent or unparseable, which the callers read as "evaluate"."""
    return engine.parse_timestamp(value)


def change_covered_by_last_evaluation(compliance_record, change_time=None, completion_time=None):
    """Whether the asset's last evaluation started after the change and so already covers it.

    `completion_time` is the instant of the recorded completion the change belongs to — on the file
    path `file_event_completion_time` of the row (the later of its `lastUploadAt` and
    `lastAssetVersionAt`), on the stream path the MODIFY image's `lastChangeAt` (a workflow
    execution's MODIFY is skipped before this point, so that stamp is an upload's, an asset
    version's, an asset edit's, a metadata write's or a link change's). The stamp is written after
    the change it records (every object of an upload or revert copied, the metadata or link row
    written), so an evaluation whose start (`lastEvaluatedAt`) is at or after the stamp has seen
    that change — the comparison is causal and needs no margin.
    `change_time` is an S3 object's `eventTime`. An object written at or before the recorded
    completion belongs to that upload and is judged by the stamp; an object written after it (or an
    asset with no stamp) is judged against its own `eventTime` with EVALUATION_COVERS_CHANGE_MARGIN,
    the two instants coming from unrelated clocks. An asset never evaluated, or a change with neither
    instant known, is never covered. Any `lastEvaluationStatus` counts, because the inputs were read
    after the change either way. A file that lands after a covering evaluation started is a new
    change and yields a second evaluation."""
    last_evaluated_at = parse_event_time(compliance_record.get("lastEvaluatedAt"))
    if last_evaluated_at is None:
        return False
    if completion_time is not None and (change_time is None or completion_time >= change_time):
        return last_evaluated_at >= completion_time
    if change_time is None:
        return False
    return last_evaluated_at >= change_time + EVALUATION_COVERS_CHANGE_MARGIN


def _process_file_event(message, batch, message_id=""):
    """A file indexer message: one evaluation candidate per S3 record it carries.

    Within the message, the first record of an asset that is not a workflow execution's decides for
    the asset (`_evaluate_file_record`): a second record for it (an N-file upload) is neither read
    nor evaluated again. Across the batch, the asset row and the evaluation target are read once."""
    # A part the helper cannot read is noted on the batch's collector there.
    s3_records = s3_records_from_indexer_message(message, _unreadable_of(batch))
    if not s3_records:
        return

    decided = set()
    for s3_record in s3_records:
        batch.add_candidate(message_id, _evaluate_file_record, s3_record, message, decided)


def _evaluate_file_record(s3_record, message, decided, batch=None):
    """Judge one S3 record of a file indexer message (see `_process_file_event`).

    The asset row and the evaluation target (the database's auto-evaluation flag and the asset's
    bound schema) are resolved before any object is read: an asset that is not evaluated costs no
    HEAD. For an asset that is, the object's provenance is read and a record naming an object a
    workflow execution wrote is skipped."""
    batch = batch if batch is not None else TriggerBatch()
    s3_info = s3_record.get("s3") or {}
    object_key = (s3_info.get("object") or {}).get("key", "")
    change_time = parse_event_time(s3_record.get("eventTime"))
    bucket = (s3_info.get("bucket") or {}).get("name") or message.get("ASSET_BUCKET_NAME", "")

    resolved = _file_event_target(s3_record, bucket, object_key, batch=batch,
                                  registration_bucket_id=stamped_bucket_id(s3_record, message))
    if resolved is None:
        return
    database_id, asset_id, asset_row, target = resolved
    if (database_id, asset_id) in decided or (database_id, asset_id) in batch.evaluated:
        return

    change_source = object_change_source(s3_info, message)
    if change_source == VAMS_CHANGE_SOURCE_WORKFLOW_EXECUTION:
        logger.info(f"Object under asset {asset_id} was written by a workflow execution; "
                    "skipping compliance evaluation")
        return
    if change_source in VAMS_CHANGE_SOURCE_RELOCATION_VALUES:
        # The upgrade step that moves a single-file asset's file into its own folder copies versions the
        # file already held to a new key at the same asset path, and moves their records with them: the
        # content, the paths and the version records the verdict reads are what they were.
        logger.info(f"Object under asset {asset_id} was written by '{change_source}', which relocates a "
                    "stored version; skipping compliance evaluation")
        return
    if removal_superseded_by_workflow_write(s3_record, s3_info, message):
        logger.info(f"Object removal under asset {asset_id} was superseded by a workflow execution's "
                    "write of the same key; skipping compliance evaluation")
        return

    decided.add((database_id, asset_id))
    if _revert_in_progress_on_row(asset_row):
        # An asset-version revert is still copying: its closing `lastAssetVersionAt` stamp evaluates
        # the asset once with every file in place, so no object event judges a partial file set.
        logger.info(f"Asset {asset_id} is being reverted to an earlier version; the evaluation is "
                    "left to the revert's closing stamp")
        return
    # The object is not a workflow execution's (those were skipped above), so it belongs to a
    # user upload's completion, to an asset-version revert's stamp, or to a direct write.
    stamp_attribute, completion_time = file_event_completion_stamp(asset_row)
    if (upload_object_awaits_its_completion(change_source, change_time, completion_time)
            or upload_object_awaits_its_settling_completion(change_source, stamp_attribute,
                                                            change_time, completion_time)):
        logger.info(coverage_log_line(asset_id, COVERAGE_PATH_FILE, stamp_attribute,
                                      completion_time, change_time, target[0], False,
                                      outcome="deferred"))
        return
    _evaluate_if_uncovered(
        database_id, asset_id, target, change_time=change_time,
        completion_time=completion_time, path=COVERAGE_PATH_FILE,
        stamp_attribute=stamp_attribute, batch=batch)


def _revert_in_progress_on_row(asset_row):
    """Whether the asset row records an asset-version revert that is still copying
    (`revert_in_progress`)."""
    if not isinstance(asset_row, dict):
        return False
    return revert_in_progress(parse_event_time(asset_row.get(ASSET_VERSION_REVERT_STARTED_ATTRIBUTE)),
                              parse_event_time(asset_row.get(LAST_ASSET_VERSION_AT_ATTRIBUTE)), _now())


def upload_object_awaits_its_completion(change_source, change_time, completion_time):
    """Whether a file event's object defers to the completion stamp of the upload that wrote it
    instead of starting an evaluation itself: the object carries `vams-changesource: upload` (the
    upload API wrote it — a completion copies the files and stamps the row only after the last
    copy, and an asset-version revert copies an uploaded version's metadata with it and stamps
    `lastAssetVersionAt` after its copies; the revert's other copies are held back by the start
    mark, see `_evaluate_file_record`) and the row records no completion at or after the
    object's `eventTime` yet. That completion's stream MODIFY evaluates the asset once with every
    file in place, so an N-file upload yields one evaluation, not one over a partial file set per
    early file event. An object written at or before the latest completion stamp is judged by
    that stamp as before (it is covered once the completion's evaluation started), and an object
    with any other provenance — a direct bucket write, a file copy, move or rename — is judged by
    its own `eventTime`.

    An upload whose completion never stamps the row (its Lambda failed after copying) leaves its
    objects unevaluated until the asset's next change or a sweep."""
    if change_source != VAMS_CHANGE_SOURCE_UPLOAD:
        return False
    if completion_time is None:
        return True
    return change_time is not None and change_time > completion_time


def upload_object_awaits_its_settling_completion(change_source, stamp_attribute, change_time,
                                                 completion_time):
    """Whether an object the upload API wrote, of an upload completion the row already records,
    leaves the evaluation to that completion's stream record because the completion is still
    settling (`UPLOAD_COMPLETION_SETTLE_SECONDS`). That record is held back until then and
    evaluates the asset unless a later completion of the same upload superseded it, so an object
    event must not evaluate the partial file set meanwhile. Once the completion has settled, the
    object is judged by the stamp as before."""
    return (change_source == VAMS_CHANGE_SOURCE_UPLOAD
            and stamp_attribute == LAST_UPLOAD_AT_ATTRIBUTE
            and completion_time is not None
            and (change_time is None or change_time <= completion_time)
            and upload_completion_wait_seconds(completion_time) > 0)


def removal_superseded_by_workflow_write(s3_record, s3_info, message):
    """Whether an S3 removal record names a key that a workflow execution has written again since:
    the key's current version carries `vams-changesource: workflowExecution` and was written no
    earlier than the removal's second (`LastModified` has second precision; `eventTime` has
    milliseconds).

    A removal leaves a delete marker, which carries no object metadata (a HEAD of it answers 405),
    so `object_change_source` reports it as unknown. A key a workflow execution has written again by
    the time the removal is read is the execution's output, and a workflow execution's write starts
    no evaluation. A removal the key's current state does not supersede (a user archiving a file,
    whose delete marker is the current version) is evaluated as before. Unreadable reads as not
    superseded.

    Only the decoded key is read. S3 event notifications form-encode the object key (a space as
    '+', a literal '+' as '%2B'), so the decoded key is the removed object's own; the raw key, when
    it differs, names another object, whose write must not stand in for this removal."""
    if not str(s3_record.get("eventName") or "").startswith("ObjectRemoved"):
        return False
    bucket = (s3_info.get("bucket") or {}).get("name") or message.get("ASSET_BUCKET_NAME", "")
    raw_key = (s3_info.get("object") or {}).get("key", "")
    removed_at = parse_event_time(s3_record.get("eventTime"))
    if not bucket or not raw_key or removed_at is None:
        return False
    try:
        head = s3_client.head_object(Bucket=bucket, Key=urllib.parse.unquote_plus(raw_key))
    except Exception as e:
        logger.info(f"Could not read the current version of a removed object under {bucket}: {e}")
        return False
    written_at = head.get("LastModified")
    change_source = (head.get("Metadata") or {}).get(VAMS_CHANGE_SOURCE_METADATA_KEY, "")
    return (change_source == VAMS_CHANGE_SOURCE_WORKFLOW_EXECUTION
            and isinstance(written_at, datetime)
            and written_at >= removed_at.replace(microsecond=0))


def file_event_completion_time(asset_row):
    """The recorded completion a file event's object is judged against: the LATEST user-change
    completion the asset row records, the later of its `lastUploadAt` (an upload completion) and its
    `lastAssetVersionAt` (an asset-version create or revert), either of which may be absent;
    None when the row records neither. `lastChangeSource` is not consulted.

    Every completion raises a stream MODIFY that evaluates the asset, and each is stamped only after
    the objects it wrote were copied: an upload completion after its copies, a revert after copying
    the target version's objects (new S3 versions, `eventTime` the revert's), a create having copied
    none. So an evaluation started at or after the latest completion has seen every object written
    before it, whichever completion wrote it, and the indexer's later messages for those objects do
    not start a second evaluation. A workflow execution's output write and an asset edit move neither
    stamp — they re-stamp `lastChangeSource` / `lastChangeAt` only — so a pipeline rule's output
    landing between a revert and its copies' messages, or an edit after a revert, leaves the copies
    judged by the revert's stamp. (Keyed on `lastChangeSource` instead, the copies fell back to the
    older `lastUploadAt` after such a write and started a second evaluation, and for a pipeline rule
    a second workflow execution, per revert.) An object written after the latest stamp postdates
    it: an upload's object waits for that upload's completion stamp, whose MODIFY evaluates the
    asset (`upload_object_awaits_its_completion`); any other object is judged by its own
    `eventTime` with the margin."""
    return file_event_completion_stamp(asset_row)[1]


def file_event_completion_stamp(asset_row):
    """`(attribute, instant)` of the latest completion stamp of FILE_EVENT_COMPLETION_STAMPS on the
    asset row (see `file_event_completion_time`); `(None, None)` when the row records none that
    parses. A tie keeps the earlier-listed attribute."""
    latest_attribute, latest_instant = None, None
    for attribute in FILE_EVENT_COMPLETION_STAMPS:
        instant = parse_event_time(asset_row.get(attribute))
        if instant is not None and (latest_instant is None or instant > latest_instant):
            latest_attribute, latest_instant = attribute, instant
    return latest_attribute, latest_instant


def _file_event_target(s3_record, bucket, object_key, batch=None, registration_bucket_id=""):
    """`(database_id, asset_id, asset row, evaluation target)` for the live asset that holds the
    object a file event names, or None (logged) when no live asset holds it, several do, or its
    database or binding does not evaluate it.

    The asset is the one whose stored location contains the key, in the event's bucket
    (`fileAttribution.attribute_object`): the record's `vamsBinding`, then the location index, and
    before the index is ready the first folder under a registered prefix, each with the bucket and
    containment checks. The object's own metadata is not read for it, so a file event of a database
    that evaluates nothing costs no bucket read. Event keys arrive form-encoded; the decoded key is
    attributed. `registration_bucket_id` is the message's `ASSET_BUCKET_ID` stamp; an owner in
    another registration is not used."""
    batch = batch if batch is not None else TriggerBatch()
    key = urllib.parse.unquote_plus(object_key or "")
    attribution = attribute_object(
        bucket, key, asset_table=batch.asset_index(), buckets_table=store.s3_asset_buckets_table,
        binding=binding_of(s3_record), asset_table_name=store.asset_table_name,
        get_row=batch.asset_row, registration_bucket_id=registration_bucket_id)
    if attribution.status == AMBIGUOUS:
        logger.info("Several live assets hold the event's object; skipping compliance evaluation")
        return None
    if not attribution.attributed or not attribution.database_id:
        logger.info("No live asset holds the event's object; skipping compliance evaluation")
        return None
    database_id, asset_id = attribution.database_id, attribution.asset_id
    target = batch.evaluation_target(database_id, asset_id)
    if target is None:
        return None
    return database_id, asset_id, attribution.asset_row or {}, target


def object_change_source(s3_info, message):
    """The `vams-changesource` object metadata of the object a file event names, read with a HEAD on
    the event's object version; "" when the object carries none or cannot be read.

    The file indexer message carries the S3 event record only, not the object's metadata, so the
    provenance is read from the object itself. Event keys arrive form-encoded; the decoded key is
    tried first and the raw key second, since a literal '+' in a key decodes to a space that names
    no object. Unreadable is reported as unknown rather than as a workflow write, so a missing
    permission or a deleted object leaves the evaluation to proceed."""
    bucket = (s3_info.get("bucket") or {}).get("name") or message.get("ASSET_BUCKET_NAME", "")
    raw_key = (s3_info.get("object") or {}).get("key", "")
    version_id = (s3_info.get("object") or {}).get("versionId", "")
    if not bucket or not raw_key:
        return ""
    decoded_key = urllib.parse.unquote_plus(raw_key)
    candidates = [decoded_key] if decoded_key == raw_key else [decoded_key, raw_key]
    for key in candidates:
        head_kwargs = {"Bucket": bucket, "Key": key}
        if version_id and version_id != "null":
            head_kwargs["VersionId"] = version_id
        try:
            head = s3_client.head_object(**head_kwargs)
        except Exception as e:
            logger.info(f"Could not read the change provenance of an object under {bucket}: {e}")
            continue
        return (head.get("Metadata") or {}).get(VAMS_CHANGE_SOURCE_METADATA_KEY, "") or ""
    return ""


def _database_item(database_id):
    return database_table.get_item(Key={"databaseId": database_id}).get("Item")


def _process_compliance_event(database_id, asset_id, change_time=None, completion_time=None,
                              path=COVERAGE_PATH_DIRECT, stamp_attribute=None, batch=None):
    """Evaluate an asset when its database has auto-evaluation on and it has a bound schema.

    `completion_time` is the recorded completion's instant (the MODIFY image's `lastChangeAt` on
    the stream path, `file_event_completion_time` of the row on the file path) and `change_time`
    the S3 record's `eventTime` (file path only). A change the asset's last evaluation already
    covers is not evaluated again, so one upload or revert reaches one evaluation whichever of the
    two paths reports it first and however many files it carries.
    An evaluation still awaiting its pipeline rules covers the changes made at or before its start
    like any other; a change after its start is evaluated now, and the state row records whichever
    evaluation is newest. An asset the batch already evaluated is not evaluated again. `path` and
    `stamp_attribute` (the row attribute `completion_time` was read from) only name the decision in
    its log line."""
    batch = batch if batch is not None else TriggerBatch()
    if (database_id, asset_id) in batch.evaluated:
        return
    target = batch.evaluation_target(database_id, asset_id)
    if target is None:
        return
    _evaluate_if_uncovered(database_id, asset_id, target, change_time, completion_time,
                           path=path, stamp_attribute=stamp_attribute, batch=batch)


def _evaluation_target(database_id, asset_id, batch=None):
    """`(compliance record, schema name)` for an asset to evaluate: its database has
    `complianceAutoEval` on and it has a bound schema (the asset override, else the database
    binding, registering the asset under it). None (logged) when it is not to be evaluated.

    The record is the one the coverage decision reads, so it is read strongly consistent: an
    evaluation of the same change that another invocation started moments ago has already claimed
    the row (`lastEvaluatedAt` its start), and an eventually-consistent replica could still show the
    row from before that claim and start a second evaluation."""
    batch = batch if batch is not None else TriggerBatch()
    db_item = batch.database_item(database_id)
    if not db_item or db_item.get("complianceAutoEval") is not True:
        logger.info(f"Database {database_id} does not have complianceAutoEval enabled, skipping")
        return None

    compliance_record = store.get_compliance_record(database_id, asset_id, consistent_read=True)
    if not compliance_record:
        compliance_record = check_default_schema(database_id, asset_id, db_item)
        if not compliance_record:
            return None
    elif compliance_record.get("schemaSource") == SCHEMA_SOURCE_ASSET:
        logger.info(f"Asset {database_id}:{asset_id} has an asset-level schema override")

    schema_name = compliance_record.get("schemaName")
    if not schema_name:
        logger.info(f"Asset {database_id}:{asset_id} has no schema assigned")
        return None
    return compliance_record, schema_name


def _evaluate_if_uncovered(database_id, asset_id, target, change_time=None, completion_time=None,
                           path=COVERAGE_PATH_DIRECT, stamp_attribute=None, batch=None):
    """Run the evaluation unless the asset's last evaluation already covers the change, or the asset
    is archived or gone by now (`automatic_evaluation_target`, read only for a change that is not
    covered), logging the decision in one INFO line (`coverage_log_line`). The asset is recorded as
    evaluated in the batch before the evaluation runs, so a failed evaluation is retried through its
    own queue record rather than a second time in this batch."""
    compliance_record, schema_name = target
    covered = change_covered_by_last_evaluation(compliance_record, change_time, completion_time)
    if covered and store.claim_orphaned(compliance_record):
        # The covering evaluation is a claim whose run stopped before it recorded anything (a
        # timeout): it read nothing that will be applied, so the change is evaluated now.
        logger.info(f"Asset {asset_id}: its last evaluation "
                    f"{compliance_record.get('lastEvaluationId')} stopped before it completed; "
                    "the change is evaluated again")
        covered = False
    presence = EVALUATION_TARGET_LIVE
    if not covered:
        presence = automatic_evaluation_target(database_id, asset_id)
    logger.info(coverage_log_line(asset_id, path, stamp_attribute, completion_time, change_time,
                                  compliance_record, covered,
                                  outcome=None if presence == EVALUATION_TARGET_LIVE else presence))
    if covered or presence == EVALUATION_TARGET_ARCHIVED:
        return
    if batch is not None:
        batch.evaluated.add((database_id, asset_id))
    if presence == EVALUATION_TARGET_REMOVED:
        return
    trigger_evaluation(database_id, asset_id, schema_name)


def coverage_log_line(asset_id, path, stamp_attribute, completion_time, change_time,
                      compliance_record, covered, outcome=None):
    """The one INFO line a coverage decision logs: the asset (by id only, no object key), the path
    that reported the change, the row stamp the decision used and its instant, the S3 `eventTime`
    (file path) or, for a stamp this trigger wrote from an indexer event, the stamp's instant (it is
    judged across the skew margin like an `eventTime`), the last evaluation it was compared with, and
    the outcome (`covered`, `evaluating`, or `deferred` for an upload's object that waits for its
    completion stamp, `upload_object_awaits_its_completion`, or for its completion to settle,
    `upload_object_awaits_its_settling_completion`, or `archived` / `removed` for an uncovered change
    of an asset that is archived or gone when its evaluation would start,
    `automatic_evaluation_target`). An absent value reads `none`."""
    def _instant(value):
        return value.isoformat() if value is not None else "none"

    stamp = stamp_attribute if stamp_attribute and completion_time is not None else "none"
    return (f"Compliance coverage asset={asset_id} path={path} stamp={stamp} "
            f"stampAt={_instant(completion_time)} eventTime={_instant(change_time)} "
            f"lastEvaluationId={compliance_record.get('lastEvaluationId') or 'none'} "
            f"lastEvaluatedAt={compliance_record.get('lastEvaluatedAt') or 'none'} "
            f"outcome={outcome or ('covered' if covered else 'evaluating')}")


def check_default_schema(database_id, asset_id, db_item=None):
    """Register an asset under its database's bound schema (when the database has one) and
    return the new asset-state row, else None. An asset that no longer exists is not registered:
    a change event delivered after the asset's permanent delete must not bring its compliance
    record back."""
    db_item = db_item or _database_item(database_id)
    if not db_item:
        return None
    schema_name = db_item.get("complianceSchemaName")
    if not schema_name:
        return None
    asset_row = asset_table.get_item(Key={"databaseId": database_id, "assetId": asset_id},
                                     ConsistentRead=True,
                                     ProjectionExpression="assetId, assetName").get("Item")
    if not asset_row:
        logger.info(f"Asset {database_id}:{asset_id} no longer exists; not registering it")
        return None

    now = datetime.now(timezone.utc).isoformat()
    record = {
        "databaseId": database_id,
        "assetId": asset_id,
        "schemaName": schema_name,
        "schemaSource": SCHEMA_SOURCE_DATABASE,
        "complianceState": engine.STATE_UNKNOWN,
        "registeredAt": now,
        "updatedAt": now,
        store.RECORD_REVISION_FIELD: 1,
        **listing.asset_name_attributes(asset_id, asset_row.get("assetName")),
    }
    # Decided on a read that found no record, so it is written only while there is still none
    # (D159): a record another writer created meanwhile (an evaluation's claim, a binding) is kept,
    # and the evaluation goes on from it.
    try:
        asset_state_table.put_item(Item=record, ConditionExpression="attribute_not_exists(databaseId)")
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
            raise
        logger.info(f"Asset {database_id}:{asset_id} gained a compliance record since it was read; "
                    "the evaluation goes on from it")
        return store.get_compliance_record(database_id, asset_id, consistent_read=True)
    logger.info(f"Registered asset {database_id}:{asset_id} under the database schema '{schema_name}'")
    return record


def trigger_evaluation(database_id, asset_id, schema_name):
    """Run an evaluation for the asset and open a cascade for its children.

    A failure to open the cascade is logged rather than raised: the evaluation has claimed the
    asset-state row, so a redelivered record would find its change covered and open nothing either."""
    result = store.run_evaluation(database_id, asset_id, schema_name, store.SYSTEM_ACTOR)
    logger.info(
        f"Evaluation {result.get('evaluationId')} for {database_id}:{asset_id}: "
        f"verdict={result.get('verdict')}")
    _record_evaluation(database_id, asset_id, schema_name, result, trigger="assetChange")
    if not result.get("error") and result.get("verdict") != EvaluationVerdict.error.value:
        try:
            check_and_trigger_cascade(database_id, asset_id)
        except Exception as e:
            logger.exception(f"Failed opening a cascade for {database_id}:{asset_id}: {e}")


def _record_evaluation(database_id, asset_id, schema_name, result, **details):
    """The `complianceAutoEvaluate` record of one automatic evaluation: its evaluation id and the
    state it set, or `failed` with a generic reason when it could not run."""
    failed = bool(result.get("error"))
    _record("complianceAutoEvaluate", outcome="failed" if failed else "success",
            reason="internal" if failed else None, database_id=database_id, asset_id=asset_id,
            evaluationId=result.get("evaluationId"), schemaName=schema_name,
            changes=None if failed else {"complianceState": result.get("complianceState")},
            details={"verdict": result.get("verdict"), **details})


def check_and_trigger_cascade(database_id: str, asset_id: str):
    """Open a cascade awaiting approval when the asset has downstream children — `parentChild`
    links where it is the parent (`store.is_cascade_link`; a `related` link opens none) — and none
    is already pending for it.

    At most one opens however many evaluations of the parent overlap: the cascade is written in one
    transaction with the parent's pending-cascade marker, conditional on no marker
    (`_open_cascade_claiming_parent`). The StateIndex check before it also finds a pending cascade
    opened before markers existed, and aborts a timed-out one."""
    children = [link for link in store.get_child_links(database_id, asset_id)
                if store.is_cascade_link(link)]
    if not children:
        return

    asset_key = f"{database_id}:{asset_id}"
    if pending_cascade_exists(database_id, asset_id):
        logger.info(f"Asset {asset_key} already has a cascade awaiting approval; not opening another")
        return
    logger.info(f"Asset {asset_key} has {len(children)} children; opening a cascade")
    # Archiving keeps an asset's links, so a child may be archived. Its count is recorded per
    # database, outside `childCount`: the audit service counts it only for a reader who may see
    # that archived asset, and the approval notification, one message for every subscriber,
    # not at all. Read before the cascade opens, like the links, so a failed read opens nothing.
    details = opened_details("parent_update", _child_keys(children), _child_is_archived)

    now = datetime.now(timezone.utc)
    cascade_id = str(uuid.uuid4())
    parent_name = _cascade_parent_name(database_id, asset_id)
    opened = _open_cascade_claiming_parent({
        "cascadeId": cascade_id,
        "state": CASCADE_STATE_PENDING_APPROVAL,
        "triggeredByDatabaseId": database_id,
        "triggeredByAssetId": asset_id,
        "triggeredByAssetName": parent_name,
        "searchText": " ".join(part for part in (listing.normalized_text(parent_name),
                                                 listing.normalized_text(asset_id)) if part),
        "triggerReason": "Parent asset updated; downstream re-evaluation needed",
        "createdAt": now.isoformat(),
        "actor": store.SYSTEM_ACTOR,
        "requireApproval": True,
        "approvalTimeoutAt": (now + timedelta(hours=CASCADE_APPROVAL_TIMEOUT_HOURS)).isoformat(),
        "nodes": json.dumps({}),
        "executionOrder": json.dumps([]),
    })
    if not opened:
        logger.info(f"Asset {asset_key} already has a cascade awaiting approval; not opening another")
        return

    _record("complianceCascadeAutoCreate", database_id=database_id, asset_id=asset_id,
            cascadeId=cascade_id, changes={"requireApproval": True},
            details={"childCount": details.get("childCount")})
    store.write_audit(
        database_id, asset_id,
        event_type="cascade_auto_triggered",
        actor=store.SYSTEM_ACTOR,
        cascade_id=cascade_id,
        details=details,
    )

    try:
        from handlers.compliance.complianceNotifications import notify_cascade_pending
        notify_cascade_pending(database_id, asset_id, cascade_id, details["childCount"])
    except Exception as e:
        logger.exception(f"Failed sending cascade notification: {e}")

    logger.info(f"Created cascade {cascade_id} for parent {asset_key}")


def _child_keys(children):
    """`(databaseId, assetId)` of each child a cascade link names, each child once."""
    keys, seen = [], set()
    for link in children:
        key = (link.get("toAssetDatabaseId") or "", link.get("toAssetId") or "")
        if key not in seen:
            seen.add(key)
            keys.append(key)
    return keys


def _child_is_archived(database_id: str, asset_id: str) -> bool:
    """Whether a child is archived: its archived row, read strongly consistent (one GetItem). A
    link that names no asset partition has no archived child."""
    return names_an_asset(database_id, asset_id) and asset_is_archived(
        asset_table, database_id, asset_id)


def _cascade_parent_name(database_id: str, asset_id: str) -> str:
    """The parent's name for the cascade listing: one read of its row's `assetName`, in this
    asynchronous path; best-effort ("" when it cannot be read), the cascade opens either way."""
    try:
        row = asset_table.get_item(Key={"databaseId": database_id, "assetId": asset_id},
                                   ProjectionExpression="assetName").get("Item")
    except Exception as e:
        logger.info(f"Could not read the name of cascade parent {database_id}:{asset_id}: {e}")
        return ""
    name = row.get("assetName") if isinstance(row, dict) else None
    return name if isinstance(name, str) else ""


def _open_cascade_claiming_parent(cascade) -> bool:
    """Write an automatic cascade together with its parent's pending-cascade marker, in one
    transaction whose marker put is conditional on no marker for the parent. Returns whether this
    call opened the cascade; False when another cascade holds the parent.

    The pending check and the write were separate steps, so evaluations of one parent finishing a
    few milliseconds apart each opened a cascade. Now the marker decides: of overlapping opens
    exactly one transaction commits, and the others are refused before writing anything. A refused
    open retries only after `_marker_released` removed a marker whose cascade can no longer be
    approved (one whose release after an approve, reject or timeout was lost)."""
    database_id = cascade["triggeredByDatabaseId"]
    asset_id = cascade["triggeredByAssetId"]
    marker = store.cascade_pending_marker(cascade)
    for _ in range(CASCADE_OPEN_ATTEMPTS):
        try:
            # The table resource's client: it takes the items as plain values, like the table.
            cascade_table.meta.client.transact_write_items(TransactItems=[
                {"Put": {"TableName": cascade_table.name, "Item": marker,
                         "ConditionExpression": "attribute_not_exists(cascadeId)"}},
                {"Put": {"TableName": cascade_table.name, "Item": cascade,
                         "ConditionExpression": "attribute_not_exists(cascadeId)"}},
            ])
            return True
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") != "TransactionCanceledException":
                raise
            if not _marker_released(database_id, asset_id):
                return False
    logger.warning(f"Could not claim {database_id}:{asset_id} for a cascade after "
                   f"{CASCADE_OPEN_ATTEMPTS} attempts; not opening one")
    return False


def _marker_released(database_id: str, asset_id: str) -> bool:
    """After a refused open: whether the parent is free to claim again. False while the marker
    names a cascade still awaiting approval within its timeout. A marker naming a cascade that timed
    out is released by aborting that cascade; one naming a cascade that is gone or has left
    `pending_approval` is deleted (conditionally, so a fresh claim by another opener stays). No
    marker at all means the refusal was a conflict with another opener's transaction: try again,
    and that opener's marker answers."""
    marker = cascade_table.get_item(Key=store.cascade_pending_marker_key(database_id, asset_id),
                                    ConsistentRead=True).get("Item")
    if not marker:
        return True
    holder_id = marker.get("markerFor", "")
    holder = cascade_table.get_item(Key={"cascadeId": holder_id},
                                    ConsistentRead=True).get("Item") if holder_id else None
    if holder and holder.get("state") == CASCADE_STATE_PENDING_APPROVAL:
        if not store.cascade_approval_timed_out(holder):
            return False
        store.expire_timed_out_cascade(cascade_table, holder)
        return True
    logger.info(f"Releasing the pending-cascade marker of {database_id}:{asset_id}: its cascade "
                f"{holder_id} is no longer awaiting approval")
    store.clear_cascade_pending_marker(cascade_table, {
        "cascadeId": holder_id, "triggeredByDatabaseId": database_id,
        "triggeredByAssetId": asset_id})
    return True


def pending_cascade_exists(database_id: str, asset_id: str) -> bool:
    """Whether a cascade in `pending_approval` that can still be approved was triggered by the
    given asset.

    Reads the cascade table's `StateIndex` (partition `state`) to exhaustion with a filter on the
    trigger asset: the filter is applied after each page is read, so a single page is not an
    answer (backend Rule 14). A pending cascade past its approval timeout is aborted here
    ("approval timed out") and does not count, so a parent whose cascade timed out opens a new one
    on its next evaluation."""
    rows = query_all_items(
        cascade_table,
        IndexName=CASCADE_STATE_INDEX,
        KeyConditionExpression=Key("state").eq(CASCADE_STATE_PENDING_APPROVAL),
        FilterExpression=(Attr("triggeredByDatabaseId").eq(database_id)
                          & Attr("triggeredByAssetId").eq(asset_id)),
    )
    pending = False
    for row in rows:
        if store.cascade_approval_timed_out(row):
            store.expire_timed_out_cascade(cascade_table, row)
        else:
            pending = True
    return pending
