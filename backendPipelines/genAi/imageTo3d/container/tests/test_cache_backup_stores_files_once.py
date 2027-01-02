#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The S3 backup of a model's HuggingFace cache stores each file once (#3276).

HuggingFace keeps a cached file once under ``blobs`` and links it from ``snapshots``. ``aws s3 sync`` follows
the links, so with ``blobs`` in it the backup held every file twice, and a restore wrote both copies onto the
shared cache."""

import fnmatch
import os
import shutil
import subprocess
from pathlib import Path

import pytest

import model_manager
from hfguard import hf_pins

pytestmark = pytest.mark.unit

REPO = "stepfun-ai/Step1X-3D"
REPO_DIR = "hub/models--stepfun-ai--Step1X-3D"
SNAPSHOT = f"{REPO_DIR}/snapshots/{hf_pins.revision_for(REPO)}"
PREFIX = "imageTo3d/hf_cache/step1x3d"
# What the backup and a restored cache hold: each file once, a repository's own ``blobs`` folder and the
# weights kept outside the HuggingFace layout included.
EXPECTED = [f"{REPO_DIR}/refs/main", f"{SNAPSHOT}/assets/blobs/shape.json", f"{SNAPSHOT}/model.safetensors",
            "rembg/u2net.onnx"]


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


def _downloaded_cache(hf_home):
    """A cache as finished downloads leave it: each blob once, and a snapshot entry linking to it."""
    for name in ("model.safetensors", "assets/blobs/shape.json"):
        blob = hf_home / REPO_DIR / "blobs" / f"hash-of-{name.replace('/', '-')}"
        entry = hf_home / SNAPSHOT / name
        blob.parent.mkdir(parents=True, exist_ok=True)
        entry.parent.mkdir(parents=True, exist_ok=True)
        blob.write_bytes(b"weights")
        entry.symlink_to(os.path.relpath(blob, entry.parent))
    for name in (f"{REPO_DIR}/refs/main", "rembg/u2net.onnx"):
        (hf_home / name).parent.mkdir(parents=True, exist_ok=True)
        (hf_home / name).write_text("content")


@pytest.fixture
def s3(tmp_path, monkeypatch):
    monkeypatch.setattr(model_manager.subprocess, "run", _DirectoryBackedS3(tmp_path / "s3"))
    return tmp_path / "s3" / "bucket" / PREFIX


def test_backup_and_restore_hold_one_copy_and_the_check_hits(s3, tmp_path):
    _downloaded_cache(tmp_path / "efs")
    model_manager.backup_cache_to_s3(str(tmp_path / "efs"), "bucket", PREFIX)
    assert _files(s3) == EXPECTED

    fresh = tmp_path / "fresh"
    model_manager.ensure_models_cached(str(fresh), "bucket", PREFIX, repos=(REPO,))
    assert _files(fresh) == EXPECTED
    assert not (fresh / SNAPSHOT / "model.safetensors").is_symlink()
    assert model_manager._has_cached_models(str(fresh), (REPO,))


def test_a_restore_leaves_out_the_blobs_of_an_older_backup(s3, tmp_path):
    _downloaded_cache(s3)
    assert any(name.startswith(f"{REPO_DIR}/blobs/") for name in _files(s3))

    model_manager.ensure_models_cached(str(tmp_path / "fresh"), "bucket", PREFIX, repos=(REPO,))
    assert _files(tmp_path / "fresh") == EXPECTED
