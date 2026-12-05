#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""A Zip Archive workflow run on a single-file asset's own file together with its companion folders (#2291).

A single-file asset stored at ``proj/model.glb`` holds that object and every key under ``proj/model.glb/``.
Its own file is archived relative to the folder holding the object (``proj/``) and a companion relative to
the companion folder (``proj/model.glb/``), so the two kinds of entry have different bases and one root.
They are one asset's files: a run that selects both archives both, each under the name it has when it is
selected alone."""

import pytest

from test_runner import ASSETS, FakeDynamo, FakeS3, FakeVersionsTable
from test_single_file_and_later_step_inputs import _entry, _job, _members
from zip_archive_pipeline import runner

pytestmark = pytest.mark.unit
ROOT = "proj/model.glb"


def _own():
    return _entry("/model.glb", ASSETS, ROOT, root=ROOT)


def _companion(rel):
    return _entry(rel, ASSETS, ROOT + rel, root=ROOT)


@pytest.fixture
def s3():
    s = FakeS3()
    s.add(ROOT, b"MODEL")
    s.add(ROOT + "/extras/n.txt", b"NOTE", content_type="text/plain")
    s.add(ROOT + "/extras/deep/d.txt", b"DEEP", content_type="text/plain")
    s.add(ROOT + "/tex/t.png", b"TEX", content_type="image/png")
    s.add("proj/sibling.glb", b"SIBLING")
    return s


def test_the_two_entries_have_two_bases_and_one_asset():
    own, extras = _own(), _companion("/extras/")
    bases = [runner.input_asset_root(e, "xasset1") for e in (own, extras)]
    assert bases == ["proj/", ROOT + "/"]
    assert {runner.input_asset_identity(e, b) for e, b in zip((own, extras), bases)} == {ROOT}


def test_each_selection_alone_names_its_entries(s3):
    assert _members(s3, _job(s3, [_own()])[0].run()) == {"model.glb": b"MODEL"}
    assert _members(s3, _job(s3, [_companion("/extras/")])[0].run()) == {
        "extras/n.txt": b"NOTE", "extras/deep/d.txt": b"DEEP"}


@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
def test_the_file_and_a_companion_folder_are_archived_in_one_run(s3, order):
    entries = [_own(), _companion("/extras/")]
    job, _ = _job(s3, [entries[i] for i in order])
    # The names each selection has alone; the sibling beside the object and the other folder are not read
    assert _members(s3, job.run()) == {"model.glb": b"MODEL", "extras/n.txt": b"NOTE",
                                       "extras/deep/d.txt": b"DEEP"}


def test_the_file_with_two_companion_selections(s3):
    job, _ = _job(s3, [_companion("/tex/"), _own(), _companion("/extras/n.txt")], {"format": "tar"})
    result = job.run()
    assert result["status"] == "succeeded" and result["files"] == 3


def test_a_companion_named_as_the_file_is_refused_by_name_not_overwritten(s3):
    s3.add(ROOT + "/model.glb", b"COMPANION")
    job, _ = _job(s3, [_own(), _companion("/model.glb")])
    with pytest.raises(runner.ArchiveFailure) as e:
        job.run()
    assert e.value.refusal and "would have the same name in the archive" in str(e.value)
    assert s3.completed == {}


def test_a_pinned_version_reads_each_selection_under_its_own_base(s3, monkeypatch):
    monkeypatch.setenv("ASSET_FILE_VERSIONS_STORAGE_TABLE_NAME", "versions")
    rows = [{"fileKey": "model.glb", "versionId": "v1", "size": 5},
            {"fileKey": "extras/n.txt", "versionId": "v1", "size": 4},
            {"fileKey": "tex/t.png", "versionId": "v1", "size": 3}]
    job, _ = _job(s3, [_own(), _companion("/extras/")], {"format": "zip", "assetVersionId": "3"})
    job.dynamodb = FakeDynamo(FakeVersionsTable(rows))
    assert _members(s3, job.run()) == {"model.glb": b"MODEL", "extras/n.txt": b"NOTE"}


def test_another_single_file_assets_companion_is_still_refused(s3):
    s3.add("proj/other.glb", b"OTHER")
    s3.add("proj/other.glb/extras/o.txt", b"O", content_type="text/plain")
    other = _entry("/extras/", ASSETS, "proj/other.glb/extras/", asset_id="", root="proj/other.glb")
    job, _ = _job(s3, [_own(), other])
    with pytest.raises(runner.ArchiveFailure) as e:
        job.run()
    assert e.value.refusal and str(e.value) == "A zipArchive run archives files of one asset"
    assert s3.completed == {}


def test_a_folder_asset_beside_the_single_file_asset_is_still_refused(s3):
    s3.add("proj/sub/a.txt", b"A", content_type="text/plain")
    folder = _entry("/a.txt", ASSETS, "proj/sub/a.txt", asset_id="", root="proj/sub/")
    job, _ = _job(s3, [folder, _companion("/extras/")])
    with pytest.raises(runner.ArchiveFailure) as e:
        job.run()
    assert e.value.refusal and str(e.value) == "A zipArchive run archives files of one asset"
