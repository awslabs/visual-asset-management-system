# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The derived transforms table of a ROS transform topic (``tf2_msgs/TFMessage`` in ROS 2, ``tf/tfMessage`` in
ROS 1: ``/tf`` and ``/tf_static``).

Such a message holds a list of transforms, so its topic table has one ``transforms`` column of a list of structs,
which a query cannot read into. Schema inference adds, for each such topic, one more extract table over the same
files with ``"derive": "tfTransforms"`` and one row per transform (``TRANSFORM_COLUMNS`` plus the extractor's
columns). The topic table itself is never changed. A topic is recognised by the shape of its ``transforms`` column
(``is_transform_list``), so ROS 1 and ROS 2 definitions, MCAP, ``.bag`` and ``.db3`` sources all qualify.

Bounds: at most ``TRANSFORMS_PER_MESSAGE_LIMIT`` transforms of one message become rows; a message with more keeps
its first ones and is counted as truncated. Strings go through the extractor's string converter (length and
UTF-8 checks), as every string column does. Everything else the extractor bounds (time, memory, decoded bytes,
part sizes) applies to these rows too: each row is charged to the item's decoded-bytes budget.
"""

import math
from typing import Any, Dict, Iterator, List, Optional, Tuple

DERIVE_KEY = "derive"
DERIVE_TF = "tfTransforms"
TABLE_SUFFIX = "_transforms"
TRANSFORMS_COLUMN = "transforms"
TRANSFORMS_PER_MESSAGE_LIMIT = 256
# What one derived row costs against the item's decoded-bytes budget (twelve values of about 48 bytes each).
ROW_WEIGHT_BYTES = 12 * 48

TRANSFORM_COLUMNS: Tuple[Tuple[str, str], ...] = (
    ("topic", "string"),
    ("transform_index", "int"),
    ("header_stamp_ns", "bigint"),
    ("parent_frame_id", "string"),
    ("child_frame_id", "string"),
    ("translation_x", "double"),
    ("translation_y", "double"),
    ("translation_z", "double"),
    ("rotation_x", "double"),
    ("rotation_y", "double"),
    ("rotation_z", "double"),
    ("rotation_w", "double"),
)

_NUMERIC = ("float", "double")
_INTEGER = ("tinyint", "smallint", "int", "bigint")


def _fields(node: Any) -> Optional[Dict[str, Any]]:
    if isinstance(node, tuple) and len(node) == 2 and node[0] == "struct":
        return dict(node[1])
    return None


def _numeric_struct(node: Any, names: Tuple[str, ...]) -> bool:
    fields = _fields(node)
    return fields is not None and all(fields.get(name) in _NUMERIC for name in names)


def is_transform_list(node: Any) -> bool:
    """True for the inferred type of a ``transforms`` column of ``geometry_msgs/TransformStamped`` elements:
    a list of structs with ``header`` (``stamp`` of ``sec``/``nanosec`` and a string ``frame_id``), a string
    ``child_frame_id`` and ``transform`` (numeric ``translation`` x, y, z and ``rotation`` x, y, z, w)."""
    if not (isinstance(node, tuple) and len(node) == 2 and node[0] == "array"):
        return False
    element = _fields(node[1])
    if element is None:
        return False
    header = _fields(element.get("header"))
    transform = _fields(element.get("transform"))
    if header is None or transform is None or element.get("child_frame_id") != "string":
        return False
    stamp = _fields(header.get("stamp"))
    if stamp is None or stamp.get("sec") not in _INTEGER or stamp.get("nanosec") not in _INTEGER:
        return False
    return (header.get("frame_id") == "string"
            and _numeric_struct(transform.get("translation"), ("x", "y", "z"))
            and _numeric_struct(transform.get("rotation"), ("x", "y", "z", "w")))


def derived_table(topic_table: Dict[str, Any]) -> Dict[str, Any]:
    """The derived table declaration for a topic table (its name is set by the caller)."""
    table = {"name": "", "source": "extract", "format": topic_table["format"], "location": topic_table["location"],
             "match": list(topic_table.get("match") or []),
             "columns": [{"name": name, "type": kind} for name, kind in TRANSFORM_COLUMNS],
             "topics": list(topic_table["topics"]), "timeColumn": "log_time_ns", "timeUnit": "ns",
             DERIVE_KEY: DERIVE_TF}
    if topic_table.get("definitionsSha256"):
        table["definitionsSha256"] = topic_table["definitionsSha256"]
    return table


def raw_table_name(sanitised_topic_name: str, name_limit: int) -> str:
    """The name to ask the table-name sanitiser for: the topic table's name with the suffix, cut so the suffix
    always fits."""
    return sanitised_topic_name[:name_limit - len(TABLE_SUFFIX)] + TABLE_SUFFIX


def is_derived(table: Dict[str, Any]) -> bool:
    return table.get(DERIVE_KEY) == DERIVE_TF


def _integer(value: Any) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _number(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _stamp_ns(header: Any) -> Optional[int]:
    stamp = header.get("stamp") if isinstance(header, dict) else None
    if not isinstance(stamp, dict):
        return None
    seconds, nanos = _integer(stamp.get("sec")), _integer(stamp.get("nanosec"))
    if seconds is None or nanos is None:
        return None
    value = seconds * 1_000_000_000 + nanos
    return value if -2 ** 63 <= value < 2 ** 63 else None


def _xyz(node: Any, names: Tuple[str, ...]) -> List[Optional[float]]:
    if not isinstance(node, dict):
        return [None] * len(names)
    return [_number(node.get(name)) for name in names]


def transform_rows(row: Dict[str, Any], topic: str) -> Tuple[Iterator[Dict[str, Any]], bool]:
    """The derived rows of one decoded message row (``row`` as the extractor's decoder returns it, envelope
    columns included) and whether its transforms were cut at ``TRANSFORMS_PER_MESSAGE_LIMIT``. A message whose
    payload did not decode (no ``transforms`` list) gives no row."""
    transforms = row.get(TRANSFORMS_COLUMN)
    if not isinstance(transforms, list):
        return iter(()), False
    truncated = len(transforms) > TRANSFORMS_PER_MESSAGE_LIMIT
    kept = transforms[:TRANSFORMS_PER_MESSAGE_LIMIT]
    envelope = {name: row.get(name) for name in ("log_time_ns", "publish_time_ns", "sequence")}

    def rows() -> Iterator[Dict[str, Any]]:
        for index, item in enumerate(kept):
            if not isinstance(item, dict):
                continue
            header = item.get("header")
            transform = item.get("transform") if isinstance(item.get("transform"), dict) else {}
            tx, ty, tz = _xyz(transform.get("translation"), ("x", "y", "z"))
            rx, ry, rz, rw = _xyz(transform.get("rotation"), ("x", "y", "z", "w"))
            yield dict(envelope, topic=topic, transform_index=index, header_stamp_ns=_stamp_ns(header),
                       parent_frame_id=header.get("frame_id") if isinstance(header, dict) else None,
                       child_frame_id=item.get("child_frame_id"), translation_x=tx, translation_y=ty,
                       translation_z=tz, rotation_x=rx, rotation_y=ry, rotation_z=rz, rotation_w=rw)
    return rows(), truncated
