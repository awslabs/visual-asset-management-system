#!/usr/bin/env python3
# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""
v2.7 to v2.8 upload backfill (#3103): give every existing asset the upload count and last upload the usage
metrics would hold had they been counting from the start.

What it counts
    One upload is one file-version history row (AssetFileVersionHistoryStorageTable, one row per file and S3
    version) whose change source is ``upload``, written by a person: the live hook counts a stored file version when
    its stamp is an upload and the actor is not ``SYSTEM_USER`` (rev 3 section 2), and the backfill applies the same
    rule. Workflow outputs, pipeline writes, copies, moves, reverts, direct S3 writes and every other change source
    are never counted. A row that names ``SYSTEM_USER`` or no user is left out and reported (the live hook does
    not count an action without a user either). A row with no readable time is left out and reported.
    Only history strictly before ``--cutover`` counts: that is the time the live counters went live, so the
    live counters hold everything from the cutover on and nothing is counted twice.

Where it writes (UsageMetricsStorageTable)
    The asset row ``A#<databaseId>#<assetId>`` / ``#A`` gets ``ulCount`` and, when newer than what it holds,
    ``lastUlAt`` / ``lastUlBy``. The database row ``D#<databaseId>`` / ``#D`` gets the same count added and the newest
    last upload of its assets. The asset row also gets the marker ``ulBackfillAt`` (and ``ulBackfillCutover``,
    ``ulBackfillCount``).

Why a second run changes nothing
    The count is added by one transaction that also writes the marker and is conditional on the marker being absent;
    the same transaction adds the count to the database row, so the two never disagree. A run that finds the marker
    skips the count. The last-upload writes are conditional on the stored time being older, so they are repeatable
    and never replace a newer live value. An asset without uploads before the cutover gets no row.

Which assets
    The driver is the asset table (live rows and archived rows under ``<databaseId>#deleted``): history rows are keyed
    by the original database id and survive an archive, and an archived asset keeps its counters (rev 3 section 7).
    A history row of an asset that no longer exists is never read, so no counter row appears for it. For each
    asset the history index ``DatabaseIdAssetIdIndex`` is queried and aggregated in constant memory.

The tool is safe to run while the system is live: it only ADDs, conditionally, and never overwrites a live value.
A dry run (the default) reads, prints what a real run would write and writes nothing. ``--apply`` needs
``--confirm-account``.
"""

import argparse
import json
import logging
import sys
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional, Tuple

from botocore.exceptions import ClientError

import usage_metrics_common as common
from usage_metrics_common import (
    ARCHIVED_SUFFIX, ASSET_SORT_KEY, DATABASE_SORT_KEY, HISTORY_BY_ASSET_INDEX, HISTORY_BY_ASSET_PK,
    HISTORY_CHANGE_SOURCE_UPLOAD, SYSTEM_USER_ID, UL_COUNT, UL_FIRST_AT, UL_LAST_AT, UL_LAST_BY, Counters, RateLimiter, Report)
from ssm_resource_lookup import ResourceParamKeys

logger = logging.getLogger("usage_upload_backfill")

STEP = "usageUploadBackfill"
MARKER = "ulBackfillAt"
MARKER_CUTOVER = "ulBackfillCutover"
MARKER_COUNT = "ulBackfillCount"

COUNTER_NAMES = (
    "assets-scanned", "assets-with-uploads", "uploads-counted", "uploads-system-user", "uploads-no-user",
    "uploads-at-or-after-cutover", "uploads-undated", "assets-would-write", "assets-written",
    "assets-already-backfilled", "assets-cutover-differs", "assets-live-before-cutover", "assets-skipped-flagged",
    "last-actor-updated", "errors",
)


class UploadAggregate:
    """What one asset's history says: the uploads to count, the newest of them, and what was left out."""

    __slots__ = ("count", "newest_time", "newest_user", "system_user", "no_user", "after_cutover", "undated")

    def __init__(self) -> None:
        self.count = 0
        self.newest_time: Optional[datetime] = None
        self.newest_user: Optional[str] = None
        self.system_user = 0
        self.no_user = 0
        self.after_cutover = 0
        self.undated = 0


def row_time(row: dict) -> Optional[datetime]:
    """The time a history row's version was written: the S3 last-modified the sync recorded, else the row's own
    creation time."""
    return common.parse_time(row.get("s3LastModified")) or common.parse_time(row.get("recordCreated"))


def aggregate_history(history_table: Any, database_id: str, asset_id: str, cutover: datetime,
                      limiter: Optional[RateLimiter]) -> UploadAggregate:
    """Count one asset's counted uploads. Streams the index pages; memory does not depend on the history size."""
    aggregate = UploadAggregate()
    kwargs: Dict[str, Any] = {
        "IndexName": HISTORY_BY_ASSET_INDEX,
        "KeyConditionExpression": "#k = :k",
        "ExpressionAttributeNames": {"#k": HISTORY_BY_ASSET_PK, "#s": "changeSource", "#u": "changeUserId"},
        "ExpressionAttributeValues": {":k": f"{database_id}:{asset_id}"},
        "ProjectionExpression": "#s, #u, s3LastModified, recordCreated",
    }
    while True:
        if limiter:
            limiter.acquire(1)
        response = history_table.query(**kwargs)
        for row in response.get("Items", []):
            if row.get("changeSource") != HISTORY_CHANGE_SOURCE_UPLOAD:
                continue
            user = row.get("changeUserId")
            if not user:
                aggregate.no_user += 1
                continue
            if user == SYSTEM_USER_ID:
                aggregate.system_user += 1
                continue
            moment = row_time(row)
            if moment is None:
                aggregate.undated += 1
                continue
            if moment >= cutover:
                aggregate.after_cutover += 1
                continue
            aggregate.count += 1
            if aggregate.newest_time is None or moment > aggregate.newest_time:
                aggregate.newest_time = moment
                aggregate.newest_user = user
        last = response.get("LastEvaluatedKey")
        if not last:
            return aggregate
        kwargs["ExclusiveStartKey"] = last


def _key(pk: str, sk: str) -> dict:
    return {"pk": {"S": pk}, "sk": {"S": sk}}


def write_counts(client: Any, metrics_table_name: str, database_id: str, asset_id: str, count: int,
                 cutover_text: str, now_text: str, limiter: Optional[RateLimiter]) -> bool:
    """One transaction: the asset row's count and marker (conditional on no marker) and the database row's count.
    Returns True when it wrote, False when the marker was already there. Conflicts with live writers are retried."""
    asset_pk = f"A#{database_id}#{asset_id}"
    items = [
        {"Update": {
            "TableName": metrics_table_name, "Key": _key(asset_pk, ASSET_SORT_KEY),
            "UpdateExpression": "ADD #c :n SET #m = :now, #mc = :cut, #mn = :n",
            "ConditionExpression": "attribute_not_exists(#m)",
            "ExpressionAttributeNames": {"#c": UL_COUNT, "#m": MARKER, "#mc": MARKER_CUTOVER, "#mn": MARKER_COUNT},
            "ExpressionAttributeValues": {":n": {"N": str(count)}, ":now": {"S": now_text},
                                          ":cut": {"S": cutover_text}},
        }},
        {"Update": {
            "TableName": metrics_table_name, "Key": _key(f"D#{database_id}", DATABASE_SORT_KEY),
            "UpdateExpression": "ADD #c :n",
            "ExpressionAttributeNames": {"#c": UL_COUNT},
            "ExpressionAttributeValues": {":n": {"N": str(count)}},
        }},
    ]
    for attempt in range(common.TRANSACTION_RETRIES):
        if limiter:
            limiter.acquire(2)
        try:
            client.transact_write_items(TransactItems=items)
            return True
        except ClientError as error:
            code = error.response.get("Error", {}).get("Code", "")
            if code == "TransactionCanceledException":
                reasons = common.cancellation_reasons(error)
                if reasons and reasons[0] == "ConditionalCheckFailed":
                    return False
                if any(reason in ("TransactionConflict", "ThrottlingError", "ProvisionedThroughputExceeded")
                       for reason in reasons):
                    time.sleep(min(0.05 * (2 ** attempt), 1.0))
                    continue
                raise
            if common.retryable(error):
                time.sleep(min(0.05 * (2 ** attempt), 1.0))
                continue
            raise
    raise RuntimeError("The database row stayed busy; run the command again")


def write_last_actor(client: Any, metrics_table_name: str, pk: str, sk: str, when: str, user: str,
                     limiter: Optional[RateLimiter]) -> bool:
    """Set the last upload time and user when the stored time is absent or older. Returns True when it wrote."""
    if limiter:
        limiter.acquire(1)
    try:
        client.update_item(
            TableName=metrics_table_name, Key=_key(pk, sk),
            UpdateExpression="SET #at = :t, #by = :u",
            ConditionExpression="attribute_not_exists(#at) OR #at < :t",
            ExpressionAttributeNames={"#at": UL_LAST_AT, "#by": UL_LAST_BY},
            ExpressionAttributeValues={":t": {"S": when}, ":u": {"S": user}},
        )
        return True
    except ClientError as error:
        if common.is_conditional_failure(error):
            return False
        raise


def existing_marker(client: Any, metrics_table_name: str, database_id: str, asset_id: str) -> Dict[str, Any]:
    """What the asset's counter row says (consistent read): the backfill marker (`marker` None without one) and
    the live count and last upload time, which only live counting writes while there is no marker."""
    response = client.get_item(
        TableName=metrics_table_name, Key=_key(f"A#{database_id}#{asset_id}", ASSET_SORT_KEY), ConsistentRead=True,
        ProjectionExpression="#m, #mc, #mn, #c, #at, #fa",
        ExpressionAttributeNames={"#m": MARKER, "#mc": MARKER_CUTOVER, "#mn": MARKER_COUNT, "#c": UL_COUNT,
                                  "#at": UL_LAST_AT, "#fa": UL_FIRST_AT})
    item = response.get("Item") or {}
    marker = None
    if MARKER in item:
        marker = {"at": item[MARKER].get("S"), "cutover": item.get(MARKER_CUTOVER, {}).get("S"),
                  "count": item.get(MARKER_COUNT, {}).get("N")}
    return {"marker": marker, "liveCount": int(item.get(UL_COUNT, {}).get("N", 0)),
            "liveLastAt": item.get(UL_LAST_AT, {}).get("S"), "liveFirstAt": item.get(UL_FIRST_AT, {}).get("S")}


def live_before_cutover(state: Dict[str, Any], cutover_text: str) -> bool:
    """True for an asset with no backfill marker whose live counter proves live counting started before the cutover.

    Exact when the row carries `ulFirstAt` (the first upload the live counters counted): flagged when it is before
    the cutover, whatever came after. Otherwise a heuristic that sees only part of the cases: the newest live
    upload (`lastUlAt`) is before the cutover. An asset that kept uploading after the cutover has a newest upload
    after it and is NOT flagged by the heuristic, although its earlier live uploads are counted again."""
    if state["marker"] is not None:
        return False
    first = state.get("liveFirstAt")
    if first is not None:
        return first < cutover_text
    return state["liveCount"] > 0 and state["liveLastAt"] is not None and state["liveLastAt"] < cutover_text


def process_asset(context: "Context", database_id: str, asset_id: str) -> None:
    counters = context.counters
    counters.add("assets-scanned")
    aggregate = aggregate_history(context.history_table, database_id, asset_id, context.cutover, context.limiter)
    counters.add("uploads-system-user", aggregate.system_user)
    counters.add("uploads-no-user", aggregate.no_user)
    counters.add("uploads-at-or-after-cutover", aggregate.after_cutover)
    counters.add("uploads-undated", aggregate.undated)
    if aggregate.count == 0:
        return
    counters.add("assets-with-uploads")
    counters.add("uploads-counted", aggregate.count)
    newest_text = common.format_event_time(aggregate.newest_time)
    state = existing_marker(context.client, context.metrics_name, database_id, asset_id)
    marker = state["marker"]
    if live_before_cutover(state, context.cutover_text):
        counters.add("assets-live-before-cutover")
        context.report.write(step=STEP, event="live-before-cutover", databaseId=database_id, assetId=asset_id)
        if context.apply and context.skip_flagged:
            counters.add("assets-skipped-flagged")
            return
    if marker is not None:
        counters.add("assets-already-backfilled")
        if marker["cutover"] != context.cutover_text:
            counters.add("assets-cutover-differs")
            context.report.write(step=STEP, event="cutover-differs", databaseId=database_id, assetId=asset_id,
                                 markerCutover=marker["cutover"], runCutover=context.cutover_text)
    if not context.apply:
        if marker is None:
            counters.add("assets-would-write")
            context.report.write(step=STEP, event="would-write", databaseId=database_id, assetId=asset_id,
                                 count=aggregate.count, lastUlAt=newest_text)
        return
    if marker is None:
        wrote = write_counts(context.client, context.metrics_name, database_id, asset_id, aggregate.count,
                             context.cutover_text, context.now_text, context.limiter)
        if wrote:
            counters.add("assets-written")
            context.report.write(step=STEP, event="written", databaseId=database_id, assetId=asset_id,
                                 count=aggregate.count, lastUlAt=newest_text)
        else:
            # The marker appeared between the read and the write: another run did it.
            counters.add("assets-already-backfilled")
    # The last-upload fields are repeatable and conditional, so a run stopped after the count catches up here.
    for pk, sk in ((f"A#{database_id}#{asset_id}", ASSET_SORT_KEY), (f"D#{database_id}", DATABASE_SORT_KEY)):
        if write_last_actor(context.client, context.metrics_name, pk, sk, newest_text, aggregate.newest_user,
                            context.limiter):
            counters.add("last-actor-updated")


class Context:
    def __init__(self, **values: Any) -> None:
        self.__dict__.update(values)


def database_and_asset(item: dict) -> Optional[Tuple[str, str]]:
    database_id = item.get("databaseId")
    asset_id = item.get("assetId")
    if not isinstance(database_id, str) or not isinstance(asset_id, str) or not database_id or not asset_id:
        return None
    if database_id.endswith(ARCHIVED_SUFFIX):
        database_id = database_id[:-len(ARCHIVED_SUFFIX)]
    return database_id, asset_id


def scan_live_counts(context: "Context", metrics_table: Any,
                     cutover_text: Optional[str]) -> Tuple[int, Optional[str], Optional[str]]:
    """One streamed scan of the asset counter rows that carry a live upload count and no backfill marker.
    Returns (rows that show live counting started before `cutover_text`, the earliest `ulFirstAt` seen or None, the
    earliest newest-upload time seen). A row shows it by `ulFirstAt` when it carries one (exact), else by a newest
    live upload before the cutover (a heuristic that misses an asset that uploaded again after the cutover). It reads
    only the counter table, so it costs a fraction of the backfill."""
    found = {"flagged": 0, "first": None, "newest": None}

    def page(items: list) -> None:
        for item in items:
            newest = item.get(UL_LAST_AT)
            first_at = item.get(UL_FIRST_AT)
            if MARKER in item or common.number(item, UL_COUNT) <= 0 or not isinstance(newest, str):
                continue
            if found["newest"] is None or newest < found["newest"]:
                found["newest"] = newest
            if isinstance(first_at, str) and (found["first"] is None or first_at < found["first"]):
                found["first"] = first_at
            evidence = first_at if isinstance(first_at, str) else newest
            if cutover_text is not None and evidence < cutover_text:
                found["flagged"] += 1

    common.scan_segments(
        metrics_table, context.segments, None, page, context.limiter,
        FilterExpression="sk = :a", ExpressionAttributeValues={":a": ASSET_SORT_KEY},
        ProjectionExpression="pk, #c, #at, #m, #fa",
        ExpressionAttributeNames={"#c": UL_COUNT, "#at": UL_LAST_AT, "#m": MARKER, "#fa": UL_FIRST_AT})
    return found["flagged"], found["first"], found["newest"]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Backfill the upload count and last upload of every asset from the file version history "
                    "(#3103). A dry run unless --apply is given.",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    common.add_common_arguments(parser)
    parser.add_argument("--cutover", required=False, default=None, type=common.cutover_argument,
                        help="REQUIRED (except with --find-first-live-count), no default: the time the live usage counters "
                             "went live (ISO-8601, for example 2026-12-30T08:00:00Z). Only uploads before it are "
                             "counted. When unsure choose the EARLIER time: a cutover earlier than the truth "
                             "misses the uploads in between (an undercount), a later one counts them twice.")
    parser.add_argument("--find-first-live-count", dest="find_first_live", action="store_true",
                        help="print what the live counters show about when counting started and exit: the earliest "
                             "first-upload time (only for rows that carry ulFirstAt, exact) and the earliest of each "
                             "asset's NEWEST live upload (an upper bound only: the true start can be earlier).")
    parser.add_argument("--accept-double-count-risk", dest="accept_double_count", action="store_true",
                        help="with --apply: go on although some assets show live counting started before "
                             "--cutover; their uploads between the two are counted twice. The check sees only "
                             "assets whose newest live upload (or first, with ulFirstAt) is before the cutover.")
    parser.add_argument("--skip-flagged", dest="skip_flagged", action="store_true",
                        help="with --apply: leave the assets that show live counting started before --cutover "
                             "untouched (report them; rerun with an earlier --cutover)")
    parser.add_argument("--history-table", dest="history_table", default=None,
                        help="override: the file version history table name")
    parser.add_argument("--limit", type=common.positive_int, default=None,
                        help="stop after about this many assets (a trial run; it scans in one segment). The checkpoint then "
                             "lets --resume go on: repeat --limit or give --segments 1.")
    return parser


def run(args: argparse.Namespace, session: Any = None, limiter: Optional[RateLimiter] = None) -> int:
    common.configure_logging(args.log_level)
    session = session or common.make_session(args)
    if args.cutover is None and not args.find_first_live:
        print("--cutover is required: the time the live counters went live.", file=sys.stderr)
        return common.EXIT_USAGE
    if args.cutover is not None and args.cutover > datetime.now(timezone.utc) + timedelta(minutes=5):
        print("--cutover is in the future; give the time the live counters went live.", file=sys.stderr)
        return common.EXIT_USAGE
    problem = common.check_account(session, args)
    if problem:
        print(problem, file=sys.stderr)
        return common.EXIT_USAGE
    tables = common.Tables(session, args)
    assets_name, assets_table = tables.assets()
    metrics_name, _ = tables.metrics()
    _, history_table = tables.history()
    limiter = limiter or RateLimiter(args.rate)
    counters = Counters(COUNTER_NAMES)
    report = Report(args.report_file)
    if args.find_first_live:
        probe = Context(segments=args.segments, limiter=limiter)
        _, first, newest = scan_live_counts(probe, tables.metrics()[1], None)
        print(json.dumps({"step": STEP, "earliestFirstLiveUpload": first, "earliestNewestLiveUpload": newest,
                          "note": "earliestFirstLiveUpload is exact but only present when rows carry ulFirstAt; "
                                  "earliestNewestLiveUpload is the earliest of each asset's NEWEST live upload and can "
                                  "be later than the first live count: a cutover before it is not proven safe"},
                         sort_keys=True))
        return common.EXIT_OK
    cutover_text = common.format_event_time(args.cutover)
    fingerprint = {"step": STEP, "cutover": cutover_text, "segments": 1 if args.limit is not None else args.segments, "assets": assets_name,
                   "metrics": metrics_name}
    checkpoint = common.Checkpoint(common.default_checkpoint_path(args, STEP), fingerprint, args.resume)
    context = Context(client=tables.client, history_table=history_table, metrics_name=metrics_name,
                      cutover=args.cutover, cutover_text=cutover_text, apply=args.apply, limiter=limiter,
                      counters=counters, report=report, skip_flagged=args.skip_flagged, segments=args.segments, now_text=common.format_event_time(datetime.now(timezone.utc)))
    stop = {"reached": False}

    def handle_page(items: list) -> None:
        for item in items:
            if args.limit is not None and counters.values["assets-scanned"] >= args.limit:
                stop["reached"] = True
                raise common.StopScan()
            pair = database_and_asset(item)
            if pair is None:
                continue
            try:
                process_asset(context, *pair)
            except Exception as error:
                counters.add("errors")
                logger.error("Asset %s/%s failed (%s)", pair[0], pair[1], type(error).__name__)
                report.write(step=STEP, event="error", databaseId=pair[0], assetId=pair[1],
                             error=type(error).__name__)

    flagged, first_exact, first_newest = scan_live_counts(context, tables.metrics()[1], cutover_text)
    if flagged:
        message = (f"{flagged} asset(s) show that live counting started before {cutover_text} (earliest evidence: "
                   f"{first_exact or first_newest}). Their uploads between the two would be counted twice. Other "
                   "assets that kept uploading after the cutover are not caught by this check. Choose an earlier "
                   "--cutover.")
        print(message, file=sys.stderr)
        if args.apply and not (args.accept_double_count or args.skip_flagged):
            report.close()
            print("Nothing was written. Give an earlier --cutover, or --skip-flagged to leave those assets alone, "
                  "or --accept-double-count-risk to count them anyway.", file=sys.stderr)
            return common.EXIT_USAGE
    mode = "APPLY" if args.apply else "DRY RUN (nothing is written)"
    logger.info("%s: upload backfill, cutover %s", mode, cutover_text)
    segments = fingerprint["segments"]
    try:
        common.scan_segments(assets_table, segments, checkpoint, handle_page, limiter=limiter,
                             page_size=min(args.limit, 100) if args.limit is not None else 100,
                             ProjectionExpression="databaseId, assetId")
    except common.StopScan:
        logger.info("Stopped at --limit; --resume continues from the saved position")
    report.close()
    summary = counters.snapshot()
    summary.update({"step": STEP, "mode": "apply" if args.apply else "dry-run", "cutover": cutover_text})
    print(json.dumps(summary, sort_keys=True))
    if summary["errors"]:
        return common.EXIT_ERRORS
    if not stop["reached"]:
        checkpoint.finish()
    return common.EXIT_OK


def main(argv: Optional[list] = None) -> int:
    return run(build_parser().parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
