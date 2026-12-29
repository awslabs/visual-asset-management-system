#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The startup sweep of every NVIDIA pipeline's entrypoint.sh spares a live job's downloads (#1689).

The Hugging Face cache is on one EFS mount shared by every job on every instance. A job that starts while
another downloads a multi-GB model into the cache used to delete that job's partial files and locks, so
the running download failed or restarted. Only files older than any live job may go: the age comes from
the job definition (HF_CACHE_STALE_MINUTES, from the Batch attempt duration), and without a whole number of
minutes nothing is removed. Each pipeline's own entrypoint is run, since the copies diverge.
"""

import os
import pathlib
import re
import subprocess
import time

import pytest

NVIDIA = pathlib.Path(__file__).resolve().parents[1]
REPO = NVIDIA.parents[2]
ENTRYPOINTS = sorted(NVIDIA.glob("**/entrypoint.sh"))
HF_CACHE_STALE_TS = REPO / "infra/lib/nestedStacks/pipelines/genAi/nvidia/hfCacheStale.ts"
CONSTRUCTS = sorted((REPO / "infra/lib/nestedStacks/pipelines/genAi/nvidia").glob("*/constructs/*-construct.ts"))

pytestmark = pytest.mark.unit


def _ids(paths):
    return [str(p.relative_to(NVIDIA)).replace("/entrypoint.sh", "") for p in paths]


def _sweep(entrypoint, hf_home, stale_minutes="540"):
    script = entrypoint.read_text(encoding="utf-8")
    start = script.index("HF_CACHE=")
    # The sweep ends at the first line holding only "fi" after an elif: the whole if/elif/fi block
    end = script.index("\nfi\n", script.index("elif [ -d", start)) + len("\nfi\n")
    env = {k: v for k, v in os.environ.items() if k != "HF_CACHE_STALE_MINUTES"}
    env["HF_HOME"] = str(hf_home)
    if stale_minutes is not None:
        env["HF_CACHE_STALE_MINUTES"] = stale_minutes
    subprocess.run(["bash", "-c", "set -e\n" + script[start:end]], env=env, check=True)  # nosec B603 B607


def _cache(root):
    """An old and a fresh partial download, lock and xet file; returns (old files, fresh files)."""
    blobs = root / "models--org--name" / "blobs"
    locks = root / ".locks" / "models--org--name"
    xet = root / "xet" / "chunk-cache"
    for directory in (blobs, locks, xet):
        directory.mkdir(parents=True)
    old = (blobs / "old.incomplete", locks / "old.lock", xet / "old.chunk")
    live = (blobs / "live.incomplete", locks / "live.lock", xet / "live.chunk")
    for path in old + live:
        path.write_bytes(b"x")
    ten_hours_ago = time.time() - 10 * 3600
    for path in old:
        os.utime(path, (ten_hours_ago, ten_hours_ago))
    return old, live


def test_every_entrypoint_with_a_sweep_is_covered():
    # Cosmos 3, Predict v1 and v2.5, Reason, Transfer, FoundationFlow, GR00T N1.7
    assert len(ENTRYPOINTS) == 7, _ids(ENTRYPOINTS)


@pytest.mark.parametrize("entrypoint", ENTRYPOINTS, ids=_ids(ENTRYPOINTS))
class TestTheStartupSweep:
    def test_old_leftovers_go_and_a_live_jobs_files_stay(self, entrypoint, tmp_path):
        old, live = _cache(tmp_path)
        _sweep(entrypoint, tmp_path)
        assert not any(path.exists() for path in old)
        assert all(path.exists() for path in live), "another job's live download must not lose its files"

    @pytest.mark.parametrize("stale_minutes", [None, "", "0", "nine hours"])
    def test_without_an_age_from_the_job_definition_nothing_is_removed(self, entrypoint, tmp_path, stale_minutes):
        old, live = _cache(tmp_path)
        _sweep(entrypoint, tmp_path, stale_minutes)
        assert all(path.exists() for path in old + live)

    def test_no_unconditional_delete_of_the_cache_is_left(self, entrypoint):
        script = entrypoint.read_text(encoding="utf-8")
        assert not re.search(r'-name "\*\.(incomplete|lock)"\s+-delete', script)
        assert 'rm -rf "$HF_CACHE' not in script


def test_the_job_definitions_set_the_age_the_entrypoints_read():
    source = HF_CACHE_STALE_TS.read_text(encoding="utf-8")
    assert 'name: "HF_CACHE_STALE_MINUTES"' in source
    pipelines = [c for c in CONSTRUCTS if "NVIDIA_DRIVER_CAPABILITIES" in c.read_text(encoding="utf-8")]
    assert len(pipelines) == 6, [c.name for c in pipelines]
    for construct in pipelines:
        text = construct.read_text(encoding="utf-8")
        assert "NVIDIA_HF_CACHE_STALE_ENV" in text, construct.name
        assert "attemptDurationSeconds: 28800" not in text, construct.name
