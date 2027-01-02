#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The JSON fixtures of the web trajectory tests (``trajectoryFixture.json``, ``transformFixture.json``) still carry the
column names and types the catalog code produces. The fixtures are written by generator scripts run by hand; this test
fails when the pipeline's column rules change so the generators are run again."""

import json
from pathlib import Path

import pytest

import catalogInference as ci
import catalogTransforms

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[5]
TESTDATA = ROOT / "web/src/addons/assetDataCatalog/testdata"
HUMBLE = Path(__file__).resolve().parents[1] / "ros2Definitions/humble.json"
ROOTS = {
    "nav_msgs/msg/Odometry": "nav_msgs/Odometry",
    "geometry_msgs/msg/PoseStamped": "geometry_msgs/PoseStamped",
    "tf2_msgs/msg/TFMessage": "tf2_msgs/TFMessage",
}
EXTRACTOR = [["relative_key", "string"], ["version_id", "string"], ["log_time_ns", "bigint"],
             ["publish_time_ns", "bigint"], ["sequence", "bigint"], ["payload_bytes", "bigint"]]


def test_the_trajectory_fixture_has_the_columns_inference_gives_the_message_types():
    fixture = json.loads((TESTDATA / "trajectoryFixture.json").read_text())
    types = json.loads(HUMBLE.read_text())["types"]
    for name, root in ROOTS.items():
        columns, nodes = ci._ros_columns(types[name], root, "ros2msg", [c for c, _ in EXTRACTOR])
        expected = EXTRACTOR + [[c, ci.render_type(n)] for c, n in zip(columns, nodes)]
        assert fixture["tables"][name] == expected, f"{name}: run generateTrajectoryFixture.py again"


def test_the_transform_fixture_has_the_columns_of_the_derived_table():
    fixture = json.loads((TESTDATA / "transformFixture.json").read_text())
    topic_table = {"name": "tf", "source": "extract", "format": "mcap", "location": "bag/",
                   "match": ["bag/*.mcap"], "topics": ["/tf"]}
    derived = catalogTransforms.derived_table(topic_table)
    declared = [[c["name"], c["type"]] for c in derived["columns"]]
    shipped = [[c["name"], c["type"]] for c in fixture["table"]["columns"]]
    assert shipped[:len(declared)] == declared, "run generateTransformFixture.py again"
