#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The usage metric registry: the one list of metrics the usage counters carry.

Each metric has a short id (lower camel case, letters and digits). For a metric with id `<id>` the
usage metrics table holds, on each entity that carries it:

  - `<id>Count`           (number, ADD)
  - `last<Id>At`          (ISO-8601 UTC string; metrics with a last time)
  - `last<Id>By`          (user id string; metrics with a last actor, shown only to editors)
  - `<id><Name>Count`     (a second number some metrics keep, for example `dlFileCount`)

No table key depends on a metric id, so a new metric adds attributes only. The aggregator, the
metrics API serializer, the search mapping builder and the web column list read this registry and
hard-code no metric. `usageMetricsRegistry.json` (next to the CDK constants, `infra/common/`) is the
checked-in export of `export_registry()` that the CDK side and the web read; a backend test fails when
the file and this module disagree.

Entities:
  - `file`      row pk `A#<databaseId>#<assetId>`, sk `F#<filePath>`
  - `asset`     row pk `A#<databaseId>#<assetId>`, sk `#A`
  - `database`  row pk `D#<databaseId>`,           sk `#D`
"""

import re
from typing import Dict, List, NamedTuple, Optional, Tuple

ENTITY_FILE = "file"
ENTITY_ASSET = "asset"
ENTITY_DATABASE = "database"
ENTITIES = (ENTITY_FILE, ENTITY_ASSET, ENTITY_DATABASE)

# Producer names: who writes the metric. `queue` metrics arrive as events on the usage metrics queue
# and are summed by the aggregator. `direct` metrics are written by their own API in one
# transaction (favorites), never through the queue.
PRODUCER_QUEUE = "queue"
PRODUCER_DIRECT = "direct"

_METRIC_ID_PATTERN = re.compile(r"^[a-z][a-zA-Z0-9]{0,15}$")
_EXTRA_NAME_PATTERN = re.compile(r"^[A-Z][a-zA-Z0-9]{0,15}$")


class ExtraCounter(NamedTuple):
    """A second number a metric keeps, named `<id><name>Count`, on the listed entities.

    `source` says what the aggregator adds: `files` is the number of files an event delivered
    (the length of its file list, or its explicit file count)."""

    name: str
    entities: Tuple[str, ...]
    source: str


class MetricSpec(NamedTuple):
    metric_id: str
    label: str
    entities: Tuple[str, ...]
    producer: str
    has_last_at: bool
    has_last_by: bool
    # Counter on file rows: +1 per file path an event names (downloads), absent for asset-level metrics.
    file_rows: bool
    extra_counters: Tuple[ExtraCounter, ...] = ()
    # Keep `<id>FirstAt` on asset and database rows (written once, never overwritten). It is not in
    # `all_attribute_names()` or the export: only the aggregator and the migration tools read it.
    has_first_at: bool = False

    @property
    def first_at_attr(self) -> Optional[str]:
        return f"{self.metric_id}FirstAt" if self.has_first_at else None

    @property
    def count_attr(self) -> str:
        return f"{self.metric_id}Count"

    @property
    def last_at_attr(self) -> Optional[str]:
        return f"last{self.metric_id[0].upper()}{self.metric_id[1:]}At" if self.has_last_at else None

    @property
    def last_by_attr(self) -> Optional[str]:
        return f"last{self.metric_id[0].upper()}{self.metric_id[1:]}By" if self.has_last_by else None

    def extra_attr(self, extra: ExtraCounter) -> str:
        return f"{self.metric_id}{extra.name}Count"

    def carries(self, entity: str) -> bool:
        return entity in self.entities

    @property
    def search_count_field(self) -> str:
        return f"num_{_snake(self.metric_id)}_count"

    @property
    def search_last_at_field(self) -> Optional[str]:
        return f"date_last_{_snake(self.metric_id)}" if self.has_last_at else None


def _snake(metric_id: str) -> str:
    return re.sub(r"(?<!^)([A-Z])", r"_\1", metric_id).lower()


FILES_SOURCE = "files"

# The metrics of this feature. Future ids (view, share, comment, version, preview, export, link) are
# reserved by name only; nothing in this module or its consumers is built for them.
USAGE_METRICS: Tuple[MetricSpec, ...] = (
    # Download actions. File rows count deliveries of that file, asset and database rows count
    # actions, `dlFileCount` on asset and database counts the files delivered.
    MetricSpec(
        "dl", "Downloads", (ENTITY_FILE, ENTITY_ASSET, ENTITY_DATABASE), PRODUCER_QUEUE,
        has_last_at=True, has_last_by=True, file_rows=True,
        extra_counters=(ExtraCounter("File", (ENTITY_ASSET, ENTITY_DATABASE), FILES_SOURCE),),
    ),
    # Downloads made by the web viewers, deduped per user, file and window by the producer. The asset
    # and database count is a session count; `dlViewerFileCount` counts deduped file deliveries.
    MetricSpec(
        "dlViewer", "Viewer downloads", (ENTITY_FILE, ENTITY_ASSET, ENTITY_DATABASE), PRODUCER_QUEUE,
        has_last_at=True, has_last_by=True, file_rows=True,
        extra_counters=(ExtraCounter("File", (ENTITY_ASSET, ENTITY_DATABASE), FILES_SOURCE),),
    ),
    # Completed user uploads (file versions written by a person, never by a workflow).
    MetricSpec(
        "ul", "Uploads", (ENTITY_ASSET, ENTITY_DATABASE), PRODUCER_QUEUE,
        has_last_at=True, has_last_by=True, file_rows=False, has_first_at=True,
    ),
    # Workflow runs launched by a user or a trigger (never a system pipeline).
    MetricSpec(
        "wf", "Workflow runs", (ENTITY_ASSET, ENTITY_DATABASE), PRODUCER_QUEUE,
        has_last_at=True, has_last_by=False, file_rows=False,
    ),
    # Users who favorited an asset (database: sum over its assets). Written by the favorites API in
    # its own transaction, so it never travels on the queue.
    MetricSpec(
        "fav", "Favorites", (ENTITY_ASSET, ENTITY_DATABASE), PRODUCER_DIRECT,
        has_last_at=False, has_last_by=False, file_rows=False,
    ),
)

_BY_ID: Dict[str, MetricSpec] = {m.metric_id: m for m in USAGE_METRICS}


def _validate_registry() -> None:
    seen_attrs = set()
    for metric in USAGE_METRICS:
        if not _METRIC_ID_PATTERN.match(metric.metric_id):
            raise ValueError(f"Invalid usage metric id: {metric.metric_id}")
        if metric.has_last_by and not metric.has_last_at:
            raise ValueError(f"Usage metric {metric.metric_id} has a last actor without a last time")
        if metric.file_rows and not metric.carries(ENTITY_FILE):
            raise ValueError(f"Usage metric {metric.metric_id} counts file rows but has no file entity")
        for entity in metric.entities:
            if entity not in ENTITIES:
                raise ValueError(f"Usage metric {metric.metric_id} names unknown entity {entity}")
        attrs = [metric.count_attr, metric.last_at_attr, metric.last_by_attr]
        for extra in metric.extra_counters:
            if not _EXTRA_NAME_PATTERN.match(extra.name):
                raise ValueError(f"Invalid extra counter name: {extra.name}")
            attrs.append(metric.extra_attr(extra))
        for attr in attrs:
            if attr is None:
                continue
            if attr in seen_attrs:
                raise ValueError(f"Usage metric attribute {attr} is defined twice")
            seen_attrs.add(attr)


_validate_registry()


def get_metric(metric_id: str) -> Optional[MetricSpec]:
    """The registry entry for an id, or None for an unknown id."""
    return _BY_ID.get(metric_id) if isinstance(metric_id, str) else None


def queued_metrics() -> List[MetricSpec]:
    """The metrics whose events travel on the usage metrics queue."""
    return [m for m in USAGE_METRICS if m.producer == PRODUCER_QUEUE]


def all_attribute_names() -> List[str]:
    """Every counter and last-* attribute name the registry defines, in registry order."""
    names: List[str] = []
    for metric in USAGE_METRICS:
        names.append(metric.count_attr)
        for extra in metric.extra_counters:
            names.append(metric.extra_attr(extra))
        if metric.last_at_attr:
            names.append(metric.last_at_attr)
        if metric.last_by_attr:
            names.append(metric.last_by_attr)
    return names


def export_registry() -> dict:
    """The registry as plain JSON data. The checked-in `infra/common/usageMetricsRegistry.json` holds
    this value (formatted with Prettier, so a test compares it as data); the CDK constants and the web
    column list read that file."""
    metrics = []
    for metric in USAGE_METRICS:
        entry = {
            "id": metric.metric_id,
            "label": metric.label,
            "entities": list(metric.entities),
            "producer": metric.producer,
            "countAttribute": metric.count_attr,
            "lastAtAttribute": metric.last_at_attr,
            "lastByAttribute": metric.last_by_attr,
            "fileRows": metric.file_rows,
            "extraCounters": [
                {
                    "name": extra.name,
                    "attribute": metric.extra_attr(extra),
                    "entities": list(extra.entities),
                    "source": extra.source,
                }
                for extra in metric.extra_counters
            ],
            "searchCountField": metric.search_count_field,
            "searchLastAtField": metric.search_last_at_field,
        }
        metrics.append(entry)
    return {"version": 1, "metrics": metrics}
