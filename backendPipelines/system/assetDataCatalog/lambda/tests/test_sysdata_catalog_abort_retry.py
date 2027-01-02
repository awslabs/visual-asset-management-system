#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

""" On moto, each case driving the handlers in sequence: a retried extraction, a commit retried after its
guarded update applied, an abort before the commit, a duplicate launch and a re-run after a failure."""

import json

import pytest
from moto import mock_aws

from sysdata_catalog_aws import aws_environment
from sysdata_catalog_commit_run_world import client_error
from sysdata_catalog_pipeline_driver import AUX, BUCKET, ROOT, Pipeline

pytestmark = pytest.mark.unit

SCHEMA = (b'{"schemaVersion": 1, "tables": [{"name": "d", "source": "extract", "format": "csv", "location": "d/", '
          b'"match": ["d/*.csv"], "columns": [{"name": "v", "type": "bigint"}]}]}')


@pytest.fixture()
def pipeline(monkeypatch):
    aws_environment(monkeypatch)
    with mock_aws():
        p = Pipeline()
        p.raw.put_object(Bucket=BUCKET, Key=ROOT + ".vams-catalog/schema.json", Body=SCHEMA)
        yield p


def put_files(pipeline, *names):
    for name in names:
        pipeline.put(f"/d/{name}.csv", f"v\n{len(name)}\n".encode())


def clear_results(pipeline, state):
    page = pipeline.raw.list_objects_v2(Bucket=AUX, Prefix=state["mapResultKeyPrefix"])
    for obj in page.get("Contents") or []:
        pipeline.raw.delete_object(Bucket=AUX, Key=obj["Key"])


def current_rows(pipeline):
    return [r for r in pipeline.rows("FILE#") if r.get("state", "current") == "current"]


def test_task_retry_overwrites_in_the_unregistered_folder(pipeline):
    put_files(pipeline, "a")
    state = pipeline.gate_and_resolve("exec-1")
    pipeline.map(state)
    folder = ROOT + f".vams-catalog/tables/d/{state['run']['runKey']}/"
    first = {v["VersionId"] for v in pipeline.raw.list_object_versions(Bucket=BUCKET, Prefix=folder)["Versions"]}
    clear_results(pipeline, state)
    pipeline.map(state)  # the Map child retried: the same part keys, a second version each
    versions = pipeline.raw.list_object_versions(Bucket=BUCKET, Prefix=folder)["Versions"]
    assert len(versions) == 2 * len(first)
    result = pipeline.commit(state)
    assert result["commit"]["outcome"] == "committed"
    left = pipeline.raw.list_object_versions(Bucket=BUCKET, Prefix=folder)["Versions"]
    assert {v["VersionId"] for v in left}.isdisjoint(first) and len(left) == len(first)
    writes = pipeline.aux_json(result["commit"]["writesS3Key"])
    parts = {w["versionId"] for w in writes if w["key"].startswith(folder)}
    assert parts == {v["VersionId"] for v in left}


def test_commit_retry_after_an_applied_commit(pipeline):
    put_files(pipeline, "a", "bb", "ccc")
    pipeline.run("exec-1")
    put_files(pipeline, "dddd")  # one new file against three: an append
    state = pipeline.gate_and_resolve("exec-2")
    pipeline.map(state)
    module = pipeline.handlers["commitCatalog"]
    real = module.guardedCommit.commit_asset_record

    class Crash(BaseException):
        """The function ends uncaught (a timeout or a crash) right after the guarded update applied."""

    def applied_then_crash(*args, **kwargs):
        assert real(*args, **kwargs) is True
        raise Crash()
    module.guardedCommit.commit_asset_record = applied_then_crash
    generation = int(pipeline.record()["generation"])
    with pytest.raises(Crash):
        pipeline.commit(state, retry=0)
    copies_first = [c["Key"] for name, c in pipeline.s3.calls if name == "copy_object"]
    module.guardedCommit.commit_asset_record = real
    pipeline.s3.calls.clear()
    result = pipeline.commit(state, retry=1)
    assert result["commit"]["outcome"] == "committed"
    assert int(pipeline.record()["generation"]) == generation + 1 == result["commit"]["generationAfter"]
    assert sorted(r["relativeFileKey"] for r in current_rows(pipeline)) == ["/d/a.csv", "/d/bb.csv", "/d/ccc.csv",
                                                                            "/d/dddd.csv"]
    repeated = [c["Key"] for name, c in pipeline.s3.calls if name == "copy_object"]
    assert copies_first and not set(repeated) & set(copies_first)
    assert not pipeline.record().get("appendPendingRunIds")


def test_abort_before_commit_leaves_glue_unchanged(pipeline):
    put_files(pipeline, "a")
    state = pipeline.gate_and_resolve("exec-1")
    pipeline.map(state)
    assert pipeline.glue.calls == []
    assert [r["executionId"] for r in pipeline.record()["openRuns"]] == ["exec-1"]


def test_duplicate_launch_is_no_change(pipeline):
    put_files(pipeline, "a")
    pipeline.run("exec-1")
    before = [o["Key"] for o in pipeline.latest(ROOT + ".vams-catalog/tables/d/")]
    pipeline.s3.calls.clear()
    second = pipeline.run("exec-2")
    assert second["commit"]["outcome"] == "noChange"
    assert second["counts"]["skippedAlreadyCatalogued"] == 1
    assert not [c for name, c in pipeline.s3.calls if name == "put_object" and "/.vams-catalog/tables/" in c["Key"]]
    assert [o["Key"] for o in pipeline.latest(ROOT + ".vams-catalog/tables/d/")] == before


def test_rerun_after_failure_is_incremental(pipeline):
    put_files(pipeline, "a", "bb")
    first = pipeline.run("exec-1")
    put_files(pipeline, "ccc")
    pipeline.glue.fail["batch_update_partition"] = [client_error("AccessDeniedException")]
    failed = pipeline.run("exec-2")
    assert failed["outcome"]["status"] == "failed"
    third = pipeline.run("exec-3")
    assert third["run"]["runKey"] not in (first["run"]["runKey"], failed["run"]["runKey"])
    assert third["counts"]["skippedAlreadyCatalogued"] == 2 and third["commit"]["outcome"] == "committed"
    assert len(current_rows(pipeline)) == 3
    assert json.dumps(third["commit"]["tables"])


def test_an_error_answer_from_an_applied_guard_finishes_the_commit(pipeline):
    put_files(pipeline, "a")
    state = pipeline.gate_and_resolve("exec-1")
    pipeline.map(state)
    module = pipeline.handlers["commitCatalog"]
    real = module.guardedCommit.commit_asset_record

    def applied_then_error(*args, **kwargs):
        assert real(*args, **kwargs) is True
        raise client_error("RequestTimeout")
    module.guardedCommit.commit_asset_record = applied_then_error
    result = pipeline.commit(state)
    assert result["commit"]["outcome"] == "committed" and "outcome" not in result
    assert len(current_rows(pipeline)) == 1 and pipeline.glue.named("batch_delete_partition") == []
