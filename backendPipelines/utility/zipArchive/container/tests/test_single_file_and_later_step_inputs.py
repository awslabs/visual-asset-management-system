#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Zip Archive workflow runs over a single-file asset (#1854) and as a later workflow step (#1850).

The manifest entries are built with the same keys as the backend's ``build_manifest_entry`` (a test pins
the key set to its source, so a new field cannot drift unnoticed). A later step's resolved manifest holds
two shapes of entry that point away from the asset: an input an earlier step's output shadows (it keeps
the asset root, with the asset's bucket, and points bucket, key and version at the output) and a new file
an earlier step wrote (no asset identity at all)."""

import ast
import io
import json
import os
import zipfile

import pytest

from test_runner import ASSETS, FakeS3, OneClient
from zip_archive_pipeline import runner

pytestmark = pytest.mark.unit
REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), *[".."] * 5))
RUN_BUCKET = "run-bkt"
OUT_KEY = "pipelines/p0/J/output/E1/files/"


def _entry(rel, bucket, key, version="", asset_id="xasset1", root="", root_bucket=""):
    """An entry with exactly the fields ``build_manifest_entry`` writes."""
    return {"relativePath": rel, "databaseId": "db1" if asset_id else "", "assetId": asset_id,
            "assetRootS3Key": root, "assetRootBucket": (root_bucket or bucket) if root else "",
            "auxPreviewPrefix": "", "bucket": bucket, "bucketId": "", "bucketRegion": "",
            "bucketAccountId": "", "key": key, "versionId": version}


def _job(s3, entries, config=None):
    s3.add("pipelines/run/manifest.json", json.dumps({"inputFiles": entries}).encode(), bucket=ASSETS)
    definition = {"mode": "archiveRun", "archiveRun": {
        "runManifest": {"bucket": ASSETS, "key": "pipelines/run/manifest.json"}, "assetId": "xasset1",
        "databaseId": "db1", "outputBucket": ASSETS, "outputDir": "pipelines/run/output/files/",
        "config": config or {"format": "zip"}}}
    logs = []
    return runner.Job(definition, OneClient(s3), None, logger=logs.append), logs


def _members(s3, result):
    with zipfile.ZipFile(io.BytesIO(s3.completed[(ASSETS, result["archiveKey"])])) as z:
        return {n: z.read(n) for n in z.namelist()}


@pytest.fixture
def s3():
    s = FakeS3()
    s.add("xasset1/model.glb", b"ORIGINAL", content_type="model/gltf-binary")
    s.add("xasset1/other.glb", b"SIBLING", content_type="model/gltf-binary")
    s.add("xasset1/sub/part.obj", b"PART", content_type="text/plain")
    return s


def test_the_manifest_fixture_has_the_backends_entry_fields():
    tree = ast.parse(open(os.path.join(REPO, "backend/backend/common/workflows/executionRecords.py")).read())
    fn = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "build_manifest_entry")
    dict_node = next(n for n in ast.walk(fn) if isinstance(n, ast.Assign) and isinstance(n.value, ast.Dict)).value
    assert {k.value for k in dict_node.keys} == set(_entry("/a", "b", "k"))


# ---- #1854: a single-file asset ------------------------------------------------------------------
@pytest.mark.parametrize("key,base", [("xasset1/model.glb", "xasset1/"), ("model.glb", ""), ("a/b/c.glb", "a/b/")])
def test_a_single_file_assets_root_is_the_folder_holding_it(key, base):
    entry = _entry("/" + key.rsplit("/", 1)[-1], "b", key, root=key)
    assert runner.input_asset_root(entry, "xasset1") == base


def test_a_single_file_asset_archives_its_file_and_not_the_siblings(s3):
    entry = _entry("/model.glb", ASSETS, "xasset1/model.glb", root="xasset1/model.glb")
    job, _ = _job(s3, [entry])
    result = job.run()
    assert _members(s3, result) == {"model.glb": b"ORIGINAL"}


def test_a_single_file_asset_at_the_top_of_a_bucket(s3):
    s3.add("top.glb", b"TOP", content_type="model/gltf-binary")
    job, _ = _job(s3, [_entry("/top.glb", ASSETS, "top.glb", root="top.glb")])
    assert _members(s3, job.run()) == {"top.glb": b"TOP"}


def test_a_key_beside_a_single_file_root_is_still_refused(s3):
    entry = _entry("/other.glb", ASSETS, "xasset1/other.glb", root="xasset1/model.glb")
    job, _ = _job(s3, [entry])
    with pytest.raises(runner.ArchiveFailure) as e:
        job.run()
    # The sibling is never read: the entry maps under the single-file root, where the key does not exist
    assert e.value.refusal and s3.completed == {}


# ---- #1850: an earlier step's outputs ------------------------------------------------------------
def _shadowed(rel="/model.glb", root="xasset1/", out_name="model.glb"):
    return _entry(rel, RUN_BUCKET, OUT_KEY + out_name, version="out-v1", root=root, root_bucket=ASSETS)


def _new_output(rel="/converted.usd"):
    return _entry(rel, RUN_BUCKET, OUT_KEY + rel[1:], version="out-v1", asset_id="")


def test_a_shadowed_input_archives_the_assets_original_not_the_steps_output(s3):
    s3.add(OUT_KEY + "model.glb", b"STEP-OUTPUT", bucket=RUN_BUCKET)
    job, _ = _job(s3, [_shadowed()])
    # The run bucket is not the asset's: the container reads the original, at its current version
    assert _members(s3, job.run()) == {"model.glb": b"ORIGINAL"}


def test_a_new_output_file_is_left_out_and_logged(s3):
    s3.add(OUT_KEY + "converted.usd", b"NEW", bucket=RUN_BUCKET)
    entry = _entry("/model.glb", ASSETS, "xasset1/model.glb", root="xasset1/")
    job, logs = _job(s3, [entry, _new_output()])
    assert _members(s3, job.run()) == {"model.glb": b"ORIGINAL"}
    assert any("/converted.usd" in line for line in logs)


def test_a_later_step_with_a_shadowed_input_and_a_new_output(s3):
    s3.add(OUT_KEY + "model.glb", b"STEP-OUTPUT", bucket=RUN_BUCKET)
    s3.add(OUT_KEY + "converted.usd", b"NEW", bucket=RUN_BUCKET)
    entries = [_shadowed(), _entry("/sub/part.obj", ASSETS, "xasset1/sub/part.obj", root="xasset1/"),
               _new_output()]
    job, _ = _job(s3, entries)
    assert _members(s3, job.run()) == {"model.glb": b"ORIGINAL", "sub/part.obj": b"PART"}


def test_a_shadowed_input_in_a_subfolder(s3):
    job, _ = _job(s3, [_shadowed("/sub/part.obj", out_name="sub/part.obj")])
    assert _members(s3, job.run()) == {"sub/part.obj": b"PART"}


def test_a_shadowed_single_file_asset_archives_the_original_object(s3):
    entry = _shadowed(root="xasset1/model.glb")
    job, _ = _job(s3, [entry])
    assert _members(s3, job.run()) == {"model.glb": b"ORIGINAL"}


def test_a_shadowed_input_of_another_asset_is_still_refused(s3):
    s3.add("xother/model.glb", b"OTHER")
    entries = [_entry("/model.glb", ASSETS, "xasset1/model.glb", root="xasset1/"),
               _entry("/model.glb", RUN_BUCKET, OUT_KEY + "x.glb", version="v", asset_id="xother",
                      root="xother/", root_bucket=ASSETS)]
    job, _ = _job(s3, entries)
    with pytest.raises(runner.ArchiveFailure) as e:
        job.run()
    assert e.value.refusal and "outside the run's asset" in e.value.reason
    assert s3.completed == {}


def test_a_shadowed_relative_path_cannot_leave_the_asset(s3):
    s3.add("secret.txt", b"S")
    job, _ = _job(s3, [_shadowed("/../secret.txt")])
    with pytest.raises(runner.ArchiveFailure) as e:
        job.run()
    assert e.value.refusal


def test_a_run_with_only_new_output_files_is_refused(s3):
    s3.add(OUT_KEY + "converted.usd", b"NEW", bucket=RUN_BUCKET)
    job, _ = _job(s3, [_new_output()])
    with pytest.raises(runner.ArchiveFailure) as e:
        job.run()
    assert e.value.refusal and e.value.reason == "The run has no input files from the asset"


# ---- input validation: an entry names the run's asset and database ------------------------------------
def test_a_manifest_of_only_another_assets_entries_is_refused(s3):
    s3.add("xother/model.glb", b"OTHER", content_type="model/gltf-binary")
    entry = _entry("/model.glb", ASSETS, "xother/model.glb", asset_id="xother", root="xother/")
    job, _ = _job(s3, [entry])
    with pytest.raises(runner.ArchiveFailure) as e:
        job.run()
    assert e.value.refusal and "outside the run's asset" in e.value.reason
    assert s3.completed == {}


def test_a_shadowed_entry_of_another_asset_alone_is_refused(s3):
    s3.add("xother/model.glb", b"OTHER", content_type="model/gltf-binary")
    s3.add(OUT_KEY + "model.glb", b"STEP-OUTPUT", bucket=RUN_BUCKET)
    entry = _entry("/model.glb", RUN_BUCKET, OUT_KEY + "model.glb", version="v", asset_id="xother",
                   root="xother/", root_bucket=ASSETS)
    job, _ = _job(s3, [entry])
    with pytest.raises(runner.ArchiveFailure) as e:
        job.run()
    assert e.value.refusal and "outside the run's asset" in e.value.reason
    assert s3.completed == {}


def test_an_entry_of_another_database_is_refused(s3):
    entry = _entry("/model.glb", ASSETS, "xasset1/model.glb", root="xasset1/")
    entry["databaseId"] = "other-db"
    job, _ = _job(s3, [entry])
    with pytest.raises(runner.ArchiveFailure) as e:
        job.run()
    assert e.value.refusal and "outside the run's asset" in e.value.reason


def test_an_entry_without_asset_or_database_names_keeps_its_path_checks(s3):
    """A manifest of an earlier build names neither: the root and key checks decide, as before."""
    entry = _entry("/model.glb", ASSETS, "xasset1/model.glb", root="xasset1/")
    entry.pop("assetId")
    entry.pop("databaseId")
    job, _ = _job(s3, [entry])
    assert _members(s3, job.run()) == {"model.glb": b"ORIGINAL"}


# ---- #2089: a bucket whose layout is {databaseId}/{assetId} --------------------------------------
@pytest.fixture
def layout_s3():
    """Two assets of one database and one asset of another, all under the prefix `assets/`."""
    s = FakeS3()
    s.add("assets/db1/xasset1/model.glb", b"ORIGINAL", content_type="model/gltf-binary")
    s.add("assets/db1/xasset1/sub/part.obj", b"PART", content_type="text/plain")
    s.add("assets/db1/yasset2/secret.glb", b"SIBLING-ASSET", content_type="model/gltf-binary")
    s.add("assets/db2/xasset1/other-db.glb", b"OTHER-DB", content_type="model/gltf-binary")
    return s


def test_a_layout_asset_with_its_root_archives_its_own_files_only(layout_s3):
    entry = _entry("/", ASSETS, "assets/db1/xasset1/", root="assets/db1/xasset1/")
    job, _ = _job(layout_s3, [entry])
    assert _members(layout_s3, job.run()) == {"model.glb": b"ORIGINAL", "sub/part.obj": b"PART"}


def test_a_layout_single_file_asset_archives_its_file_and_not_the_siblings(layout_s3):
    key = "assets/db1/xasset1/model.glb"
    job, _ = _job(layout_s3, [_entry("/model.glb", ASSETS, key, root=key)])
    assert _members(layout_s3, job.run()) == {"model.glb": b"ORIGINAL"}


def test_a_layout_shadowed_input_archives_the_original(layout_s3):
    layout_s3.add(OUT_KEY + "model.glb", b"STEP-OUTPUT", bucket=ASSETS)
    entry = _entry("/model.glb", ASSETS, OUT_KEY + "model.glb", version="v-out", root="assets/db1/xasset1/")
    job, _ = _job(layout_s3, [entry])
    assert _members(layout_s3, job.run()) == {"model.glb": b"ORIGINAL"}


def test_a_sibling_assets_key_in_the_same_database_is_never_read(layout_s3):
    """A key of another asset under the run's root reads as a shadowed entry: the run's own root plus the
    relative path is read, which holds no such file, and the sibling's bytes are not archived."""
    entry = _entry("/secret.glb", ASSETS, "assets/db1/yasset2/secret.glb", root="assets/db1/xasset1/")
    job, _ = _job(layout_s3, [entry])
    with pytest.raises(runner.ArchiveFailure) as e:
        job.run()
    assert e.value.refusal and "secret.glb was not found" in e.value.reason
    assert b"SIBLING-ASSET" not in b"".join(layout_s3.completed.values())


def test_the_same_asset_id_in_another_database_is_refused(layout_s3):
    entry = _entry("/other-db.glb", ASSETS, "assets/db2/xasset1/other-db.glb", root="assets/db2/xasset1/")
    entry["databaseId"] = "db2"
    job, _ = _job(layout_s3, [entry])
    with pytest.raises(runner.ArchiveFailure) as e:
        job.run()
    assert e.value.refusal and "outside the run's asset" in e.value.reason


@pytest.mark.parametrize("key,root", [
    ("assets/db1/xasset1/model.glb", "assets/db1/xasset1/"),
    ("assets/db1/xasset1/sub/part.obj", "assets/db1/xasset1/"),
    # The database and the asset share an ID: the database's folder is not the asset's root
    ("assets/same/same/model.glb", "assets/same/same/"),
    ("assets/same/same/same/model.glb", "assets/same/same/"),
])
def test_an_entry_without_a_root_takes_the_database_and_asset_folders(key, root):
    asset = key.split("/")[2]
    database = key.split("/")[1]
    assert runner.input_asset_root(_entry("/x", "b", key, asset_id=asset), asset, database) == root
