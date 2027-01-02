#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The derived transforms table of a ROS transform topic (``catalogTransforms``), through the real inference and
extraction entry points: ``.db3`` and MCAP bags generated here (CDR from the ``rosbags`` typestore and from this
file's own encoder for the other CDR variants), a ROS 1 ``.bag``, bounds, hostile strings, and the regression that
every other table is unchanged (moto)."""

import io
import json
import os
import struct
import tempfile

import pytest
from moto import mock_aws

from sysdata_catalog_aws import aws_environment
from sysdata_catalog_db3_fixtures import db3_bytes, imu_cdr, mcap_of, typestore
from sysdata_catalog_extract_world import ExtractWorld
from sysdata_catalog_fixtures import FakeAsset
from sysdata_catalog_harness import load_local

pytestmark = pytest.mark.unit

DROPPED = ("relative_key", "version_id")
TF_TYPE = "tf2_msgs/msg/TFMessage"


# ---------------------------------------------------------------------------------------------------------------
# Messages
# ---------------------------------------------------------------------------------------------------------------

def tf_cdr_rosbags(transforms):
    """``(parent, child, sec, nanosec, (tx, ty, tz), (rx, ry, rz, rw))`` items as CDR by the rosbags typestore."""
    store = typestore()
    types = store.types
    items = []
    for parent, child, sec, nanosec, translation, rotation in transforms:
        header = types["std_msgs/msg/Header"](stamp=types["builtin_interfaces/msg/Time"](sec=sec, nanosec=nanosec),
                                              frame_id=parent)
        transform = types["geometry_msgs/msg/Transform"](
            translation=types["geometry_msgs/msg/Vector3"](x=translation[0], y=translation[1], z=translation[2]),
            rotation=types["geometry_msgs/msg/Quaternion"](x=rotation[0], y=rotation[1], z=rotation[2],
                                                          w=rotation[3]))
        items.append(types["geometry_msgs/msg/TransformStamped"](header=header, child_frame_id=child,
                                                                 transform=transform))
    return bytes(store.serialize_cdr(types[TF_TYPE](transforms=items), TF_TYPE))


def tf_cdr(transforms, kind=1, raw_strings=None):
    """The same message by this file's encoder: ``kind`` 0/1 is plain CDR big/little endian (8-byte alignment),
    6/7 plain CDR2 (4-byte alignment). ``raw_strings`` maps (index, "parent"|"child") to raw bytes."""
    little = kind in (1, 7)
    max_align = 4 if kind in (6, 7) else 8
    order = "<" if little else ">"
    body = bytearray(bytes([0, kind, 0, 0]))

    def align(size):
        size = min(size, max_align)
        while (len(body) - 4) % size:
            body.append(0)

    def put(code, value, size):
        align(size)
        body.extend(struct.pack(order + code, value))

    def string(raw):
        put("I", len(raw) + 1, 4)
        body.extend(raw + b"\x00")

    put("I", len(transforms), 4)
    for index, (parent, child, sec, nanosec, translation, rotation) in enumerate(transforms):
        put("i", sec, 4)
        put("I", nanosec, 4)
        string((raw_strings or {}).get((index, "parent"), parent.encode("utf-8")))
        string((raw_strings or {}).get((index, "child"), child.encode("utf-8")))
        for value in tuple(translation) + tuple(rotation):
            put("d", value, 8)
    return bytes(body)


def transform(parent, child, i, scale=1.0):
    return (parent, child, 100 + i, 500, (scale * i, 2.0 * i, 0.5), (0.0, 0.0, 0.0, 1.0))


def tf_recording(count=4):
    tf = [(1_000_000_000 + i * 100_000_000,
           tf_cdr_rosbags([transform("odom", "base_link", i), transform("map", "odom", i, 0.0)]))
          for i in range(count)]
    static = [(1_000_000_000, tf_cdr_rosbags([transform("base_link", "laser", 0)]))]
    return [("/imu", "sensor_msgs/msg/Imu", [(1_000_000_000 + i, imu_cdr(i)) for i in range(3)]),
            ("/tf", TF_TYPE, tf), ("/tf_static", TF_TYPE, static)]


def tf_definition():
    return typestore().generate_msgdef(TF_TYPE)[0]


# ---------------------------------------------------------------------------------------------------------------
# The world
# ---------------------------------------------------------------------------------------------------------------

@pytest.fixture()
def world(monkeypatch, tmp_path):
    aws_environment(monkeypatch)
    with mock_aws():
        yield ExtractWorld(tmp_path)


def infer(key, data, derive=True):
    """``derive=False`` runs inference as it was before derived tables: no topic is a transform topic."""
    asset = FakeAsset()
    if not derive:
        real = asset._inference.catalogTransforms.is_transform_list
        asset._inference.catalogTransforms.is_transform_list = lambda node: False
        try:
            return asset.put(key, data).infer()
        finally:
            asset._inference.catalogTransforms.is_transform_list = real
    return asset.put(key, data).infer()


def run(world, key, data, derive=True):
    """Infer, extract, and return ``(document, result, {table name: sorted rows})``."""
    version = world.put(key, data)
    document = infer(key, data, derive).document
    names = [table["name"] for table in document["tables"]]
    result = world.extract_one(world.item(key, version, tables=names), document)
    rows = {}
    source = world.keys.source_key(key)
    for table in document["tables"]:
        data_rows = []
        for part in world.part_keys(table["name"]):
            if "part-%s-" % source in part:
                data_rows += world.read_part(part).read().to_pylist()
        rows[table["name"]] = sorted(({k: v for k, v in row.items() if k not in DROPPED} for row in data_rows),
                                     key=lambda row: (row["log_time_ns"], row["sequence"],
                                                      row.get("transform_index") or 0))
    return document, result, rows


# ---------------------------------------------------------------------------------------------------------------
# Inference
# ---------------------------------------------------------------------------------------------------------------

def test_the_encoder_matches_the_rosbags_typestore_for_plain_cdr():
    items = [transform("odom", "base_link", 3), transform("map", "odom", 1, 0.0)]
    assert tf_cdr(items, kind=1) == tf_cdr_rosbags(items)
    store = typestore()
    message = store.deserialize_cdr(tf_cdr(items, kind=0), TF_TYPE)
    assert message.transforms[0].child_frame_id == "base_link"
    assert message.transforms[0].transform.translation.x == 3.0


@pytest.mark.parametrize("key,make", [("/bag/run_0.db3", lambda r: db3_bytes(r)), ("/bag/run.mcap", mcap_of)])
def test_a_transform_topic_gets_one_derived_table_after_every_other_table(key, make):
    document = infer(key, make(tf_recording())).document
    names = [table["name"] for table in document["tables"]]
    assert names == ["imu", "tf", "tf_static", "tf_transforms", "tf_static_transforms"]
    derived = document["tables"][3]
    assert derived["derive"] == "tfTransforms"
    assert derived["topics"] == ["/tf"]
    assert derived["timeColumn"] == "log_time_ns" and derived["timeUnit"] == "ns"
    assert [c["name"] for c in derived["columns"]] == [
        "topic", "transform_index", "header_stamp_ns", "parent_frame_id", "child_frame_id", "translation_x",
        "translation_y", "translation_z", "rotation_x", "rotation_y", "rotation_z", "rotation_w"]
    tf_table = document["tables"][1]
    assert derived["location"] == tf_table["location"] and derived["match"] == tf_table["match"]
    assert derived["format"] == tf_table["format"]
    schema = load_local("catalogSchema")
    inference = load_local("catalogInference")
    schema.parse_catalog_schema(inference.validated_schema_bytes(document))


@pytest.mark.parametrize("key,make", [("/bag/run_0.db3", lambda r: db3_bytes(r)), ("/bag/run.mcap", mcap_of)])
def test_every_other_table_is_unchanged(key, make):
    data = make(tf_recording())
    with_derived = infer(key, data).document["tables"]
    without = infer(key, data, derive=False).document["tables"]
    assert with_derived[:len(without)] == without
    assert all("derive" not in table for table in without)


def test_a_bag_without_a_transform_topic_gets_no_derived_table():
    recording = [("/imu", "sensor_msgs/msg/Imu", [(1, imu_cdr(1))])]
    assert all("derive" not in table for table in infer("/bag/a.mcap", mcap_of(recording)).document["tables"])


def test_an_existing_topic_keeps_the_name_the_derived_table_would_take():
    recording = tf_recording() + [("/tf_transforms", TF_TYPE, [(5, tf_cdr_rosbags([transform("a", "b", 1)]))])]
    names = [t["name"] for t in infer("/bag/a.mcap", mcap_of(recording)).document["tables"]]
    assert names[:4] == ["imu", "tf", "tf_static", "tf_transforms"]
    assert names[4:] == ["tf_transforms_2", "tf_static_transforms", "tf_transforms_transforms"]


def test_a_long_topic_name_keeps_the_suffix_within_the_name_limit():
    topic = "/" + "very_long_robot_namespace_" * 4 + "tf"
    recording = [(topic, TF_TYPE, [(5, tf_cdr_rosbags([transform("a", "b", 1)]))])]
    names = [t["name"] for t in infer("/bag/a.mcap", mcap_of(recording)).document["tables"]]
    assert len(names) == 2 and names[1].endswith("_transforms") and len(names[1]) <= 63


def test_the_table_limit_leaves_the_derived_tables_out_and_says_so():
    asset = FakeAsset()
    asset._inference.MAX_TABLES = 3
    result = asset.put("/bag/a.mcap", mcap_of(tf_recording())).infer()
    assert [t["name"] for t in result.document["tables"]] == ["imu", "tf", "tf_static"]
    # The dropped derived tables are counted once each; no file of the topic is listed as skipped.
    assert result.skipped == [{"moreSkipped": 2, "reason": "tableLimit"}]
    assert not any("relativeFileKey" in entry for entry in result.skipped)


def test_a_topic_whose_derived_table_does_not_fit_keeps_its_files_catalogued():
    asset = FakeAsset()
    asset._inference.MAX_TABLES = 4        # imu, tf, tf_static and room for one derived table only
    result = asset.put("/bag/a.mcap", mcap_of(tf_recording())).infer()
    assert [t["name"] for t in result.document["tables"]] == ["imu", "tf", "tf_static", "tf_transforms"]
    assert result.skipped == [{"moreSkipped": 1, "reason": "tableLimit"}]


# ---------------------------------------------------------------------------------------------------------------
# Extraction
# ---------------------------------------------------------------------------------------------------------------

def test_db3_and_mcap_give_the_same_transform_rows(world):
    recording = tf_recording()
    _, first, db3_rows = run(world, "/bag/a_0.db3", db3_bytes(recording))
    _, second, mcap_rows = run(world, "/bag/a.mcap", mcap_of(recording))
    assert first["status"] == second["status"] == "ok"
    assert db3_rows["tf_transforms"] == mcap_rows["tf_transforms"]
    rows = db3_rows["tf_transforms"]
    assert len(rows) == 8 and len(db3_rows["tf_static_transforms"]) == 1
    first_row = rows[0]
    assert first_row["topic"] == "/tf"
    assert first_row["transform_index"] == 0
    assert first_row["parent_frame_id"] == "odom" and first_row["child_frame_id"] == "base_link"
    assert first_row["header_stamp_ns"] == 100 * 1_000_000_000 + 500
    assert first_row["log_time_ns"] == 1_000_000_000
    assert (first_row["translation_x"], first_row["translation_y"], first_row["translation_z"]) == (0.0, 0.0, 0.5)
    assert first_row["rotation_w"] == 1.0
    third = [r for r in rows if r["child_frame_id"] == "base_link"][3]
    assert third["translation_x"] == 3.0 and third["log_time_ns"] == 1_300_000_000
    assert {r["parent_frame_id"] for r in rows} == {"odom", "map"}


def test_the_topic_table_rows_and_the_file_index_row_are_unchanged(world):
    data = mcap_of(tf_recording())
    _, with_result, with_rows = run(world, "/bag/a.mcap", data)
    _, without_result, without_rows = run(world, "/bag/b.mcap", data, derive=False)
    for name in ("imu", "tf", "tf_static"):
        assert with_rows[name] == without_rows[name]
    for key in ("topics", "message_count", "record_count", "format"):
        assert with_result["fileIndexRow"].get(key) == without_result["fileIndexRow"].get(key)
    assert with_result["fileIndexRow"]["topics"] == without_result["fileIndexRow"]["topics"]
    assert sorted(entry["table"] for entry in with_result["tables"]) == sorted(
        [entry["table"] for entry in without_result["tables"]] + ["tf_static_transforms", "tf_transforms"])


@pytest.mark.parametrize("kind", [0, 1, 6, 7])
def test_every_cdr_variant_gives_the_same_rows(world, kind):
    items = [transform("odom", "base_link", 2), transform("map", "odom", 1, 0.0)]
    recording = [("/tf", TF_TYPE, [(1_000, tf_cdr(items, kind=kind))])]
    _, result, rows = run(world, "/bag/v%d.mcap" % kind, mcap_of(recording))
    assert result["status"] == "ok"
    derived = rows["tf_transforms"]
    assert [(r["parent_frame_id"], r["child_frame_id"], r["translation_x"], r["header_stamp_ns"]) for r in derived] == [
        ("odom", "base_link", 2.0, 102 * 1_000_000_000 + 500), ("map", "odom", 0.0, 101 * 1_000_000_000 + 500)]


def test_a_message_over_the_transform_bound_keeps_its_first_transforms_and_counts_as_cut(world):
    transforms_module = load_local("catalogTransforms")
    limit = transforms_module.TRANSFORMS_PER_MESSAGE_LIMIT
    items = [transform("odom", "f%d" % i, i) for i in range(limit + 44)]
    recording = [("/tf", TF_TYPE, [(1_000, tf_cdr(items)), (2_000, tf_cdr(items[:3]))])]
    _, result, rows = run(world, "/bag/big.mcap", mcap_of(recording))
    assert result["status"] == "ok"
    first = [r for r in rows["tf_transforms"] if r["log_time_ns"] == 1_000]
    assert len(first) == limit and first[-1]["child_frame_id"] == "f%d" % (limit - 1)
    assert len(rows["tf_transforms"]) == limit + 3
    # The cut is recorded per topic in the item's container statistics.
    extract = world.extract
    stats = extract._ContainerStats(topics={})
    writer = type("W", (), {"rows": [], "add": lambda self, row, weight=0: self.rows.append(row)})()
    deadline = extract._Deadline(60)
    table = {"name": "tf_transforms", "topics": ["/tf"], "derive": "tfTransforms"}
    extract._add_transform_rows(writer, table, {"transforms": [{}] * (limit + 1)}, {}, stats, deadline)
    assert stats.transforms_truncated == {"/tf": 1} and len(writer.rows) == limit


def test_each_transform_row_is_charged_to_the_decoded_budget():
    extract = load_local("catalogExtract")
    transforms_module = load_local("catalogTransforms")
    deadline = extract._Deadline(60, 0, transforms_module.ROW_WEIGHT_BYTES * 2 + 1)
    writer = type("W", (), {"add": lambda self, row, weight=0: None})()
    stats = extract._ContainerStats(topics={})
    table = {"name": "t", "topics": ["/tf"], "derive": "tfTransforms"}
    with pytest.raises(extract._Skip):
        extract._add_transform_rows(writer, table, {"transforms": [{}] * 3}, {}, stats, deadline)


def test_hostile_frame_ids_are_text_or_null_and_never_fail_the_item(world, monkeypatch):
    items = [transform("odom\nINJECT", "base_link", 1), transform("map", "x" * 200, 2)]
    monkeypatch.setattr(world.extract, "STRING_VALUE_BYTES_LIMIT", 64)
    recording = [("/tf", TF_TYPE, [(1_000, tf_cdr(items))])]
    _, result, rows = run(world, "/bag/hostile.mcap", mcap_of(recording))
    assert result["status"] == "ok"
    derived = rows["tf_transforms"]
    assert derived[0]["parent_frame_id"] == "odom\nINJECT"
    assert derived[1]["child_frame_id"] is None          # over the string bound: stored null, as any string column


def test_a_frame_id_that_is_not_utf8_is_sanitised_as_every_decoded_string(world):
    items = [transform("odom", "base_link", 1)]
    bad = tf_cdr(items, raw_strings={(0, "parent"): b"\xff\xfe\xfd"})
    recording = [("/tf", TF_TYPE, [(1_000, bad), (2_000, tf_cdr(items))])]
    _, result, rows = run(world, "/bag/notutf8.mcap", mcap_of(recording))
    assert result["status"] == "ok"
    derived = rows["tf_transforms"]
    assert derived[0]["parent_frame_id"] == "\ufffd\ufffd\ufffd"   # replaced, as the decoder does for any string
    assert derived[1]["parent_frame_id"] == "odom"
    assert len(rows["tf"]) == 2


def test_a_truncated_message_gives_no_transform_rows(world):
    items = [transform("odom", "base_link", 1)]
    recording = [("/tf", TF_TYPE, [(1_000, tf_cdr(items)[:30]), (2_000, tf_cdr(items))])]
    _, result, rows = run(world, "/bag/cut.mcap", mcap_of(recording))
    assert result["status"] == "ok"
    assert [r["log_time_ns"] for r in rows["tf_transforms"]] == [2_000]


ROS1_TF_DEFINITION = "\n".join([
    "geometry_msgs/TransformStamped[] transforms",
    "=" * 80, "MSG: geometry_msgs/TransformStamped", "Header header", "string child_frame_id",
    "Transform transform",
    "=" * 80, "MSG: std_msgs/Header", "uint32 seq", "time stamp", "string frame_id",
    "=" * 80, "MSG: geometry_msgs/Transform", "Vector3 translation", "Quaternion rotation",
    "=" * 80, "MSG: geometry_msgs/Vector3", "float64 x", "float64 y", "float64 z",
    "=" * 80, "MSG: geometry_msgs/Quaternion", "float64 x", "float64 y", "float64 z", "float64 w", ""])


def ros1_tf(items):
    body = struct.pack("<I", len(items))
    for seq, (parent, child, sec, nanosec, translation, rotation) in enumerate(items):
        body += struct.pack("<III", seq, sec, nanosec)
        body += struct.pack("<I", len(parent)) + parent.encode()
        body += struct.pack("<I", len(child)) + child.encode()
        body += struct.pack("<7d", *(tuple(translation) + tuple(rotation)))
    return body


def test_a_ros1_bag_transform_topic_gets_the_same_derived_table(world):
    from rosbags.rosbag1 import Writer
    handle, path = tempfile.mkstemp(suffix=".bag")
    os.close(handle)
    os.unlink(path)
    try:
        with Writer(path) as writer:
            connection = writer.add_connection("/tf", "tf2_msgs/msg/TFMessage", msgdef=ROS1_TF_DEFINITION,
                                               md5sum="0" * 32)
            writer.write(connection, 1_000_000_000, ros1_tf([transform("odom", "base_link", 4)]))
        with open(path, "rb") as stream:
            data = stream.read()
    finally:
        if os.path.exists(path):
            os.unlink(path)
    document, result, rows = run(world, "/bag/old.bag", data)
    assert [t["name"] for t in document["tables"]] == ["tf", "tf_transforms"]
    assert result["status"] == "ok"
    row = rows["tf_transforms"][0]
    assert (row["parent_frame_id"], row["child_frame_id"], row["translation_x"]) == ("odom", "base_link", 4.0)
    assert row["header_stamp_ns"] == 104 * 1_000_000_000 + 500


def test_transform_rows_of_a_row_without_transforms_or_with_junk():
    module = load_local("catalogTransforms")
    rows, cut = module.transform_rows({"log_time_ns": 1}, "/tf")
    assert list(rows) == [] and cut is False
    rows, _ = module.transform_rows({"transforms": [None, "x", {"header": "bad", "transform": 5}]}, "/tf")
    produced = list(rows)
    assert len(produced) == 1 and produced[0]["parent_frame_id"] is None and produced[0]["translation_x"] is None
    rows, _ = module.transform_rows({"transforms": [{"header": {"stamp": {"sec": True, "nanosec": 1}}}]}, "/tf")
    assert list(rows)[0]["header_stamp_ns"] is None


def test_is_transform_list_needs_the_whole_shape():
    module = load_local("catalogTransforms")
    good = ("array", ("struct", (
        ("header", ("struct", (("stamp", ("struct", (("sec", "int"), ("nanosec", "bigint")))),
                               ("frame_id", "string")))),
        ("child_frame_id", "string"),
        ("transform", ("struct", (("translation", ("struct", (("x", "double"), ("y", "double"), ("z", "double")))),
                                  ("rotation", ("struct", (("x", "double"), ("y", "double"), ("z", "double"),
                                                           ("w", "double"))))))))))
    assert module.is_transform_list(good)
    assert not module.is_transform_list(good[1])
    no_child = ("array", ("struct", tuple(f for f in good[1][1] if f[0] != "child_frame_id")))
    assert not module.is_transform_list(no_child)
    assert not module.is_transform_list("string")


# ---------------------------------------------------------------------------------------------------------------
# The schema
# ---------------------------------------------------------------------------------------------------------------

def _document(**changes):
    table = {"name": "tf_transforms", "source": "extract", "format": "mcap", "location": "bag/",
             "match": ["bag/*.mcap"], "columns": [{"name": "topic", "type": "string"}], "topics": ["/tf"],
             "derive": "tfTransforms"}
    table.update(changes)
    return json.dumps({"schemaVersion": 1, "tables": [table]}).encode()


def test_the_schema_takes_a_derived_container_table_with_one_topic():
    schema = load_local("catalogSchema")
    assert schema.parse_catalog_schema(_document())["tables"][0]["derive"] == "tfTransforms"
    for bad in (_document(format="csv"), _document(topics=["/tf", "/tf_static"]), _document(derive="other")):
        with pytest.raises(schema.CatalogSchemaInvalid):
            schema.parse_catalog_schema(bad)
    without_topics = json.loads(_document())
    del without_topics["tables"][0]["topics"]
    with pytest.raises(schema.CatalogSchemaInvalid):
        schema.parse_catalog_schema(json.dumps(without_topics).encode())


def test_a_cut_message_is_counted_in_the_topic_health_statistics(world):
    limit = load_local("catalogTransforms").TRANSFORMS_PER_MESSAGE_LIMIT
    items = [transform("odom", "f%d" % i, i) for i in range(limit + 1)]
    recording = [("/tf", TF_TYPE, [(1_000, tf_cdr(items)), (2_000, tf_cdr(items[:2]))]),
                 ("/imu", "sensor_msgs/msg/Imu", [(1_500, imu_cdr(1))])]
    _, result, _ = run(world, "/bag/cut_stats.mcap", mcap_of(recording))
    stats = json.loads(result["fileIndexRow"]["topic_stats"])
    by_topic = {entry["topic"]: entry for entry in stats["topics"]}
    assert by_topic["/tf"]["transforms_truncated_count"] == 1
    assert "transforms_truncated_count" not in by_topic["/imu"]


def test_non_finite_numbers_are_null_and_the_stamp_is_bounded_to_64_bits():
    module = load_local("catalogTransforms")
    nan, inf = float("nan"), float("inf")
    item = {"header": {"stamp": {"sec": 2 ** 40, "nanosec": 0}, "frame_id": "a"}, "child_frame_id": "b",
            "transform": {"translation": {"x": nan, "y": inf, "z": 1.5},
                          "rotation": {"x": -inf, "y": 0.0, "z": 0.0, "w": 1.0}}}
    rows, _ = module.transform_rows({"transforms": [item], "log_time_ns": 1}, "/tf")
    row = list(rows)[0]
    assert row["translation_x"] is None and row["translation_y"] is None and row["translation_z"] == 1.5
    assert row["rotation_x"] is None and row["rotation_w"] == 1.0
    assert row["header_stamp_ns"] is None            # 2**40 s overflows int64 nanoseconds
    item["header"]["stamp"]["sec"] = 2 ** 33         # 8.6e18 ns, still inside int64
    row = list(module.transform_rows({"transforms": [item]}, "/tf")[0])[0]
    assert row["header_stamp_ns"] == 2 ** 33 * 1_000_000_000
    item["header"]["stamp"]["sec"] = 2 ** 34         # 1.7e19 ns, above int64
    row = list(module.transform_rows({"transforms": [item]}, "/tf")[0])[0]
    assert row["header_stamp_ns"] is None


def test_a_long_transform_list_is_decoded_only_up_to_one_past_the_limit():
    messages = load_local("catalogMessages")
    module = load_local("catalogTransforms")
    limit = module.TRANSFORMS_PER_MESSAGE_LIMIT
    decoder = messages.ChannelDecoder(TF_TYPE, "ros2msg", tf_definition().encode("utf-8"))
    items = [transform("odom", "f%d" % i, i) for i in range(limit * 8)]
    budget = messages.ElementBudget()
    row = decoder.decode(tf_cdr(items), budget)
    assert len(row["transforms"]) == limit + 1           # one past the limit is how the cut is seen
    assert budget.used < limit * 8                        # the rest of the list was never decoded
    rows, truncated = module.transform_rows(row, "/tf")
    assert truncated and len(list(rows)) == limit
    short = decoder.decode(tf_cdr(items[:3]), messages.ElementBudget())
    assert len(short["transforms"]) == 3 and not module.transform_rows(short, "/tf")[1]
