#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Regression tests for the review of the inference reader: the document-size budget, a failed read versus a bad file, the
per-key cost, the guard around building a table, and one rule for JSON type conflicts.

The corpus cases come from review-logs/round2 (r2_h2size.py, r2_inject.py, r2_deep.py)."""

import time

import pyarrow as pa
import pytest

from sysdata_catalog_fixtures import csv_bytes, jsonl_bytes, mcap_bytes, parquet_bytes
from sysdata_catalog_harness import load_local
from test_sysdata_catalog_round2_inference import Source as _Source
from test_sysdata_catalog_round2_inference import assert_valid, column_types, skipped, tables_by_name

inference = load_local("catalogInference")
resolve = load_local("catalogResolve")
schema = load_local("catalogSchema")

pytestmark = pytest.mark.unit

GOOD_CSV = csv_bytes(["id", "value"], [["1", "x"], ["2", "y"]])


class Source(_Source):
    """The earlier helper, bound to this file's copy of the module (each ``load_local`` makes a new one)."""

    def infer(self):
        return inference.infer_schema(self.files(), self.read_range, self.read_object)


def header(columns, prefix="c"):
    return (",".join(f"{prefix}{i}" for i in range(columns)) + "\n").encode("utf-8")


def assert_fits(result):
    raw = inference.validated_schema_bytes(result.document)
    assert len(raw) <= inference.DOCUMENT_BYTES_BUDGET < schema.MAX_SCHEMA_BYTES
    assert_valid(result)
    return raw


# ------------------------------------------------------------------------------------------------- H1

def test_twenty_folders_of_512_columns_no_longer_abort_the_run():
    source = Source({f"/f{i:02d}/a.csv": header(512) for i in range(20)}, good=False)
    result = source.infer()
    assert_fits(result)
    left_out = {key for key, reason in skipped(result) if reason == "documentTooLarge"}
    kept = {table["location"] for table in result.document["tables"]}
    assert left_out and len(kept) + len(left_out) == 20
    assert all(key.split("/")[1] + "/" not in kept for key in left_out)
    # The tables kept are the first ones in the order the module reads folders, so a rerun gives the same document.
    assert result.document == source.infer().document


def test_the_budget_is_the_serialised_size_the_writer_uses():
    result = Source({f"/f{i:02d}/a.csv": header(512) for i in range(20)}, good=False).infer()
    raw = resolve.schema_file_bytes(result.document)
    assert raw == inference.serialise_schema(result.document) == inference.validated_schema_bytes(result.document)
    assert len(raw) <= inference.DOCUMENT_BYTES_BUDGET
    stamped = inference.validated_schema_bytes(result.document, "e" * 128, "2026-12-12T00:00:00Z")
    assert len(stamped) <= schema.MAX_SCHEMA_BYTES
    assert resolve.with_written_by(result.document, "e" * 128, "2026-12-12T00:00:00Z")["writtenBy"]["kind"] == "inferred"
    assert schema.parse_catalog_schema(stamped)["writtenBy"]["executionId"] == "e" * 128


def test_validated_schema_bytes_refuses_an_invalid_document_with_a_rule_id_only():
    with pytest.raises(inference.InferenceDocumentInvalid) as raised:
        inference.validated_schema_bytes({"schemaVersion": 1, "tables": [{"name": "x"}]})
    assert raised.value.rule == "jsonSchema"
    with pytest.raises(inference.InferenceDocumentInvalid) as raised:
        inference.validated_schema_bytes({"schemaVersion": 1, "tables": [], "description": "x" * 300000})
    assert raised.value.rule in ("tooLarge", "jsonSchema")


def test_a_table_over_the_budget_alone_is_left_out_and_later_small_tables_are_kept():
    row = {("column_%03d" % i).ljust(100, "y"): {("f%02d" % j).ljust(58, "x"): 1 for j in range(25)}
           for i in range(512)}
    line = jsonl_bytes([row])
    assert len(line) < inference.JSONL_LINE_BYTES_LIMIT
    result = Source({"/aaa/a.jsonl": line, "/zzz/a.csv": GOOD_CSV}, good=False).infer()
    assert_fits(result)
    assert ("/aaa/a.jsonl", "documentTooLarge") in skipped(result)
    assert "zzz" in tables_by_name(result) and "aaa" not in tables_by_name(result)


@pytest.mark.parametrize("folders", [1, 10, 14, 20, 40, 64, 80])
@pytest.mark.parametrize("columns", [1, 64, 110, 256, 512])
def test_document_size_sweep_over_table_and_column_counts(folders, columns):
    source = Source({f"/f{i:02d}/a.csv": header(columns, prefix="c" + "x" * 40) for i in range(folders)}, good=False)
    result = source.infer()
    raw = assert_fits(result)
    tables = len(result.document["tables"])
    assert tables == min(folders, inference.MAX_TABLES) or any(
        reason == "documentTooLarge" for _, reason in skipped(result)) or result.skipped_total
    if tables < min(folders, inference.MAX_TABLES):
        assert result.skipped_total >= folders - tables
        assert len(raw) > inference.DOCUMENT_BYTES_BUDGET * 0.5 or tables == inference.MAX_TABLES


def test_long_column_names_and_types_are_inside_the_sweep():
    names = ",".join(("x%d" % i).ljust(120, "y") for i in range(512)).encode("utf-8") + b"\n"
    result = Source({f"/g{i}/a.csv": names for i in range(8)}, good=False).infer()
    assert_fits(result)
    assert any(reason == "documentTooLarge" for _, reason in skipped(result))


def test_wide_mcap_topics_stop_at_the_budget():
    fields = b"".join(b"float64 field_number_%03d\n" % i for i in range(480))
    topics = [(f"/t{i}", "pkg/A", "ros1msg", fields) for i in range(64)]
    result = Source({"/m/a.mcap": mcap_bytes(topics)}, good=False).infer()
    assert_fits(result)
    assert ("/m/a.mcap", "documentTooLarge") in skipped(result)
    assert 0 < len(result.document["tables"]) < 64


def test_the_aggregate_count_survives_a_long_list_of_left_out_files():
    files = {f"/f{i:02d}/a.csv": header(512) for i in range(40)}
    result = Source(files, good=False).infer()
    assert result.skipped_total >= 20
    assert_fits(result)


# ------------------------------------------------------------------------------------------------- M1

class Throttled(Exception):
    """Looks like botocore's ClientError: a ``response`` dict with an error code."""

    def __init__(self, code="Throttling"):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class ReadTimeout(Exception):
    pass


ERRORS = [Throttled(), Throttled("SlowDown"), Throttled("InternalError"), Throttled("ServiceUnavailable"),
          ReadTimeout("timed out"), ConnectionResetError("reset"), TimeoutError("t"), OSError("io"),
          RuntimeError("anything the transport raises")]


def broken_source(files, reader_error, only=None):
    source = Source(files)
    original_range, original_object = source.read_range, source.read_object

    def fail(listed, *arguments):
        if only is None or listed.relative_key == only:
            raise reader_error
        return original_range(listed, *arguments)

    def fail_object(listed, limit):
        if only is None or listed.relative_key == only:
            raise reader_error
        return original_object(listed, limit)
    source.read_range, source.read_object = fail, fail_object
    return source


@pytest.mark.parametrize("error", ERRORS, ids=lambda e: type(e).__name__ + str(e)[:12])
@pytest.mark.parametrize("name,payload", [
    ("csv", GOOD_CSV), ("jsonl", jsonl_bytes([{"a": 1}])), ("parquet", parquet_bytes({"a": (pa.int32(), [1])})),
    ("mcap", mcap_bytes([("/t", "p/A", "ros1msg", b"int32 a\n")])),
    ("mcap_nosummary", mcap_bytes([("/t", "p/A", "ros1msg", b"int32 a\n")], summary=False)),
])
def test_a_failed_read_fails_the_run_and_never_reports_a_file_unreadable(error, name, payload):
    extension = "mcap" if name.startswith("mcap") else name
    source = broken_source({f"/x/a.{extension}": payload}, error)
    with pytest.raises(inference.InferenceReadError) as raised:
        source.infer()
    assert raised.value.__cause__ is error or isinstance(raised.value.__cause__, type(error))
    assert str(raised.value) == "a read of the asset failed"


def test_a_throttled_read_of_a_good_file_never_yields_an_ok_result_with_zero_tables():
    source = broken_source({"/x/a.csv": GOOD_CSV}, Throttled(), only="/x/a.csv")
    with pytest.raises(inference.InferenceReadError):
        source.infer()


def test_a_read_that_fails_after_the_first_bytes_still_fails_the_run():
    data = parquet_bytes({"a": (pa.int32(), list(range(100)))})
    source = Source({"/p/a.parquet": data})
    calls = {"count": 0}
    real = source.read_range

    def flaky(listed, start, end):
        calls["count"] += 1
        if calls["count"] > 2:
            raise Throttled()
        return real(listed, start, end)
    source.read_range = flaky
    with pytest.raises(inference.InferenceReadError):
        source.infer()
    assert calls["count"] >= 3


def test_a_read_error_inside_an_mcap_summary_scan_is_not_swallowed_by_the_library_wrapper():
    data = mcap_bytes([("/t", "p/A", "ros1msg", b"int32 a\n")], summary=False)
    source = Source({"/m/a.mcap": data})
    real = source.read_range
    state = {"calls": 0}

    def flaky(listed, start, end):
        state["calls"] += 1
        if state["calls"] > 4:
            raise ReadTimeout("timed out")
        return real(listed, start, end)
    source.read_range = flaky
    with pytest.raises(inference.InferenceReadError):
        source.infer()


def test_an_error_the_caller_already_wrapped_passes_through_unchanged():
    wrapped = inference.InferenceReadError("mine")
    with pytest.raises(inference.InferenceReadError) as raised:
        broken_source({"/x/a.csv": GOOD_CSV}, wrapped).infer()
    assert raised.value is wrapped


def test_a_failed_read_of_one_file_among_good_ones_still_fails_the_run():
    source = broken_source({"/x/a.csv": GOOD_CSV, "/y/b.csv": GOOD_CSV}, Throttled(), only="/y/b.csv")
    with pytest.raises(inference.InferenceReadError):
        source.infer()


def test_parse_errors_of_the_bytes_stay_unreadable_and_do_not_fail_the_run():
    result = Source({"/x/a.csv": b"\xff\xfe,a\n", "/x/b.jsonl": b"{bad\n", "/x/c.parquet": b"PAR1" * 10,
                     "/x/d.mcap": b"\x89MCAP0\r\n" * 5}).infer()
    assert {reason for _, reason in skipped(result)} == {"unreadableFile"}
    assert "good" in tables_by_name(result)


# ------------------------------------------------------------------------------------------------- Lows

def test_a_column_building_error_after_a_good_read_skips_the_group_not_the_run(monkeypatch):
    def broken(_node):
        raise ValueError("boom")
    monkeypatch.setattr(inference, "render_type", broken)
    result = Source({"/j/a.jsonl": jsonl_bytes([{"a": 1}]), "/p/a.parquet": parquet_bytes({"a": (pa.int8(), [1])}),
                     "/m/a.mcap": mcap_bytes([("/t", "p/A", "ros1msg", b"int32 a\n")])}).infer()
    assert {("/j/a.jsonl", "unreadableFile"), ("/p/a.parquet", "unreadableFile"),
            ("/m/a.mcap", "unreadableFile")} <= skipped(result)
    assert "good" in tables_by_name(result)


def test_the_group_guard_does_not_swallow_a_failed_read_or_the_time_limit(monkeypatch):
    def broken(*_arguments):
        raise inference.InferenceReadError("x")
    monkeypatch.setattr(inference, "render_type", broken)
    with pytest.raises(inference.InferenceReadError):
        Source({"/j/a.jsonl": jsonl_bytes([{"a": 1}])}).infer()


def test_deep_keys_cost_a_bounded_number_of_prefix_tests_per_key():
    base = "/" + "/".join(["a"] * 60) + "/"
    files = {base + f"k{i}.bin": b"x" for i in range(30000)}
    files["/a/x.csv"] = GOOD_CSV
    started = time.perf_counter()
    result = Source(files, good=False).infer()
    assert time.perf_counter() - started < 10
    assert result.unmatched_total == 30000


def test_a_file_deeper_than_the_depth_limit_is_skipped_and_one_at_the_limit_is_kept():
    at_limit = "/" + "/".join(["a"] * inference.FOLDER_DEPTH_LIMIT) + "/x.csv"
    over = "/" + "/".join(["a"] * (inference.FOLDER_DEPTH_LIMIT + 1)) + "/x.csv"
    result = Source({at_limit: GOOD_CSV, over: GOOD_CSV}, good=False).infer()
    assert (over, "unreadableFile") in skipped(result)
    assert (at_limit, "unreadableFile") not in skipped(result)
    assert_valid(result)


def test_first_owner_equals_match_table_on_a_random_listing():
    objects = {}
    for index in range(30):
        objects[f"/{'/'.join(['a', 'b', '[c]'][: 1 + index % 3])}/f{index}.{['csv', 'jsonl', 'glb'][index % 3]}"] = (
            GOOD_CSV if index % 3 == 0 else b'{"a":1}\n')
    result = Source(objects, good=False).infer()
    for key in objects:
        assert (inference._first_owner(result.document["tables"], key) is None) == (
            inference.match_table(result.document, key) is None)


@pytest.mark.parametrize("rows,expected", [
    ([{"a": 1}, {"a": 1.5}], "extract"), ([{"a": 1}, {"a": "x"}], "extract"), ([{"a": [1, "x"]}], "extract"),
    ([{"a": [1, 2]}, {"a": []}], "inPlace"), ([{"a": 1}, {"a": 2}], "inPlace"), ([{"a": None}, {"a": 2}], "inPlace"),
])
def test_a_json_type_conflict_makes_the_table_extract_in_one_file_and_across_files(rows, expected):
    one_file = Source({"/j/a.jsonl": jsonl_bytes(rows)}).infer()
    assert tables_by_name(one_file)["j"]["source"] == expected
    two_files = Source({"/j/a.jsonl": jsonl_bytes(rows[:1]), "/j/b.jsonl": jsonl_bytes(rows[1:] or rows[:1])}).infer()
    assert tables_by_name(two_files)["j"]["source"] == expected
    if expected == "extract" and len(rows) > 1:
        assert column_types(tables_by_name(one_file)["j"]) == column_types(tables_by_name(two_files)["j"])
