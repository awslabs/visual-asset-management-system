#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Asset files staged into the container before Isaac Lab starts.

``trainingConfig.stageAssetPaths`` names files and folders of the executing asset that a task reads
from disk: robot and scene USD files with their materials and textures, meshes, terrains. openPipeline
validates the paths, counts what they select and passes the asset root (``rootS3Uri``) with the
validated paths in the job configuration's ``stageAssetFiles`` block. The selection is listed again
here, because the asset can change between that count and the job start, and the same limits apply.

Files of other assets stored inside the asset are not the asset's own: the step's manifest lists their
locations (``assetNestedLocations``), the listing leaves out every key one of them holds, and a run whose
manifest does not list them stages nothing and fails.

Every file lands at its asset-relative path under ``STAGED_ASSET_FILES_PATH``, so references between
the files resolve locally as they do in the asset, and the run exports that folder to the Isaac Lab
process as ``STAGED_ASSET_FILES_ENV``. The job role can read every asset bucket, so the paths are
re-validated here and every local path is confirmed to stay inside the staging folder.
"""

import itertools
import json
import os
import re
import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from typing import List, Optional
from urllib.parse import urlparse

from boto3.s3.transfer import TransferConfig

# The image creates /tmp/assets for the runtime user (Dockerfile); the container runs one job.
STAGED_ASSET_FILES_PATH = "/tmp/assets"  # nosec B108 - see the comment above
STAGED_ASSET_FILES_ENV = "VAMS_ASSET_FILES_DIR"

# A second copy of the limits in lambda/openPipeline.py, which rejects an oversized selection before
# the Batch job is submitted. lambda/tests/test_isaaclab_stage_assets.py asserts the two agree.
MAX_STAGE_ASSET_PATHS = 50
MAX_STAGE_ASSET_PATH_LENGTH = 1024
MAX_STAGE_ASSET_PATHS_TOTAL_LENGTH = 2048
MAX_STAGED_ASSET_FILES = 10000
MAX_STAGED_ASSET_BYTES = 50 * 1024 ** 3
# NAME_MAX (255) less the 9-byte temporary suffix the boto3 downloader adds while a file downloads,
# which it cuts by characters rather than bytes.
MAX_STAGED_NAME_BYTES = 246

# A VAMS file preview (`<file>.previewFile.<ext>`, the backend's `s3PathPatterns`).
PREVIEW_FILE_PATTERN = ".previewFile."

# The reason a setting that reads files of the run's asset by their path in it cannot be used, and the
# reason a file it names is refused; lambda/openPipeline.py holds the same texts.
NESTED_LOCATIONS_UNKNOWN = ("{} cannot be used: VAMS could not list the assets stored inside the run's asset. "
                            "The asset location index may not be ready (run the assetLocationIndex migration "
                            "step), the read failed (run again), or more than 2,000 are stored there.")
NESTED_FILE_REFUSED = "{} must name a file of the run's own asset, not of an asset stored inside it (received {})"

# Where each job configuration field ``runAssetFiles`` may name holds its S3 URI.
RUN_ASSET_FILE_FIELDS = {
    "customEnvironmentS3Uri": lambda job_config: job_config.get("customEnvironmentS3Uri"),
    "policyS3Uri": lambda job_config: (job_config.get("trainingConfig") or {}).get("policyS3Uri"),
}

# Free disk kept beyond the staged files, for Isaac Sim's caches, checkpoints, logs and video.
DISK_HEADROOM_BYTES = 2 * 1024 ** 3
# Files downloaded at once, and parallel ranged GETs within one large file.
DOWNLOAD_WORKERS = 16
TRANSFER_CONFIG = TransferConfig(max_concurrency=4)

_CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")
_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]*:")
# What a path naming one file of the run's asset may not hold, the rule openPipeline applies to
# checkpointPath, customEnvironmentPath and a discovered checkpoint.
_RUN_ASSET_FILE_PATH_FORBIDDEN = r"[\x00-\x1f\x7f\\?#]"
_RUN_ASSET_FILE_PATH_SCHEME = r"^[A-Za-z][A-Za-z0-9+.\-]*:"
_RUN_ASSET_FILE_PATH_ENCODED = r"(?i)%(2e|2f|5c)"


def _shown(value) -> str:
    """``value`` quoted for a message, cut short so a long value cannot fill it."""
    text = repr(value)
    return text if len(text) <= 120 else text[:117] + "..."


def run_asset_file_path_problem(path) -> Optional[str]:
    """Why ``path``, relative to the run's asset root, cannot name one file of the asset, or None: the rule
    openPipeline applies before it resolves the path."""
    if not isinstance(path, str) or not path:
        return "must be a non-blank path to a file within the asset"
    if len(path) > MAX_STAGE_ASSET_PATH_LENGTH:
        return f"must be at most {MAX_STAGE_ASSET_PATH_LENGTH} characters"
    if re.search(_RUN_ASSET_FILE_PATH_FORBIDDEN, path) or re.match(_RUN_ASSET_FILE_PATH_SCHEME, path):
        return ("must be a path within the asset, not a URI, and must not hold '?', '#', backslashes or "
                "control characters")
    if re.search(_RUN_ASSET_FILE_PATH_ENCODED, path):
        return "must not hold encoded path syntax (%2e, %2f or %5c)"
    if any(segment in ("", ".", "..") for segment in path.split("/")):
        return "must name a file within the asset: no '.', '..' or empty path segment"
    return None


def normalize_stage_asset_path(value) -> str:
    """One validated path relative to the asset root, by the rules openPipeline applies.

    ``""`` is the whole asset, a trailing ``/`` marks a folder, and a bare path names that file or the
    folder of that name.
    """
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"stageAssetPaths entries must be non-blank strings (received {_shown(value)})")
    path = value.strip()
    if len(path) > MAX_STAGE_ASSET_PATH_LENGTH:
        raise ValueError(f"stageAssetPaths entries must be at most {MAX_STAGE_ASSET_PATH_LENGTH} characters")
    if _CONTROL_CHARACTERS.search(path) or "\\" in path or _SCHEME.match(path):
        raise ValueError(f"stageAssetPaths entries must be paths within the asset (received {_shown(value)})")
    path = path.lstrip("/")
    if not path:
        return ""
    segments = path.rstrip("/").split("/")
    if any(segment in ("", ".", "..") for segment in segments):
        raise ValueError(f"stageAssetPaths entries must stay inside the asset (received {_shown(value)})")
    return "/".join(segments) + ("/" if path.endswith("/") else "")


def _is_staged_key(key: str, root_prefix: str) -> bool:
    if key.endswith("/") or len(key) <= len(root_prefix):
        return False
    return PREVIEW_FILE_PATTERN not in key.rsplit("/", 1)[-1]


def parse_stage_config(stage_config: dict):
    """``(bucket, root_prefix, paths)`` from a job configuration's ``stageAssetFiles`` block."""
    if not isinstance(stage_config, dict):
        raise ValueError("stageAssetFiles must be a configuration object")
    parsed = urlparse(str(stage_config.get("rootS3Uri") or ""))
    root_prefix = parsed.path.lstrip("/")
    if parsed.scheme != "s3" or not parsed.netloc or not root_prefix.endswith("/"):
        raise ValueError("stageAssetFiles.rootS3Uri must be the asset root, an s3:// prefix ending in '/'")
    paths = stage_config.get("paths")
    if not isinstance(paths, list) or not paths or len(paths) > MAX_STAGE_ASSET_PATHS:
        raise ValueError(f"stageAssetFiles.paths must list 1 to {MAX_STAGE_ASSET_PATHS} paths")
    # openPipeline sends each path as validated, where the whole asset ('/') is ''.
    paths = ["" if p == "" else normalize_stage_asset_path(p) for p in paths]
    total_length = encoded_length(paths)
    if total_length > MAX_STAGE_ASSET_PATHS_TOTAL_LENGTH:
        raise ValueError(
            f"stageAssetPaths entries take {total_length} characters in the job's command (a character "
            f"outside ASCII takes 6 or 12); at most {MAX_STAGE_ASSET_PATHS_TOTAL_LENGTH} are allowed")
    return parsed.netloc, root_prefix, paths


def encoded_length(paths) -> int:
    """Characters the paths take in the Batch job's command, which carries them JSON-encoded."""
    return sum(len(json.dumps(path)) - 2 for path in paths)


# `normalize_location`, `_is_preview_of`, `contains`, `candidate_locations` and `deeper_holder` repeat the
# backend's location rule (`common/assetLocations.py`), because pipeline code cannot import `backend/`;
# `backendPipelines/tests/test_isaaclab_stage_location_rule_matches_core.py` holds them to it.
def normalize_location(key: Optional[str]) -> str:
    """The location key in its stored S3 form: no leading ``/``; empty for no location."""
    return (key or "").lstrip("/")


def _is_preview_of(base_key: str, object_key: str) -> bool:
    """Whether ``object_key`` is ``{base_key}.previewFile.{ext}``, a preview directly beside the base key."""
    stem = base_key + PREVIEW_FILE_PATTERN
    if not object_key.startswith(stem):
        return False
    extension = object_key[len(stem):]
    return bool(extension) and "/" not in extension


def contains(location: Optional[str], object_key: Optional[str]) -> bool:
    """Whether an S3 object key belongs to an asset location.

    A folder location contains every key that starts with it, the folder marker
    itself included. A single-file location contains its own key, every key under
    ``{file key}/`` and its own previews. An empty location contains nothing.
    """
    loc = normalize_location(location)
    if not loc or not object_key:
        return False
    if loc.endswith("/"):
        return object_key.startswith(loc)
    return object_key == loc or object_key.startswith(loc + "/") or _is_preview_of(loc, object_key)


def candidate_locations(object_key: Optional[str]) -> List[str]:
    """The stored locations that could contain ``object_key``, deepest first: the key itself, the
    single-file location whose companion folder marker it is, a preview's base, and each ancestor
    folder ``X/`` with the single-file location ``X`` whose companion folder it is."""
    key = normalize_location(object_key)
    if not key:
        return []
    candidates = {key}
    if key.endswith('/'):
        candidates.add(key[:-1])
    last_segment_start = key.rfind('/', 0, len(key) - 1) + 1
    position = key.find(PREVIEW_FILE_PATTERN, last_segment_start)
    while position > 0:
        if _is_preview_of(key[:position], key):
            candidates.add(key[:position])
        position = key.find(PREVIEW_FILE_PATTERN, position + 1)
    position = len(key) - 1 if key.endswith('/') else len(key)
    while True:
        position = key.rfind('/', 0, position)
        if position <= 0:
            break
        candidates.add(key[:position + 1])
        candidates.add(key[:position])
    candidates.discard('')
    return sorted(candidates, key=lambda c: (-len(c), c))


def deeper_holder(location: Optional[str], nested_locations, object_key: Optional[str]) -> Optional[str]:
    """The location among ``nested_locations`` (a set of locations nested in ``location``) that holds
    ``object_key`` and is deeper than ``location``, the deepest one when several do; None when no nested
    location holds the key. Reads only the key's candidate locations, so the cost does not grow with the
    number of nested locations."""
    if not nested_locations:
        return None
    depth = len(normalize_location(location))
    key = normalize_location(object_key)
    for candidate in candidate_locations(key):
        if len(candidate) <= depth:
            return None
        if candidate in nested_locations and contains(candidate, key):
            return candidate
    return None


def nested_locations_of_root(manifest, bucket, root):
    """The stored locations of other assets nested in the run asset's location (``root`` in ``bucket``),
    from the manifest's ``assetNestedLocations``, which VAMS writes when the execution starts: ``[]`` when
    none are. None when the manifest does not say (no such field, or a record VAMS could not complete), so
    a file of the asset named by a run setting cannot be shown to be the asset's own."""
    records = manifest.get("assetNestedLocations") if isinstance(manifest, dict) else None
    if not isinstance(records, list) or not bucket or not normalize_location(root):
        return None
    root = normalize_location(root)
    for record in records:
        if (isinstance(record, dict) and record.get("bucket") == bucket
                and normalize_location(record.get("assetRootS3Key")) == root):
            locations = record.get("locations")
            if not isinstance(locations, list) or not all(isinstance(loc, str) for loc in locations):
                return None
            return locations
    return []


def stage_root_nested_locations(manifest, bucket, root_prefix):
    """The stored locations of other assets nested in the asset whose files the run stages (``root_prefix``
    in ``bucket``: its folder, or a single file's companion folder), from the manifest. None when no input
    file the manifest lists has that asset root, or when the manifest does not list them."""
    entries = manifest.get("inputFiles") if isinstance(manifest, dict) else None
    for entry in entries if isinstance(entries, list) else ():
        if not isinstance(entry, dict) or not bucket or entry.get("assetRootBucket") != bucket:
            continue
        root = normalize_location(entry.get("assetRootS3Key"))
        if root and (root if root.endswith("/") else root + "/") == normalize_location(root_prefix):
            return nested_locations_of_root(manifest, bucket, root)
    return None


def read_manifest(s3, manifest_s3_uri):
    """The step's manifest (``inputManifestS3Location``, an ``s3://`` location VAMS wrote), or None when
    the job configuration names none."""
    parsed = urlparse(manifest_s3_uri if isinstance(manifest_s3_uri, str) else "")
    key = parsed.path.lstrip("/")
    if parsed.scheme != "s3" or not parsed.netloc or not key:
        return None
    try:
        body = s3.client_for_bucket(parsed.netloc).get_object(Bucket=parsed.netloc, Key=key)["Body"].read()
        return json.loads(body)
    except Exception as e:
        raise RuntimeError(f"Could not read the run's manifest: {type(e).__name__}") from e


def require_run_asset_files(s3, job_config: dict) -> None:
    """Fail before anything is downloaded when a checkpoint or environment package openPipeline accepted
    (a relative ``customEnvironmentPath`` or ``checkpointPath``, a discovered checkpoint, or an explicit
    ``policyS3Uri`` or ``customEnvironmentS3Uri``) is not a file of the asset itself: it lies outside the asset root, its path in the asset is not a plain file path
    (``run_asset_file_path_problem``), one of the assets stored inside the asset holds it, or the step's
    manifest does not list those assets. ``runAssetFiles`` names the fields to check; a job
    configuration without it has none."""
    block = job_config.get("runAssetFiles")
    if not block:
        return
    root_uri = str(block.get("rootS3Uri") or "") if isinstance(block, dict) else ""
    parsed = urlparse(root_uri)
    bucket, root_prefix = parsed.netloc, parsed.path.lstrip("/")
    fields = block.get("fields") if isinstance(block, dict) else None
    if parsed.scheme != "s3" or not bucket or not root_prefix.endswith("/") or not isinstance(fields, list):
        raise ValueError("runAssetFiles must name the asset root (an s3:// prefix ending in '/') and its fields")
    nested_locations = None
    for field in fields:
        if field not in RUN_ASSET_FILE_FIELDS:
            raise ValueError(f"runAssetFiles names an unknown field: {_shown(field)}")
        raw = str(RUN_ASSET_FILE_FIELDS[field](job_config) or "")
        uri = urlparse(raw)
        key = uri.path.lstrip("/")
        if (uri.scheme != "s3" or uri.netloc != bucket or not key.startswith(root_prefix) or key == root_prefix
                or not raw.startswith(root_uri)):
            raise ValueError(f"{field} must name a file of the run's own asset")
        # The path in the asset as openPipeline wrote it, before a URI reader splits off a query or a fragment.
        relative = raw[len(root_uri):]
        problem = run_asset_file_path_problem(relative)
        if problem:
            raise ValueError(f"{field} {problem} (received {_shown(relative)})")
        if nested_locations is None:
            nested_locations = stage_root_nested_locations(
                read_manifest(s3, job_config.get("inputManifestS3Location")), bucket, root_prefix)
            if nested_locations is None:
                raise ValueError(NESTED_LOCATIONS_UNKNOWN.format(field))
            nested_locations = frozenset(normalize_location(loc) for loc in nested_locations)
        if deeper_holder(root_prefix, nested_locations, key):
            raise ValueError(NESTED_FILE_REFUSED.format(field, _shown(key[len(root_prefix):])))


def list_selected_files(client, bucket: str, root_prefix: str, paths: list, nested_locations=frozenset()) -> dict:
    """``{key: size}`` of the files the paths select, within the file and byte limits.

    The same listing openPipeline counts: a bare path is its exact key, when there is one, plus the
    folder of that name; a key one of ``nested_locations`` holds (a file of another asset stored inside
    this one) is left out; a selection that names no file fails the run.
    """
    paginator = client.get_paginator("list_objects_v2")
    files = {}
    total_bytes = 0
    for path in paths:
        matched = False
        exact_match = []
        if path and not path.endswith("/"):
            exact = root_prefix + path
            # The exact key, when it exists, is the first key S3 lists under itself as a prefix.
            response = client.list_objects_v2(Bucket=bucket, Prefix=exact, MaxKeys=1)
            first = (response.get("Contents") or [{}])[0]
            if first.get("Key") == exact:
                exact_match.append(first)
            folder = exact + "/"
        else:
            folder = root_prefix + path
        listed = (obj for page in paginator.paginate(Bucket=bucket, Prefix=folder)
                  for obj in page.get("Contents", []))
        for obj in itertools.chain(exact_match, listed):
            key = obj["Key"]
            if not _is_staged_key(key, root_prefix) or deeper_holder(root_prefix, nested_locations, key):
                continue
            matched = True
            if key in files:
                continue
            files[key] = int(obj.get("Size") or 0)
            total_bytes += files[key]
            if len(files) > MAX_STAGED_ASSET_FILES:
                raise ValueError(f"stageAssetPaths selects more than {MAX_STAGED_ASSET_FILES} files")
            if total_bytes > MAX_STAGED_ASSET_BYTES:
                raise ValueError(
                    f"stageAssetPaths selects more than {MAX_STAGED_ASSET_BYTES // 1024 ** 3} GiB of files")
        if not matched:
            raise ValueError(f"stageAssetPaths entry {path or '/'!r} names no file in the asset")
    return files


def unstageable_reason(relative: str):
    """Why an asset file at ``relative``, its path under the asset root, cannot be written under the
    staging folder, or ``None`` when it can. The same check openPipeline makes before the job."""
    segments = relative.split("/")
    if any(segment in ("", ".", "..") for segment in segments):
        return "its path has a '.', '..' or empty segment"
    if "\x00" in relative:
        return "its path holds a NUL character"
    if any(len(segment.encode("utf-8")) > MAX_STAGED_NAME_BYTES for segment in segments):
        return f"a name in its path is longer than {MAX_STAGED_NAME_BYTES} bytes"
    return None


def require_stageable(files, root_prefix: str) -> None:
    """Fail before any download when a selected file cannot be written to disk: one
    ``unstageable_reason`` names, or one at the same path as a folder that holds other selected files."""
    relatives = sorted(key[len(root_prefix):] for key in files)
    folders = set()
    for relative in relatives:
        reason = unstageable_reason(relative)
        if reason:
            raise ValueError(f"stageAssetPaths selects asset file {_shown(relative)}, which cannot be "
                             f"staged: {reason}")
        parts = relative.split("/")
        folders.update("/".join(parts[:i]) for i in range(1, len(parts)))
    for relative in relatives:
        if relative in folders:
            raise ValueError(f"stageAssetPaths selects asset file {_shown(relative)}, which cannot be "
                             f"staged: a folder of other selected files has the same path")


def local_path_for(key: str, root_prefix: str, local_root: str) -> str:
    """Where an asset file lands: its asset-relative path under ``local_root``.

    S3 keys are opaque, so one can hold ``.``, ``..`` or empty segments that would resolve outside
    the staging folder; such a key fails the run rather than being written elsewhere or skipped.
    """
    relative = key[len(root_prefix):]
    segments = relative.split("/")
    if not relative or any(segment in ("", ".", "..") for segment in segments):
        raise ValueError(f"Asset file {_shown(relative)} cannot be staged: its path leaves the staging folder")
    local = os.path.join(local_root, *segments)
    root = os.path.realpath(local_root)
    if os.path.commonpath([root, os.path.realpath(local)]) != root:
        raise ValueError(f"Asset file {_shown(relative)} cannot be staged: its path leaves the staging folder")
    return local


def _existing_parent(path: str) -> str:
    while path and not os.path.exists(path):
        path = os.path.dirname(path)
    return path or "/"


def require_free_disk(local_root: str, total_bytes: int) -> None:
    """Fail before downloading when the staged files and the headroom do not fit on the disk."""
    free = shutil.disk_usage(_existing_parent(local_root)).free
    if total_bytes + DISK_HEADROOM_BYTES > free:
        raise RuntimeError(
            f"stageAssetPaths selects {total_bytes} bytes, but {local_root} has {free} bytes free "
            f"and {DISK_HEADROOM_BYTES} are kept for the run")


def stage_asset_files(s3, stage_config: dict, local_root: str = STAGED_ASSET_FILES_PATH,
                      manifest_s3_uri: Optional[str] = None) -> dict:
    """Download the selected asset files under ``local_root``; returns what was staged.

    ``s3`` is the job's ``S3Client``; the asset bucket's requests use the client for its Region.
    Files of other assets stored inside the asset are left out, by the locations the step's manifest
    (``manifest_s3_uri``) lists; a run whose manifest does not list them stages nothing and fails.
    """
    started = time.monotonic()
    bucket, root_prefix, paths = parse_stage_config(stage_config)
    # The nested locations come only from the manifest VAMS wrote for this step.
    nested_locations = stage_root_nested_locations(read_manifest(s3, manifest_s3_uri), bucket, root_prefix)
    if nested_locations is None:
        raise ValueError(NESTED_LOCATIONS_UNKNOWN.format("stageAssetPaths"))
    client = s3.client_for_bucket(bucket)
    nested_locations = frozenset(normalize_location(loc) for loc in nested_locations)
    files = list_selected_files(client, bucket, root_prefix, paths, nested_locations)
    require_stageable(files, root_prefix)
    total_bytes = sum(files.values())
    targets = {key: local_path_for(key, root_prefix, local_root) for key in files}
    require_free_disk(local_root, total_bytes)

    def download(key):
        target = targets[key]
        try:
            os.makedirs(os.path.dirname(target), exist_ok=True)
            client.download_file(bucket, key, target, Config=TRANSFER_CONFIG)
        except Exception as e:
            relative = key[len(root_prefix):]
            raise RuntimeError(f"Could not stage asset file {_shown(relative)}: {e}") from e

    os.makedirs(local_root, exist_ok=True)
    with ThreadPoolExecutor(max_workers=DOWNLOAD_WORKERS) as pool:
        futures = [pool.submit(download, key) for key in sorted(files)]
        try:
            for future in futures:
                future.result()
        except Exception:
            # The first failure fails the run; downloads not yet started are not begun.
            for future in futures:
                future.cancel()
            raise

    return {
        "path": local_root,
        "paths": paths,
        "files": len(files),
        "bytes": total_bytes,
        "seconds": round(time.monotonic() - started, 1),
    }
