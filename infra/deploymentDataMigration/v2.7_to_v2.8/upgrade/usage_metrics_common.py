# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""
Shared pieces of the v2.7 to v2.8 usage metrics tools (#3103): the upload backfill
(``usage_upload_backfill.py``) and the reconcile tool (``usage_metrics_reconcile.py``).

Everything here runs on the operator's machine without the backend. The names it shares with the backend
(table keys, attribute names, index names) are mirrored as constants below and pinned to the backend by
backend/tests/common/test_usage_metrics_migration_tools.py, so a rename in the backend fails a test instead of
silently making a tool read the wrong attribute.

Conventions of both tools (see the README next to this file):

-   a dry run is the default; ``--apply`` writes, and needs ``--confirm-account <12-digit id>`` that matches the
    credentials in use;
-   every write is conditional or an ADD of a delta computed against a fresh read, so a second run changes nothing
    and a live system's own counters are never overwritten;
-   scans are streamed page by page in parallel segments with a rate limit; memory does not grow with the table;
-   progress is saved after every page in a checkpoint file and ``--resume`` continues from it;
-   resource names come from the deployment's SSM parameters (``tools/ssm_resource_lookup.py``); an explicit
    ``--<name>-table`` argument overrides one;
-   logs carry counts and ids of assets and databases, never a user id or a file path.
"""

import argparse
import hashlib
import json
import logging
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Set, Tuple

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, "..", "..", "tools"))
from ssm_resource_lookup import ResourceParamKeys, SsmResourceLookup  # noqa: E402

logger = logging.getLogger("usage_metrics_tools")

# ---------------------------------------------------------------------------
# Names mirrored from the backend (pinned by the backend test named above)
# ---------------------------------------------------------------------------

# UsageMetricsStorageTable: pk / sk. backend/common/usageMetrics.py (asset_key, database_key, file_key).
ASSET_SORT_KEY = "#A"
DATABASE_SORT_KEY = "#D"
FILE_SORT_PREFIX = "F#"
ASSET_PARTITION_PREFIX = "A#"
DATABASE_PARTITION_PREFIX = "D#"

# Counter attributes (backend/common/usageMetricsRegistry.py: `<id>Count`, `<id><Name>Count`, last-actor pairs).
UL_COUNT, UL_LAST_AT, UL_LAST_BY = "ulCount", "lastUlAt", "lastUlBy"
# The time of the first upload the live counters counted on an asset, set once. Not written by this release's
# live writer yet (follow-up for slice 2b); the backfill uses it when an asset row carries it.
UL_FIRST_AT = "ulFirstAt"
WF_COUNT, WF_LAST_AT = "wfCount", "lastWfAt"
FAV_COUNT = "favCount"
# Every counter and last-actor attribute of the counter table (backend/common/usageMetricsRegistry.py
# all_attribute_names()) and the upload backfill marker. A conditional delete names each one.
ALL_COUNTER_ATTRIBUTES = (
    "dlCount", "dlFileCount", "lastDlAt", "lastDlBy", "dlViewerCount", "dlViewerFileCount", "lastDlViewerAt",
    "lastDlViewerBy", "ulCount", "lastUlAt", "lastUlBy", "wfCount", "lastWfAt", "favCount",
    "ulBackfillAt", "ulBackfillCutover", "ulBackfillCount", "ulFirstAt",
)
DOWNLOAD_COUNTERS = ("dlCount", "dlFileCount", "dlViewerCount", "dlViewerFileCount")
# (count attribute, last-at attribute, last-by attribute or None) of the metrics whose roll-up the tool recomputes.
ROLLUP_METRICS = {
    "ul": ((UL_COUNT,), UL_LAST_AT, UL_LAST_BY),
    "wf": ((WF_COUNT,), WF_LAST_AT, None),
    "fav": ((FAV_COUNT,), None, None),
}

# UserFavoritesStorageTable (backend/common/favorites.py).
FAV_TABLE_PK, FAV_TABLE_SK = "userId", "fav"
FAV_ASSET_PREFIX = "A#"
FAV_FILE_PREFIX = "F#"  # reserved for file favorites; nothing writes it yet
FAV_COUNTER_SORT_KEY = "#META"
FAV_COUNTER_ATTRIBUTE = "favTotal"
FAV_INDEX_NAME = "FavoritesByEntityIndex"
FAV_INDEX_PK = "scopeKey"  # `<databaseId>#<assetId>`

# AssetFileVersionHistoryStorageTable (infra/lib/nestedStacks/storage/storageBuilder-nestedStack.ts).
HISTORY_BY_ASSET_INDEX = "DatabaseIdAssetIdIndex"
HISTORY_BY_ASSET_PK = "databaseId:assetId"
HISTORY_CHANGE_SOURCE_UPLOAD = "upload"  # backend/common/s3MetadataKeys.py VAMS_CHANGE_SOURCE_UPLOAD
SYSTEM_USER_ID = "SYSTEM_USER"  # backend/common/constants.py

# Archiving an asset or deleting a database moves its row under `<databaseId>#deleted`.
ARCHIVED_SUFFIX = "#deleted"

BATCH_GET_LIMIT = 100
TRANSACTION_RETRIES = 6

EXIT_OK = 0
EXIT_ERRORS = 1
EXIT_USAGE = 2


# ---------------------------------------------------------------------------
# Time
# ---------------------------------------------------------------------------

def parse_time(value: Any) -> Optional[datetime]:
    """An ISO-8601 time as an aware UTC datetime, or None when it cannot be read. A value without a zone is UTC."""
    if not isinstance(value, str) or not value:
        return None
    text = value.strip()
    if text.endswith("Z") or text.endswith("z"):
        text = text[:-1] + "+00:00"
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def format_event_time(moment: datetime) -> str:
    """The form the backend stores in a `last*At` attribute (backend/models/usageMetrics.py): UTC, milliseconds, Z.
    Equal-length strings of this shape sort in time order, which the conditional last-actor writes rely on."""
    moment = moment.astimezone(timezone.utc).replace(tzinfo=None)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def cutover_argument(value: str) -> datetime:
    moment = parse_time(value)
    if moment is None:
        raise argparse.ArgumentTypeError(f"expected an ISO-8601 time such as 2026-12-30T08:00:00Z, not {value!r}")
    return moment


def positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected a whole number of at least 1, not {value!r}")
    if number < 1:
        raise argparse.ArgumentTypeError(f"expected a whole number of at least 1, not {number}")
    return number


def positive_float(value: str) -> float:
    try:
        number = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected a number above 0, not {value!r}")
    if number <= 0:
        raise argparse.ArgumentTypeError(f"expected a number above 0, not {number}")
    return number


def user_label(user_id: str) -> str:
    """A short stable label for a user in a report: the first 10 hex digits of the id's SHA-256. A report names
    no user id."""
    return hashlib.sha256(str(user_id).encode("utf-8")).hexdigest()[:10]


# ---------------------------------------------------------------------------
# Rate limit
# ---------------------------------------------------------------------------

class RateLimiter:
    """A steady limit of `rate` units per second shared by every thread of a run. `acquire(n)` returns once
    the n units are allowed. The clock and the sleep are parameters so a test runs without waiting."""

    def __init__(self, rate: float, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        if rate <= 0:
            raise ValueError("rate must be above 0")
        self.rate = float(rate)
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._next = clock()
        self.waited = 0.0
        self.acquired = 0

    def acquire(self, units: float = 1) -> None:
        with self._lock:
            now = self._clock()
            start = max(self._next, now)
            self._next = start + units / self.rate
            delay = start - now
            self.acquired += units
        if delay > 0:
            self.waited += delay
            self._sleep(delay)


# ---------------------------------------------------------------------------
# Checkpoint
# ---------------------------------------------------------------------------

class Checkpoint:
    """Scan positions saved after every page: {"fingerprint": ..., "segments": {"0": {"key": ..., "done": bool}}}.
    A checkpoint of another run configuration (the fingerprint differs) is refused, because its positions would
    skip pages of this one. The file is replaced atomically."""

    def __init__(self, path: str, fingerprint: Dict[str, Any], resume: bool):
        self.path = path
        self.fingerprint = fingerprint
        self._lock = threading.Lock()
        self.segments: Dict[str, Dict[str, Any]] = {}
        self.extra: Dict[str, Any] = {}
        if resume and os.path.exists(path):
            with open(path, "r", encoding="utf-8") as handle:
                saved = json.load(handle)
            if saved.get("fingerprint") != fingerprint:
                raise SystemExit(
                    f"The checkpoint {path} was written by a run with other arguments; delete it to start over, "
                    "or repeat the arguments of the run it belongs to.")
            self.segments = saved.get("segments", {})
            self.extra = saved.get("extra", {})
        elif not resume and os.path.exists(path):
            os.remove(path)

    def position(self, segment: int) -> Tuple[Optional[Dict[str, Any]], bool]:
        entry = self.segments.get(str(segment), {})
        return entry.get("key"), bool(entry.get("done"))

    def save(self, segment: int, key: Optional[Dict[str, Any]], done: bool) -> None:
        with self._lock:
            self.segments[str(segment)] = {"key": key, "done": done}
            self._write()

    def set_extra(self, name: str, value: Any) -> None:
        with self._lock:
            self.extra[name] = value
            self._write()

    def _write(self) -> None:
        temporary = f"{self.path}.tmp"
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump({"fingerprint": self.fingerprint, "segments": self.segments, "extra": self.extra}, handle)
        os.replace(temporary, self.path)

    def finish(self) -> None:
        """A finished run leaves no checkpoint: a later run starts from the beginning."""
        with self._lock:
            if os.path.exists(self.path):
                os.remove(self.path)


class Counters:
    """Thread-safe named counters."""

    def __init__(self, names: Iterable[str] = ()):
        self._lock = threading.Lock()
        self.values: Dict[str, int] = {name: 0 for name in names}

    def add(self, name: str, amount: int = 1) -> None:
        with self._lock:
            self.values[name] = self.values.get(name, 0) + amount

    def snapshot(self) -> Dict[str, int]:
        with self._lock:
            return dict(self.values)


class Report:
    """One JSON object per line. Thread-safe. `path` None keeps nothing (a run without --report-file)."""

    def __init__(self, path: Optional[str]):
        self.path = path
        self._lock = threading.Lock()
        self._handle = open(path, "a", encoding="utf-8") if path else None

    def write(self, **fields: Any) -> None:
        if not self._handle:
            return
        with self._lock:
            self._handle.write(json.dumps(fields, sort_keys=True) + "\n")
            self._handle.flush()

    def close(self) -> None:
        if self._handle:
            self._handle.close()
            self._handle = None


# ---------------------------------------------------------------------------
# Scanning
# ---------------------------------------------------------------------------

class StopScan(Exception):
    """Raised by a page handler to end a scan early (a --limit run). The page being handled is not saved as done."""


def scan_segments(table: Any, segments: int, checkpoint: Optional[Checkpoint], handle_page: Callable[[List[dict]], None],
                  limiter: Optional[RateLimiter] = None, page_size: int = 100,
                  on_segment_end: Optional[Callable[[], None]] = None, **scan_kwargs: Any) -> None:
    """Scan a table in `segments` parallel segments, `handle_page(items)` once per page (a page is at most
    `page_size` items). Memory holds one page per segment. The position of a segment is saved after its page
    was handled, so a stopped run repeats at most one page per segment, which every handler tolerates
    (all writes are idempotent). A page handler that raises stops the scan with that error.
    `on_segment_end()` runs in the segment's own thread when the segment has no page left (a handler that keeps
    per-thread state across pages flushes it there)."""
    def run(segment: int) -> None:
        start_key, done = (checkpoint.position(segment) if checkpoint else (None, False))
        if done:
            return
        scan_one(segment, start_key)
        if on_segment_end:
            on_segment_end()

    def scan_one(segment: int, start_key: Optional[Dict[str, Any]]) -> None:
        kwargs = dict(scan_kwargs)
        kwargs["Limit"] = page_size
        if segments > 1:
            kwargs["Segment"] = segment
            kwargs["TotalSegments"] = segments
        if start_key:
            kwargs["ExclusiveStartKey"] = start_key
        while True:
            if limiter:
                limiter.acquire(1)
            response = table.scan(**kwargs)
            items = response.get("Items", [])
            if items:
                handle_page(items)
            last = response.get("LastEvaluatedKey")
            if checkpoint:
                checkpoint.save(segment, last, done=last is None)
            if not last:
                return
            kwargs["ExclusiveStartKey"] = last

    if segments == 1:
        run(0)
        return
    with ThreadPoolExecutor(max_workers=segments) as pool:
        for future in [pool.submit(run, index) for index in range(segments)]:
            future.result()


def query_all(table: Any, **kwargs: Any) -> Iterator[dict]:
    """Stream a query's items page by page."""
    while True:
        response = table.query(**kwargs)
        for item in response.get("Items", []):
            yield item
        last = response.get("LastEvaluatedKey")
        if not last:
            return
        kwargs["ExclusiveStartKey"] = last


def query_count(table: Any, **kwargs: Any) -> int:
    """The number of items a query matches (Select=COUNT, every page)."""
    kwargs["Select"] = "COUNT"
    total = 0
    while True:
        response = table.query(**kwargs)
        total += response.get("Count", 0)
        last = response.get("LastEvaluatedKey")
        if not last:
            return total
        kwargs["ExclusiveStartKey"] = last


def retryable(error: ClientError) -> bool:
    code = error.response.get("Error", {}).get("Code", "")
    return code in ("TransactionConflict", "ProvisionedThroughputExceededException", "ThrottlingException",
                    "RequestLimitExceeded", "TransactionInProgressException", "InternalServerError")


def cancellation_reasons(error: ClientError) -> List[str]:
    return [reason.get("Code", "") for reason in (error.response.get("CancellationReasons") or [])]


def is_conditional_failure(error: ClientError) -> bool:
    return error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException"


# ---------------------------------------------------------------------------
# Existence of assets and databases
# ---------------------------------------------------------------------------

class AssetExistence:
    """Answers whether an asset still exists, live or archived (rev 3 section 7: an archived asset keeps its
    counters and favorites; only a permanently deleted one loses them). One BatchGetItem per 50 assets reads the
    live row (`databaseId`, `assetId`) and the archived row (`<databaseId>#deleted`, `assetId`). A bounded cache
    holds recent answers; an answer is only trusted for the page it was read for (callers re-check just before a
    delete)."""

    def __init__(self, asset_table_name: str, client: Any, limiter: Optional[RateLimiter] = None,
                 cache_size: int = 50000):
        self.table_name = asset_table_name
        self.client = client
        self.limiter = limiter
        self.cache_size = cache_size
        self._cache: Dict[Tuple[str, str], bool] = {}
        self._lock = threading.Lock()

    def _remember(self, key: Tuple[str, str], value: bool) -> None:
        with self._lock:
            if len(self._cache) >= self.cache_size:
                self._cache.clear()
            self._cache[key] = value

    def check(self, pairs: Iterable[Tuple[str, str]], use_cache: bool = True) -> Dict[Tuple[str, str], bool]:
        wanted = list(dict.fromkeys(pairs))
        result: Dict[Tuple[str, str], bool] = {}
        missing: List[Tuple[str, str]] = []
        for pair in wanted:
            cached = self._cache.get(pair) if use_cache else None
            if cached is None:
                missing.append(pair)
            else:
                result[pair] = cached
        for start in range(0, len(missing), BATCH_GET_LIMIT // 2):
            chunk = missing[start:start + BATCH_GET_LIMIT // 2]
            keys: List[dict] = []
            for database_id, asset_id in chunk:
                keys.append({"databaseId": {"S": database_id}, "assetId": {"S": asset_id}})
                keys.append({"databaseId": {"S": database_id + ARCHIVED_SUFFIX}, "assetId": {"S": asset_id}})
            found: Set[Tuple[str, str]] = set()
            request = {self.table_name: {"Keys": keys, "ProjectionExpression": "databaseId, assetId"}}
            attempts = 0
            while request:
                if self.limiter:
                    self.limiter.acquire(1)
                response = self.client.batch_get_item(RequestItems=request)
                for row in response.get("Responses", {}).get(self.table_name, []):
                    database_id = row["databaseId"]["S"]
                    if database_id.endswith(ARCHIVED_SUFFIX):
                        database_id = database_id[:-len(ARCHIVED_SUFFIX)]
                    found.add((database_id, row["assetId"]["S"]))
                request = response.get("UnprocessedKeys") or {}
                if request:
                    attempts += 1
                    if attempts > 8:
                        raise RuntimeError("The asset table kept returning unprocessed keys")
                    time.sleep(min(0.05 * (2 ** attempts), 2))
            for pair in chunk:
                exists = pair in found
                result[pair] = exists
                self._remember(pair, exists)
        return result


# ---------------------------------------------------------------------------
# Command line and resources
# ---------------------------------------------------------------------------

def add_common_arguments(parser: argparse.ArgumentParser) -> None:
    group = parser.add_argument_group("deployment")
    group.add_argument("--resource-prefix", dest="resource_prefix", default=None,
                       help="SSM resource-name prefix, the core stack output ResourceNamesSSMParamPrefixOutput "
                            "(/{configName}-{baseStackName}-{region}/resourceNames). Required unless every table "
                            "the command needs is named with its --*-table argument.")
    group.add_argument("--profile", default=None, help="AWS profile name")
    group.add_argument("--region", default=None, help="AWS region of the deployment")
    group.add_argument("--assets-table", default=None, help="override: the asset table name")
    group.add_argument("--metrics-table", default=None, help="override: the usage metrics table name")
    run = parser.add_argument_group("run")
    run.add_argument("--apply", action="store_true",
                     help="write the changes. Without it the command is a dry run: it reads, reports what it would "
                          "change and writes nothing.")
    run.add_argument("--confirm-account", dest="confirm_account", default=None,
                     help="with --apply: the 12-digit account id the credentials must belong to")
    run.add_argument("--segments", type=positive_int, default=4, help="parallel scan segments (default 4)")
    run.add_argument("--max-requests-per-second", dest="rate", type=positive_float, default=50.0,
                     help="steady limit of DynamoDB requests per second across all segments (default 50)")
    run.add_argument("--checkpoint-file", dest="checkpoint_file", default=None,
                     help="where the scan position is saved after every page (default: a file named after the "
                          "command in the working directory)")
    run.add_argument("--resume", action="store_true", help="continue from the checkpoint file")
    run.add_argument("--report-file", dest="report_file", default=None,
                     help="write one JSON line per finding to this file (asset and database ids only, no user ids "
                          "or file paths)")
    run.add_argument("--log-level", choices=["DEBUG", "INFO", "WARNING", "ERROR"], default="INFO")


def configure_logging(level: str) -> None:
    logging.basicConfig(level=getattr(logging, level), format="%(asctime)s %(levelname)s %(message)s")
    # botocore logs request bodies at DEBUG; the tools never ask for that.
    logging.getLogger("botocore").setLevel(logging.WARNING)
    logging.getLogger("boto3").setLevel(logging.WARNING)


def make_session(args: argparse.Namespace) -> boto3.Session:
    kwargs: Dict[str, Any] = {}
    if args.profile:
        kwargs["profile_name"] = args.profile
    if args.region:
        kwargs["region_name"] = args.region
    return boto3.Session(**kwargs)


def check_account(session: boto3.Session, args: argparse.Namespace) -> Optional[str]:
    """For --apply: the credentials' account must equal --confirm-account. Returns an error text or None."""
    if not args.apply:
        return None
    if not args.confirm_account or not (len(args.confirm_account) == 12 and args.confirm_account.isdigit()):
        return "--apply needs --confirm-account with the 12-digit id of the account you mean to change."
    account = session.client("sts").get_caller_identity()["Account"]
    if account != args.confirm_account:
        return "The credentials belong to another account than --confirm-account; nothing was changed."
    return None


class Tables:
    """Resolves and holds the table handles a command needs. A name comes from its override argument, else from
    the deployment's SSM parameters."""

    def __init__(self, session: boto3.Session, args: argparse.Namespace):
        self.session = session
        self.args = args
        self._lookup: Optional[SsmResourceLookup] = None
        self.client = session.client("dynamodb", config=Config(retries={"max_attempts": 8, "mode": "adaptive"}))
        self.resource = session.resource("dynamodb", config=Config(retries={"max_attempts": 8, "mode": "adaptive"}))

    def name(self, override: Optional[str], key: str) -> str:
        if override:
            return override
        if not self.args.resource_prefix:
            raise SystemExit(f"Name the deployment with --resource-prefix, or name this table with its override "
                             f"argument (needed: {key}).")
        if self._lookup is None:
            self._lookup = SsmResourceLookup(self.args.resource_prefix, self.args.profile, self.args.region)
        return self._lookup.resolve(key)

    def table(self, override: Optional[str], key: str) -> Tuple[str, Any]:
        table_name = self.name(override, key)
        return table_name, self.resource.Table(table_name)

    def assets(self) -> Tuple[str, Any]:
        return self.table(getattr(self.args, "assets_table", None), ResourceParamKeys.ASSET_STORAGE_TABLE)

    def metrics(self) -> Tuple[str, Any]:
        return self.table(getattr(self.args, "metrics_table", None), ResourceParamKeys.USAGE_METRICS_STORAGE_TABLE)

    def favorites(self) -> Tuple[str, Any]:
        return self.table(getattr(self.args, "favorites_table", None), ResourceParamKeys.USER_FAVORITES_STORAGE_TABLE)

    def databases(self) -> Tuple[str, Any]:
        return self.table(getattr(self.args, "databases_table", None), ResourceParamKeys.DATABASE_STORAGE_TABLE)

    def history(self) -> Tuple[str, Any]:
        return self.table(getattr(self.args, "history_table", None),
                          ResourceParamKeys.ASSET_FILE_VERSION_HISTORY_STORAGE_TABLE)


def default_checkpoint_path(args: argparse.Namespace, name: str) -> str:
    return args.checkpoint_file or f"{name}-checkpoint.json"


def asset_scope(database_id: str, asset_id: str) -> str:
    return f"{database_id}#{asset_id}"


def split_asset_partition(pk: str) -> Optional[Tuple[str, str]]:
    """(databaseId, assetId) of an `A#<databaseId>#<assetId>` partition key, or None."""
    if not isinstance(pk, str) or not pk.startswith(ASSET_PARTITION_PREFIX):
        return None
    parts = pk[len(ASSET_PARTITION_PREFIX):].split("#")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        return None
    return parts[0], parts[1]


def number(item: dict, attribute: str) -> int:
    """A stored count as an int; absent or unreadable is 0."""
    value = item.get(attribute)
    try:
        return int(value) if value is not None else 0
    except (TypeError, ValueError):
        return 0
