#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Regression tests for the P8a review (2026-12-11): every reader error is a skip, no data condition makes the
inferred document invalid, the table limit and the schema parse are linear, and exclusivity is conservative.

The corpus cases come from the review scripts (t1, t2, t3, m, m2, m3, p); each fails on the first P8a commit."""

import json
import random
import struct
import time
import tracemalloc

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from sysdata_catalog_fixtures import (FakeAsset, all_encodings_mcap, bag_bytes, csv_bytes, jsonl_bytes,
                                      mcap_bytes, parquet_bytes)
from sysdata_catalog_harness import load_local

inference = load_local("catalogInference")
resolve = load_local("catalogResolve")
schema = load_local("catalogSchema")

pytestmark = pytest.mark.unit

GOOD = {"/good/good.csv": csv_bytes(["id", "value"], [["1", "x"], ["2", "y"]])}
KNOWN_REASONS = set(inference.SKIP_REASONS)


class Source:
    """Objects served through the two readers; a value is bytes or an object with ``size`` and ``read(a, b)``."""

    def __init__(self, objects=None, good=True):
        self.objects = dict(GOOD) if good else {}
        self.objects.update(objects or {})

    def put(self, key, data):
        self.objects[key] = data
        return self

    def files(self):
        return [inference.ListedFile(key, "v1", len(data) if isinstance(data, (bytes, bytearray)) else data.size)
                for key, data in self.objects.items()]

    def read_range(self, listed, start, end):
        data = self.objects[listed.relative_key]
        return bytes(data[start:end]) if isinstance(data, (bytes, bytearray)) else data.read(start, end)

    def read_object(self, listed, limit):
        return self.read_range(listed, 0, limit)

    def infer(self):
        return inference.infer_schema(self.files(), self.read_range, self.read_object)


class Generated:
    """A huge object that is never held in memory: ``prefix`` then ``fill`` repeated up to ``size`` bytes."""

    def __init__(self, size, fill=b"a", prefix=b""):
        self.size, self.fill, self.prefix = size, fill, prefix

    def read(self, start, end):
        end = min(end, self.size)
        body = (self.prefix + self.fill * max(0, end))[start:end]
        return body


def tables_by_name(result):
    return {table["name"]: table for table in result.document["tables"]}


def column_types(table):
    return {column["name"]: column["type"] for column in table["columns"]}


def skipped(result):
    return {(entry["relativeFileKey"], entry["reason"]) for entry in result.skipped if "relativeFileKey" in entry}


def assert_valid(result):
    schema.parse_catalog_schema(resolve.schema_file_bytes(result.document))
    assert {entry["reason"] for entry in result.skipped} <= KNOWN_REASONS


def assert_good_survives(result):
    assert column_types(tables_by_name(result)["good"]) == {"id": "bigint", "value": "string"}
    assert_valid(result)


# ----------------------------------------------------------------------------------------------------- H1

def test_a_csv_field_of_5000_digits_is_not_an_integer_and_does_not_abort():
    result = Source({"/d/a.csv": b"a,b\n" + b"9" * 5000 + b",1\n"}).infer()
    assert column_types(tables_by_name(result)["d"]) == {"a": "string", "b": "bigint"}   # float() overflows
    assert_good_survives(result)


def test_a_csv_field_over_the_digit_limit_with_a_letter_is_a_string():
    result = Source({"/d/a.csv": b"a\n" + b"9" * 10000 + b"x\n"}).infer()
    assert column_types(tables_by_name(result)["d"]) == {"a": "string"}


def test_the_int64_boundary_is_read_exactly():
    result = Source({"/d/a.csv": csv_bytes(["a", "b", "c"], [["9223372036854775807", "9223372036854775808", "-9223372036854775808"]])}).infer()
    assert column_types(tables_by_name(result)["d"]) == {"a": "bigint", "b": "double", "c": "bigint"}


def test_a_json_integer_of_10000_digits_is_skipped_or_string_never_an_exception():
    result = Source({"/d/a.jsonl": b'{"a":' + b"9" * 10000 + b"}\n"}).infer()
    assert_good_survives(result)


@pytest.mark.parametrize("name", ["_read_csv", "_read_jsonl", "_read_parquet", "_read_mcap", "_read_bag"])
@pytest.mark.parametrize("error", [ValueError("x"), OverflowError("x"), RecursionError("x"), MemoryError("x"),
                                   KeyError("x"), TypeError("x"), AttributeError("x"), IndexError("x"),
                                   struct.error("x"), EOFError("x"), OSError("x"), UnicodeError("x"),
                                   ZeroDivisionError("x"), AssertionError("x"), RuntimeError("x"),
                                   NotImplementedError("x")])
def test_any_reader_error_is_unreadable_file_for_that_file_only(monkeypatch, name, error):
    def broken(*_arguments):
        raise error
    monkeypatch.setattr(inference, name, broken)
    objects = {"/z/a.csv": b"a\n1\n", "/z/b.jsonl": b'{"a":1}\n', "/z/c.parquet": parquet_bytes({"a": pa.int8()}),
               "/z/d.mcap": mcap_bytes([("/t", "p/A", "ros1msg", b"int32 a\n")]), "/z/e.bag": bag_bytes()}
    result = Source(objects).infer()
    if name != "_read_csv":     # the good file is a CSV and goes through the broken reader too
        assert_good_survives(result)
    kind = {"_read_csv": "csv", "_read_jsonl": "jsonl", "_read_parquet": "parquet", "_read_mcap": "mcap",
            "_read_bag": "bag"}[name]
    broken_key = next(key for key in objects if key.endswith(kind if kind not in ("jsonl",) else "jsonl"))
    assert (broken_key, "unreadableFile") in skipped(result)


def build_corpus():
    ros = b"int32 a\nstring[] names\nfloat64[3] v\nuint8[] blob\n"
    return {
        "csv": csv_bytes(["id", "name", "event_time"], [["1", "a", "1730000000123"], ["2", "b", "1730000000124"]]),
        "jsonl": jsonl_bytes([{"a": 1, "b": {"c": [1, 2]}}, {"a": 2, "b": {"c": []}}]),
        "parquet": parquet_bytes({"a": (pa.int32(), [1, 2]), "b": (pa.list_(pa.struct([("x", pa.string())])), None),
                                  "c": (pa.map_(pa.string(), pa.int64()), None)}, rows=2),
        "mcap": mcap_bytes([("/t", "p/A", "ros1msg", ros)]),
        "mcap_nosummary_zstd": mcap_bytes([("/t", "p/A", "ros1msg", ros)], summary=False),
        "mcap_nosummary_lz4": mcap_bytes([("/t", "p/A", "ros1msg", ros)], summary=False, compression="lz4"),
        "mcap_all": all_encodings_mcap(),
        "bag": bag_bytes([("/imu", "pkg/msg/Imu", "float64 x\nint32 n\n")]),
    }


def mutations(data, rng):
    kind = rng.choice(["flip", "truncate", "insert", "delete", "fill", "duplicate", "swap"])
    buffer = bytearray(data)
    if kind == "flip":
        for _ in range(rng.randint(1, 8)):
            buffer[rng.randrange(len(buffer))] ^= 1 << rng.randrange(8)
    elif kind == "truncate":
        del buffer[rng.randrange(1, len(buffer)):]
    elif kind == "insert":
        at = rng.randrange(len(buffer))
        buffer[at:at] = bytes(rng.randrange(256) for _ in range(rng.randint(1, 64)))
    elif kind == "delete":
        at = rng.randrange(len(buffer))
        del buffer[at:at + rng.randint(1, 64)]
    elif kind == "fill":
        at = rng.randrange(len(buffer))
        length = rng.randint(1, 32)
        buffer[at:at + length] = bytes([rng.choice([0, 255, 127, 128])]) * length
    elif kind == "duplicate":
        at = rng.randrange(len(buffer))
        buffer[at:at] = buffer[at:at + rng.randint(1, 128)]
    else:
        a, b = rng.randrange(len(buffer)), rng.randrange(len(buffer))
        buffer[a], buffer[b] = buffer[b], buffer[a]
    return bytes(buffer)


EXTENSIONS = {"csv": "csv", "jsonl": "jsonl", "parquet": "parquet", "mcap": "mcap", "mcap_nosummary_zstd": "mcap",
              "mcap_nosummary_lz4": "mcap", "mcap_all": "mcap", "bag": "bag"}


@pytest.mark.parametrize("name", sorted(EXTENSIONS))
def test_fuzzing_every_reader_never_raises_and_the_document_stays_valid(name):
    corpus = build_corpus()
    rng = random.Random(f"p8a-round2-{name}")
    for iteration in range(150):
        data = corpus[name]
        for _ in range(rng.randint(1, 3)):
            data = mutations(data, rng)
        source = Source({f"/f/x.{EXTENSIONS[name]}": data})
        try:
            result = source.infer()
        except Exception as exc:  # noqa: BLE001 - the point of the test is that nothing escapes
            pytest.fail(f"{name} iteration {iteration} raised {type(exc).__name__}: {exc}")
        assert_good_survives(result)


def test_fuzzed_text_with_random_bytes_never_raises():
    rng = random.Random("p8a-round2-text")
    for iteration in range(150):
        data = bytes(rng.randrange(256) for _ in range(rng.randint(0, 300)))
        for extension in ("csv", "jsonl", "parquet", "mcap", "bag"):
            result = Source({f"/f/x.{extension}": data}).infer()
            assert_valid(result)


# ----------------------------------------------------------------------------------------------------- H2

@pytest.mark.parametrize("reserved", list(inference.EXTRACTOR_COLUMNS))
def test_a_reserved_extractor_name_is_renamed_in_every_format(reserved):
    parquet = parquet_bytes({reserved: (pa.int32(), [1])})
    objects = {"/c/a.csv": csv_bytes([reserved], [["1"]]), "/j/a.jsonl": jsonl_bytes([{reserved: 1}]),
               "/p/a.parquet": parquet,
               # a table that ends up extract through the overlap rule carries the name too
               "/o/a.jsonl": jsonl_bytes([{reserved: 1}]), "/o/e/b.jsonl": jsonl_bytes([{reserved: 1}])}
    result = Source(objects).infer()
    tables = tables_by_name(result)
    for name in ("c", "j", "p", "o", "e"):
        assert reserved not in column_types(tables[name]), name
        assert f"{reserved}_2" in column_types(tables[name]), name
    assert_good_survives(result)


def test_a_jsonl_column_named_sequence_in_an_overlapping_folder_does_not_abort_the_run():
    result = Source({"/d/a.jsonl": b'{"sequence":1}\n', "/d/e/b.jsonl": b'{"sequence":1}\n'}).infer()
    assert tables_by_name(result)["d"]["source"] == "extract"
    assert_good_survives(result)


def test_a_folder_name_of_500_open_brackets_is_skipped_with_a_reason():
    key = "/" + "[" * 500 + "/a.csv"
    result = Source({key: b"a\n1\n"}).infer()
    assert (key, "unreadableFile") in skipped(result)
    assert key in result.unmatched_files
    assert_good_survives(result)


def test_a_folder_name_whose_escaped_glob_is_exactly_at_the_limit_is_kept_and_one_over_is_skipped():
    fits = "/" + "[" * ((inference.GLOB_LIMIT - 10) // 3) + "/a.csv"
    over = "/" + "[" * ((inference.GLOB_LIMIT - 10) // 3 + 1) + "/a.csv"
    result = Source({fits: b"a\n1\n", over: b"a\n1\n"}).infer()
    assert (over, "unreadableFile") in skipped(result)
    assert (fits, "unreadableFile") not in skipped(result)
    assert_good_survives(result)


def test_a_table_the_schema_would_refuse_is_dropped_with_its_files_reported(monkeypatch):
    monkeypatch.setattr(inference, "_globs", lambda folder, files, kind: ["x" * 2000] if folder == "bad/" else
                        ["%s*.csv" % folder])
    result = Source({"/bad/a.csv": b"a\n1\n"}).infer()
    assert (("/bad/a.csv", "unreadableFile")) in skipped(result)
    assert "bad" not in tables_by_name(result)
    assert_good_survives(result)


def test_topics_the_schema_cannot_hold_are_dropped_not_fatal():
    topics = [("/ok", "p/A", "ros1msg", b"int32 a\n"), ("/" + "t" * 600, "p/A", "ros1msg", b"int32 a\n"),
              ("", "p/A", "ros1msg", b"int32 a\n")]
    result = Source({"/m/a.mcap": mcap_bytes(topics)}).infer()
    assert sorted(name for name, table in tables_by_name(result).items() if table["format"] == "mcap") == ["ok"]
    assert ("/m/a.mcap", "unreadableFile") in skipped(result)
    assert_good_survives(result)


def test_a_key_that_is_not_utf_8_text_is_skipped():
    result = Source({"/d/\ud800.csv": b"a\n1\n"}).infer()
    assert_good_survives(result)


def test_decimal_with_a_negative_scale_is_a_string_and_not_exact():
    state = {"exact": True}
    node = inference._arrow_node(pa.decimal128(10, -2), 1, state, inference._Counter())
    assert node == "string" and state["exact"] is False


NAME_POOL = ["a", "A", "[", "]", "*", "?", "'", '"', "`", "%", "+", "#", " ", "\u540d", "\u00e9", "-", "_", ".", "..",
             "_x", ".x", "\x01", "x" * 300, "file_index", "catalog", "9", "select", ""]


def test_random_file_names_never_make_the_document_invalid():
    rng = random.Random("p8a-round2-names")
    csv = b"a\n1\n"
    for iteration in range(120):
        objects = {}
        for _ in range(rng.randint(1, 6)):
            parts = [rng.choice(NAME_POOL) for _ in range(rng.randint(1, 4))]
            name = "/" + "/".join(parts) + rng.choice(["/a.csv", "/a.jsonl", "/a.parquet", "/a.mcap", "/a.txt"])
            objects[name] = csv if name.endswith(".csv") else (
                b'{"a":1}\n' if name.endswith(".jsonl") else (
                    parquet_bytes({"a": (pa.int8(), [1])}) if name.endswith(".parquet") else b"x"))
        try:
            result = Source(objects, good=False).infer()
        except Exception as exc:  # noqa: BLE001
            pytest.fail(f"iteration {iteration} {sorted(objects)} raised {type(exc).__name__}: {exc}")
        assert_valid(result)


def test_random_column_names_never_make_the_document_invalid():
    rng = random.Random("p8a-round2-columns")
    for iteration in range(60):
        names = [rng.choice(NAME_POOL + list(inference.EXTRACTOR_COLUMNS) + ["payload_bytes"])
                 for _ in range(rng.randint(1, 8))]
        csv_text = (",".join('"%s"' % name.replace('"', '""') for name in names) + "\n"
                    + ",".join(["1"] * len(names)) + "\n").encode("utf-8")
        json_row = {name: 1 for name in names}
        objects = {"/c/a.csv": csv_text, "/j/a.jsonl": jsonl_bytes([json_row]), "/o/a.jsonl": jsonl_bytes([json_row]),
                   "/o/e/b.jsonl": jsonl_bytes([json_row])}
        try:
            result = Source(objects, good=False).infer()
        except Exception as exc:  # noqa: BLE001
            pytest.fail(f"iteration {iteration} {names} raised {type(exc).__name__}: {exc}")
        assert_valid(result)


# ----------------------------------------------------------------------------------------------------- H3

def distinct_topics(file_index, count=inference.MCAP_CHANNEL_LIMIT):
    return [(f"/f{file_index}/t{i}", "pkg/A", "ros1msg", b"int32 a\n") for i in range(count)]


def test_the_table_limit_is_linear_in_the_number_of_files():
    corpus = {index: mcap_bytes(distinct_topics(index)) for index in range(8)}
    timings, peaks = {}, {}
    for count in (1, 2, 4, 8):
        source = Source({f"/m/f{index}.mcap": corpus[index] for index in range(count)})
        tracemalloc.start()
        started = time.perf_counter()
        result = source.infer()
        timings[count] = time.perf_counter() - started
        peaks[count] = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        assert len(result.document["tables"]) == inference.MAX_TABLES
        assert len(result.skipped) <= inference.MAX_SKIPPED_ENTRIES + 4
        assert result.skipped_total >= count
    # Quadratic growth would make 8 files cost about 60 times one file; linear costs 8 times (+ fixed costs).
    assert timings[8] <= 16 * timings[1] + 1.0, timings
    assert peaks[8] <= 16 * peaks[1] + 20 * 1024 * 1024, peaks


def test_the_skipped_list_is_capped_and_the_rest_counted_per_reason():
    files = {f"/e//{index:05d}.csv": b"" for index in range(inference.MAX_SKIPPED_ENTRIES + 500)}
    result = Source(files).infer()
    assert len(result.skipped) == inference.MAX_SKIPPED_ENTRIES + 1
    assert result.skipped[-1] == {"moreSkipped": 500, "reason": "emptySegment"}
    assert result.skipped_total == inference.MAX_SKIPPED_ENTRIES + 500
    assert_good_survives(result)


def test_the_unmatched_list_is_capped_and_counted():
    original = inference.MAX_UNMATCHED_ENTRIES
    inference.MAX_UNMATCHED_ENTRIES = 5
    try:
        result = Source({f"/x/f{index}.glb": b"x" for index in range(12)}).infer()
    finally:
        inference.MAX_UNMATCHED_ENTRIES = original
    assert len(result.unmatched_files) == 5 and result.unmatched_total == 12


def test_inferred_matching_equals_match_table_for_inferred_documents():
    rng = random.Random("p8a-round2-owner")
    objects = {}
    for index in range(40):
        folder = "/".join(rng.choice(["a", "b", "c", "[x]"]) for _ in range(rng.randint(1, 3)))
        objects[f"/{folder}/f{index}.{rng.choice(['csv', 'jsonl', 'glb'])}"] = (
            b"a\n1\n" if index % 2 == 0 else b'{"a":1}\n')
    source = Source(objects, good=False)
    result = source.infer()
    expected = sorted(key for key in objects if inference.match_table(result.document, key) is None)
    assert result.unmatched_files == expected


def test_post_processing_runs_under_the_total_deadline(monkeypatch):
    objects = {f"/x/f{index}.glb": b"x" for index in range(12000)}
    calls = {"count": 0}
    state = {"limit": None}

    def clock():
        calls["count"] += 1
        return 0 if state["limit"] is None or calls["count"] <= state["limit"] else 10 ** 6
    monkeypatch.setattr(inference, "_clock", clock)
    Source(objects, good=False).infer()
    total = calls["count"]
    calls["count"], state["limit"] = 0, total - 1
    with pytest.raises(inference.InferenceLimitExceeded):
        Source(objects, good=False).infer()


# ----------------------------------------------------------------------------------------------------- M1

def raw_mcap(summary):
    def string(value):
        return struct.pack("<I", len(value)) + value

    def record(opcode, body):
        return bytes([opcode]) + struct.pack("<Q", len(body)) + body

    magic = b"\x89MCAP0\r\n"
    out = magic + record(1, string(b"") + string(b"")) + record(0x0F, struct.pack("<I", 0))
    start = len(out)
    out += summary + record(2, struct.pack("<QQI", start, 0, 0)) + magic
    return out


def raw_schema_and_channels(schema_text, channels):
    def string(value):
        return struct.pack("<I", len(value)) + value

    def record(opcode, body):
        return bytes([opcode]) + struct.pack("<Q", len(body)) + body

    out = record(3, struct.pack("<H", 1) + string(b"pkg/Msg") + string(b"ros2msg") + string(schema_text))
    for index in range(channels):
        out += record(4, struct.pack("<HH", index, 1) + string(b"t%d" % index) + string(b"cdr")
                      + struct.pack("<I", 0))
    return out


def test_one_shared_megabyte_schema_on_4096_channels_is_parsed_once():
    line = b"# comment line padding padding padding padding padding\n"
    text = (line * 20000)[:1000000] + b"int32 a\n"
    data = raw_mcap(raw_schema_and_channels(text, 4096))
    assert len(data) < 1.2 * 1024 * 1024
    started = time.perf_counter()
    result = Source({"/m/a.mcap": data}).infer()
    assert time.perf_counter() - started < 5.0
    assert len([t for t in result.document["tables"] if t["format"] == "mcap"]) == 63
    assert_good_survives(result)


def test_the_schema_parse_cache_parses_a_shared_definition_once(monkeypatch):
    calls = {"count": 0}
    real = inference._topic_columns

    def counting(*arguments):
        calls["count"] += 1
        return real(*arguments)
    monkeypatch.setattr(inference, "_topic_columns", counting)
    Source({"/m/a.mcap": mcap_bytes([(f"/t{i}", "p/A", "ros1msg", b"int32 a\n") for i in range(50)])}).infer()
    assert calls["count"] == 1


def test_distinct_definitions_over_the_total_byte_cap_make_the_file_unreadable(monkeypatch):
    monkeypatch.setattr(inference, "MCAP_SCHEMA_TOTAL_LIMIT", 100)
    topics = [(f"/t{i}", "p/A", "ros1msg", b"int32 a%d\n" % i + b"#" * 40) for i in range(5)]
    result = Source({"/m/a.mcap": mcap_bytes(topics)}).infer()
    assert ("/m/a.mcap", "unreadableFile") in skipped(result)
    assert_good_survives(result)


def test_the_message_definition_parse_stops_at_the_file_deadline(monkeypatch):
    ticks = {"now": 0.0}

    def clock():
        ticks["now"] += 1.0
        return ticks["now"]
    monkeypatch.setattr(inference, "_clock", clock)
    monkeypatch.setattr(inference, "FILE_SECONDS_LIMIT", 5.0)
    monkeypatch.setattr(inference, "TOTAL_SECONDS_LIMIT", 10 ** 9)
    text = b"# c\n" * 50000 + b"int32 a\n"
    result = Source({"/m/a.mcap": raw_mcap(raw_schema_and_channels(text, 2))}).infer()
    assert ("/m/a.mcap", "unreadableFile") in skipped(result)


def test_two_thousand_chunk_bombs_stop_at_the_file_deadline(monkeypatch):
    import zstandard
    compressed = zstandard.ZstdCompressor(level=1).compress(b"\x00" * (4 * 1024 * 1024))

    def chunk():
        body = (struct.pack("<QQQI", 0, 0, 4 * 1024 * 1024, 0) + struct.pack("<I", 4) + b"zstd"
                + struct.pack("<Q", len(compressed)) + compressed)
        return bytes([6]) + struct.pack("<Q", len(body)) + body

    magic = b"\x89MCAP0\r\n"
    data = (magic + bytes([1]) + struct.pack("<Q", 8) + struct.pack("<I", 0) * 2 + chunk() * 200
            + bytes([0x0F]) + struct.pack("<Q", 4) + struct.pack("<I", 0)
            + bytes([2]) + struct.pack("<Q", 20) + struct.pack("<QQI", 0, 0, 0) + magic)
    monkeypatch.setattr(inference, "FILE_SECONDS_LIMIT", 0.2)
    started = time.perf_counter()
    result = Source({"/m/a.mcap": data}).infer()
    assert time.perf_counter() - started < 10
    assert any(key == "/m/a.mcap" for key, _ in skipped(result))
    assert_good_survives(result)


# ----------------------------------------------------------------------------------------- M4 and the rest

def test_an_empty_segment_key_under_an_in_place_folder_keeps_it_out_of_in_place():
    result = Source({"/d/c.csv": b"a\n1\n", "/d//a.csv": b"a\n1\n"}).infer()
    assert tables_by_name(result)["d"]["source"] == "extract"
    assert ("/d//a.csv", "emptySegment") in skipped(result)
    assert "/d//a.csv" in result.unmatched_files
    assert_good_survives(result)


def test_an_empty_segment_key_elsewhere_does_not_change_an_unrelated_table():
    result = Source({"/e//a.csv": b"a\n1\n"}).infer()
    assert tables_by_name(result)["good"]["source"] == "inPlace"


def test_the_location_may_hold_quotes_and_unicode_raw_and_the_document_is_valid():
    key = "/d/we\"ird`n'ame ; x/a.csv"
    other = "/d/\u540d\u524d%41/x.csv"
    result = Source({key: b"a\n1\n", other: b"a\n1\n"}).infer()
    locations = {table["location"] for table in result.document["tables"]}
    assert {"d/we\"ird`n'ame ; x/", "d/\u540d\u524d%41/"} <= locations
    assert_valid(result)


def test_json_lines_infinity_through_an_exponent_is_unreadable():
    result = Source({"/j/a.jsonl": b'{"a":1e999}\n', "/k/a.jsonl": b'{"a":-1e999}\n'}).infer()
    assert ("/j/a.jsonl", "unreadableFile") in skipped(result)
    assert ("/k/a.jsonl", "unreadableFile") in skipped(result)
    assert_good_survives(result)


def test_a_json_lines_list_of_30000_numbers_is_read():
    data = b'{"a":[' + b",".join([b"1"] * 30000) + b"]}\n"
    assert column_types(tables_by_name(Source({"/j/a.jsonl": data}).infer())["j"]) == {"a": "array<bigint>"}


@pytest.mark.parametrize("payload", [b'{"a":NaN}\n', b'{"a":Infinity}\n', b'{"a":"\xff"}\n', b'{"\\ud800":1}\n'])
def test_json_lines_edge_values_are_skipped_or_sanitised(payload):
    assert_good_survives(Source({"/j/a.jsonl": payload}).infer())


def test_review_corpus_one_gigabyte_lines_and_wide_files_are_bounded():
    objects = {
        "/c/a.csv": Generated(1 << 30, b"a"),
        "/c2/a.jsonl": Generated(1 << 30, b"1", b'{"a":'),
        "/c3/a.csv": b",".join(b"c%d" % i for i in range(100000)) + b"\n",
        "/c4/a.csv": b'a,b\n"' + b"x" * (7 << 20),
        "/c5/a.csv": b"\xff\xfe,a\n1,2\n",
    }
    result = Source(objects).infer()
    for key in ("/c/a.csv", "/c2/a.jsonl", "/c3/a.csv", "/c4/a.csv", "/c5/a.csv"):
        assert (key, "unreadableFile") in skipped(result), key
    assert_good_survives(result)


def test_review_corpus_parquet_shapes():
    deep = pa.int32()
    for level in range(60):
        deep = pa.list_(deep) if level % 2 else pa.struct([("a", deep)])
    buffer = pa.BufferOutputStream()
    pq.write_table(pa.table({"c": pa.array([None], type=deep)}), buffer)
    objects = {
        "/deep/a.parquet": buffer.getvalue().to_pybytes(),
        "/wide/a.parquet": parquet_bytes({f"c{i}": (pa.int8(), [1]) for i in range(5000)}),
        "/names/a.parquet": parquet_bytes({"x" * 100000: (pa.int8(), [1]), "`;\n\x00": (pa.int8(), [1]),
                                           "\u00c4\u00d6": (pa.int8(), [2]), "A": (pa.int8(), [1]),
                                           "a": (pa.int8(), [1])}),
        "/map/a.parquet": parquet_bytes({"m": (pa.map_(pa.string(), pa.int32()), None)}),
    }
    result = Source(objects).infer()
    assert ("/wide/a.parquet", "unreadableFile") in skipped(result)
    names = [column["name"] for column in tables_by_name(result)["names"]["columns"]]
    assert len(names) == len(set(names)) == 5 and all(len(name) <= 128 for name in names)
    assert tables_by_name(result)["map"]["columns"][0]["type"] == "map<string,int>"
    assert_good_survives(result)


def test_review_corpus_mcap_shapes():
    chunk_body = struct.pack("<QQQI", 0, 0, 64 * 1024 * 1024, 0) + struct.pack("<I", 4) + b"zstd"
    import zstandard
    compressed = zstandard.ZstdCompressor(level=1).compress(b"\x00" * (64 * 1024 * 1024 + 1))
    record = bytes([6]) + struct.pack("<Q", len(chunk_body) + 8 + len(compressed)) + chunk_body + struct.pack(
        "<Q", len(compressed)) + compressed
    objects = {
        "/m/zero.mcap": raw_mcap(b"") if False else b"\x89MCAP0\r\n" + record + b"\x89MCAP0\r\n",
        "/m/protogarbage.mcap": raw_mcap(raw_schema_and_channels(b"x", 1).replace(b"ros2msg", b"protobuf")),
    }
    result = Source(objects).infer()
    assert_good_survives(result)
