#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""
NVIDIA FoundationFlow model manager

FoundationFlow needs one file, ``foundationflow_v1.pth`` from the gated Hugging Face repository
``nvidia/FoundationFlow`` (code and weights under the NVIDIA License, non-commercial research or
evaluation use only; the frozen DINOv3 weights inside it under the DINOv3 License). VAMS ships no weights:
the container downloads the file at run time with the operator's token, at a pinned revision, and refuses
it unless its SHA-256 equals the value pinned here.

Caching, on the EFS file system the Cosmos pipelines share (one directory per pipeline):
1. The pinned file on EFS with the pinned SHA-256 -> used directly, no Hugging Face call
2. Otherwise the S3 backup under ``foundationflow/hf_cache`` in the model cache bucket -> restored to EFS
3. Otherwise downloaded from Hugging Face at the pinned revision
4. After a successful run, the cache is backed up to S3 (only what changed is uploaded)

To move the pin: set PINNED_REVISION to the new revision, run
``python model_manager.py checkpoint-sha256`` in the image with the token, read the file's SHA-256 from
its output, and set PINNED_CHECKPOINT_SHA256 to it.
"""

import hashlib
import logging
import os
import subprocess  # nosec B404 - the AWS CLI, with argument lists only
import sys
from pathlib import Path

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO)

REPO_ID = "nvidia/FoundationFlow"
CHECKPOINT_FILENAME = "foundationflow_v1.pth"
PINNED_REVISION = "099f320679a3a64c8564d6ceaf056211493aadd2"
# The SHA-256 of foundationflow_v1.pth at PINNED_REVISION (1,268,619,147 bytes).
PINNED_CHECKPOINT_SHA256 = "6e07176e01a659e5598d3b6a465dab65d247c2810aee8187c4d238a3d73f6389"
CHECKPOINT_SIZE_BYTES = 1268619147

# S3 prefix for the cache backup (separate from the Cosmos pipelines' prefixes)
S3_HF_CACHE_PREFIX = "foundationflow/hf_cache"

# The file kinds that mean a repository's weights are really present. A snapshot directory exists as soon
# as a download starts, so its presence proves nothing.
WEIGHT_EXTENSIONS = (".safetensors", ".bin", ".pth", ".ckpt")

# Filesystem types that mean the cache is genuinely shared between instances.
NETWORK_FILESYSTEMS = ("nfs", "nfs4", "efs")


class CheckpointError(RuntimeError):
    """The checkpoint could not be fetched, or it is not the pinned file."""


def _repo_cache_dir(hub_dir, repo: str):
    """Where the HuggingFace cache keeps one repo: ``hub/models--org--name``."""
    return hub_dir / ("models--" + repo.replace("/", "--"))


def _has_cached_repo(hub_dir, repo: str) -> bool:
    """Whether ONE repository's snapshot holds a weight file.

    Looks only under that repository's own ``snapshots`` directory, whose layout the HuggingFace cache
    fixes as ``hub/models--org--name/snapshots/{revision}/``. Those entries are symlinks into ``blobs``,
    so the walk covers a handful of names rather than every blob in the cache.
    """
    snapshots = _repo_cache_dir(hub_dir, repo) / "snapshots"
    if not snapshots.is_dir():
        return False
    for revision in snapshots.iterdir():
        if revision.is_dir():
            for _current, _dirs, files in os.walk(revision):
                if any(name.endswith(WEIGHT_EXTENSIONS) for name in files):
                    return True
    return False



def warn_if_cache_is_not_shared(path: str) -> bool:
    """Whether the cache path is backed by a NETWORK filesystem. Logs loudly when it is not.

    The cache is a host path bind-mounted into the container, and the difference between a shared network
    filesystem and an empty directory on the instance's own disk is the whole value of the cache. When the
    mount silently failed on the Image to 3D pipeline, every run restored its weights from Amazon S3 onto
    local disk and uploaded them again afterwards, and nothing in the logs said so.

    Discriminated by filesystem TYPE, not by the presence of a mount point: a Docker bind mount appears
    in /proc/mounts whatever backs it, so looking for the path there reports every run as correctly
    mounted -- a check that cannot fail is worse than no check.
    """
    try:
        with open("/proc/mounts", encoding="utf-8") as handle:
            entries = [line.split() for line in handle]
    except OSError:
        return True  # Not a Linux container; nothing useful to say.

    # The entry governing the path is the longest mount point that is a prefix of it.
    covering = None
    for fields in entries:
        if len(fields) < 3:
            continue
        point, fstype = fields[1], fields[2]
        if path == point or path.startswith(point.rstrip("/") + "/"):
            if covering is None or len(point) > len(covering[0]):
                covering = (point, fstype)

    if covering and covering[1] in NETWORK_FILESYSTEMS:
        logger.info(f"The model cache at {path} is on {covering[1]} ({covering[0]}), so it is shared")
        return True

    seen = "nothing" if covering is None else f"{covering[1]} at {covering[0]}"
    logger.warning(
        f"The model cache at {path} is NOT on a shared filesystem -- {seen}, which is this instance's "
        f"own disk. Every run here restores its weights from S3 and uploads them again, and no other "
        f"instance can reuse them. Check /var/log/*-efs-mount.log on the instance")
    return False




def _has_cached_models(hf_home: str, repos=()) -> bool:
    """
    Whether HF_HOME holds weight files for the declared repositories (any weights when none is declared).

    Stops at the first weight file instead of walking the whole cache tree, which is slow over a network
    filesystem.
    """
    hf_path = Path(hf_home)
    if not hf_path.exists():
        return False
    hub_dir = hf_path / "hub"
    if not hub_dir.exists():
        return False
    if repos:
        missing = [repo for repo in repos if not _has_cached_repo(hub_dir, repo)]
        if missing:
            logger.info(f"HF cache miss: no weights for {', '.join(missing)} under {hub_dir}")
            return False
        logger.info(f"HF cache hit: weights present for {', '.join(repos)}")
        return True
    for ext in WEIGHT_EXTENSIONS:
        found = next(hub_dir.rglob(f"*{ext}"), None)
        if found is not None:
            logger.info(f"HF cache hit: {found.name} under {hub_dir} (no repository declared, so this "
                        f"does not confirm THIS run's model)")
            return True
    return False


def _s3_prefix_exists(s3_bucket: str) -> bool:
    """Whether the S3 backup of the cache holds any object."""
    s3_path = f"s3://{s3_bucket}/{S3_HF_CACHE_PREFIX}/"
    try:
        result = subprocess.run(  # nosemgrep: dangerous-subprocess-use-audit
            ["aws", "s3", "ls", s3_path, "--recursive", "--summarize"],
            capture_output=True, text=True, timeout=30
        )  # nosemgrep: dangerous-subprocess-use-audit
        if result.returncode == 0 and "Total Objects:" in result.stdout:
            for line in result.stdout.splitlines():
                if "Total Objects:" in line and int(line.split(":")[-1].strip()) > 0:
                    return True
        return False
    except Exception as e:
        logger.warning(f"Failed to check S3 backup: {e}")
        return False


def _restore_from_s3(hf_home: str, s3_bucket: str) -> bool:
    """Restores the cache from its S3 backup to HF_HOME."""
    s3_path = f"s3://{s3_bucket}/{S3_HF_CACHE_PREFIX}/"
    Path(hf_home).mkdir(parents=True, exist_ok=True)
    try:
        logger.info(f"Restoring HF cache from S3: {s3_path} -> {hf_home}")
        result = subprocess.run(  # nosemgrep: dangerous-subprocess-use-audit
            ["aws", "s3", "sync", s3_path, str(hf_home), "--quiet"],
            capture_output=True, text=True, timeout=3600
        )  # nosemgrep: dangerous-subprocess-use-audit
        if result.returncode == 0:
            return True
        logger.error(f"S3 restore failed: {result.stderr}")
        return False
    except subprocess.TimeoutExpired:
        logger.error("S3 restore timed out after 1 hour")
        return False
    except Exception as e:
        logger.error(f"S3 restore failed: {e}")
        return False


def ensure_models_cached(hf_home: str, s3_bucket: str, repos=(REPO_ID,)) -> None:
    """Makes sure HF_HOME holds the repository's weights when a copy exists: EFS first, then the S3
    backup. Leaves the download to fetch_checkpoint when neither has them."""
    warn_if_cache_is_not_shared(hf_home)
    if _has_cached_models(hf_home, repos):
        logger.info(f"HF cache found on EFS at {hf_home}, using fast path")
        return
    logger.info("No HF cache on EFS, checking S3 backup...")
    if _s3_prefix_exists(s3_bucket) and _restore_from_s3(hf_home, s3_bucket):
        if _has_cached_models(hf_home, repos):
            logger.info("Restored HF cache from S3")
            return
        logger.warning("S3 restore completed but no model files found")
    Path(hf_home).mkdir(parents=True, exist_ok=True)


def backup_cache_to_s3(hf_home: str, s3_bucket: str, repos=(REPO_ID,)) -> None:
    """Backs HF_HOME up to S3 after a successful run; only changed files are uploaded.

    The Hugging Face cache keeps each file once under ``blobs`` and links it from ``snapshots``; the sync
    follows the link and leaves out ``blobs``, so the checkpoint is uploaded once and a restore puts it at
    its snapshot path.
    """
    hf_path = Path(hf_home)
    if not hf_path.exists():
        logger.warning(f"HF_HOME does not exist at {hf_home}, nothing to backup")
        return
    if not _has_cached_models(hf_home, repos):
        logger.warning("No model files in HF cache, skipping backup")
        return
    s3_path = f"s3://{s3_bucket}/{S3_HF_CACHE_PREFIX}/"
    try:
        logger.info(f"Backing up HF cache to S3: {hf_home} -> {s3_path}")
        result = subprocess.run(  # nosemgrep: dangerous-subprocess-use-audit
            ["aws", "s3", "sync", str(hf_path), s3_path, "--quiet",
             "--exclude", "*/blobs/*", "--exclude", "*.lock", "--exclude", "*.incomplete",
             "--exclude", "xet/*"],
            capture_output=True, text=True, timeout=3600
        )  # nosemgrep: dangerous-subprocess-use-audit
        if result.returncode == 0:
            logger.info("Successfully backed up HF cache to S3")
        else:
            logger.warning(f"S3 backup had issues: {result.stderr}")
    except subprocess.TimeoutExpired:
        logger.warning("S3 backup timed out after 1 hour (non-fatal)")
    except Exception as e:
        logger.warning(f"S3 backup failed (non-fatal): {e}")


def file_sha256(path, chunk_bytes=8 * 1024 * 1024) -> str:
    """The SHA-256 of a file, read in chunks."""
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(chunk_bytes), b""):
            digest.update(chunk)
    return digest.hexdigest()


def pinned_checkpoint_path(hf_home: str) -> Path:
    """Where the Hugging Face cache keeps the pinned checkpoint: ``hub/models--nvidia--FoundationFlow/
    snapshots/<PINNED_REVISION>/foundationflow_v1.pth``."""
    return _repo_cache_dir(Path(hf_home) / "hub", REPO_ID) / "snapshots" / PINNED_REVISION / CHECKPOINT_FILENAME


def verify_checkpoint(path, expected_sha256=None) -> str:
    """Returns the file's SHA-256 when it equals the pinned value; raises CheckpointError otherwise. The
    checkpoint is unpickled (torch.load with weights_only=True) only after this check passes."""
    expected = PINNED_CHECKPOINT_SHA256 if expected_sha256 is None else expected_sha256
    if not expected:
        raise CheckpointError(
            "No SHA-256 is pinned for the FoundationFlow checkpoint, so it cannot be verified. Pin it in "
            "model_manager.py (see its docstring)")
    path = Path(path)
    size = path.stat().st_size
    if size != CHECKPOINT_SIZE_BYTES:
        raise CheckpointError(
            f"{path.name} is {size} bytes, not the {CHECKPOINT_SIZE_BYTES} of the pinned revision {PINNED_REVISION}")
    actual = file_sha256(path)
    if actual != expected:
        raise CheckpointError(
            f"{path.name} has SHA-256 {actual}, not the pinned {expected}; refusing to load an unknown checkpoint")
    return actual


def _download(hf_home: str, token: str) -> Path:
    """Downloads the checkpoint at the pinned revision into the Hugging Face cache under HF_HOME."""
    from huggingface_hub import hf_hub_download  # noqa: PLC0415 - imported where it is used

    logger.info(f"Downloading {REPO_ID}/{CHECKPOINT_FILENAME} at revision {PINNED_REVISION} from Hugging Face")
    try:
        local = hf_hub_download(
            repo_id=REPO_ID, filename=CHECKPOINT_FILENAME, revision=PINNED_REVISION,
            cache_dir=str(Path(hf_home) / "hub"), token=token or None)
    except Exception as error:
        name = type(error).__name__
        if "GatedRepo" in name or "401" in str(error) or "403" in str(error):
            raise CheckpointError(
                f"Hugging Face refused the download of {REPO_ID} ({name}). The token's account must accept "
                "the model's licence on its Hugging Face page, and the token must be able to read gated "
                "repositories") from None
        raise CheckpointError(f"The checkpoint download failed: {name}: {error}") from None
    return Path(local)


def fetch_checkpoint(hf_home: str, s3_bucket: str, token: str = ""):
    """The local path of the verified, pinned checkpoint, and where it came from (``efs``, ``s3`` or
    ``huggingface``). A cached copy that fails the check is replaced by a fresh download."""
    path = pinned_checkpoint_path(hf_home)
    on_efs = path.exists()
    ensure_models_cached(hf_home, s3_bucket, repos=(REPO_ID,))
    if path.exists():
        try:
            verify_checkpoint(path)
            source = "efs" if on_efs else "s3"
            logger.info(f"Checkpoint verified from the {source} cache; no Hugging Face call")
            return path, source
        except CheckpointError as error:
            logger.warning(f"The cached checkpoint is refused ({error}); downloading it again")
            path.unlink()
    downloaded = _download(hf_home, token)
    verify_checkpoint(downloaded)
    logger.info("Checkpoint downloaded from Hugging Face and verified")
    return downloaded, "huggingface"


def _print_checkpoint_sha256() -> int:
    """Downloads the checkpoint at PINNED_REVISION (no pin check) and prints its size and SHA-256, the
    values to pin. Run it in the image, with HF_TOKEN set, when moving the pin."""
    hf_home = os.environ.get("HF_HOME") or "/tmp/foundationflow-hf"  # nosec B108 - a maintenance command's scratch cache
    path = _download(hf_home, os.environ.get("HF_TOKEN", ""))
    print(f"revision {PINNED_REVISION}")
    print(f"size {path.stat().st_size}")
    print(f"sha256 {file_sha256(path)}")
    return 0


if __name__ == "__main__":
    if sys.argv[1:] == ["checkpoint-sha256"]:
        sys.exit(_print_checkpoint_sha256())
    print("usage: python model_manager.py checkpoint-sha256", file=sys.stderr)
    sys.exit(2)
