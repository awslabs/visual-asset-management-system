# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Writes trajectoryFixture.json next to this file, from the real catalog code.

The column types come from the pipeline's own schema inference (``catalogInference._ros_columns`` on the
ROS 2 Humble message definitions), so they are the types a catalogued odometry, pose or tf2 topic really
has. The result rows go through the API's own cell conversion (``dataCatalogQueryResults.convert_value``),
so a time in nanoseconds above 2^53 is text, a double is a number, and a double that is not finite stays the
text Athena wrote. The path is a circle of 10 m radius driven for 100 s at 20 Hz, averaged per 100 ms bucket
the way the query's ``avg`` and ``bucket`` projections do.

Run with a Python that has the pipeline's requirements (jsonschema, pydantic v1 for the backend module):
    python generateTrajectoryFixture.py
"""
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "../../../../.."))
LAMBDA = os.path.join(ROOT, "backendPipelines/system/assetDataCatalog/lambda")
BACKEND = os.path.join(ROOT, "backend")
sys.path.insert(0, LAMBDA)

import catalogInference as ci  # noqa: E402
import ast  # noqa: E402
import re  # noqa: E402



def load_convert_value():
    """The API's own ``convert_value`` and the constants it reads, taken from the module source (the module
    imports the whole backend, which this generator does not need)."""
    path = os.path.join(BACKEND, "backend/handlers/addon/assetDataCatalog/dataCatalogQueryResults.py")
    tree = ast.parse(open(path).read())
    wanted = {"_INTEGER_TYPES", "_INTEGER_TEXT", "_FLOAT_TYPES", "_TIMESTAMP", "MAX_SAFE_INTEGER"}
    keep = []
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(target, "id", None) in wanted for target in node.targets):
            keep.append(node)
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", None) in wanted:
            keep.append(node)
        if isinstance(node, ast.FunctionDef) and node.name == "convert_value":
            keep.append(node)
    from typing import Any, Optional
    namespace = {"re": re, "Any": Any, "Optional": Optional}
    exec(compile(ast.Module(body=keep, type_ignores=[]), path, "exec"), namespace)
    return namespace["convert_value"]


convert_value = load_convert_value()
TYPES = json.load(open(os.path.join(LAMBDA, "ros2Definitions/humble.json")))["types"]
ROOTS = {
    "nav_msgs/msg/Odometry": "nav_msgs/Odometry",
    "geometry_msgs/msg/PoseStamped": "geometry_msgs/PoseStamped",
    "tf2_msgs/msg/TFMessage": "tf2_msgs/TFMessage",
}
EXTRACTOR = [
    ["relative_key", "string"],
    ["version_id", "string"],
    ["log_time_ns", "bigint"],
    ["publish_time_ns", "bigint"],
    ["sequence", "bigint"],
    ["payload_bytes", "bigint"],
]

tables = {}
for name, root in ROOTS.items():
    cols, nodes = ci._ros_columns(TYPES[name], root, "ros2msg", [c for c, _ in EXTRACTOR])
    tables[name] = EXTRACTOR + [[c, ci.render_type(n)] for c, n in zip(cols, nodes)]

START_NS = 1_766_000_000_000_000_000
BUCKET_NS = 100_000_000
RATE_HZ = 20
SECONDS = 100
RADIUS = 10.0


def sample(i):
    t = i / RATE_HZ
    angle = t * 0.2
    return (
        START_NS + int(t * 1e9),
        RADIUS * math.cos(angle),
        RADIUS * math.sin(angle),
        0.1 * t / SECONDS,
        math.sin((angle + math.pi / 2) / 2),
        math.cos((angle + math.pi / 2) / 2),
    )


buckets = {}
for i in range(RATE_HZ * SECONDS):
    t, x, y, z, qz, qw = sample(i)
    key = (t // BUCKET_NS) * BUCKET_NS
    buckets.setdefault(key, []).append((x, y, z, qz, qw))


def mean(values):
    return sum(values) / len(values)


rows = []
for key in sorted(buckets):
    group = buckets[key]
    cells = [str(key)]
    for axis in range(3):
        cells.append(repr(mean([g[axis] for g in group])))
    cells.append("0.0")  # qx
    cells.append("0.0")  # qy
    cells.append(repr(mean([g[3] for g in group])))
    cells.append(repr(mean([g[4] for g in group])))
    types = ["bigint", "double", "double", "double", "double", "double", "double", "double"]
    rows.append([convert_value(text, kind) for text, kind in zip(cells, types)])

# A bucket Athena writes NaN for (an odometry message with a NaN position) and one with a NULL cell.
nan_row = list(rows[10])
nan_row[1] = convert_value("NaN", "double")
null_row = list(rows[20])
null_row[2] = convert_value(None, "double")
rows[10], rows[20] = nan_row, null_row

out = {
    "generator": "generateTrajectoryFixture.py",
    "tables": tables,
    "startNs": str(START_NS),
    "bucketNs": BUCKET_NS,
    "pathResult": {
        "columns": [
            {"name": "bucket_start", "type": "bigint"},
            {"name": "v0_avg", "type": "double"},
            {"name": "v1_avg", "type": "double"},
            {"name": "v2_avg", "type": "double"},
            {"name": "v3_avg", "type": "double"},
            {"name": "v4_avg", "type": "double"},
            {"name": "v5_avg", "type": "double"},
            {"name": "v6_avg", "type": "double"},
        ],
        "rows": rows,
    },
    "framesResult": {
        "columns": [{"name": "frame_name", "type": "varchar"}, {"name": "frame_rows", "type": "bigint"}],
        "rows": [[convert_value("odom", "varchar"), convert_value("2000", "bigint")]],
    },
}
with open(os.path.join(HERE, "trajectoryFixture.json"), "w") as handle:
    json.dump(out, handle, indent=1)
print("rows", len(rows), "first", rows[0], "type of time", type(rows[0][0]).__name__)
