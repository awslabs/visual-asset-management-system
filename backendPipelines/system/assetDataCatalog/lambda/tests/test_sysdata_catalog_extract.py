#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Extraction of one item: parts, row values, limits, pinned reads, keys and the file_index row (moto)."""

import datetime as dt
import os
import re

import pyarrow as pa
import pytest
from moto import mock_aws

from sysdata_catalog_aws import aws_environment
from sysdata_catalog_extract_world import (BUCKET, JSON_DEF, ROS1_DEF, ROS2_DEF, SH, ExtractWorld, cdr_message,
                                           document, protobuf_message, real_bag, real_mcap, ros1_message, table)
from sysdata_catalog_fixtures import FakeAsset, csv_bytes, jsonl_bytes, parquet_bytes
from sysdata_catalog_harness import LAMBDA_DIR, REPO_ROOT, load_local

pytestmark = pytest.mark.unit


@pytest.fixture()
def world(monkeypatch, tmp_path):
    aws_environment(monkeypatch)
    with mock_aws():
        yield ExtractWorld(tmp_path)


def rows_of(world, key):
    return world.read_part(key).read().to_pylist()


def inferred(relative_key, data):
    """The document inference builds for one file, so extraction is tested against the names it declared."""
    return FakeAsset().put(relative_key, data).infer().document


def extract_inferred(world, relative_key, data):
    version = world.put(relative_key, data)
    doc = inferred(relative_key, data)
    names = [t["name"] for t in doc["tables"]]
    return world.extract_one(world.item(relative_key, version, tables=names), doc), doc, version


def _assert_part_layout(world, table_name, relative_key):
    keys = world.part_keys(table_name)
    source = world.keys.source_key(relative_key)
    assert keys == [f"a1/.vams-catalog/tables/{table_name}/{'k' * 12}/part-{source}-00000.parquet"]
    meta = world.read_part(keys[0]).metadata
    assert all(meta.row_group(0).column(i).compression == "SNAPPY" for i in range(meta.num_columns))
    return keys[0]


def test_csv_rows_are_typed_and_carry_the_extractor_columns(world):
    data = csv_bytes(["id", "value", "label"], [["1", "2.5", "a"], ["2", "", "b"]])
    doc = document(table("runs", "csv", [("id", "bigint"), ("value", "double"), ("label", "string")],
                         ["data/*.csv"]))
    version = world.put("/data/a.csv", data)
    result = world.extract_one(world.item("/data/a.csv", version, tables=["runs"]), doc)
    assert result["status"] == "ok"
    key = _assert_part_layout(world, "runs", "/data/a.csv")
    rows = rows_of(world, key)
    assert rows[0]["id"] == 1 and rows[0]["value"] == 2.5 and rows[0]["label"] == "a"
    assert rows[1]["value"] is None
    assert all(r["relative_key"] == "/data/a.csv" and r["version_id"] == version for r in rows)
    assert result["tables"][0]["rows"] == 2 and result["tables"][0]["parts"][0]["key"] == key
    head = world.raw.head_object(Bucket=BUCKET, Key=key)
    assert result["tables"][0]["parts"][0]["versionId"] == head["VersionId"]
    assert head["Metadata"]["vams-changeworkflowid"] == "system-asset-data-catalog"


def test_jsonl_rows(world):
    data = jsonl_bytes([{"A": 1, "b": {"c": "x"}}, {"A": 2}])
    doc = document(table("j", "jsonl", [("a", "bigint"), ("b", "struct<c:string>")], ["data/*.jsonl"]))
    version = world.put("/data/a.jsonl", data)
    result = world.extract_one(world.item("/data/a.jsonl", version, tables=["j"]), doc)
    rows = rows_of(world, _assert_part_layout(world, "j", "/data/a.jsonl"))
    assert result["status"] == "ok" and [r["a"] for r in rows] == [1, 2] and rows[0]["b"] == {"c": "x"}


def test_parquet_rows_are_read_by_name_and_cast(world):
    data = parquet_bytes({"T": (pa.int32(), [1, 2, 3]), "other": (pa.string(), ["x", "y", "z"])})
    doc = document(table("p", "parquet", [("t", "bigint")], ["data/*.parquet"]))
    version = world.put("/data/a.parquet", data)
    world.extract_one(world.item("/data/a.parquet", version, tables=["p"]), doc)
    rows = rows_of(world, _assert_part_layout(world, "p", "/data/a.parquet"))
    assert [r["t"] for r in rows] == [1, 2, 3] and "other" not in rows[0]


def test_mcap_ros2_messages_are_decoded(world):
    image = b"\x07" * 10
    data = real_mcap([("/imu", "pkg/msg/Imu", "ros2msg", ROS2_DEF.encode(),
                       [(1000, cdr_message(1.5, [3, 4], "base", image)), (2000, cdr_message(2.5, [], "", b""))])])
    result, doc, _ = extract_inferred(world, "/bag/a.mcap", data)
    name = doc["tables"][0]["name"]
    rows = rows_of(world, _assert_part_layout(world, name, "/bag/a.mcap"))
    assert rows[0]["x"] == 1.5 and rows[0]["ids"] == [3, 4] and rows[0]["frame"] == "base"
    assert rows[0]["image__bytes"] == 10 and rows[0]["payload_bytes"] > 0
    assert rows[0]["log_time_ns"] == 1000 and rows[0]["publish_time_ns"] == 1001 and rows[0]["sequence"] == 0
    assert rows[1]["x"] == 2.5 and rows[1]["ids"] == []
    index = result["fileIndexRow"]
    assert index["format"] == "mcap" and index["topics"] == ["/imu"] and index["message_count"] == 2
    assert index["start_time_ns"] == 1000 and index["end_time_ns"] == 2000


def test_mcap_ros1_protobuf_and_json_messages_are_decoded(world):
    proto_schema, proto_payload = protobuf_message(4.25)
    data = real_mcap([
        ("/ros1", "pkg/Imu", "ros1msg", ROS1_DEF.encode(), [(10, ros1_message(0.5, [9], "r1"))]),
        ("/proto", "vams.test.Imu", "protobuf", proto_schema, [(20, proto_payload)]),
        ("/json", "Imu", "jsonschema", JSON_DEF, [(30, b'{"x": 1.25, "n": 7}')]),
        ("/opaque", "Blob", "flatbuffer", b"\x00", [(40, b"\x01\x02")]),
    ], compression="lz4")
    result, doc, _ = extract_inferred(world, "/bag/b.mcap", data)
    by_topic = {t["topics"][0]: t["name"] for t in doc["tables"]}
    ros1 = rows_of(world, world.part_keys(by_topic["/ros1"])[0])[0]
    assert ros1["x"] == 0.5 and ros1["ids"] == [9] and ros1["frame"] == "r1"
    proto = rows_of(world, world.part_keys(by_topic["/proto"])[0])[0]
    assert proto["x"] == 4.25 and proto["ids"] == [1, 2] and proto["blob__bytes"] == 3
    assert proto["inner"] == {"flag": True}
    js = rows_of(world, world.part_keys(by_topic["/json"])[0])[0]
    assert js["x"] == 1.25 and js["n"] == 7
    opaque = rows_of(world, world.part_keys(by_topic["/opaque"])[0])[0]
    assert opaque["payload_bytes"] == 2 and opaque["log_time_ns"] == 40
    assert result["fileIndexRow"]["message_count"] == 4


def test_an_undecodable_message_keeps_its_envelope(world):
    data = real_mcap([("/imu", "pkg/msg/Imu", "ros2msg", ROS2_DEF.encode(), [(5, b"\x00\x01\x00\x00\xff")])])
    result, doc, _ = extract_inferred(world, "/bag/c.mcap", data)
    row = rows_of(world, world.part_keys(doc["tables"][0]["name"])[0])[0]
    assert result["status"] == "ok" and row["x"] is None and row["payload_bytes"] == 5


def test_ros1_bag_messages_are_decoded(world):
    data = real_bag(messages=[ros1_message(1.5, [1, 2], "f"), ros1_message(3.0, [], "g")])
    result, doc, _ = extract_inferred(world, "/bag/a.bag", data)
    rows = rows_of(world, _assert_part_layout(world, doc["tables"][0]["name"], "/bag/a.bag"))
    assert [r["x"] for r in rows] == [1.5, 3.0] and rows[0]["ids"] == [1, 2]
    assert rows[0]["log_time_ns"] == 1_000_000_000
    assert result["fileIndexRow"]["format"] == "bag" and result["fileIndexRow"]["message_count"] == 2


def test_split_limits(world):
    data = csv_bytes(["id", "text"], [[str(i), os.urandom(100).hex()] for i in range(3000)])
    doc = document(table("runs", "csv", [("id", "bigint"), ("text", "string")], ["data/*.csv"]))
    version = world.put("/data/a.csv", data)
    limits = world.extract.Limits(row_group_bytes=64 * 1024, part_bytes=256 * 1024, rows_per_batch=500)
    result = world.extract_one(world.item("/data/a.csv", version, tables=["runs"]), doc, limits=limits)
    keys = world.part_keys("runs")
    source = world.keys.source_key("/data/a.csv")
    assert len(keys) > 1
    assert keys == [f"a1/.vams-catalog/tables/runs/{'k' * 12}/part-{source}-{n:05d}.parquet" for n in range(len(keys))]
    total = 0
    for key in keys:
        size = world.raw.head_object(Bucket=BUCKET, Key=key)["ContentLength"]
        assert size <= limits.part_bytes
        meta = world.read_part(key).metadata
        for group in range(meta.num_row_groups):
            assert meta.row_group(group).total_byte_size <= limits.row_group_bytes
        total += meta.num_rows
    assert total == 3000 and result["tables"][0]["rows"] == 3000


def test_the_default_limits_are_the_spec_values():
    module = load_local("catalogExtract")
    assert module.ROW_GROUP_MAX_BYTES == 33554432 and module.PART_MAX_BYTES == 134217728
    assert module.LAMBDA_LIMITS.seconds < 900 and module.LAMBDA_ITEM_SECONDS == 840.0
    assert module.FARGATE_LIMITS.seconds < 6300


def test_reads_only_the_pinned_version(world):
    data = csv_bytes(["id"], [["1"]])
    version = world.put("/data/a.csv", data)
    world.put("/data/a.csv", csv_bytes(["id"], [["2"]]))
    doc = document(table("runs", "csv", [("id", "bigint")], ["data/*.csv"]))
    world.extract_one(world.item("/data/a.csv", version, tables=["runs"]), doc)
    assert world.s3.named("get_object") and all(c["VersionId"] == version for c in world.s3.named("get_object"))
    assert all(c["VersionId"] == version for c in world.s3.named("head_object"))
    assert rows_of(world, world.part_keys("runs")[0])[0]["id"] == 1


@pytest.mark.parametrize("root", ["a1/", "assets/a1/", "team1/dbA/a9/"])
def test_source_key_is_the_root_plus_the_path(world, root):
    version = world.put("/bag/a.csv", csv_bytes(["id"], [["1"]]), root=root)
    doc = document(table("runs", "csv", [("id", "bigint")], ["bag/*.csv"], location="bag/"))
    world.extract_one(world.item("/bag/a.csv", version, tables=["runs"]), doc, root=root)
    expected = {"a1/": "a1/bag/a.csv", "assets/a1/": "assets/a1/bag/a.csv",
                "team1/dbA/a9/": "team1/dbA/a9/bag/a.csv"}[root]
    assert expected == world.keys.object_key(root, "/bag/a.csv")
    assert {c["Key"] for c in world.s3.named("get_object")} == {expected}


def test_no_source_key_is_built_by_hand():
    pattern = re.compile(r"\.lstrip\(\s*[\"']/|\.strip\(\s*[\"']/")
    for name in ("catalogExtract.py", "extractFile.py", "fargateExtract.py", "claimAndRoute.py"):
        text = open(os.path.join(LAMBDA_DIR, name), encoding="utf-8").read()
        assert not pattern.search(text), name
    assert pattern.search('key.lstrip("/")')


def test_zero_rows_write_no_part(world):
    version = world.put("/data/a.csv", csv_bytes(["id"], []))
    doc = document(table("runs", "csv", [("id", "bigint")], ["data/*.csv"]))
    result = world.extract_one(world.item("/data/a.csv", version, tables=["runs"]), doc)
    assert result["status"] == "ok" and world.part_keys("runs") == [] and result["tables"][0]["parts"] == []


def _file_index_columns():
    text = open(os.path.join(REPO_ROOT, "infra", "lib", "nestedStacks", "addon", "assetDataCatalog",
                             "fileIndexColumns.ts"), encoding="utf-8").read()
    body = text.split("FILE_INDEX_COLUMNS")[1].split("];")[0]
    return re.findall(r'name: "([a-z_]+)"', body)


def test_file_index_row_keys_follow_the_infra_list(world):
    version = world.put("/data/a.csv", csv_bytes(["id"], [["1"]]))
    doc = document(table("runs", "csv", [("id", "bigint")], ["data/*.csv"]))
    result = world.extract_one(world.item("/data/a.csv", version, tables=["runs"]), doc)
    columns = _file_index_columns()
    assert columns and "relative_key" in columns
    assert list(result["fileIndexRow"]) == columns
    identity = result["fileIndexRow"]["content_identity"]
    canonical = result["fileRow"]["contentIdentity"]
    # Both forms come from the same checksum field: the index shows the display form of the row's value.
    assert canonical and identity == world.keys.display_content_identity(canonical)
    assert result["fileIndexRow"]["schema_hash"] == SH and result["fileIndexRow"]["cataloged_at"]


def test_content_identity_forms():
    module = load_local("catalogExtract")
    assert module.content_identity({"ChecksumCRC64NVME": "AbC=", "ChecksumType": "FULL_OBJECT"}, "ff") == \
        "crc64nvme:AbC="
    assert module.content_identity({"ChecksumCRC64NVME": "AbC=", "ChecksumType": "COMPOSITE"}, "ff") == "sha256:ff"
    assert module.content_identity({}, "ff") == "sha256:ff"
    assert module.content_identity({}, None) is None


def test_index_only_without_a_checksum_has_no_identity(world):
    version = world.put("/m/a.glb", b"glTF")
    result = world.extract_one(world.item("/m/a.glb", version, mode="indexOnly"), document())
    row = result["fileIndexRow"]
    assert result["status"] == "ok" and world.s3.named("get_object") == []
    assert row["format"] == "other" and row["table_names"] == [] and row["extension"] == ".glb"
    assert row["start_time_ns"] is None and row["topics"] is None and row["message_count"] is None
    canonical = result["fileRow"]["contentIdentity"]
    assert row["content_identity"] == (world.keys.display_content_identity(canonical) if canonical else None)


def test_review_focus_1_keys_are_never_encoded(world):
    key = "/runs/day 1/a+b 100% é#2.csv"
    version = world.put(key, csv_bytes(["id"], [["1"], ["2"]]))
    doc = document(table("runs", "csv", [("id", "bigint")], ["runs/*"], location="runs/"))
    result = world.extract_one(world.item(key, version, tables=["runs"]), doc)
    assert result["fileIndexRow"]["relative_key"] == key
    part = world.part_keys("runs")[0]
    assert part.endswith(f"part-{world.keys.source_key(key)}-00000.parquet")
    assert {r["relative_key"] for r in rows_of(world, part)} == {key}


def test_csv_time_column_gives_the_range(world):
    data = csv_bytes(["t_ms"], [["1730000000123"], ["1730000000456"]])
    doc = document(table("runs", "csv", [("t_ms", "bigint")], ["runs/*.CSV"], location="runs/",
                         timeColumn="t_ms", timeUnit="ms"))
    version = world.put("/runs/Day.CSV", data)
    result = world.extract_one(world.item("/runs/Day.CSV", version, tables=["runs"]), doc)
    row = result["fileIndexRow"]
    assert row["file_name"] == "Day.CSV" and row["extension"] == ".csv" and row["format"] == "csv"
    assert row["table_names"] == ["runs"] and row["record_count"] == 2
    assert row["start_time_ns"] == 1730000000123000000 and row["end_time_ns"] == 1730000000456000000
    assert row["topics"] is None and row["message_count"] is None


def test_ndjson_format():
    assert load_local("catalogExtract").file_format("/x/a.NDJSON") == (".ndjson", "jsonl")
    assert load_local("catalogExtract").file_format("/x/noext") == ("", "other")


def test_in_place_check_writes_nothing(world):
    version = world.put("/data/a.csv", csv_bytes(["id", "v"], [["1", "2"]]))
    good = document(dict(table("t", "csv", [("id", "bigint")], ["data/*.csv"]), source="inPlace"))
    bad = document(dict(table("t", "csv", [("id", "bigint"), ("zz", "bigint")], ["data/*.csv"]), source="inPlace"))
    ok = world.extract_one(world.item("/data/a.csv", version, mode="inPlaceCheck", tables=["t"]), good)
    failed = world.extract_one(world.item("/data/a.csv", version, mode="inPlaceCheck", tables=["t"]), bad)
    assert ok["status"] == "ok" and failed["status"] == "failed" and failed["reason"] == "inPlaceHeaderMismatch"
    assert world.s3.named("put_object") == []


def test_null_version_id_is_extracted_and_recorded(monkeypatch, tmp_path):
    aws_environment(monkeypatch)
    with mock_aws():
        import boto3
        raw = boto3.client("s3", region_name="us-east-1")
        raw.create_bucket(Bucket=BUCKET)
        raw.put_object(Bucket=BUCKET, Key="a1/data/a.csv", Body=csv_bytes(["id"], [["1"]]))
        raw.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
        world = ExtractWorld.__new__(ExtractWorld)
        from sysdata_catalog_extract_world import SpyS3
        world.raw, world.s3, world.tmp = raw, SpyS3(raw), tmp_path
        world.extract, world.keys = load_local("catalogExtract"), load_local("dataCatalogKeys")
        world.stamp = load_local("catalogWrites").catalog_stamp("db1", "a1", "u1", "exec-1")
        doc = document(table("runs", "csv", [("id", "bigint")], ["data/*.csv"]))
        result = world.extract_one(world.item("/data/a.csv", "null", tables=["runs"]), doc)
        assert result["status"] == "ok"
        assert all(c["VersionId"] == "null" for c in world.s3.named("get_object") + world.s3.named("head_object"))
        assert result["fileRow"]["recordKey"] == world.keys.file_record_key("/data/a.csv", "null")
        assert result["fileIndexRow"]["version_id"] == "null"
        assert {r["version_id"] for r in rows_of(world, world.part_keys("runs")[0])} == {"null"}


def test_a_transient_read_error_raises(world):
    from botocore.exceptions import ClientError
    version = world.put("/data/a.csv", csv_bytes(["id"], [["1"]]))

    def throttled(**kwargs):
        raise ClientError({"Error": {"Code": "SlowDown", "Message": "x"}}, "GetObject")
    world.s3.client.get_object = throttled
    doc = document(table("runs", "csv", [("id", "bigint")], ["data/*.csv"]))
    with pytest.raises(world.extract.ExtractReadError):
        world.extract_one(world.item("/data/a.csv", version, tables=["runs"]), doc)


def test_a_deleted_source_version_is_skipped(world):
    version = world.put("/data/a.csv", csv_bytes(["id"], [["1"]]))
    world.raw.delete_object(Bucket=BUCKET, Key="a1/data/a.csv", VersionId=version)
    doc = document(table("runs", "csv", [("id", "bigint")], ["data/*.csv"]))
    result = world.extract_one(world.item("/data/a.csv", version, tables=["runs"]), doc)
    assert result["status"] == "skipped" and result["reason"] == "sourceVersionMissing"


def test_the_item_deadline_ends_with_extract_timeout(world, monkeypatch):
    version = world.put("/data/a.csv", csv_bytes(["id"], [[str(i)] for i in range(3000)]))
    doc = document(table("runs", "csv", [("id", "bigint")], ["data/*.csv"]))
    limits = world.extract.Limits(seconds=-1.0)
    result = world.extract_one(world.item("/data/a.csv", version, tables=["runs"]), doc, limits=limits)
    assert result["status"] == "failed" and result["reason"] == "extractTimeout"
    assert world.part_keys("runs") == []


def test_a_file_above_the_download_limit_is_skipped(world):
    version = world.put("/data/a.csv", csv_bytes(["id"], [["1"]] * 100))
    doc = document(table("runs", "csv", [("id", "bigint")], ["data/*.csv"]))
    limits = world.extract.Limits(max_file_bytes=10)
    result = world.extract_one(world.item("/data/a.csv", version, tables=["runs"]), doc, limits=limits)
    assert result["status"] == "skipped" and result["reason"] == "fileTooLargeForLambda"


@pytest.mark.parametrize("hive,value,expected", [
    ("tinyint", "127", 127), ("tinyint", "128", None), ("bigint", "9223372036854775807", 9223372036854775807),
    ("bigint", "1" * 30, None), ("double", "1e3", 1000.0), ("boolean", "TRUE", True), ("boolean", "x", None),
    ("date", "2024-01-02", dt.date(2024, 1, 2)), ("timestamp", 0, dt.datetime(1970, 1, 1)),
    ("decimal(5,2)", "1234.5", None), ("decimal(5,2)", "123.456", __import__("decimal").Decimal("123.46")), ("decimal(6,2)", "1234.5", __import__("decimal").Decimal("1234.50")),
    ("array<int>", [1, "2", "x"], [1, 2, None]), ("map<string,int>", {"a": 1}, [("a", 1)]),
])
def test_value_conversion(hive, value, expected):
    module = load_local("catalogExtract")
    types = load_local("dataCatalogGlueTypes")
    assert module.converter(types.parse_hive_type(hive))(value) == expected


def test_string_values_above_the_limit_are_null(monkeypatch):
    module = load_local("catalogExtract")
    monkeypatch.setattr(module, "STRING_VALUE_BYTES_LIMIT", 4)
    assert module._to_string("abcd") == "abcd" and module._to_string("abcde") is None


def test_large_nested_byte_sequences_are_null():
    module = load_local("catalogExtract")
    types = load_local("dataCatalogGlueTypes")
    convert = module.converter(types.parse_hive_type("array<smallint>"))
    assert convert(b"\x01" * module.NESTED_BYTES_LIMIT) == [1] * module.NESTED_BYTES_LIMIT
    assert convert(b"\x01" * (module.NESTED_BYTES_LIMIT + 1)) is None


def test_large_messages_flush_by_bytes(world, monkeypatch):
    module = world.extract
    writer = module.PartWriter(table("t", "mcap", [], ["x/*.mcap"]), "0" * 12, str(world.tmp),
                               module.Limits(row_group_bytes=100, rows_per_batch=10 ** 6))
    flushes = []
    real = writer.flush
    monkeypatch.setattr(writer, "flush", lambda: (flushes.append(len(writer.rows)), real())[1])
    for _ in range(5):
        writer.add({"log_time_ns": 1}, weight=60)
    assert flushes and flushes[0] == 2


def test_the_file_row_identity_is_the_plan_form():
    import re as _re
    module = load_local("catalogExtract")
    text = open(os.path.join(LAMBDA_DIR, "resolveSchema.py"), encoding="utf-8").read()
    block = text.split("CHECKSUM_FIELDS = ")[1].split("\n\n")[0]
    pairs = tuple(_re.findall(r'\("(Checksum[A-Z0-9]+)", "([A-Z0-9]+)"\)', block))
    assert pairs and pairs == module.PLAN_CHECKSUM_FIELDS
    head = {"ChecksumCRC64NVME": "AbC=", "ChecksumType": "FULL_OBJECT"}
    assert module.plan_identity(head) == "CRC64NVME:AbC="
    assert module.plan_identity({"ChecksumType": "COMPOSITE", "ChecksumSHA256": "x"}) is None



def _part_key(world, key, table_name="runs"):
    return f"a1/.vams-catalog/tables/{table_name}/{'k' * 12}/part-{world.keys.source_key(key)}-00000.parquet"


def test_parts_are_written_only_where_no_object_is(world):
    version = world.put("/data/a.csv", csv_bytes(["id"], [["1"]]))
    doc = document(table("runs", "csv", [("id", "bigint")], ["data/*.csv"]))
    world.extract_one(world.item("/data/a.csv", version, tables=["runs"]), doc)
    assert world.s3.named("put_object")[0]["IfNoneMatch"] == "*"


def test_a_retried_item_rewrites_its_own_part(world):
    version = world.put("/data/a.csv", csv_bytes(["id"], [["1"]]))
    doc = document(table("runs", "csv", [("id", "bigint")], ["data/*.csv"]))
    first = world.extract_one(world.item("/data/a.csv", version, tables=["runs"]), doc)
    again = world.extract_one(world.item("/data/a.csv", version, tables=["runs"]), doc)
    assert again["status"] == "ok"
    assert again["tables"][0]["parts"][0]["versionId"] != first["tables"][0]["parts"][0]["versionId"]


def test_an_object_of_another_writer_at_the_part_name_is_a_collision(world):
    version = world.put("/data/a.csv", csv_bytes(["id"], [["1"]]))
    world.raw.put_object(Bucket=BUCKET, Key=_part_key(world, "/data/a.csv"), Body=b"someone else's")
    doc = document(table("runs", "csv", [("id", "bigint")], ["data/*.csv"]))
    result = world.extract_one(world.item("/data/a.csv", version, tables=["runs"]), doc)
    assert (result["status"], result["reason"]) == ("skipped", "partNameCollision")
    body = world.raw.get_object(Bucket=BUCKET, Key=_part_key(world, "/data/a.csv"))["Body"].read()
    assert body == b"someone else's"


def test_a_delete_marker_version_is_a_missing_source(world):
    from botocore.exceptions import ClientError
    version = world.put("/data/a.csv", csv_bytes(["id"], [["1"]]))

    def marker(**kwargs):
        raise ClientError({"Error": {"Code": "MethodNotAllowed", "Message": "x"}}, "HeadObject")
    world.s3.client.head_object = marker
    doc = document(table("runs", "csv", [("id", "bigint")], ["data/*.csv"]))
    result = world.extract_one(world.item("/data/a.csv", version, tables=["runs"]), doc)
    assert (result["status"], result["reason"]) == ("skipped", "sourceVersionMissing")


def test_a_fargate_item_above_its_bound_names_the_extractor(world):
    version = world.put("/data/a.csv", csv_bytes(["id"], [["1"]] * 50))
    doc = document(table("runs", "csv", [("id", "bigint")], ["data/*.csv"]))
    limits = world.extract.Limits(max_file_bytes=10, too_large_reason="fileTooLargeForExtractor")
    result = world.extract_one(world.item("/data/a.csv", version, tables=["runs"]), doc, limits=limits)
    assert result["reason"] == "fileTooLargeForExtractor"
