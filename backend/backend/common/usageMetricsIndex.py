#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Usage metrics in the search indexes (#3103, slice 4): field names, values and the sync of changed rows.

The field set comes from the metric registry (`common/usageMetricsRegistry.py`), so a new metric gets its search
fields without a change here. For each metric an entity carries:

  num_um_<id>_count            the count (long)
  num_um_<id>_<extra>count     each extra counter, for example num_um_dl_filecount (long)
  date_um_<id>_last            the last time, when the metric has one (date)

`<id>` is the metric id in lower case (`dlviewer` for `dlViewer`). The last actor (`lastBy`) is never put in an
index (owner decision D5): search results could show it to callers who may not edit the asset.

The infra mapping (`infra/lib/nestedStacks/searchAndIndexing/constructs/schemaDeploy/deployschema.ts`,
`getUsageMetricsProperties`) declares the same names; `tests/common/test_usageMetricsIndex.py` fails when the two
drift. A field is written only when its row holds a value, so an asset with no activity carries none and sorts
last (`missing: _last`); a range filter treats it as zero only when the query says so.

Dates are sent as the row stores them (ISO 8601 in UTC with milliseconds and `Z`). The explicit mapping uses
`strict_date_optional_time||epoch_millis`, which accepts that form; the dynamic `date_*` template would not.
"""

from typing import Any, Dict, Iterable, List, Optional, Tuple

from common.usageMetricsRegistry import ENTITY_ASSET, ENTITY_FILE, USAGE_METRICS

FIELD_PREFIX_COUNT = "num_um_"
FIELD_PREFIX_DATE = "date_um_"
DATE_FORMAT = "strict_date_optional_time||epoch_millis"
INDEXED_ENTITIES = (ENTITY_ASSET, ENTITY_FILE)


def _metric_token(metric_id: str) -> str:
    return metric_id.lower()


def field_specs(entity: str) -> List[Tuple[str, str, str]]:
    """(field name, OpenSearch type, row attribute) for every search field of `entity`, in registry order."""
    specs: List[Tuple[str, str, str]] = []
    for metric in USAGE_METRICS:
        if not metric.carries(entity):
            continue
        token = _metric_token(metric.metric_id)
        specs.append((f"{FIELD_PREFIX_COUNT}{token}_count", "long", metric.count_attr))
        for extra in metric.extra_counters:
            if entity in extra.entities:
                specs.append((f"{FIELD_PREFIX_COUNT}{token}_{extra.name.lower()}count", "long",
                              metric.extra_attr(extra)))
        if metric.last_at_attr:
            specs.append((f"{FIELD_PREFIX_DATE}{token}_last", "date", metric.last_at_attr))
    return specs


def field_names(entity: str) -> List[str]:
    return [name for name, _, _ in field_specs(entity)]


def all_field_names() -> List[str]:
    """Every usage field of every indexed entity, without repeats."""
    return list(dict.fromkeys(name for entity in INDEXED_ENTITIES for name in field_names(entity)))


def mapping_properties(entity: str) -> Dict[str, Dict[str, Any]]:
    """The OpenSearch mapping of the usage fields of `entity` (mirrored in deployschema.ts)."""
    properties: Dict[str, Dict[str, Any]] = {}
    for name, field_type, _ in field_specs(entity):
        properties[name] = {"type": "date", "format": DATE_FORMAT} if field_type == "date" else {"type": "long"}
    return properties


def _count(value: Any) -> Optional[int]:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return None


def document_fields(row: Optional[Dict[str, Any]], entity: str) -> Dict[str, Any]:
    """The usage fields of one counter row, ready to put in a document. Absent attributes are left out; a
    redirect marker or a missing row gives no fields. Never the last actor."""
    if not row or row.get("movedTo"):
        return {}
    fields: Dict[str, Any] = {}
    for name, field_type, attribute in field_specs(entity):
        value = row.get(attribute)
        if value is None or value == "":
            continue
        if field_type == "long":
            count = _count(value)
            if count is not None:
                fields[name] = count
        else:
            fields[name] = str(value)
    return fields


def empty_fields(entity: str) -> Dict[str, Any]:
    """Every usage field of `entity` set to None: a partial update that clears them (a row that was removed)."""
    return {name: None for name in field_names(entity)}


def parse_asset_partition(pk: Any) -> Optional[Tuple[str, str]]:
    """(databaseId, assetId) of an `A#<db>#<asset>` partition key, or None. A database id holds no `#`; an asset
    id may."""
    if not isinstance(pk, str) or not pk.startswith("A#"):
        return None
    database_id, separator, asset_id = pk[2:].partition("#")
    if not separator or not database_id or not asset_id:
        return None
    return database_id, asset_id


def document_target(pk: Any, sk: Any) -> Optional[Tuple[str, str, str, Optional[str]]]:
    """Which search document a counter row belongs to: (entity, databaseId, assetId, filePath or None), or None
    for a row no document carries (database rows, and file rows keyed by a path hash, whose path is unknown)."""
    parsed = parse_asset_partition(pk)
    if parsed is None or not isinstance(sk, str):
        return None
    database_id, asset_id = parsed
    if sk == "#A":
        return ENTITY_ASSET, database_id, asset_id, None
    if sk.startswith("F#") and not sk.startswith("F#sha256:"):
        return ENTITY_FILE, database_id, asset_id, sk[2:]
    return None


def read_document_fields(entity: str, database_id: str, asset_id: str,
                         file_path: Optional[str] = None) -> Dict[str, Any]:
    """The usage fields for a document an indexer is about to write: one read of the counter row. Empty when
    usage metrics are off (`USAGE_METRICS_ENABLED`), when the row does not exist, or when the read fails: a
    failed read never blocks indexing, and the next counter change sets the fields again (the sync)."""
    from common.usageMetrics import asset_key, file_key, usage_metrics_enabled

    if not usage_metrics_enabled():
        return {}
    database_id = database_id.replace("#deleted", "")
    key = asset_key(database_id, asset_id) if entity == ENTITY_ASSET else file_key(database_id, asset_id,
                                                                                  file_path or "")
    try:
        from common.usageMetricsRead import batch_get_rows

        row = batch_get_rows([key]).get(key)
    except Exception as error:  # the indexer goes on without the fields
        from customLogging.logger import safeLogger

        safeLogger().warning(f"Usage fields not read for a search document ({type(error).__name__})")
        return {}
    return document_fields(row, entity)


def newest_images(records: Iterable[Dict[str, Any]]) -> Dict[Tuple[str, str], Optional[Dict[str, Any]]]:
    """The last image per (pk, sk) of a batch of DynamoDB stream records, in stream order; None for a key whose
    last record removed the row. Ten changes to one asset in a batch become one document update."""
    from boto3.dynamodb.types import TypeDeserializer

    deserializer = TypeDeserializer()
    latest: Dict[Tuple[str, str], Optional[Dict[str, Any]]] = {}
    for record in records:
        dynamodb = record.get("dynamodb") or {}
        keys = dynamodb.get("Keys") or {}
        try:
            pk = deserializer.deserialize(keys["pk"])
            sk = deserializer.deserialize(keys["sk"])
        except (KeyError, TypeError):
            continue
        if record.get("eventName") == "REMOVE":
            latest[(pk, sk)] = None
            continue
        image = dynamodb.get("NewImage")
        if image is None:
            continue
        latest[(pk, sk)] = {k: deserializer.deserialize(v) for k, v in image.items()}
    return latest
