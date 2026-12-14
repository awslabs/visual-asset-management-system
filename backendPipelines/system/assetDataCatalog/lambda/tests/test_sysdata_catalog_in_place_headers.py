#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The ``inPlaceCheck`` of a CSV table names the header cells the way inference named the columns and compares
them by position (live smoke D1, P10a round 3): a header that needs sanitising, such as ``Order ID,Amount ($)``,
matches the table inference built from it, and a header that no longer matches fails with the non-final
``inPlaceHeaderMismatch``."""

import pytest
from moto import mock_aws

from sysdata_catalog_aws import aws_environment
from sysdata_catalog_extract_world import ExtractWorld, document, table
from sysdata_catalog_fixtures import FakeAsset
from sysdata_catalog_harness import load_local

pytestmark = pytest.mark.unit

ROWS = 3


@pytest.fixture()
def world(monkeypatch, tmp_path):
    aws_environment(monkeypatch)
    with mock_aws():
        yield ExtractWorld(tmp_path)


def _csv(header_line: str) -> bytes:
    width = header_line.count(",") + 1
    body = "\n".join(",".join(str(row * 10 + column) for column in range(width)) for row in range(ROWS))
    return (header_line + "\n" + body + "\n").encode("utf-8")


def _in_place_document(relative_key: str, data: bytes):
    """The document inference builds for the file, with its one table read in place (what a single-header CSV
    folder gets)."""
    doc = FakeAsset().put(relative_key, data).infer().document
    assert len(doc["tables"]) == 1
    doc["tables"][0]["source"] = "inPlace"
    return doc


def _check(world, relative_key, data, doc):
    version = world.put(relative_key, data)
    item = world.item(relative_key, version, mode="inPlaceCheck", tables=[doc["tables"][0]["name"]])
    return world.extract_one(item, doc)


# Each header needs the inference rules to name it; the current-code bug compared these raw cells with the names.
HEADER_VARIANTS = {
    "spaces": "Order ID,Ship Date",
    "punctuation": "Order ID,Amount ($),qty/unit",
    "unicode": "Größe,naïve,数量",
    "duplicate after sanitising": "a b,a-b,a.b",
    "leading digits": "1st,2nd place",
    "empty names": ",x,",
    "case collisions": "Name,name,NAME",
    "extractor column names": "relative_key,version_id,value",
    "SQL reserved words": "select,from,Order",
    "padded cells": " id , Value ",
}


@pytest.mark.parametrize("header", list(HEADER_VARIANTS.values()), ids=list(HEADER_VARIANTS))
def test_a_header_matches_the_table_inference_built_from_it(world, header):
    data = _csv(header)
    doc = _in_place_document("/data/a.csv", data)
    result = _check(world, "/data/a.csv", data, doc)
    assert (result["status"], result.get("reason")) == ("ok", None), doc["tables"][0]["columns"]


def test_the_live_smoke_header_is_sanitised_by_inference():
    data = _csv("Order ID,Amount ($)")
    doc = _in_place_document("/data/a.csv", data)
    assert [c["name"] for c in doc["tables"][0]["columns"]] == ["order_id", "amount____"]


def test_a_later_file_with_trailing_columns_still_matches(world):
    doc = _in_place_document("/data/a.csv", _csv("Order ID,Amount ($)"))
    result = _check(world, "/data/b.csv", _csv("Order ID,Amount ($),Note"), doc)
    assert result["status"] == "ok"


@pytest.mark.parametrize("header", ["Amount ($),Order ID", "Order ID", "Order Id2,Amount ($)"],
                         ids=["reordered", "fewer columns", "renamed"])
def test_a_header_that_no_longer_matches_is_a_non_final_mismatch(world, header):
    doc = _in_place_document("/data/a.csv", _csv("Order ID,Amount ($)"))
    result = _check(world, "/data/b.csv", _csv(header), doc)
    assert (result["status"], result["reason"]) == ("failed", "inPlaceHeaderMismatch")
    failures = load_local("catalogFailures")
    marker = {"failureReason": result["reason"], "failedAttempts": 99, "freshRetryFailures": 5}
    assert failures.failure_kind(result["reason"]) == failures.KIND_NAMING
    assert failures.is_final(marker) is False


def test_a_user_authored_in_place_table_matches_by_sanitised_name_and_position(world):
    doc = document(dict(table("t", "csv", [("order_id", "bigint"), ("amount____", "bigint")], ["data/*.csv"]),
                        source="inPlace"))
    assert _check(world, "/data/a.csv", _csv("Order ID,Amount ($)"), doc)["status"] == "ok"


def test_a_table_without_a_header_is_not_checked(world):
    doc = document(dict(table("t", "csv", [("a", "bigint")], ["data/*.csv"], csv={"header": False}),
                        source="inPlace"))
    assert _check(world, "/data/a.csv", _csv("1,2"), doc)["status"] == "ok"


def test_a_quoted_header_uses_the_table_reader_options(world):
    data = b"'Order, ID';'Amount ($)'\n1;2\n"
    doc = document(dict(table("t", "csv", [("order__id", "bigint"), ("amount____", "bigint")], ["data/*.csv"],
                              csv={"separatorChar": ";", "quoteChar": "'"}), source="inPlace"))
    assert _check(world, "/data/a.csv", data, doc)["status"] == "ok"


@pytest.mark.parametrize("header", [" id , Value ", "relative_key,Order ID,  "], ids=["padded cells", "reserved and blank"])
def test_an_extract_table_gets_every_column_inference_declared(world, header):
    data = _csv(header)
    version = world.put("/data/a.csv", data)
    doc = FakeAsset().put("/data/a.csv", data).infer().document
    names = [c["name"] for c in doc["tables"][0]["columns"]]
    result = world.extract_one(world.item("/data/a.csv", version, tables=[doc["tables"][0]["name"]]), doc)
    assert result["status"] == "ok"
    rows = world.read_part(result["tables"][0]["parts"][0]["key"]).read().to_pylist()
    assert len(rows) == ROWS and all(row[name] is not None for row in rows for name in names)
