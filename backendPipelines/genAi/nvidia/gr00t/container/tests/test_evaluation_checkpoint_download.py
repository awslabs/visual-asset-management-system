#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""An evaluation downloads the ``checkpoint-N`` folders only when it needs one of them.

A fine-tuning run writes the final model to the root of its output folder, beside a ``checkpoint-N``
folder (optimizer state included) for every ``saveSteps``. The evaluation loads the root model when the
root has a ``config.json``, and the highest ``checkpoint-N`` when it does not.

Its module name is private to this suite: every pipeline ships a top-level ``__main__.py``, so a sibling
suite loading one by path under a shared alias would assert against another pipeline's file.
"""

import fnmatch
import importlib.util
import os
import sys
import types
from pathlib import Path

import pytest

_CONTAINER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _CONTAINER_DIR not in sys.path:
    sys.path.insert(0, _CONTAINER_DIR)


def _load_container_entrypoint():
    spec = importlib.util.spec_from_file_location(
        "gr00t_container_entrypoint_evaluation_checkpoint", os.path.join(_CONTAINER_DIR, "__main__.py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


container = _load_container_entrypoint()

ASSET = "s3://abkt/xid/"
FOLDER = "gr00tOutput_N1.5-3B_trainingjob_20260101T000000_job1"
ROOT_MODEL = ["config.json", "model.safetensors", "experiment_cfg/metadata.json"]
CHECKPOINTS = [
    "checkpoint-50/config.json", "checkpoint-50/optimizer.pt",
    "checkpoint-100/config.json", "checkpoint-100/optimizer.pt",
]


@pytest.fixture
def s3(monkeypatch):
    """A fake ``aws s3 sync`` over ``s3.keys`` (relative to ``FOLDER``). ``s3.downloaded`` records each
    key it copies. As in the CLI, ``*`` in an ``--exclude`` pattern also matches ``/``, and a file that
    is already local is not copied again."""
    bucket = types.SimpleNamespace(keys=[], downloaded=[])

    def run(argv, **kwargs):
        assert argv[:3] == ["aws", "s3", "sync"]
        source, local_dir = argv[3], Path(argv[4])
        excludes = [argv[i + 1] for i, arg in enumerate(argv) if arg == "--exclude"]
        for key in bucket.keys:
            uri = f"{ASSET}{FOLDER}/{key}"
            if not uri.startswith(source):
                continue
            relative = uri[len(source):]
            target = local_dir / relative
            if target.exists() or any(fnmatch.fnmatchcase(relative, pattern) for pattern in excludes):
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("{}", encoding="utf-8")
            bucket.downloaded.append(key)
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(container.subprocess, "run", run)
    return bucket


@pytest.mark.unit
class TestEvaluationCheckpointDownload:
    def test_a_root_model_is_downloaded_without_the_intermediate_checkpoints(self, s3, tmp_path):
        s3.keys = ROOT_MODEL + CHECKPOINTS
        assert container.download_checkpoint_from_s3(ASSET, FOLDER, tmp_path, []) == str(tmp_path)
        assert s3.downloaded == ROOT_MODEL

    def test_only_top_level_checkpoint_number_folders_are_left_out(self, s3, tmp_path):
        kept = ["checkpoint-best/config.json", "checkpoint-notes.txt", "checkpoint-50.txt",
                "my-checkpoint-50/config.json", "runs/checkpoint-50/events.log"]
        s3.keys = ROOT_MODEL + kept + CHECKPOINTS
        container.download_checkpoint_from_s3(ASSET, FOLDER, tmp_path, [])
        assert s3.downloaded == ROOT_MODEL + kept

    def test_without_a_root_model_the_highest_checkpoint_is_downloaded_and_used(self, s3, tmp_path):
        s3.keys = ["experiment_cfg/metadata.json"] + CHECKPOINTS
        assert container.download_checkpoint_from_s3(ASSET, FOLDER, tmp_path, []) == str(
            tmp_path / "checkpoint-100")
        assert s3.downloaded == s3.keys

    def test_an_explicitly_chosen_checkpoint_is_downloaded(self, s3, tmp_path):
        s3.keys = ROOT_MODEL + CHECKPOINTS
        folder = container.resolve_checkpoint_folder(ASSET, f"{FOLDER}/checkpoint-50", [])
        assert container.download_checkpoint_from_s3(ASSET, folder, tmp_path, []) == str(tmp_path)
        assert s3.downloaded == ["checkpoint-50/config.json", "checkpoint-50/optimizer.pt"]

    def test_the_files_of_a_nested_asset_stay_left_out_when_the_checkpoints_are_needed(self, s3, tmp_path):
        s3.keys = CHECKPOINTS
        nested = [f"xid/{FOLDER}/checkpoint-100/"]
        assert container.download_checkpoint_from_s3(ASSET, FOLDER, tmp_path, nested) == str(
            tmp_path / "checkpoint-50")
        assert s3.downloaded == ["checkpoint-50/config.json", "checkpoint-50/optimizer.pt"]
