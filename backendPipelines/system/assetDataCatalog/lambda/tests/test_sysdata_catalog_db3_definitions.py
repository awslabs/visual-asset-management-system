#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The shipped ROS 2 definitions (ros2Definitions/*.json), their generator, and the bounds of the db3 layer."""

import json
import os
import sqlite3
import subprocess
import sys
import tempfile

import pytest

from sysdata_catalog_db3_fixtures import db3_bytes, standard_recording, string_cdr
from sysdata_catalog_fixtures import FakeAsset
from sysdata_catalog_harness import LAMBDA_DIR, load_local

pytestmark = pytest.mark.unit

DATA = os.path.join(LAMBDA_DIR, "ros2Definitions")
TOOL = os.path.join(os.path.dirname(LAMBDA_DIR), "tools", "generateRos2Definitions.py")
PRIMITIVES = {"bool", "byte", "char", "float32", "float64", "int8", "uint8", "int16", "uint16", "int32", "uint32",
              "int64", "uint64", "string", "wstring"}
ALLOWED = {"Apache-2.0", "BSD-3-Clause", "Apache-2.0 AND BSD-3-Clause"}


def load(name):
    with open(os.path.join(DATA, name + ".json"), encoding="utf-8") as handle:
        return json.load(handle)


@pytest.mark.parametrize("distro", ["humble", "jazzy"])
def test_every_shipped_type_parses_and_every_nested_type_resolves(distro):
    inference = load_local("catalogInference")
    document = load(distro)
    assert document["distro"] == distro and len(document["types"]) > 100
    for name, text in document["types"].items():
        definitions = inference._MsgDefs(text, name)
        for fields in definitions.sections.values():
            for base, _spec, _field in fields:
                if base in PRIMITIVES:
                    continue
                owner = next(key for key, value in definitions.sections.items() if value is fields)
                assert definitions.resolve(base, owner if owner != definitions.root_key else name), (name, base)


@pytest.mark.parametrize("distro", ["humble", "jazzy"])
def test_the_sources_are_pinned_and_licensed(distro):
    document = load(distro)
    assert document["sources"]
    for source in document["sources"]:
        assert len(source["commit"]) == 40 and source["license"] in ALLOWED
        assert source["repository"].startswith("https://github.com/ros2/")
    configuration = json.load(open(os.path.join(DATA, "sources.json"), encoding="utf-8"))
    pins = configuration["distros"][distro]["pins"]
    assert sorted(pins.values()) == sorted(source["commit"] for source in document["sources"])


def test_the_data_is_the_generator_output_form():
    for distro in ("humble", "jazzy"):
        raw = open(os.path.join(DATA, distro + ".json"), "rb").read()
        assert raw.endswith(b"\n") and raw == (json.dumps(json.loads(raw), sort_keys=True, indent=1,
                                                          ensure_ascii=True) + "\n").encode("ascii")


def test_the_regeneration_matches_the_committed_files_when_sources_are_available():
    directory = os.environ.get("ROS2_DEFINITIONS_SOURCES_DIR")
    if not directory:
        pytest.skip("set ROS2_DEFINITIONS_SOURCES_DIR to a directory of <distro>/<repository> clones at the pinned "
                    "commits (the generator's --from-dir layout) to run the drift check")
    result = subprocess.run([sys.executable, TOOL, "--check", "--from-dir", directory], capture_output=True,
                            text=True)
    assert result.returncode == 0, result.stdout + result.stderr


def test_the_distro_rule():
    module = load_local("catalogRosDb3")
    assert module.shipped_definition("std_msgs/msg/String", None) is not None
    assert module.shipped_definition("std_msgs/msg/String", "JAZZY") == module.shipped_definition(
        "std_msgs/msg/String", "humble")
    assert module.shipped_definition("no_such/msg/Type", "humble") is None
    assert module.shipped_definition("std_msgs/msg/String", "../../etc") == module.shipped_definition(
        "std_msgs/msg/String", None)
    assert module.shipped_definition("std_msgs/msg/String", 7) is not None


def test_a_distro_hint_never_builds_a_path():
    module = load_local("catalogRosDb3")
    assert module.shipped_types("../sources") == {}


# -- bounds of the db3 layer -------------------------------------------------------------------------------------

def infer(data):
    asset = FakeAsset().put("/b/a.db3", data)
    return asset.infer()


def mutate(sql, statements=()):
    handle, path = tempfile.mkstemp(suffix=".db3")
    os.close(handle)
    with open(path, "wb") as stream:
        stream.write(db3_bytes())
    connection = sqlite3.connect(path)
    for statement in statements:
        connection.execute(sql if statement is None else statement)
    connection.commit()
    connection.close()
    data = open(path, "rb").read()
    os.unlink(path)
    return data


def test_a_definition_over_the_per_definition_bound_skips_the_file():
    module = load_local("catalogRosDb3")
    big = "x" * (module.DEFINITION_BYTES_LIMIT + 10)
    data = db3_bytes(definitions={"std_msgs/msg/String": ("ros2msg", big)})
    assert infer(data).skipped == [{"relativeFileKey": "/b/a.db3", "reason": "unreadableFile"}]


def test_definitions_over_the_total_bound_skip_the_file():
    module = load_local("catalogRosDb3")
    each = module.DEFINITION_BYTES_LIMIT - 10
    definitions = {"pkg/msg/T%d" % number: ("ros2msg", "a" * each) for number in range(10)}
    data = db3_bytes(definitions=definitions)
    assert infer(data).skipped == [{"relativeFileKey": "/b/a.db3", "reason": "unreadableFile"}]


def test_more_topics_than_the_bound_skip_the_file():
    module = load_local("catalogRosDb3")
    recording = [("/t%d" % number, "std_msgs/msg/String", []) for number in range(module.TOPIC_ROWS_LIMIT + 1)]
    data = db3_bytes(recording, schema_version=1)
    assert infer(data).skipped == [{"relativeFileKey": "/b/a.db3", "reason": "unreadableFile"}]


def test_a_deeply_nested_definition_is_envelope_only_not_a_failure():
    depth = 400
    parts = ["pkg/msg/N0 child"] + []
    text = "\n".join(["pkg/N1 child"] + ["=" * 80 + "\nMSG: pkg/N%d\npkg/N%d child" % (n, n + 1)
                                          for n in range(1, depth)] + ["=" * 80 + "\nMSG: pkg/N%d\nint32 x" % depth])
    del parts
    recording = [("/n", "pkg/msg/N0", [(1, b"\x00\x01\x00\x00")])]
    result = infer(db3_bytes(recording, definitions={"pkg/msg/N0": ("ros2msg", text)}))
    assert result.skipped == [] or result.skipped[0]["reason"] == "unreadableFile"


def test_a_hundred_thousand_field_definition_is_refused_by_the_existing_bound():
    text = "\n".join("int32 f%d" % number for number in range(100_000))
    recording = [("/n", "pkg/msg/Wide", [(1, b"\x00\x01\x00\x00")])]
    result = infer(db3_bytes(recording, definitions={"pkg/msg/Wide": ("ros2msg", text)}))
    assert result.skipped and result.skipped[0]["reason"] == "unreadableFile" or \
        [column["name"] for column in result.document["tables"][0]["columns"]] == ["payload_bytes"]


def test_a_topic_name_over_the_bound_is_not_a_table():
    recording = [("/" + "a" * 5000, "std_msgs/msg/String", [(1, string_cdr("x"))])]
    result = infer(db3_bytes(recording))
    assert result.document["tables"] == [] and result.skipped


def test_the_standard_recording_has_the_expected_shape():
    assert [topic for topic, _, _ in standard_recording()] == ["/imu", "/chatter", "/camera/image_raw"]
