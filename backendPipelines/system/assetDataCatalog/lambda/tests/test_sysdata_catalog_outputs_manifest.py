#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""execution.outputs.json: groups, cap, what is never listed, validation and core parity."""

import os
import re

import pytest
from moto import mock_aws

from sysdata_catalog_aws import aws_environment
from sysdata_catalog_commit_world import NEW, OLD, CommitWorld
from sysdata_catalog_harness import REPO_ROOT, load_local

pytestmark = pytest.mark.unit

ROOT = "a1/"


def module():
    return load_local("outputsManifest")


def write(key, copy=False, version="v", size=3):
    return {"key": ROOT + key, "versionId": version, "bytes": size, "unchangedCopy": copy}


def test_three_groups_each_sorted():
    manifest, omitted = module().build_outputs_manifest(
        {"key": ROOT + ".vams-catalog/schema.json", "versionId": "s", "bytes": 9},
        [write(".vams-catalog/tables/t/k/part-b-00000.parquet", copy=True), write(".vams-catalog/tables/t/k/part-z-00000.parquet"),
         write(".vams-catalog/tables/t/k/part-a-00000.parquet", copy=True), write(".vams-catalog/tables/file_index/k/part-all-00000.parquet")],
        ROOT)
    keys = [e["relativeFileKey"] for e in manifest["directWrites"]]
    assert keys == ["/.vams-catalog/schema.json", "/.vams-catalog/tables/file_index/k/part-all-00000.parquet",
                    "/.vams-catalog/tables/t/k/part-z-00000.parquet", "/.vams-catalog/tables/t/k/part-a-00000.parquet",
                    "/.vams-catalog/tables/t/k/part-b-00000.parquet"]
    assert [e.get("unchangedCopy", False) for e in manifest["directWrites"]] == [False, False, False, True, True]
    assert all(k.startswith("/") and not k.startswith("//") for k in keys)
    assert all("bytes" in e for e in manifest["directWrites"]) and omitted == 0


def test_the_cap_and_its_count():
    m = module()
    writes = [write(f".vams-catalog/tables/t/k/part-{n:012x}-00000.parquet") for n in range(m.MAX_DIRECT_WRITES + 1)]
    manifest, omitted = m.build_outputs_manifest(None, writes, ROOT)
    assert len(manifest["directWrites"]) == 10000 and manifest["directWritesOmitted"] == 1 and omitted == 1
    report = load_local("catalogReport").build_report(
        {"run": {"assetRoot": ROOT}, "commit": {"outcome": "committed"}}, writes, None, 0)
    assert report["outputsManifestOmitted"] == 1
    assert len(m.serialise(manifest)) <= m.MAX_MANIFEST_BYTES
    m.validate_outputs_manifest(manifest)


@pytest.fixture()
def world(monkeypatch):
    aws_environment(monkeypatch)
    with mock_aws():
        yield CommitWorld()


def test_staging_keys_and_merged_away_parts_are_never_listed(world):
    commit = load_local("catalogCommit")
    # imu: three committed parts and one new file staged in the run folder (an append).
    old = world.folder("imu", OLD)
    for key in ("/o1.csv", "/o2.csv", "/o3.csv"):
        world.put_part(old, key)
        world.current_row(key, tables=("imu",))
    staged_imu = [world.put_part(world.folder("imu", NEW), "/n.csv")]
    # logs: a first build whose one file staged two small parts that compaction merges.
    staged_logs = [world.put_part(world.folder("logs", NEW), "/l.csv", n) for n in range(2)]
    items = [{"status": "ok", "relativeFileKey": "/n.csv", "versionId": "v9", "mode": "extract",
              "fileIndexRow": {"relative_key": "/n.csv", "version_id": "v9"},
              "tables": [{"table": "imu", "rows": 2, "parts": staged_imu}]},
             {"status": "ok", "relativeFileKey": "/l.csv", "versionId": "v9", "mode": "extract",
              "fileIndexRow": {"relative_key": "/l.csv", "version_id": "v9"},
              "tables": [{"table": "logs", "rows": 2, "parts": staged_logs}]}]
    table_rows = {"imu": {"location": old[len(ROOT):], "source": "extract", "partCount": 3}}
    plan = commit.prepare_commit({"s3": world.s3, "state": world.states}, world.run(), {}, items,
                                 {"databaseId": "db1", "assetId": "a1"}, {}, table_rows,
                                 conditional_copy_supported=True, max_workers=1)
    manifest, _ = module().build_outputs_manifest(None, plan.write_list, ROOT)
    listed = {e["relativeFileKey"] for e in manifest["directWrites"]}
    gone = {"/" + p["key"][len(ROOT):] for p in staged_imu + staged_logs}
    assert gone and not (gone & listed)
    assert all(p["key"] in str(items) for p in staged_imu + staged_logs)  # control


@pytest.mark.parametrize("mutate", [
    lambda m: m["directWrites"][0].update(bytes=-1),
    lambda m: m["directWrites"][0].update(unchangedCopy="yes"),
    lambda m: m["directWrites"][0].pop("versionId"),
    lambda m: m["directWrites"][0].update(extra=1),
    lambda m: m.update(other=1),
    lambda m: m["directWrites"][0].pop("bytes")])
def test_validation_refuses(mutate):
    m = module()
    manifest, _ = m.build_outputs_manifest(None, [write(".vams-catalog/tables/t/k/part-a-00000.parquet")], ROOT)
    m.validate_outputs_manifest(manifest)
    mutate(manifest)
    with pytest.raises(ValueError):
        m.validate_outputs_manifest(manifest)


def test_parity_with_core():
    m = module()
    patterns = open(os.path.join(REPO_ROOT, "backend", "backend", "common", "s3PathPatterns.py")).read()
    assert re.search(r'^EXECUTION_OUTPUTS_RESULTS_FILENAME = "execution\.outputs\.json"$', patterns, re.M)
    assert m.OUTPUTS_MANIFEST_FILENAME == "execution.outputs.json"
    output = open(os.path.join(REPO_ROOT, "backend", "backend", "handlers", "workflows", "sfn",
                               "processWorkflowExecutionOutput.py")).read()
    assert re.search(r"^MAX_RECORDED_OUTPUT_FILE_ROWS = 10000$", output, re.M)
    assert re.search(r"^EXECUTION_OUTPUTS_MANIFEST_MAX_BYTES = 8 \* 1024 \* 1024$", output, re.M)
    assert m.MAX_DIRECT_WRITES == 10000 and m.MAX_MANIFEST_BYTES == 8 * 1024 * 1024


def test_a_write_outside_the_root_is_refused():
    with pytest.raises(ValueError):
        module().build_outputs_manifest(None, [{"key": "other/catalog/x", "versionId": "v", "bytes": 1}], ROOT)
