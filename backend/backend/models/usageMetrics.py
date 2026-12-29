#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Message schema of the usage metrics queue (Pydantic v1).

One queue message carries `version` and a list of events. An event names one metric (a registry id),
the entity keys it touched, the time and the acting user. The user id is a label for the last-actor
fields only: no consumer makes an access decision from it.
"""

import re
from datetime import datetime, timezone
from typing import List, Optional

from aws_lambda_powertools.utilities.parser import BaseModel
from pydantic import Field, root_validator, validator

MESSAGE_VERSION = 1

# The favorites API writes the asset's `favCount` in its own transaction and sends the database roll-up as
# one event of this metric and variant (delta +1 or -1), which the aggregator adds to the database row only.
FAVORITE_METRIC_ID = "fav"
ROLLUP_VARIANT = "databaseRollup"

# Most events one message may carry, and the most file paths one event may carry. The producer
# keeps messages far below both; the aggregator refuses larger ones as malformed.
MAX_EVENTS_PER_MESSAGE = 100
MAX_FILE_PATHS_PER_EVENT = 5000
MAX_FILE_PATH_LENGTH = 1024

ID_PATTERN = re.compile(r"^[-_a-zA-Z0-9]{3,63}$")
# An asset id is not a database id: it may hold spaces, dots, commas and apostrophes and run to 255
# characters (the same pattern every asset read path accepts, `filename_pattern` in common/validators.py,
# repeated here because this module imports nothing from `common`). The usage metrics queue refused such
# an asset's events with the database-id pattern, and they ended in the dead-letter queue.
ASSET_ID_PATTERN = re.compile(r"^(?!.*[<>:\"\/\\|?*])(?!.*[.\s]$)[\w\s.,\'-]{1,254}[^.\s]$")
METRIC_ID_PATTERN = re.compile(r"^[a-z][a-zA-Z0-9]{0,15}$")
# Every stored event time has this shape: UTC, millisecond precision, a literal Z. Equal-length
# strings of one shape sort in time order, which the conditional last-actor write relies on.
MIN_EVENT_YEAR = 2000
EVENT_TIME_FORMAT = "%Y-%m-%dT%H:%M:%S.%f"


def format_event_time(moment: datetime) -> str:
    """The canonical event time of a datetime (naive values are taken as UTC)."""
    if moment.tzinfo is not None:
        moment = moment.astimezone(timezone.utc).replace(tzinfo=None)
    return moment.strftime(EVENT_TIME_FORMAT)[:-3] + "Z"


def parse_event_time(value: str) -> str:
    """Return the canonical form of an ISO-8601 time, or raise ValueError."""
    if not isinstance(value, str) or not value or len(value) > 40:
        raise ValueError("time must be an ISO-8601 string")
    text = value[:-1] + "+00:00" if value.endswith("Z") else value
    moment = datetime.fromisoformat(text)
    # Years before 2000 are refused: they would not format to the fixed width the sort relies on, and
    # no producer's clock is that far back.
    if moment.year < MIN_EVENT_YEAR:
        raise ValueError("time is before the year 2000")
    return format_event_time(moment)


class UsageMetricEvent(BaseModel):
    eventId: str = Field(..., min_length=1, max_length=64)
    metricId: str = Field(..., min_length=1, max_length=16)
    time: str
    userId: str = Field(..., min_length=1, max_length=256)
    # Negative only for the favorites database roll-up (a removed favorite); every other metric counts up.
    delta: int = Field(1, ge=-1000000, le=1000000)
    databaseId: str
    assetId: str
    # File paths relative to the asset (at most the producer's per-action row cap), and the total
    # number of files the action delivered when it is larger than the list.
    filePaths: Optional[List[str]] = None
    fileCount: Optional[int] = Field(None, ge=0, le=100000000)
    variant: Optional[str] = Field(None, max_length=32)

    @root_validator(skip_on_failure=True)
    def _only_the_favorite_rollup_counts_down(cls, values):
        if values.get("delta", 1) < 0 and not (
                values.get("metricId") == FAVORITE_METRIC_ID and values.get("variant") == ROLLUP_VARIANT):
            raise ValueError("delta must not be negative")
        return values

    @validator("metricId")
    def _metric_id_shape(cls, value):
        if not METRIC_ID_PATTERN.match(value):
            raise ValueError("metricId is not a metric id")
        return value

    @validator("time")
    def _canonical_time(cls, value):
        return parse_event_time(value)

    @validator("databaseId")
    def _database_id_shape(cls, value):
        if not ID_PATTERN.match(value):
            raise ValueError("id is not a valid database or asset id")
        return value

    @validator("assetId")
    def _asset_id_shape(cls, value):
        if not ASSET_ID_PATTERN.fullmatch(value):
            raise ValueError("id is not a valid database or asset id")
        return value

    @validator("filePaths")
    def _file_paths(cls, value):
        if value is None:
            return value
        if len(value) > MAX_FILE_PATHS_PER_EVENT:
            raise ValueError("too many file paths")
        for path in value:
            if not isinstance(path, str) or not path or len(path) > MAX_FILE_PATH_LENGTH or "\x00" in path:
                raise ValueError("invalid file path")
        return value


class UsageMetricMessage(BaseModel):
    version: int
    events: List[UsageMetricEvent] = Field(..., min_items=1, max_items=MAX_EVENTS_PER_MESSAGE)

    @validator("version")
    def _known_version(cls, value):
        if value != MESSAGE_VERSION:
            raise ValueError("unsupported message version")
        return value


# ---------------------------------------------------------------------------
# File operation messages: the rest of a folder-wide file row update (#3103)
# ---------------------------------------------------------------------------

FILE_OP_ARCHIVE = "archive"
FILE_OP_UNARCHIVE = "unarchive"
FILE_OP_DELETE = "delete"
# A file written (created again) at a path: clears the archive flag of the row at that exact path, which
# `prefix` then carries (not a folder). Sent by the bucket sync for every created object, so every write
# path (upload, large copy, copy, move, revert, direct bucket write) is covered.
FILE_OP_REVIVE = "revive"
FILE_OPS = (FILE_OP_ARCHIVE, FILE_OP_UNARCHIVE, FILE_OP_DELETE, FILE_OP_REVIVE)
MAX_FILE_OP_PREFIX_LENGTH = 1024
MAX_FILE_OP_CURSOR_LENGTH = 1100


class UsageMetricFileOp(BaseModel):
    """What a file operation on a whole folder still has to do to the file usage rows under that folder:
    flag them archived, clear the flag, or delete them. `at` is the time of the file operation (rows
    carry the time of the newest archive or unarchive applied, so a late message never undoes a newer
    one). `cursor` is the sort key of the last row done; the next page starts after it."""
    op: str
    databaseId: str
    assetId: str
    prefix: str = Field(..., min_length=2, max_length=MAX_FILE_OP_PREFIX_LENGTH)
    at: str
    cursor: Optional[str] = Field(None, max_length=MAX_FILE_OP_CURSOR_LENGTH)

    @validator("op")
    def _known_op(cls, value):
        if value not in FILE_OPS:
            raise ValueError("unknown file operation")
        return value

    @validator("databaseId")
    def _database_id_shape(cls, value):
        if not ID_PATTERN.match(value):
            raise ValueError("id is not a valid database or asset id")
        return value

    @validator("assetId")
    def _asset_id_shape(cls, value):
        if not ASSET_ID_PATTERN.fullmatch(value):
            raise ValueError("id is not a valid database or asset id")
        return value

    @root_validator(skip_on_failure=True)
    def _prefix_shape(cls, values):
        value = values.get("prefix", "")
        if "\x00" in value or not value.startswith("/"):
            raise ValueError("prefix is not a path")
        if values.get("op") == FILE_OP_REVIVE:
            if value.endswith("/"):
                raise ValueError("a revive carries a file path")
        elif not value.endswith("/"):
            raise ValueError("prefix is not a folder path")
        return values

    @validator("at")
    def _canonical_at(cls, value):
        return parse_event_time(value)

    @validator("cursor")
    def _cursor_shape(cls, value):
        if value is not None and (not value.startswith("F#") or "\x00" in value):
            raise ValueError("cursor is not a file row key")
        return value


class UsageMetricFileOpMessage(BaseModel):
    version: int
    fileOp: UsageMetricFileOp

    @validator("version")
    def _known_version(cls, value):
        if value != MESSAGE_VERSION:
            raise ValueError("unsupported message version")
        return value


# ---------------------------------------------------------------------------
# API models (the metrics read routes)
# ---------------------------------------------------------------------------

MAX_METRICS_FILES_PAGE = 1000
DEFAULT_METRICS_FILES_PAGE = 100
MAX_PREFIX_LENGTH = 1024
MAX_STARTING_TOKEN_LENGTH = 8192


class GetAssetMetricsFilesRequestModel(BaseModel, extra="ignore"):
    """Query of GET .../metrics/files: a path prefix filter and the paging controls."""
    prefix: Optional[str] = Field(None, max_length=MAX_PREFIX_LENGTH)
    maxItems: int = Field(DEFAULT_METRICS_FILES_PAGE, ge=1, le=MAX_METRICS_FILES_PAGE)
    pageSize: Optional[int] = Field(None, ge=1, le=MAX_METRICS_FILES_PAGE)
    startingToken: Optional[str] = Field(None, max_length=MAX_STARTING_TOKEN_LENGTH)

    @validator("prefix")
    def _prefix_shape(cls, value):
        if value is not None and "\x00" in value:
            raise ValueError("invalid prefix")
        return value


class AssetMetricsResponseModel(BaseModel, extra="ignore"):
    databaseId: str
    assetId: str
    metrics: dict
    # The caller's own favorite flag (one read of the caller's own row; never another user's). None
    # means unknown: the read of that row failed, which never fails the counters.
    isFavorite: Optional[bool] = None


class AssetFileMetricsItemModel(BaseModel, extra="ignore"):
    # The asset-relative path; None for a row whose long path is stored as a hash (pathHash is then set).
    filePath: Optional[str] = None
    pathHash: Optional[str] = None
    metrics: dict


class AssetFileMetricsResponseModel(BaseModel, extra="ignore"):
    databaseId: str
    assetId: str
    Items: List[AssetFileMetricsItemModel]
    NextToken: Optional[str] = None
