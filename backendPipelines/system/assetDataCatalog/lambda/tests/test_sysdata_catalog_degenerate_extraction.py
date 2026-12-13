#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Review Focus 2, the extraction half: degenerate files are skipped with a reason and never fail the item; the
good file beside them still writes its part."""

import pytest
from moto import mock_aws

from sysdata_catalog_aws import aws_environment
from sysdata_catalog_extract_world import ExtractWorld, document, real_bag, real_mcap, table
from sysdata_catalog_fixtures import csv_bytes

pytestmark = pytest.mark.unit

GOOD = csv_bytes(["id", "value"], [["1", "2"]])


def doc():
    return document(table("runs", "csv", [("id", "bigint"), ("value", "bigint")], ["data/*.csv"]),
                    table("j", "jsonl", [("a", "bigint")], ["data/*.jsonl"]),
                    table("p", "parquet", [("a", "bigint")], ["data/*.parquet"]),
                    table("m", "mcap", [], ["data/*.mcap"], topics=["/imu"]),
                    table("b", "bag", [], ["data/*.bag"], topics=["/imu"]))


TABLE_OF = {".csv": "runs", ".jsonl": "j", ".parquet": "p", ".mcap": "m", ".bag": "b"}


@pytest.fixture()
def world(monkeypatch, tmp_path):
    aws_environment(monkeypatch)
    with mock_aws():
        yield ExtractWorld(tmp_path)


def run(world, files):
    """Extract good.csv and each ``(key, bytes)``; return the results by key and assert the good file wrote."""
    results = {}
    for key, data in [("/data/good.csv", GOOD)] + files:
        version = world.put(key, data)
        extension = "." + key.rsplit(".", 1)[-1]
        results[key] = world.extract_one(world.item(key, version, tables=[TABLE_OF[extension]]), doc())
    assert results["/data/good.csv"]["status"] == "ok" and results["/data/good.csv"]["tables"][0]["parts"]
    assert not any(r["status"] == "failed" for r in results.values())
    return results


@pytest.mark.parametrize("extension", [".csv", ".jsonl", ".parquet", ".mcap", ".bag"])
def test_zero_byte_files(world, extension):
    key = "/data/empty" + extension
    result = run(world, [(key, b"")])[key]
    assert result["status"] == "skipped" and result["reason"] == "emptyFile"
    assert result["fileRow"] and result["fileIndexRow"]["relative_key"] == key


def test_header_only_csv(world):
    result = run(world, [("/data/h.csv", b"id,value\n")])["/data/h.csv"]
    assert result["status"] == "ok" and result["tables"][0]["rows"] == 0 and result["tables"][0]["parts"] == []
    assert result["fileIndexRow"]["record_count"] == 0


def test_bom_header(world):
    result = run(world, [("/data/bom.csv", "\ufeffid,value\n5,6\n".encode())])["/data/bom.csv"]
    key = result["tables"][0]["parts"][0]["key"]
    assert world.read_part(key).read().to_pylist()[0]["id"] == 5


def test_ragged_csv(world):
    result = run(world, [("/data/r.csv", b"id,value\n1,2\n3\n")])["/data/r.csv"]
    assert result["status"] == "skipped" and result["reason"] == "csvRaggedRows"
    assert result["tables"] == []


def test_truncated_mcap_and_bag(world):
    mcap = real_mcap([("/imu", "Blob", "", b"", [(1, b"\x01")])])
    bag = real_bag()
    results = run(world, [("/data/t.mcap", mcap[:-20]), ("/data/t.bag", bag[:len(bag) // 2])])
    for key in ("/data/t.mcap", "/data/t.bag"):
        assert results[key]["status"] == "skipped" and results[key]["reason"] == "truncatedContainer", key


def test_a_binary_file_with_a_csv_name_is_unreadable(world):
    result = run(world, [("/data/x.csv", b"\xff\xfe\x00\x81")])["/data/x.csv"]
    assert result["status"] == "skipped" and result["reason"] in ("unreadableFile", "csvNoHeader")


def test_a_jsonl_line_above_the_limit_is_unreadable(world, monkeypatch):
    monkeypatch.setattr(world.extract, "JSONL_LINE_BYTES_LIMIT", 8)
    result = run(world, [("/data/l.jsonl", b'{"a": 123456789}\n')])["/data/l.jsonl"]
    assert result["status"] == "skipped" and result["reason"] == "unreadableFile"
