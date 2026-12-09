#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The job removes what it added to its work folder when it ends (issue #2167).

The job definition gives each job a new, empty `/tmp`, and the ECS agent deletes it only once it
cleans up the stopped job. A job that leaves its inputs and outputs there takes that disk from the
next job on the instance, so the entry point removes them whether the run succeeds or fails, and
leaves alone anything that was there before it started.
"""

import os

import pytest

pytestmark = pytest.mark.unit


def _write(path, text="x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


def _job_writing(work_folder, camera_size, exit_code=0):
    """A stand-in for `main()` that writes what a run leaves: a dataset, a camera model, outputs."""

    def fake_main():
        _write(os.path.join(work_folder, "input", "train", "capture.zip"))
        _write(os.path.join(work_folder, "input", "train", "colmap", "sparse", "0", "cameras.txt"),
               camera_size)
        _write(os.path.join(work_folder, "output", "splat.ply"))
        _write(os.path.join(work_folder, "colmap_database.db"))
        raise SystemExit(exit_code)

    return fake_main


def test_a_finished_job_leaves_nothing_it_added(container_main, tmp_path, monkeypatch):
    work = str(tmp_path / "work")
    os.makedirs(work)
    monkeypatch.setattr(container_main, "main", _job_writing(work, "2000 1500"))

    with pytest.raises(SystemExit) as exited:
        container_main.run(work)

    assert exited.value.code == 0
    assert os.listdir(work) == []


def test_a_failed_job_also_leaves_nothing_and_still_fails(container_main, tmp_path, monkeypatch):
    work = str(tmp_path / "work")
    os.makedirs(work)
    monkeypatch.setattr(container_main, "main", _job_writing(work, "2000 1500", exit_code=1))

    with pytest.raises(SystemExit) as exited:
        container_main.run(work)

    assert exited.value.code == 1
    assert os.listdir(work) == []


def test_the_next_job_finds_no_earlier_camera_model(container_main, tmp_path, monkeypatch):
    """The failure in the issue: a second capture read the first capture's camera model."""
    work = str(tmp_path / "work")
    os.makedirs(work)
    camera_model = os.path.join(work, "input", "train", "colmap", "sparse", "0", "cameras.txt")

    monkeypatch.setattr(container_main, "main", _job_writing(work, "2000 1500"))
    with pytest.raises(SystemExit):
        container_main.run(work)

    seen_by_second_job = []

    def second_job():
        seen_by_second_job.append(os.path.exists(camera_model))
        raise SystemExit(0)

    monkeypatch.setattr(container_main, "main", second_job)
    with pytest.raises(SystemExit):
        container_main.run(work)

    assert seen_by_second_job == [False]


def test_entries_present_at_start_are_left_in_place(container_main, tmp_path, monkeypatch):
    work = str(tmp_path / "work")
    _write(os.path.join(work, "from-the-image.py"), "kept")
    monkeypatch.setattr(container_main, "main", _job_writing(work, "3840 2880"))

    with pytest.raises(SystemExit):
        container_main.run(work)

    assert os.listdir(work) == ["from-the-image.py"]


def test_a_link_is_removed_but_not_its_target(container_main, tmp_path, monkeypatch):
    """The baked model is linked into the work folder; removing the link keeps the image's copy."""
    work = str(tmp_path / "work")
    os.makedirs(work)
    baked = tmp_path / "baked"
    _write(str(baked / "sam2.1_hiera_large.pt"), "weights")

    def linking_job():
        os.makedirs(os.path.join(work, "input", "model"))
        os.symlink(str(baked / "sam2.1_hiera_large.pt"),
                   os.path.join(work, "input", "model", "sam2.1_hiera_large.pt"))
        os.symlink(str(baked), os.path.join(work, "models-link"))
        raise SystemExit(0)

    monkeypatch.setattr(container_main, "main", linking_job)
    with pytest.raises(SystemExit):
        container_main.run(work)

    assert os.listdir(work) == []
    assert (baked / "sam2.1_hiera_large.pt").read_text() == "weights"


def test_an_entry_that_cannot_be_removed_is_reported(container_main, tmp_path, monkeypatch, capsys):
    work = str(tmp_path / "work")
    os.makedirs(work)
    _write(os.path.join(work, "output", "splat.ply"))

    def refuse(path, *args, **kwargs):
        raise PermissionError(13, "Permission denied", path)

    monkeypatch.setattr(container_main.shutil, "rmtree", refuse)

    assert container_main.remove_job_files(work, []) == []
    assert "Could not remove" in capsys.readouterr().out
    assert os.listdir(work) == ["output"]
