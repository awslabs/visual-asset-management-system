#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The Cosmos Transfer checkpoint counts as model weights in the cache check.

nvidia/Cosmos-Transfer2.5-2B ships its checkpoints as `.pt` files and holds no weight file of another
type. A check that does not know `.pt` reports a cache miss on every start and skips the S3 backup after
every run, while the run itself succeeds, so only the log shows it.
"""

import subprocess

import pytest

REPO = "nvidia/Cosmos-Transfer2.5-2B"
BUCKET = "model-cache-bucket"
# The file the edge control loads, at the revision the pinned upstream commit names.
REVISION = "b67b64abda3801a9aceddbff2bdb86126c06db74"  # pragma: allowlist secret - a public model revision id
EDGE_CHECKPOINT = "general/edge/61f5694b-0ad5-4ecd-8ad7-c8545627d125_ema_bf16.pt"


@pytest.fixture
def hf_home(tmp_path):
    """A HuggingFace cache as a finished edge run leaves it: the snapshot entry links to its blob."""
    repo_dir = tmp_path / "hub" / ("models--" + REPO.replace("/", "--"))
    blob = repo_dir / "blobs" / "deadbeef"
    blob.parent.mkdir(parents=True)
    blob.write_bytes(b"weights")
    checkpoint = repo_dir / "snapshots" / REVISION / EDGE_CHECKPOINT
    checkpoint.parent.mkdir(parents=True)
    checkpoint.symlink_to(blob)
    return tmp_path


@pytest.fixture
def aws_calls(transfer_model_manager, monkeypatch):
    """The AWS CLI commands the module issues, recorded instead of run."""
    calls = []

    def run(argv, *args, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(transfer_model_manager.subprocess, "run", run)
    return calls


def test_a_start_with_the_checkpoint_cached_uses_the_cache(transfer_model_manager, hf_home, aws_calls):
    transfer_model_manager.ensure_models_cached(str(hf_home), BUCKET, repos=(REPO,))

    assert aws_calls == [], "a cached checkpoint must not send the start to the S3 backup"


def test_the_checkpoint_is_backed_up_after_a_run(transfer_model_manager, hf_home, aws_calls):
    transfer_model_manager.backup_cache_to_s3(str(hf_home), BUCKET, repos=(REPO,))

    prefix = transfer_model_manager.S3_HF_CACHE_PREFIX
    assert [argv[:5] for argv in aws_calls] == [
        ["aws", "s3", "sync", str(hf_home), f"s3://{BUCKET}/{prefix}/"]]


def test_an_unfinished_download_is_not_backed_up(transfer_model_manager, hf_home, aws_calls):
    """HuggingFace links a snapshot entry only once its blob is complete; until then it is `.incomplete`."""
    repo_dir = hf_home / "hub" / ("models--" + REPO.replace("/", "--"))
    (repo_dir / "snapshots" / REVISION / EDGE_CHECKPOINT).unlink()
    (repo_dir / "blobs" / "deadbeef").rename(repo_dir / "blobs" / "deadbeef.incomplete")

    transfer_model_manager.backup_cache_to_s3(str(hf_home), BUCKET, repos=(REPO,))

    assert aws_calls == []
