#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Inference and planning of a bag far above the whole-file bound, laid out as the live check's generator writes it:
a head with a schema, a channel and messages, then gigabytes of filler records, then messages, a summary section and
the footer. Inference reads the summary at the end (it never scans such a file from the start), so the bag gets its
``/t`` table, and the plan routes the extract item to the Fargate extractor, where the ranged read takes it.

A file of the same size with no summary section is refused as ``unreadableFile`` after the bounded scan of its first
bytes: inference does not catalogue a bag whose channel list it cannot see in full."""

import dataclasses

import pytest

from sysdata_catalog_harness import load_local
from sysdata_catalog_range_fixtures import sparse_mcap

pytestmark = pytest.mark.unit

GIB = 1024 ** 3


def _files_and_reader(obj, key="/bags/big70.mcap"):
    inference = load_local("catalogInference")
    files = [inference.ListedFile(relative_key=key, version_id="v1", size=obj.size)]

    def read_range(_file, start, end):
        return obj.read(start, end - start)

    def read_object(_file):
        raise AssertionError("inference must not read a 70 GiB object whole")

    return inference, files, read_range, read_object


def test_a_70_gib_bag_with_a_summary_gets_its_topic_table_and_a_fargate_extract_item():
    obj = sparse_mcap(messages_before=100, messages_after=100, filler_bytes=70 * GIB, summary=True)
    assert obj.size > 70 * GIB
    inference, files, read_range, read_object = _files_and_reader(obj)
    result = inference.infer_schema(files, read_range, read_object)
    tables = result.document["tables"]
    assert [t["topics"] for t in tables if t.get("topics")] == [["/t"]]
    table = tables[0]
    assert table["format"] == "mcap" and table["source"] == "extract"
    assert not result.skipped
    assert obj.generated < 64 * 1024 * 1024         # the header, the footer and the summary, not the filler

    plan = load_local("catalogPlan")
    item = {"relativeFileKey": files[0].relative_key, "versionId": "v1", "mode": plan.MODE_EXTRACT,
            "size": obj.size, "tableNames": [table["name"]]}
    run, later = plan.cap_run_items([item], {}, lambda_max=10, fargate_max=2,
                                    fargate_size_limit=2048 * 1024 * 1024)
    assert later == [] and run[0]["plannedRoute"] == plan.ROUTE_FARGATE

    extract = load_local("catalogExtract")
    limits = extract.fargate_limits({"DATA_CATALOG_ROS2_RANGE_READS_MAX_BAG_BYTES": str(256 * GIB),
                                     "DATA_CATALOG_ROS2_RANGE_READS_MAX_SECONDS": "6000"})
    assert obj.size > limits.max_file_bytes and obj.size <= limits.range_max_bytes
    off = extract.fargate_limits({})
    assert off.range_max_bytes == 0                   # with the switch off the same bag is skipped as too large


def test_the_same_bag_without_a_summary_is_refused_after_the_bounded_scan():
    obj = sparse_mcap(messages_before=100, messages_after=100, filler_bytes=70 * GIB, summary=False)
    inference, files, read_range, read_object = _files_and_reader(obj)
    result = inference.infer_schema(files, read_range, read_object)
    assert [t for t in result.document["tables"] if t.get("topics")] == []
    assert {entry.get("reason") for entry in result.skipped} == {"unreadableFile"}
    assert obj.generated <= inference.MCAP_SCAN_BYTES_LIMIT + inference.MCAP_SUMMARY_BYTES_LIMIT + 1024 * 1024
