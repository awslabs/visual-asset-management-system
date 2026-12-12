#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Schema inference per format (spec 5.4), on real files built in the test."""

import json
import re

import pyarrow as pa
import pytest

from sysdata_catalog_fixtures import (FakeAsset, all_encodings_mcap, bag_bytes, csv_bytes, jsonl_bytes,
                                      mcap_bytes, parquet_bytes)
from sysdata_catalog_harness import load_local

inference = load_local("catalogInference")
resolve = load_local("catalogResolve")
schema = load_local("catalogSchema")

pytestmark = pytest.mark.unit

STAMP = {"vams-changesource": "workflowExecution", "vams-changeworkflowid": "system-asset-data-catalog"}


def tables_by_name(result):
    return {table["name"]: table for table in result.document["tables"]}


def column_types(table):
    return {column["name"]: column["type"] for column in table["columns"]}


def assert_valid(result):
    schema.parse_catalog_schema(resolve.schema_file_bytes(result.document))


# ----------------------------------------------------------------------------------------------- Parquet

def test_parquet_union_by_lower_cased_name_with_lossless_widening():
    asset = FakeAsset()
    asset.put("/pq/a.parquet", parquet_bytes({"Id": (pa.int32(), [1]), "Score": (pa.float32(), [1.5]),
                                              "name": (pa.string(), ["x"])}))
    asset.put("/pq/b.parquet", parquet_bytes({"id": (pa.int64(), [2]), "score": (pa.float64(), [2.5]),
                                              "extra": (pa.bool_(), [True])}))
    result = asset.infer()
    table = tables_by_name(result)["pq"]
    assert column_types(table) == {"id": "bigint", "score": "double", "name": "string", "extra": "boolean"}
    assert (table["source"], table["format"], table["location"], table["match"]) == (
        "inPlace", "parquet", "pq/", ["pq/*.parquet"])
    assert_valid(result)


def test_parquet_type_conflict_in_two_folders_makes_two_tables():
    asset = FakeAsset()
    asset.put("/one/a.parquet", parquet_bytes({"v": (pa.string(), ["x"])}))
    asset.put("/two/a.parquet", parquet_bytes({"v": (pa.int32(), [1])}))
    result = asset.infer()
    tables = tables_by_name(result)
    assert column_types(tables["one"]) == {"v": "string"} and column_types(tables["two"]) == {"v": "int"}
    assert_valid(result)


def test_parquet_conflict_inside_one_folder_is_a_string_extract_table():
    asset = FakeAsset()
    asset.put("/pq/a.parquet", parquet_bytes({"v": (pa.string(), ["x"])}))
    asset.put("/pq/b.parquet", parquet_bytes({"v": (pa.int32(), [1])}))
    table = tables_by_name(asset.infer())["pq"]
    assert column_types(table) == {"v": "string"} and table["source"] == "extract"


@pytest.mark.parametrize("arrow_type,expected,in_place", [
    (pa.int8(), "tinyint", True), (pa.int16(), "smallint", True), (pa.int64(), "bigint", True),
    (pa.float32(), "float", True), (pa.bool_(), "boolean", True), (pa.binary(), "binary", True),
    (pa.date32(), "date", True), (pa.timestamp("ms"), "timestamp", True),
    (pa.decimal128(10, 2), "decimal(10,2)", True),
    (pa.uint64(), "decimal(20,0)", False), (pa.uint8(), "smallint", False), (pa.time32("s"), "string", False),
    (pa.list_(pa.int32()), "array<int>", True), (pa.map_(pa.string(), pa.int32()), "map<string,int>", True),
    (pa.struct([("a", pa.int32()), ("B", pa.string())]), "struct<a:int,b:string>", True),
    (pa.decimal256(50, 2), "string", False),
])
def test_parquet_arrow_type_mapping(arrow_type, expected, in_place):
    asset = FakeAsset()
    asset.put("/pq/a.parquet", parquet_bytes({"c": (arrow_type, None)}))
    table = tables_by_name(asset.infer())["pq"]
    assert column_types(table) == {"c": expected}
    assert (table["source"] == "inPlace") is in_place


def test_a_parquet_folder_of_1001_files_reads_exactly_1000_footers_and_the_same_sample_twice():
    data = parquet_bytes({"id": (pa.int32(), [1])})
    asset = FakeAsset()
    for index in range(1001):
        asset.put(f"/many/part-{index:04d}.parquet", data)
    first = asset.infer()
    keys_first = asset.keys_read()
    assert len(keys_first) == inference.PARQUET_FOOTER_LIMIT == 1000
    reversed_listing = FakeAsset()
    for key in sorted(asset.objects, reverse=True):
        reversed_listing.put(key, data)
    second = reversed_listing.infer()
    assert reversed_listing.keys_read() == keys_first
    assert first.document == second.document


# ---------------------------------------------------------------------------------------------------- CSV

def csv_table(header, rows, name="d", **options):
    asset = FakeAsset()
    asset.put(f"/{name}/a.csv", csv_bytes(header, rows, **options))
    return tables_by_name(asset.infer())[name]


def test_csv_scalar_types_and_one_empty_value_makes_string():
    table = csv_table(["b", "i", "f", "s", "e"], [["true", "1", "1.5", "x", "1"], ["FALSE", "2", "2", "y", ""],
                                                  ["true", "-3", "1e3", "z", "3"]])
    assert column_types(table) == {"b": "boolean", "i": "bigint", "f": "double", "s": "string", "e": "string"}
    assert (table["source"], table["match"]) == ("inPlace", ["d/*.csv"])


def test_csv_time_columns_follow_the_millisecond_and_day_rules():
    table = csv_table(["event_time", "log_day", "log_date", "other_time", "count"],
                      [["1730000000123", "20033", "2024-11-06", "1730000000123", "1730000000123"],
                       ["1730000000999", "20034", "2024-11-07", "5", "7"]])
    types = column_types(table)
    assert types["event_time"] == "timestamp"
    assert types["log_day"] == "date"
    assert types["log_date"] == "string"
    assert types["other_time"] == "bigint"
    assert types["count"] == "bigint"


@pytest.mark.parametrize("header", ["ts", "created_at", "start_time", "TimeStamp", "obs_ts"])
def test_csv_time_header_suffixes(header):
    name = inference.sanitise_column_name(header, [], 1)
    assert column_types(csv_table([header], [["1730000000123"]])) == {name: "timestamp"}


def test_csv_leading_zero_nan_inf_and_padded_numbers_are_strings():
    table = csv_table(["zip", "x", "y", "z"], [["00123", "NaN", "inf", " 5"], ["00456", "1", "2", "6"]])
    assert set(column_types(table).values()) == {"string"}


def test_csv_integer_beyond_int64_is_not_bigint():
    assert column_types(csv_table(["n"], [["9223372036854775808"]])) == {"n": "double"}


def test_csv_with_a_line_break_in_a_field_is_extract():
    assert csv_table(["a", "b"], [["1", "two\nlines"]])["source"] == "extract"


def test_csv_reads_at_most_20_files_and_10000_rows():
    rows = [[str(i)] for i in range(10000)] + [["text"]]
    asset = FakeAsset()
    for index in range(25):
        asset.put(f"/d/f{index:02d}.csv", csv_bytes(["n"], rows))
    table = tables_by_name(asset.infer())["d"]
    assert column_types(table) == {"n": "bigint"}
    assert len({key for key, _ in asset.object_calls}) == inference.TEXT_SAMPLE_FILES == 20
    assert all(limit == inference.CSV_SAMPLE_BYTES == 8388608 for _, limit in asset.object_calls)


def test_csv_stops_at_the_sample_byte_cap_and_drops_the_cut_row():
    line = "x" * 1023 + "\n"
    body = ("a,b\n" + "".join(f"{i},{line}" for i in range(9000))).encode("utf-8")
    asset = FakeAsset()
    asset.put("/d/a.csv", body)
    assert len(body) > inference.CSV_SAMPLE_BYTES
    table = tables_by_name(asset.infer())["d"]
    assert column_types(table) == {"a": "bigint", "b": "string"}


def test_csv_files_with_different_headers_make_an_extract_table_with_the_union():
    asset = FakeAsset()
    asset.put("/d/a.csv", csv_bytes(["a", "b"], [["1", "x"]]))
    asset.put("/d/b.csv", csv_bytes(["a", "c"], [["2", "1.5"]]))
    table = tables_by_name(asset.infer())["d"]
    assert column_types(table) == {"a": "bigint", "b": "string", "c": "double"} and table["source"] == "extract"


def test_csv_column_names_are_made_valid_and_unique():
    table = csv_table(["Event Time", "event_time", "", "9lives", "relative_key", "\u00e9"], [["1"] * 6])
    assert [column["name"] for column in table["columns"]] == [
        "event_time", "event_time_2", "col_3", "c_9lives", "relative_key_2", "_"]
    assert table["source"] == "inPlace"


# ------------------------------------------------------------------------------------------- JSON Lines

def jsonl_table(rows, name="j", extension="jsonl"):
    asset = FakeAsset()
    asset.put(f"/{name}/a.{extension}", jsonl_bytes(rows))
    return tables_by_name(asset.infer())[name]


def test_jsonl_nested_types_and_mixed_scalars():
    table = jsonl_table([{"o": {"a": 1, "b": "x"}, "l": [1, 2], "m": 1, "f": 1.5, "t": True},
                         {"o": {"a": 2}, "l": [3], "m": "a", "f": 2, "t": False, "n": None}])
    types = column_types(table)
    assert types["o"] == "struct<a:bigint,b:string>"
    assert types["l"] == "array<bigint>"
    assert types["m"] == "string"
    assert types["f"] == "string"        # spec 5.4: mixed scalar types (1.5 and 2) become string
    assert types["n"] == "string"
    assert table["source"] == "extract"      # a type conflict inside one file keeps the table out of place


def test_jsonl_depth_five_is_string_at_the_fifth_level():
    assert column_types(jsonl_table([{"a": [[[[[1]]]]]}])) == {"a": "array<array<array<array<string>>>>"}


def test_jsonl_depth_four_is_kept():
    assert column_types(jsonl_table([{"a": [[[[1]]]]}])) == {"a": "array<array<array<array<bigint>>>>"}


def test_jsonl_upper_case_key_makes_the_table_extract():
    table = jsonl_table([{"Name": "x"}])
    assert column_types(table) == {"name": "string"} and table["source"] == "extract"


def test_ndjson_is_read_as_json_lines():
    rows = [{"a": 1, "b": [1.5]}]
    assert jsonl_table(rows, "n", "ndjson")["columns"] == jsonl_table(rows, "n", "jsonl")["columns"]
    assert jsonl_table(rows, "n", "ndjson")["match"] == ["n/*.ndjson"]


def test_a_folder_of_jsonl_and_ndjson_files_is_one_table_with_both_globs():
    asset = FakeAsset()
    asset.put("/j/a.jsonl", jsonl_bytes([{"a": 1}]))
    asset.put("/j/b.ndjson", jsonl_bytes([{"a": 2}]))
    assert tables_by_name(asset.infer())["j"]["match"] == ["j/*.jsonl", "j/*.ndjson"]


def test_jsonl_reads_at_most_20_files_and_10000_lines():
    rows = [{"n": i} for i in range(10000)] + [{"n": "text"}]
    asset = FakeAsset()
    for index in range(22):
        asset.put(f"/j/f{index:02d}.jsonl", jsonl_bytes(rows))
    assert column_types(tables_by_name(asset.infer())["j"]) == {"n": "bigint"}
    assert len({key for key, _ in asset.object_calls}) == 20


# ---------------------------------------------------------------------------------------- MCAP and bags

def test_mcap_one_table_per_topic_with_sanitised_unique_names():
    asset = FakeAsset()
    asset.put("/bag/a.mcap", mcap_bytes([("/imu/data", "pkg/Imu", "ros1msg", b"float64 x\n"),
                                         ("/imu.data", "pkg/Imu", "ros1msg", b"float64 x\n")]))
    result = asset.infer()
    tables = tables_by_name(result)
    assert sorted(tables) == ["imu_data", "imu_data_2"]
    assert tables["imu_data"]["topics"] == ["/imu/data"] and tables["imu_data_2"]["topics"] == ["/imu.data"]
    assert_valid(result)


def test_mcap_decodes_every_known_encoding_to_a_double_x_and_keeps_unknown_to_the_envelope():
    asset = FakeAsset()
    asset.put("/m/a.mcap", all_encodings_mcap())
    result = asset.infer()
    tables = tables_by_name(result)
    for name in ("ros2", "ros1", "proto", "json"):
        assert column_types(tables[name])["x"] == "double", name
        assert tables[name]["source"] == "extract" and tables[name]["format"] == "mcap"
        assert tables[name]["timeColumn"] == "log_time_ns" and tables[name]["timeUnit"] == "ns"
    assert column_types(tables["opaque"]) == {"payload_bytes": "bigint"}
    assert column_types(tables["ros2"]) == {
        "header": "struct<sec:int,nanosec:bigint,frame_id:string>", "x": "double", "covariance": "array<double>",
        "image__bytes": "bigint", "frame": "string", "payload_bytes": "bigint"}
    assert column_types(tables["ros1"]) == {"x": "double", "ids": "array<int>", "payload_bytes": "bigint"}
    assert column_types(tables["proto"]) == {"x": "double", "ids": "array<int>", "blob__bytes": "bigint",
                                              "inner": "struct<flag:boolean>", "payload_bytes": "bigint"}
    assert column_types(tables["json"]) == {"x": "double", "n": "bigint", "tags": "array<string>",
                                             "payload_bytes": "bigint"}
    assert_valid(result)


@pytest.mark.parametrize("options", [{"summary": False}, {"summary": False, "chunked": False},
                                     {"summary": False, "compression": "lz4"},
                                     {"summary": False, "compression": ""}])
def test_an_mcap_file_without_a_summary_is_scanned_in_full(options):
    asset = FakeAsset()
    asset.put("/m/a.mcap", mcap_bytes([("/t", "pkg/Imu", "ros1msg", b"float64 x\n")], **options))
    assert column_types(tables_by_name(asset.infer())["t"])["x"] == "double"


def test_mcap_files_in_one_folder_merge_their_topics():
    asset = FakeAsset()
    asset.put("/m/a.mcap", mcap_bytes([("/t", "pkg/A", "ros1msg", b"float64 x\n")]))
    asset.put("/m/b.mcap", mcap_bytes([("/t", "pkg/A", "ros1msg", b"float64 x\nint32 y\n"),
                                       ("/u", "pkg/B", "ros1msg", b"bool z\n")]))
    tables = tables_by_name(asset.infer())
    assert column_types(tables["t"]) == {"x": "double", "y": "int", "payload_bytes": "bigint"}
    assert sorted(tables) == ["t", "u"] and tables["t"]["match"] == ["m/*.mcap"]


def test_ros_scalar_array_nested_and_reserved_field_rules():
    definition = (b"int8 a\nuint8 b\nint16 c\nuint16 d\nint32 e\nuint32 f\nint64 g\nuint64 h\nfloat32 i\nfloat64 j\n"
                  b"string k\nbool l\ntime m\nduration n\nint32[] o\nint32[3] p\nuint8[100000] q\nuint8[4] r\n"
                  b"int32 SEQUENCE\nint32 version_id\nint32 CONST=5\npkg/Inner s\n"
                  b"================================================================================\n"
                  b"MSG: pkg/Inner\nint32 a\n")
    asset = FakeAsset()
    asset.put("/m/a.mcap", mcap_bytes([("/t", "pkg/Msg", "ros1msg", definition)]))
    types = column_types(tables_by_name(asset.infer())["t"])
    assert types == {"a": "tinyint", "b": "smallint", "c": "smallint", "d": "int", "e": "int", "f": "bigint",
                     "g": "bigint", "h": "decimal(20,0)", "i": "float", "j": "double", "k": "string",
                     "l": "boolean", "m": "struct<sec:int,nanosec:int>", "n": "struct<sec:int,nanosec:int>",
                     "o": "array<int>", "p": "array<int>", "q__bytes": "bigint", "r": "array<smallint>",
                     "sequence_2": "int", "version_id_2": "int", "s": "struct<a:int>", "payload_bytes": "bigint"}


def test_a_ros_bag_is_read_like_an_mcap_file():
    asset = FakeAsset()
    asset.put("/b/a.bag", bag_bytes([("/imu", "pkg/msg/Imu", "float64 x\nint32 n\n"),
                                     ("/odom", "pkg/msg/Odom", "float32 y\n")]))
    result = asset.infer()
    tables = tables_by_name(result)
    assert column_types(tables["imu"]) == {"x": "double", "n": "int", "payload_bytes": "bigint"}
    assert column_types(tables["odom"]) == {"y": "float", "payload_bytes": "bigint"}
    assert tables["imu"]["format"] == "bag" and tables["imu"]["match"] == ["b/*.bag"]
    assert_valid(result)


# --------------------------------------------------------------------------------------------- the rest

def test_unknown_extension_is_unmatched():
    asset = FakeAsset()
    asset.put("/scene/model.glb", b"glTF")
    asset.put("/scene/a.csv", csv_bytes(["a"], [["1"]]))
    result = asset.infer()
    assert result.unmatched_files == ["/scene/model.glb"] and result.skipped == []


def test_a_file_at_the_asset_root_forms_no_table():
    asset = FakeAsset()
    asset.put("/x.csv", csv_bytes(["a"], [["1"]]))
    result = asset.infer()
    assert result.document == {"schemaVersion": 1, "tables": []} and result.unmatched_files == ["/x.csv"]


def test_file_in_an_empty_segment_folder_forms_no_table():
    asset = FakeAsset()
    asset.put("/a/b/x.csv", csv_bytes(["a"], [["1"]]))
    asset.put("/a//b/x.csv", csv_bytes(["a"], [["1"]]))
    result = asset.infer()
    assert [table["location"] for table in result.document["tables"]] == ["a/b/"]
    assert result.unmatched_files == ["/a//b/x.csv"]
    assert result.skipped == [{"relativeFileKey": "/a//b/x.csv", "reason": "emptySegment"}]
    assert_valid(result)


def test_empty_first_segment_is_not_the_root_file():
    document = {"schemaVersion": 1, "tables": [{"name": "t", "source": "extract", "format": "csv",
                                                "location": "d/", "match": ["*.csv"]}]}
    assert inference.match_table(document, "/x.csv") is document["tables"][0]
    assert inference.match_table(document, "//x.csv") is None
    assert inference.match_table(document, "/d//x.csv") is None
    assert inference.match_table(document, "x.csv") is None
    asset = FakeAsset()
    asset.put("/x.csv", csv_bytes(["a"], [["1"]]))
    asset.put("//x.csv", csv_bytes(["a"], [["1"]]))
    assert asset.infer().unmatched_files == ["//x.csv", "/x.csv"]


def test_match_uses_fnmatchcase_on_the_key_without_its_first_slash():
    document = {"tables": [{"name": "t", "match": ["a/*.csv", "[[]x]/*"]}]}
    assert inference.match_table(document, "/a/b/c.csv") is not None
    assert inference.match_table(document, "/a/b/c.CSV") is None
    assert inference.match_table(document, "/[x]/f") is not None


def test_glob_characters_in_a_folder_name_are_escaped():
    asset = FakeAsset()
    asset.put("/we[ir]d*dir/a.csv", csv_bytes(["a"], [["1"]]))
    asset.put("/weird/a.csv", csv_bytes(["a"], [["1"]]))
    result = asset.infer()
    by_location = {table["location"]: table for table in result.document["tables"]}
    assert by_location["we[ir]d*dir/"]["match"] == ["we[[]ir]d[*]dir/*.csv"]
    assert inference.match_table(result.document, "/we[ir]d*dir/a.csv")["location"] == "we[ir]d*dir/"
    assert inference.match_table(result.document, "/weird/a.csv")["location"] == "weird/"


def test_preview_file_beside_csv_makes_the_table_extract():
    asset = FakeAsset()
    asset.put("/data/a.csv", csv_bytes(["a"], [["1"]]))
    assert tables_by_name(asset.infer())["data"]["source"] == "inPlace"
    asset.put("/data/a.csv.previewFile.png", b"png")
    assert tables_by_name(asset.infer())["data"]["source"] == "extract"


def test_hidden_segment_below_the_location_and_other_extensions_make_the_table_extract():
    for extra in ("/data/_tmp/b.csv", "/data/.hidden/b.csv", "/data/notes.txt", "/data/sub/model.glb"):
        asset = FakeAsset()
        asset.put("/data/a.csv", csv_bytes(["a"], [["1"]]))
        asset.put(extra, b"x")
        assert tables_by_name(asset.infer())["data"]["source"] == "extract", extra


def test_a_hidden_segment_above_the_location_does_not_stop_in_place():
    asset = FakeAsset()
    asset.put("/_raw/data/a.csv", csv_bytes(["a"], [["1"]]))
    assert tables_by_name(asset.infer())["data"]["source"] == "inPlace"


def test_nested_folders_emit_the_deepest_first_and_never_overlap_in_place():
    asset = FakeAsset()
    asset.put("/d/a.csv", csv_bytes(["a"], [["1"]]))
    asset.put("/d/sub/b.csv", csv_bytes(["a"], [["1"]]))
    result = asset.infer()
    assert [table["location"] for table in result.document["tables"]] == ["d/sub/", "d/"]
    assert {table["source"] for table in result.document["tables"]} == {"extract"}
    assert inference.match_table(result.document, "/d/sub/b.csv")["name"] == "sub"
    assert_valid(result)


def test_two_formats_in_one_folder_make_two_extract_tables_with_unique_names():
    asset = FakeAsset()
    asset.put("/d/a.csv", csv_bytes(["a"], [["1"]]))
    asset.put("/d/a.jsonl", jsonl_bytes([{"a": 1}]))
    result = asset.infer()
    assert sorted(tables_by_name(result)) == ["d", "d_2"]
    assert {table["source"] for table in result.document["tables"]} == {"extract"}
    assert_valid(result)


def test_files_under_catalog_are_not_data_files():
    asset = FakeAsset()
    asset.put("/catalog/tables/t/part.parquet", parquet_bytes({"a": (pa.int32(), [1])}))
    assert asset.infer().document["tables"] == []


def test_zero_table_inference_writes_a_valid_schema_file():
    asset = FakeAsset()
    asset.put("/model.glb", b"glTF")
    assert asset.infer().document == {"schemaVersion": 1, "tables": []}
    resolution = resolve.resolve_schema(None, {}, "upload", asset.infer)
    assert resolution.status == "inferred" and resolution.write_inferred is True
    schema.parse_catalog_schema(resolve.schema_file_bytes(resolution.document))
    stamped = resolve.SchemaFile(resolve.schema_file_bytes(resolution.document), "v1", STAMP)
    assert resolve.resolve_schema(stamped, {}, "upload", asset.infer).write_inferred is False


def test_the_inferred_document_is_a_fixed_point_of_resolution():
    asset = FakeAsset()
    asset.put("/data/a.csv", csv_bytes(["id", "name"], [["1", "x"]]))
    asset.put("/pq/a.parquet", parquet_bytes({"v": (pa.int32(), [1])}))
    asset.put("/m/a.mcap", all_encodings_mcap())
    first = resolve.resolve_schema(None, {}, "upload", asset.infer)
    stamped = resolve.SchemaFile(resolve.schema_file_bytes(resolve.with_written_by(first.document, "e", "t")),
                                 "v", STAMP)
    assert resolve.resolve_schema(stamped, {}, "upload", asset.infer).write_inferred is False


def test_inference_is_deterministic_for_any_listing_order():
    first, second = FakeAsset(), FakeAsset()
    objects = {"/data/a.csv": csv_bytes(["id"], [["1"]]), "/pq/a.parquet": parquet_bytes({"v": (pa.int32(), [1])}),
               "/m/a.mcap": all_encodings_mcap(), "/z/model.glb": b"x"}
    for key in objects:
        first.put(key, objects[key])
    for key in reversed(list(objects)):
        second.put(key, objects[key])
    assert json.dumps(first.infer().document) == json.dumps(second.infer().document)


@pytest.mark.parametrize("raw,taken,expected", [
    ("9lives", [], "t_9lives"), ("file_index", [], "file_index_2"), ("x" * 80, [], "x" * 63),
    ("/imu/data", [], "imu_data"), ("/imu.data", ["imu_data"], "imu_data_2"), ("Sensor-A", [], "sensor_a"),
    ("", [], "t"), ("___", [], "t"), ("\u00e9", [], "t"), ("a", ["a", "a_2"], "a_3"),
    ("x" * 63, ["x" * 63], "x" * 61 + "_2"), ("_lead", [], "lead"),
])
def test_sanitise_table_name(raw, taken, expected):
    name = inference.sanitise_table_name(raw, taken)
    assert name == expected and re.fullmatch(r"[a-z][a-z0-9_]{0,62}", name)


def test_sanitise_table_name_does_not_change_taken():
    taken = {"a"}
    inference.sanitise_table_name("a", taken)
    assert taken == {"a"}


@pytest.mark.parametrize("first,second,expected", [
    ("int", "bigint", "bigint"), ("bigint", "int", "bigint"), ("float", "double", "double"), ("int", "int", "int"),
    ("int", "string", None), ("bigint", "double", None), ("smallint", "int", None), ("float", "bigint", None)])
def test_widen_type(first, second, expected):
    assert inference.widen_type(first, second) == expected


def test_jsonl_without_a_type_conflict_stays_in_place():
    table = jsonl_table([{"a": 1, "o": {"b": "x"}, "l": [1, 2]}, {"a": 2, "o": {"b": "y"}, "l": []}])
    assert table["source"] == "inPlace"
