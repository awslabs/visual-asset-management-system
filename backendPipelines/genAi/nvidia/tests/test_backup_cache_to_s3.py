#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Tests for the post-inference S3 backup of each NVIDIA pipeline's HuggingFace cache.

``backup_cache_to_s3`` runs after a successful run to persist the downloaded weights to S3 so the next
run restores them instead of downloading again -- the whole point of the cache-persistence work. Its body
guards with ``_has_cached_models(hf_home, repos)`` to skip a backup when nothing is cached, but the
function took only ``(hf_home, s3_bucket)``: ``repos`` was undefined in that scope, so the guard raised
``NameError`` on EVERY call. The caller treats the backup as non-fatal and swallows the exception, so the
backup silently never ran and no run's weights were ever persisted -- a green pipeline that quietly defeats
its own cache.

Nothing exercised ``backup_cache_to_s3`` before (``test_model_cache_check.py`` covers only
``_has_cached_models``), which is why the ``NameError`` stayed invisible. These tests call it directly
with ``subprocess`` stubbed so no S3 is reached, assert it does not raise, and assert it reaches the sync
path when this run's weights are present and skips it when they are not. Every pipeline's copy is
exercised through the ``model_manager`` fixture, because the copies have diverged and a fix applied to
four of five is the same defect with a smaller blast radius.
"""

import fnmatch
import os
import shutil
import subprocess
from pathlib import Path

import pytest


class _RecordingRun:
    """A ``subprocess.run`` stand-in that records the argv it was asked to run and reports success."""

    def __init__(self):
        self.calls = []

    def __call__(self, argv, *args, **kwargs):
        self.calls.append(argv)

        class _Completed:
            returncode = 0
            stdout = ""
            stderr = ""

        return _Completed()


def _stub_subprocess(monkeypatch, model_manager):
    """Replace the module's ``subprocess`` so a backup reaches the sync path without touching S3."""
    recorder = _RecordingRun()
    fake = type("_FakeSubprocess", (), {
        "run": staticmethod(recorder),
        "TimeoutExpired": subprocess.TimeoutExpired,
    })
    monkeypatch.setattr(model_manager, "subprocess", fake)
    return recorder


def _synced_to_s3(recorder) -> bool:
    """Whether any recorded argv is the ``aws s3 sync <local> s3://...`` backup command."""
    for argv in recorder.calls:
        if (len(argv) >= 4 and argv[:3] == ["aws", "s3", "sync"]
                and any(str(part).startswith("s3://") for part in argv)):
            return True
    return False


@pytest.mark.unit
class TestBackupReachesS3WhenThisRunsWeightsArePresent:
    def test_backup_does_not_raise_name_error(self, model_manager, hf_cache, monkeypatch):
        """The D1 regression: the undefined ``repos`` in the guard raised NameError on every call.

        Fails on the old signature ``backup_cache_to_s3(hf_home, s3_bucket)`` because ``repos`` is
        undefined when the guard runs; passes once ``repos`` is a parameter threaded through.
        """
        _stub_subprocess(monkeypatch, model_manager)
        root = hf_cache("nvidia/Cosmos-Reason2-2B")

        # Must not raise -- NameError here is the defect.
        model_manager.backup_cache_to_s3(str(root), "model-cache-bucket",
                                         repos=("nvidia/Cosmos-Reason2-2B",))

    def test_backup_syncs_to_s3_when_the_runs_weights_are_cached(self, model_manager, hf_cache,
                                                                 monkeypatch):
        """With this run's weights present the guard passes and the sync command is issued."""
        recorder = _stub_subprocess(monkeypatch, model_manager)
        root = hf_cache("nvidia/Cosmos-Reason2-2B")

        model_manager.backup_cache_to_s3(str(root), "model-cache-bucket",
                                         repos=("nvidia/Cosmos-Reason2-2B",))

        assert _synced_to_s3(recorder), "a cached run must reach the aws s3 sync backup path"

    def test_backup_is_skipped_when_the_runs_weights_are_absent(self, model_manager, hf_cache,
                                                                monkeypatch):
        """A different variant's weights are not this run's: nothing to back up, no sync issued."""
        recorder = _stub_subprocess(monkeypatch, model_manager)
        root = hf_cache("nvidia/Cosmos-Reason2-2B")

        model_manager.backup_cache_to_s3(str(root), "model-cache-bucket",
                                         repos=("nvidia/Cosmos-Reason2-8B",))

        assert not _synced_to_s3(recorder), "an uncached run must skip the backup, not sync"


REPO = "nvidia/Cosmos-Reason2-2B"
REPO_DIR = "hub/models--nvidia--Cosmos-Reason2-2B"
WEIGHTS = f"{REPO_DIR}/snapshots/abc123/model.safetensors"
# FoundationFlow never wrote ``blobs`` to its backup, and its one checkpoint lies in no ``blobs`` folder.
COPIES_THAT_STORED_BLOBS = ["cosmos-predict2.5", "cosmos-reason2", "cosmos-transfer2.5", "cosmos3", "gr00t-n1-7"]


class _DirectoryBackedS3:
    """A ``subprocess.run`` stand-in for ``aws s3 ls`` and ``aws s3 sync`` that keeps buckets in a directory.

    It follows the documented sync behaviour the backup relies on: links are followed, filters are relative to
    the source root, ``*`` also matches ``/``, and the last matching filter decides."""

    def __init__(self, root):
        self.root = root

    def _local(self, path):
        return self.root / path[len("s3://"):] if path.startswith("s3://") else Path(path)

    def __call__(self, argv, *args, **kwargs):
        assert argv[:2] == ["aws", "s3"]
        if argv[2] == "ls":
            count = len(_files(self._local(argv[3])))
            return subprocess.CompletedProcess(argv, 0, stdout=f"Total Objects: {count}\n", stderr="")
        assert argv[2] == "sync" and argv[5] == "--quiet"
        source, destination, filters = self._local(argv[3]), self._local(argv[4]), argv[6:]
        for name in _files(source):
            included = True
            for option, pattern in zip(filters[::2], filters[1::2]):
                if fnmatch.fnmatch(name, pattern):
                    included = {"--exclude": False, "--include": True}[option]
            if included:
                (destination / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(source / name, destination / name)
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")


def _files(root):
    """Every file below ``root``, links included, as sorted relative names."""
    return sorted(path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file())


def _add_download(hf_home, name="model.safetensors"):
    """One file as a finished HuggingFace download leaves it: a blob, and a snapshot entry linking to it."""
    repo_dir = hf_home / REPO_DIR
    blob = repo_dir / "blobs" / f"hash-of-{name.replace('/', '-')}"
    entry = repo_dir / "snapshots" / "abc123" / name
    for path in (blob, entry, repo_dir / "refs" / "main"):
        path.parent.mkdir(parents=True, exist_ok=True)
    blob.write_bytes(b"weights")
    entry.symlink_to(os.path.relpath(blob, entry.parent))
    (repo_dir / "refs" / "main").write_text("abc123")


@pytest.mark.unit
class TestEachCachedFileIsStoredOnce:
    """The sync follows the snapshot links, so with ``blobs`` in it every file is stored twice (#3276)."""

    @pytest.fixture
    def s3(self, model_manager, tmp_path, monkeypatch):
        monkeypatch.setattr(model_manager.subprocess, "run", _DirectoryBackedS3(tmp_path / "s3"))
        return tmp_path / "s3" / "bucket" / model_manager.S3_HF_CACHE_PREFIX

    def test_backup_and_restore_hold_one_copy_and_the_check_hits(self, model_manager, s3, tmp_path):
        _add_download(tmp_path / "efs")
        model_manager.backup_cache_to_s3(str(tmp_path / "efs"), "bucket", repos=(REPO,))
        assert _files(s3) == [f"{REPO_DIR}/refs/main", WEIGHTS]

        fresh = tmp_path / "fresh"
        model_manager.ensure_models_cached(str(fresh), "bucket", repos=(REPO,))
        assert _files(fresh) == [f"{REPO_DIR}/refs/main", WEIGHTS]
        assert (fresh / WEIGHTS).read_bytes() == b"weights" and not (fresh / WEIGHTS).is_symlink()
        assert model_manager._has_cached_models(str(fresh), (REPO,))

    @pytest.mark.parametrize("model_manager", COPIES_THAT_STORED_BLOBS, indirect=True)
    def test_a_restore_leaves_out_the_blobs_of_an_older_backup(self, model_manager, s3, tmp_path):
        _add_download(s3)
        assert any("/blobs/" in name for name in _files(s3))

        model_manager.ensure_models_cached(str(tmp_path / "fresh"), "bucket", repos=(REPO,))
        assert _files(tmp_path / "fresh") == [f"{REPO_DIR}/refs/main", WEIGHTS]

    @pytest.mark.parametrize("model_manager", COPIES_THAT_STORED_BLOBS, indirect=True)
    def test_a_blobs_folder_of_the_repository_itself_is_kept(self, model_manager, s3, tmp_path):
        _add_download(tmp_path / "efs")
        _add_download(tmp_path / "efs", "assets/blobs/shape.json")
        expected = [f"{REPO_DIR}/refs/main", f"{REPO_DIR}/snapshots/abc123/assets/blobs/shape.json", WEIGHTS]

        model_manager.backup_cache_to_s3(str(tmp_path / "efs"), "bucket", repos=(REPO,))
        assert _files(s3) == expected

        model_manager.ensure_models_cached(str(tmp_path / "fresh"), "bucket", repos=(REPO,))
        assert _files(tmp_path / "fresh") == expected
