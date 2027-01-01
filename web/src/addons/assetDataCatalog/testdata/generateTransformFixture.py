# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Writes transformFixture.json next to this file from a bag run through the real catalog pipeline.

A generated MCAP bag with a ``/tf`` topic (``odom -> base_link`` driving a 10 m circle at 20 Hz for 100 s, and a
static ``map -> odom``) goes through the pipeline's own schema inference and extractor (the same entry points and
moto world as the pipeline tests), so the derived ``tf_transforms`` table's column types and rows are exactly what
a deployment writes. The query results the view reads are then computed from those rows (the frame pairs with
their counts, and per 100 ms bucket the average translation and rotation of one pair) and converted with the API's
own ``convert_value``, so integers above 2^53 are text as the results route returns them.

Run with the catalog pipeline's test environment (pyarrow, moto, rosbags, mcap):
    python generateTransformFixture.py
"""
import ast
import json
import math
import os
import re
import sys
from typing import Any, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "../../../../.."))
TESTS = os.path.join(ROOT, "backendPipelines/system/assetDataCatalog/lambda/tests")
sys.path.insert(0, TESTS)

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "testing")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "testing")

from moto import mock_aws  # noqa: E402

from sysdata_catalog_db3_fixtures import mcap_of  # noqa: E402
from sysdata_catalog_extract_world import ExtractWorld  # noqa: E402
from sysdata_catalog_fixtures import FakeAsset  # noqa: E402
from test_sysdata_catalog_tf_transforms import TF_TYPE, tf_cdr_rosbags  # noqa: E402


def load_convert_value():
    path = os.path.join(ROOT, "backend/backend/handlers/addon/assetDataCatalog/dataCatalogQueryResults.py")
    tree = ast.parse(open(path).read())
    wanted = {"_INTEGER_TYPES", "_INTEGER_TEXT", "_FLOAT_TYPES", "_TIMESTAMP", "MAX_SAFE_INTEGER"}
    keep = [node for node in tree.body
            if (isinstance(node, ast.Assign) and any(getattr(t, "id", None) in wanted for t in node.targets))
            or (isinstance(node, ast.FunctionDef) and node.name == "convert_value")]
    namespace = {"re": re, "Any": Any, "Optional": Optional}
    exec(compile(ast.Module(body=keep, type_ignores=[]), path, "exec"), namespace)
    return namespace["convert_value"]


convert_value = load_convert_value()
START_NS = 1_766_000_000_000_000_000
RATE_HZ, SECONDS, RADIUS, BUCKET_NS = 20, 100, 10.0, 100_000_000


def recording():
    moving = []
    for i in range(RATE_HZ * SECONDS):
        t = i / RATE_HZ
        angle = t * 0.2
        sec, nanos = divmod(START_NS + int(t * 1e9), 1_000_000_000)
        yaw = angle + math.pi / 2
        item = ("odom", "base_link", sec, nanos, (RADIUS * math.cos(angle), RADIUS * math.sin(angle), 0.0),
                (0.0, 0.0, math.sin(yaw / 2), math.cos(yaw / 2)))
        moving.append((START_NS + int(t * 1e9), tf_cdr_rosbags([item])))
    sec, nanos = divmod(START_NS, 1_000_000_000)
    static = ("map", "odom", sec, nanos, (1.0, 2.0, 0.0), (0.0, 0.0, 0.0, 1.0))
    return [("/tf", TF_TYPE, moving + [(START_NS + 5, tf_cdr_rosbags([static]))])]


def main():
    import tempfile
    from pathlib import Path
    with mock_aws():
        world = ExtractWorld(Path(tempfile.mkdtemp()))
        data = mcap_of(recording())
        key = "/bags/drive.mcap"
        version = world.put(key, data)
        document = FakeAsset().put(key, data).infer().document
        names = [t["name"] for t in document["tables"]]
        result = world.extract_one(world.item(key, version, tables=names), document)
        assert result["status"] == "ok", result
        derived = next(t for t in document["tables"] if t.get("derive") == "tfTransforms")
        rows = []
        for part in world.part_keys(derived["name"]):
            rows += world.read_part(part).read().to_pylist()
        part = world.read_part(world.part_keys(derived["name"])[0])
        arrow_types = {field.name: str(field.type) for field in part.schema_arrow}
    columns = [[c["name"], c["type"]] for c in derived["columns"]] + [
        ["relative_key", "string"], ["version_id", "string"], ["log_time_ns", "bigint"],
        ["publish_time_ns", "bigint"], ["sequence", "bigint"]]
    pairs = {}
    for row in rows:
        pair = (row["parent_frame_id"], row["child_frame_id"])
        pairs[pair] = pairs.get(pair, 0) + 1
    pair_rows = [[convert_value(p, "varchar"), convert_value(c, "varchar"), convert_value(str(n), "bigint")]
                 for (p, c), n in sorted(pairs.items(), key=lambda kv: -kv[1])]
    buckets = {}
    for row in rows:
        if (row["parent_frame_id"], row["child_frame_id"]) != ("odom", "base_link"):
            continue
        start = (row["log_time_ns"] // BUCKET_NS) * BUCKET_NS
        buckets.setdefault(start, []).append(row)
    path_rows = []
    keys = ["translation_x", "translation_y", "translation_z", "rotation_x", "rotation_y", "rotation_z",
            "rotation_w"]
    for start in sorted(buckets):
        group = buckets[start]
        cells = [convert_value(str(start), "bigint")]
        for name in keys:
            cells.append(convert_value(repr(sum(r[name] for r in group) / len(group)), "double"))
        path_rows.append(cells)
    out = {
        "generator": "generateTransformFixture.py",
        "table": {"table": derived["name"], "columns": [{"name": n, "type": t} for n, t in columns]},
        "partArrowTypes": arrow_types,
        "rowCount": len(rows),
        "firstRow": {k: v for k, v in sorted(rows[0].items()) if k not in ("relative_key", "version_id")},
        "startNs": str(START_NS),
        "bucketNs": BUCKET_NS,
        "pairsResult": {"columns": [{"name": "parent_frame", "type": "varchar"},
                                    {"name": "child_frame", "type": "varchar"},
                                    {"name": "pair_rows", "type": "bigint"}], "rows": pair_rows},
        "pathResult": {"columns": [{"name": "bucket_start", "type": "bigint"}] + [
            {"name": "v%d_avg" % i, "type": "double"} for i in range(7)], "rows": path_rows},
    }
    with open(os.path.join(HERE, "transformFixture.json"), "w") as handle:
        json.dump(out, handle, indent=1, default=str)
    print("derived", derived["name"], "rows", len(rows), "pairs", pair_rows, "buckets", len(path_rows))


main()
