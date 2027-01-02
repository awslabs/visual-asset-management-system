#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The run report: key order, counts before arrays, generations, table entries, caps, skips."""

import json

import pytest

from sysdata_catalog_harness import load_local

pytestmark = pytest.mark.unit

ROOT = "a1/"
BUCKET = "vams-asset-bucket-test"


def report_module():
    return load_local("catalogReport")


def state(**overrides):
    value = {"workflowExecutionId": "exec-1", "databaseId": "db1", "assetId": "a1", "relativeFileKey": "/",
             "inputVersionId": "", "startedAt": 100,
             "run": {"runId": "direct", "runKey": "k" * 12, "reason": "upload", "assetRoot": ROOT,
                     "bucketName": BUCKET, "generationAtStart": 7, "executionId": "exec-1"},
             "schema": {"schemaHash": "h", "schemaSource": "inferred", "schemaVersionId": "s1"},
             "counts": {"considered": 3, "skippedAlreadyCatalogued": 1},
             "commit": {"outcome": "committed", "generationBefore": 7, "generationAfter": 8,
                        "tables": [{"table": "imu", "source": "extract", "action": "updated", "rows": 4,
                                    "reason": None}],
                        "counts": {"extracted": 2, "failed": 0}}}
    value.update(overrides)
    return value


def write(key, version="v", size=10, copy=False):
    return {"key": ROOT + key, "versionId": version, "bytes": size, "unchangedCopy": copy}


def build(s, writes=(), schema_write=None, **kwargs):
    return report_module().build_report(s, list(writes), schema_write, 200_000, **kwargs)


def test_key_order():
    m = report_module()
    report = build(state())
    assert list(report) == list(m.REPORT_KEYS)
    assert list(report["files"]) == list(m.FILE_COUNT_KEYS)
    assert m.FILE_COUNT_KEYS.index("skippedSuperseded") < m.FILE_COUNT_KEYS.index("failed")
    text = m.serialise_report(report).decode()
    for key in ("files", "carryOverCopies", "writesOmitted", "outputsManifestOmitted", "durationMs"):
        assert text.index(f'"{key}"') < text.index('"skipped"')
    assert report["durationMs"] == 200_000 - 100_000


def test_superseded_has_no_generation_after():
    s = state(commit={"outcome": "superseded", "generationBefore": 7, "tables": [], "counts": {}})
    report = build(s)
    assert report["outcome"] == "superseded" and report["generation"] == {"before": 7}
    assert build(state())["generation"] == {"before": 7, "after": 8}


def test_table_actions():
    tables = [{"table": "imu", "source": "extract", "action": "deregistered", "rows": 0,
               "reason": "schemaIncompatible"},
              {"table": "logs", "source": "extract", "action": "failed", "rows": 0,
               "reason": "glueTableQuotaExceeded"},
              {"table": "data", "source": "inPlace", "action": "deregistered", "rows": 0,
               "reason": "inPlaceLocationNotExclusive"},
              {"table": "ok", "source": "extract", "action": "updated", "rows": 3, "reason": None}]
    report = build(state(commit={"outcome": "committed", "generationBefore": 1, "generationAfter": 2,
                                 "tables": tables, "counts": {}}))
    assert report["tables"] == tables


def test_no_glue_or_bucket_names():
    keys = load_local("dataCatalogKeys")
    glue_name = "a_" + keys.asset_key("db1", "a1") + "_imu"
    s = state()
    s["commit"]["tables"][0]["glueTableName"] = glue_name
    assert BUCKET in json.dumps(s) and glue_name in json.dumps(s)  # control
    text = report_module().serialise_report(build(s, [write(".vams-catalog/tables/imu/k/part-a-00000.parquet")])).decode()
    assert BUCKET not in text and "a_" + keys.asset_key("db1", "a1") not in text


def test_writes_order_and_cap():
    m = report_module()
    writes = [write(".vams-catalog/tables/t/k/part-b-00000.parquet", copy=True),
              write(".vams-catalog/tables/t/k/part-a-00000.parquet"),
              write(".vams-catalog/tables/file_index/k/part-all-00000.parquet")]
    report = build(state(), writes, {"key": ROOT + ".vams-catalog/schema.json", "versionId": "s1", "bytes": 5})
    assert [w["key"] for w in report["writes"]] == [".vams-catalog/schema.json",
                                                    ".vams-catalog/tables/file_index/k/part-all-00000.parquet",
                                                    ".vams-catalog/tables/t/k/part-a-00000.parquet",
                                                    ".vams-catalog/tables/t/k/part-b-00000.parquet"]
    many = [write(f".vams-catalog/tables/t/k/part-{n:012x}-00000.parquet") for n in range(m.WRITES_CAP + 1)]
    big = build(state(), many)
    assert len(big["writes"]) == m.WRITES_CAP and big["writesOmitted"] == 1
    assert big["outputsManifestOmitted"] == m.WRITES_CAP + 1 - 10000


def test_skipped_cap():
    m = report_module()
    skips = [{"relativeFileKey": f"/f{n}", "versionId": "v", "reason": "fileTooLargeForLambda"}
             for n in range(1001)]
    s = state()
    s["commit"]["counts"]["skippedTooLarge"] = 1001
    report = build(s, item_skips=skips)
    assert len(report["skipped"]) == m.SKIPPED_CAP and report["files"]["skippedTooLarge"] == 1001


def test_empty_segment_entries():
    entry = {"relativeFileKey": "/bag//odd.csv", "reason": "emptySegment"}
    report = build(state(), listing_skips=[entry])
    assert entry in report["skipped"]
    assert set(next(e for e in report["skipped"] if e["reason"] == "emptySegment")) == {"relativeFileKey", "reason"}
    assert list(report["files"]) == list(report_module().FILE_COUNT_KEYS)
    assert report["files"]["considered"] == build(state())["files"]["considered"]
    items = [{"relativeFileKey": f"/f{n}", "versionId": "v", "reason": "csvRaggedRows"} for n in range(1000)]
    capped = build(state(), item_skips=items, listing_skips=[entry] * 5)
    assert len(capped["skipped"]) == 1000 and all(e["reason"] == "csvRaggedRows" for e in capped["skipped"])


def test_recorded_skip_is_a_no_change_report():
    m = report_module()
    s = {"workflowExecutionId": "exec-1", "databaseId": "db1", "assetId": "a1", "relativeFileKey": "/",
         "outcome": {"status": "skipped", "reason": "bucketNotConnected"}}
    report = build(s, [write("catalog/x")], {"key": ROOT + ".vams-catalog/schema.json", "versionId": "v", "bytes": 1})
    assert report["outcome"] == "noChange"
    assert report["skipped"] == [{"relativeFileKey": "/", "reason": "bucketNotConnected"}]
    assert all(value == 0 for value in report["files"].values())
    assert report["tables"] == [] and report["writes"] == [] and report["deletes"] == []
    assert list(report) == list(m.REPORT_KEYS)
    assert report["runKey"] == load_local("dataCatalogKeys").run_key("exec-1")


def test_carry_over_copies():
    writes = [write(".vams-catalog/tables/t/k/part-a-00000.parquet", copy=True),
              write(".vams-catalog/tables/t/k/part-b-00000.parquet", copy=True),
              write(".vams-catalog/tables/t/k/part-c-00000.parquet")]
    assert build(state(), writes)["carryOverCopies"] == 2
    assert build(state(), writes[2:])["carryOverCopies"] == 0


def test_reason_direct_for_a_user_execute():
    s = state()
    s["run"]["reason"] = "direct"
    assert build(s)["reason"] == "direct"
    assert build(state())["reason"] == "upload"


EXPECTED_ADVICE = ("The file was skipped because extraction timed out. Split the file or convert it to MCAP or "
                 "Parquet within the documented size bound, then upload it again.")


def test_extract_timeout_recommends_splitting_or_converting_the_file():
    skips = [{"status": "failed", "reason": "extractTimeout", "relativeFileKey": "/bag/big.mcap", "versionId": "v1"},
             {"status": "skipped", "reason": "fileTooLargeForLambda", "relativeFileKey": "/bag/huge.mcap",
              "versionId": "v2"}]
    s = state()
    s["commit"]["counts"]["failed"] = 1
    report = build(s, item_skips=skips)
    assert {"relativeFileKey": "/bag/big.mcap", "versionId": "v1", "reason": "extractTimeout",
            "recommendation": EXPECTED_ADVICE} in report["skipped"]
    assert "useFargateExtractor" not in EXPECTED_ADVICE
    assert "recommendation" not in next(e for e in report["skipped"] if e["reason"] == "fileTooLargeForLambda")
    assert report["files"]["failed"] == 1
    on = build(s, item_skips=skips, use_fargate_extractor=True)
    assert all("recommendation" not in e for e in on["skipped"]) and on["files"]["failed"] == 1


def test_a_recorded_failure_is_a_failed_report():
    s = state(outcome={"status": "failed", "error": "DataCatalogCommitFailed", "cause": "c"},
              commit={"outcome": "failed", "generationBefore": 7, "tables": [], "counts": {}})
    report = build(s)
    assert report["outcome"] == "failed" and report["generation"] == {"before": 7}


def test_files_left_out_after_a_final_failure_are_counted():
    # The plan's skippedPreviouslyFailed reaches the report.
    s = state()
    s["counts"]["skippedPreviouslyFailed"] = 3
    assert build(s)["files"]["skippedPreviouslyFailed"] == 3
