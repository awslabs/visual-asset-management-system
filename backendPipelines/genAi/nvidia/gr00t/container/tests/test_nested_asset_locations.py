#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The container leaves out the files of assets stored inside the run's asset.

The run reads the stored locations of those assets from the step's manifest
(``inputManifestS3Location``, ``assetNestedLocations``), never from the definition. It leaves their files
out of the asset download, the checkpoint discovery and the checkpoint download, refuses a dataset or
checkpoint folder that one holds, checks the downloaded tree with the core rule, and refuses to run when
the manifest does not list them.

Its module name is private to this suite: every pipeline ships a top-level ``__main__.py``, so a sibling
suite loading one by path under a shared alias would assert against another pipeline's file.
"""

import fnmatch
import importlib.util
import json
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
        "gr00t_container_entrypoint_nested_locations", os.path.join(_CONTAINER_DIR, "__main__.py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


container = _load_container_entrypoint()

BUCKET = "abkt"
ROOT = "xid/"
SOURCE = f"s3://{BUCKET}/{ROOT}"
NESTED = [
    f"{ROOT}dataset/",            # a folder asset
    f"{ROOT}a/b/",                # a folder asset whose name is a prefix of siblings below
    f"{ROOT}models/m.glb",        # a single-file asset
    f"{ROOT}odd/st*r?[1].txt",    # a single-file asset whose key holds glob characters
    f"{ROOT}gr00tOutput_x/",      # a folder asset where a checkpoint folder would be
]
MANIFEST = {"assetNestedLocations": [{"bucket": BUCKET, "assetRootS3Key": ROOT, "locations": NESTED}]}

HELD = [
    f"{ROOT}dataset/meta/info.json", f"{ROOT}dataset/", f"{ROOT}a/b/1.txt", f"{ROOT}a/b/deep/2.txt",
    f"{ROOT}models/m.glb", f"{ROOT}models/m.glb/z", f"{ROOT}models/m.glb.previewFile.png",
    f"{ROOT}odd/st*r?[1].txt", f"{ROOT}gr00tOutput_x/model.safetensors",
]
KEPT = [
    f"{ROOT}a/b2/3.txt", f"{ROOT}a/b", f"{ROOT}a-old/4.txt", f"{ROOT}a.txt", f"{ROOT}dataset2/x.txt",
    f"{ROOT}dataset.txt", f"{ROOT}models/m.glb2", f"{ROOT}models/m.glbx/y", f"{ROOT}models/m.gl",
    f"{ROOT}odd/stXr?[1].txt", f"{ROOT}odd/st*rX[1].txt", f"{ROOT}odd/st*r?1.txt", f"{ROOT}gr00tOutput_y/model.json",
    f"{ROOT}own/file.parquet",
]


def _excluded_by_cli(args, key, source=SOURCE):
    """Whether ``aws s3 sync`` leaves ``key`` out for these ``--exclude`` arguments: the CLI joins the
    source (bucket and prefix) to each pattern and matches the full key with ``fnmatch``, in which ``*``
    also matches ``/``."""
    patterns = [args[i + 1] for i, a in enumerate(args) if a == "--exclude"]
    root = source[len("s3://"):]
    return any(fnmatch.fnmatch(f"{BUCKET}/{key}", os.path.join(root, p)) for p in patterns)


@pytest.mark.unit
class TestExcludePatterns:
    def test_every_nested_file_is_excluded_and_no_sibling_is(self):
        args, covered = container.nested_exclude_args(SOURCE, NESTED)
        assert covered == len(NESTED)
        assert [k for k in HELD if not _excluded_by_cli(args, k)] == []
        assert [k for k in KEPT if _excluded_by_cli(args, k)] == []

    def test_the_patterns_agree_with_the_core_rule_on_every_key(self):
        args, _ = container.nested_exclude_args(SOURCE, NESTED)
        for key in HELD + KEPT:
            assert _excluded_by_cli(args, key) == container.held_by_nested(NESTED, key), key

    def test_a_folder_location_keeps_its_trailing_slash(self):
        args, _ = container.nested_exclude_args(SOURCE, [f"{ROOT}a/b/"])
        assert args == ["--exclude", "a/b/*"]

    def test_a_single_file_location_excludes_the_key_the_keys_below_it_and_its_previews(self):
        args, _ = container.nested_exclude_args(SOURCE, [f"{ROOT}models/m.glb"])
        assert args == ["--exclude", "models/m.glb", "--exclude", "models/m.glb/*",
                        "--exclude", "models/m.glb.previewFile.*"]

    def test_glob_characters_in_a_location_are_matched_literally(self):
        args, _ = container.nested_exclude_args(SOURCE, [f"{ROOT}odd/st*r?[1].txt"])
        assert "odd/st[*]r[?][[]1].txt" in args

    def test_a_location_outside_the_source_prefix_adds_no_pattern(self):
        args, covered = container.nested_exclude_args(f"s3://{BUCKET}/{ROOT}own/", NESTED)
        assert (args, covered) == ([], 0)

    def test_locations_below_a_deeper_source_are_made_relative_to_it(self):
        args, covered = container.nested_exclude_args(f"s3://{BUCKET}/{ROOT}a/", NESTED)
        assert (args, covered) == (["--exclude", "b/*"], 1)

    @pytest.mark.parametrize("source", [f"s3://{BUCKET}/{ROOT}dataset/", f"s3://{BUCKET}/{ROOT}dataset/sub/",
                                         f"s3://{BUCKET}/{ROOT}models/m.glb"])
    def test_a_source_inside_a_nested_asset_is_refused(self, source):
        with pytest.raises(ValueError, match="stored inside another asset"):
            container.nested_exclude_args(source, NESTED)

    def test_the_real_cli_filter_agrees(self):
        """The same patterns through the AWS CLI's own filter, when this environment has the CLI package."""
        pytest.importorskip("awscli.customizations.s3.filters")
        from awscli.customizations.s3.filters import create_filter
        args, _ = container.nested_exclude_args(SOURCE, NESTED)
        filters = [(args[i], args[i + 1]) for i in range(0, len(args), 2)]
        cli_filter = create_filter({"filters": filters, "src": SOURCE, "dest": "/tmp/x", "dir_op": True})
        for key in HELD + KEPT:
            info = types.SimpleNamespace(src=f"{BUCKET}/{key}", src_type="s3")
            assert (not list(cli_filter.call([info]))) == container.held_by_nested(NESTED, key), key


@pytest.mark.unit
class TestAssetDownload:
    @pytest.fixture
    def sync(self, monkeypatch):
        calls = []

        def run(argv, **kwargs):
            calls.append(argv)
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")

        monkeypatch.setattr(container.subprocess, "run", run)
        return calls

    def test_the_sync_excludes_the_output_folders_and_every_nested_location(self, sync, tmp_path):
        container.download_asset_from_s3(SOURCE, tmp_path / "in", NESTED)
        argv = sync[0]
        assert argv[:5] == ["aws", "s3", "sync", SOURCE, str(tmp_path / "in")]
        excluded = [argv[i + 1] for i, a in enumerate(argv) if a == "--exclude"]
        assert "gr00tOutput_*/*" in excluded and "gr00tOutput_*" in excluded
        assert "dataset/*" in excluded and "a/b/*" in excluded and "models/m.glb/*" in excluded

    def test_a_run_with_no_nested_asset_adds_no_pattern(self, sync, tmp_path):
        container.download_asset_from_s3(SOURCE, tmp_path / "in", [])
        excluded = [a for a in sync[0] if a == "--exclude"]
        assert len(excluded) == 2

    def test_a_failed_sync_fails_the_run(self, monkeypatch, tmp_path):
        monkeypatch.setattr(container.subprocess, "run",
                            lambda *a, **k: types.SimpleNamespace(returncode=1, stdout="", stderr="denied"))
        with pytest.raises(RuntimeError, match="S3 download failed"):
            container.download_asset_from_s3(SOURCE, tmp_path / "in", NESTED)

    def test_a_file_the_patterns_let_through_is_removed_and_stops_the_run(self, monkeypatch, tmp_path):
        local = tmp_path / "in"

        def run(argv, **kwargs):
            # A CLI that did not apply a pattern: the nested files are on disk with the asset's own.
            for relative in ("own/file.parquet", "dataset/meta/info.json", "a/b/1.txt", "a/b2/3.txt",
                             "models/m.glb", "models/m.glb.previewFile.png", "odd/st*r?[1].txt"):
                path = local / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("x", encoding="utf-8")
            (local / "dataset" / "empty").mkdir()
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")

        monkeypatch.setattr(container.subprocess, "run", run)
        with pytest.raises(RuntimeError) as raised:
            container.download_asset_from_s3(SOURCE, local, NESTED)
        # Counts only: no key of a nested asset reaches the message.
        assert "5 downloaded file(s)" in str(raised.value)
        assert "dataset" not in str(raised.value) and "m.glb" not in str(raised.value)
        remaining = sorted(p.relative_to(local).as_posix() for p in local.rglob("*") if p.is_file())
        assert remaining == ["a/b2/3.txt", "own/file.parquet"]
        assert not (local / "dataset").exists()

    def test_file_names_with_spaces_percent_signs_and_unicode_map_back_to_their_keys(self, tmp_path):
        local = tmp_path / "in"
        names = ["dataset/my file %41.txt", "dataset/Ünï/ç.bin", "own/my file %41.txt"]
        for name in names:
            (local / name).parent.mkdir(parents=True, exist_ok=True)
            (local / name).write_text("x", encoding="utf-8")
        assert container.remove_nested_files(local, SOURCE, NESTED) == 2
        assert (local / "own/my file %41.txt").exists()

    def test_a_clean_tree_passes(self, tmp_path):
        local = tmp_path / "in"
        (local / "own").mkdir(parents=True)
        (local / "own" / "f.txt").write_text("x", encoding="utf-8")
        assert container.remove_nested_files(local, SOURCE, NESTED) == 0


@pytest.mark.unit
class TestRunNestedLocations:
    def definition(self, **overrides):
        base = {"inputManifestS3Location": f"s3://{BUCKET}/m/manifest.json", "inputAssetRootBucket": BUCKET,
                "inputAssetRootS3Key": ROOT}
        base.update(overrides)
        return base

    def serve(self, monkeypatch, manifest):
        monkeypatch.setattr(container.manifest_io, "_get_json", lambda location: manifest)

    def test_the_list_comes_from_the_manifest(self, monkeypatch):
        self.serve(monkeypatch, MANIFEST)
        assert container.require_nested_locations(self.definition(), SOURCE) == NESTED

    def test_an_asset_without_a_nested_asset_has_an_empty_list(self, monkeypatch):
        self.serve(monkeypatch, {"assetNestedLocations": []})
        assert container.require_nested_locations(self.definition(), SOURCE) == []

    def test_a_path_in_another_bucket_holds_no_nested_asset(self, monkeypatch):
        self.serve(monkeypatch, MANIFEST)
        assert container.require_nested_locations(self.definition(), "s3://run-bucket/pipelines/x/") == []

    @pytest.mark.parametrize("manifest", [
        None,                                                       # the manifest could not be read
        {},                                                         # a manifest that predates the field
        {"assetNestedLocations": [{"bucket": BUCKET, "assetRootS3Key": ROOT, "locations": None}]},
        {"assetNestedLocations": [{"bucket": BUCKET, "assetRootS3Key": ROOT, "locations": [1]}]},
        {"assetNestedLocations": "[]"},
    ])
    def test_without_the_list_the_run_is_refused(self, monkeypatch, manifest):
        self.serve(monkeypatch, manifest)
        with pytest.raises(RuntimeError, match="could not list the assets stored inside"):
            container.require_nested_locations(self.definition(), SOURCE)

    @pytest.mark.parametrize("overrides", [
        {"inputManifestS3Location": ""}, {"inputManifestS3Location": None},
        {"inputManifestS3Location": json.dumps(MANIFEST)},          # inline JSON is not a manifest location
        {"inputAssetRootBucket": ""}, {"inputAssetRootS3Key": ""},
    ])
    def test_a_definition_that_does_not_point_at_the_manifest_and_root_is_refused(self, monkeypatch, overrides):
        self.serve(monkeypatch, MANIFEST)
        with pytest.raises(RuntimeError, match="could not list the assets stored inside"):
            container.require_nested_locations(self.definition(**overrides), SOURCE)

    def test_a_list_in_the_definition_itself_is_ignored(self, monkeypatch):
        self.serve(monkeypatch, {})
        with pytest.raises(RuntimeError):
            container.require_nested_locations(self.definition(assetNestedLocations=[]), SOURCE)
        self.serve(monkeypatch, MANIFEST)
        assert container.require_nested_locations(self.definition(assetNestedLocations=[]), SOURCE) == NESTED


@pytest.mark.unit
class TestDatasetInNestedAsset:
    @pytest.mark.parametrize("dataset", ["dataset", "dataset/", "dataset/sub", "a/b", "a/../dataset", "a/b/deep/x"])
    def test_a_dataset_folder_a_nested_asset_holds_is_refused(self, dataset):
        with pytest.raises(ValueError, match="datasetPath names a folder of an asset stored inside"):
            container.require_dataset_outside_nested(SOURCE, dataset, NESTED)

    @pytest.mark.parametrize("dataset", ["dataset2", "a/b2", "own/dataset", "", ".", "a"])
    def test_a_dataset_folder_of_the_run_asset_passes(self, dataset):
        container.require_dataset_outside_nested(SOURCE, dataset, NESTED)

    def test_a_nested_asset_inside_the_dataset_folder_is_reported_not_refused(self, caplog):
        with caplog.at_level("WARNING"):
            container.require_dataset_outside_nested(SOURCE, "a", NESTED)
            container.require_dataset_outside_nested(SOURCE, "", NESTED)
        assert any("left out of the download" in r.message for r in caplog.records)


# ---------------------------------------------------------------- main(), end to end with stubs

@pytest.fixture
def run_main(monkeypatch, tmp_path):
    """``main()`` with every AWS and GPU step stubbed; returns the record of what it did."""
    record = types.SimpleNamespace(model_restores=0, downloads=[], trained=[], uploads=[], checkpoints=[])
    input_dir = tmp_path / "input"

    def configure(manifest=MANIFEST, asset_config=None, gr00t_config=None, mode="finetune"):
        monkeypatch.setattr(container, "INPUT_DIR", input_dir)
        monkeypatch.setattr(container, "OUTPUT_DIR", tmp_path / "output")
        monkeypatch.setenv("S3_MODEL_BUCKET", "models")
        monkeypatch.setenv("HF_HOME", str(tmp_path / "hf"))
        monkeypatch.setattr(container, "load_pipeline_definition", lambda: {
            "inputS3AssetPath": SOURCE,
            "outputS3AssetFilesPath": f"s3://{BUCKET}/pipelines/p/J/output/E1/files/",
            "assetId": "xid", "mode": mode, "gr00tConfig": json.dumps(gr00t_config or {}),
            "inputManifestS3Location": f"s3://{BUCKET}/pipelines/E1/manifest.json",
            "inputAssetRootBucket": BUCKET, "inputAssetRootS3Key": ROOT,
        })
        monkeypatch.setattr(container.manifest_io, "_get_json", lambda location: manifest)
        monkeypatch.setattr(container.manifest_io, "fetch_input_configuration", lambda *a, **k: {})

        def restore(**kwargs):
            record.model_restores += 1
        monkeypatch.setattr(container, "ensure_models_cached", restore)

        def download(path, local_dir, nested_locations):
            record.downloads.append((path, nested_locations))
            (input_dir / "dataset").mkdir(parents=True, exist_ok=True)
            (input_dir / "mine").mkdir(parents=True, exist_ok=True)
            if asset_config is not None:
                (input_dir / "gr00t_config.json").write_text(json.dumps(asset_config), encoding="utf-8")
        monkeypatch.setattr(container, "download_asset_from_s3", download)

        def train(**kwargs):
            record.trained.append(kwargs["dataset_path"])
            checkpoint = container.OUTPUT_DIR / "checkpoint-1"
            checkpoint.mkdir(parents=True, exist_ok=True)
            (checkpoint / "model.safetensors").write_text("w", encoding="utf-8")
        monkeypatch.setattr(container, "run_training", train)
        monkeypatch.setattr(container, "run_evaluation", lambda **kw: (
            (container.OUTPUT_DIR / "metrics.json").parent.mkdir(parents=True, exist_ok=True),
            (container.OUTPUT_DIR / "metrics.json").write_text("{}", encoding="utf-8"),
            {"averageMse": 0.1})[-1])
        monkeypatch.setattr(container, "upload_output_to_s3",
                            lambda local, dest, name: record.uploads.append(dest) or dest)
        monkeypatch.setattr(container, "backup_cache_to_s3", lambda **k: None)
        monkeypatch.setattr(container, "PeriodicOutputUpload", lambda *a, **k: _NullContext())
        return record

    record.configure = configure
    return record


class _NullContext:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.mark.unit
class TestMain:
    def test_without_the_list_nothing_is_restored_or_downloaded(self, run_main):
        run_main.configure(manifest={})
        with pytest.raises(RuntimeError, match="could not list the assets stored inside"):
            container.main()
        assert run_main.model_restores == 0 and run_main.downloads == [] and run_main.trained == []

    def test_a_dataset_the_run_names_in_its_configuration_stops_the_run_before_training(self, run_main):
        run_main.configure(gr00t_config={"datasetPath": "dataset"})
        with pytest.raises(ValueError, match="datasetPath names a folder of an asset stored inside"):
            container.main()
        assert run_main.trained == []

    def test_a_default_dataset_folder_the_asset_config_file_moves_away_from_is_not_refused(self, run_main):
        # Another asset holds the default `dataset` folder, but gr00t_config.json (the last word) names its own.
        run_main.configure(asset_config={"datasetPath": "mine"})
        container.main()
        assert len(run_main.trained) == 1

    def test_the_default_dataset_folder_held_by_a_nested_asset_is_refused_not_reported_missing(self, run_main):
        run_main.configure()
        with pytest.raises(ValueError, match="datasetPath names a folder of an asset stored inside"):
            container.main()
        assert run_main.trained == []

    @pytest.mark.parametrize("config", [{"datasetPath": "dataset/sub"}, {"datasetPath": "a/b/x"}])
    def test_a_dataset_the_asset_config_file_moves_into_a_nested_asset_is_refused(self, run_main, config):
        run_main.configure(gr00t_config={"datasetPath": "mine"}, asset_config=config)
        with pytest.raises(ValueError, match="datasetPath names a folder of an asset stored inside"):
            container.main()
        assert run_main.downloads and run_main.trained == []

    def test_a_run_on_an_asset_without_nested_assets_trains_and_uploads_to_the_staging_prefix(self, run_main):
        run_main.configure(manifest={"assetNestedLocations": []}, gr00t_config={"datasetPath": "mine"})
        container.main()
        assert run_main.downloads == [(SOURCE, [])]
        assert len(run_main.trained) == 1 and len(run_main.uploads) == 1

    def test_the_output_is_never_written_where_a_nested_asset_is_stored(self, run_main):
        run_main.configure(gr00t_config={"datasetPath": "mine"})
        container.main()
        assert run_main.downloads == [(SOURCE, NESTED)]
        assert run_main.uploads
        for destination in run_main.uploads:
            key = container.parse_s3_uri(destination)[1]
            assert not container.held_by_nested(NESTED, key)
            assert not key.startswith(ROOT)


@pytest.mark.unit
class TestCheckpoint:
    @pytest.fixture
    def listing(self, monkeypatch):
        def serve(prefixes):
            monkeypatch.setattr(container.subprocess, "run", lambda *a, **k: types.SimpleNamespace(
                returncode=0, stdout=json.dumps(prefixes), stderr=""))
        return serve

    def test_the_newest_folder_a_nested_asset_does_not_hold_is_chosen(self, listing):
        listing([f"{ROOT}gr00tOutput_a_20260101/", f"{ROOT}gr00tOutput_b_20260102/",
                 f"{ROOT}gr00tOutput_x/"])
        assert container.resolve_checkpoint_folder(SOURCE, "", NESTED) == "gr00tOutput_b_20260102"

    def test_only_nested_checkpoint_folders_leave_none_to_evaluate(self, listing):
        listing([f"{ROOT}gr00tOutput_x/"])
        with pytest.raises(ValueError, match="No gr00tOutput_"):
            container.resolve_checkpoint_folder(SOURCE, "", NESTED)

    def test_a_hand_placed_checkpoint_folder_of_the_run_asset_is_used(self):
        assert container.resolve_checkpoint_folder(SOURCE, " my-checkpoints/final/ ", NESTED) == "my-checkpoints/final"
        assert container.resolve_checkpoint_folder(
            SOURCE, "gr00tOutput_y/checkpoint-100", NESTED) == "gr00tOutput_y/checkpoint-100"

    @pytest.mark.parametrize("folder", ["gr00tOutput_x", "gr00tOutput_x/checkpoint-100", "dataset", "a/b/c"])
    def test_a_checkpoint_folder_a_nested_asset_holds_is_refused(self, folder):
        with pytest.raises(ValueError, match="stored inside another asset"):
            container.resolve_checkpoint_folder(SOURCE, folder, NESTED)

    @pytest.mark.parametrize("folder", [
        "../x", "a/../x", "a/./x", "a//x", "%2e%2e/x", "%2E%2e/x", "a%2fb", "a%5cb", "a\\b", "s3://b/k",
        "bad\x01name", "bad\nname", "x" * 1025, "é" * 600,
    ])
    def test_a_checkpoint_folder_that_is_not_a_plain_folder_path_is_refused(self, folder):
        with pytest.raises(ValueError):
            container.resolve_checkpoint_folder(SOURCE, folder, NESTED)

    def test_a_folder_of_exactly_the_key_limit_is_accepted(self):
        folder = "x" * 1024
        assert container.resolve_checkpoint_folder(SOURCE, folder, []) == folder

    def test_the_checkpoint_download_leaves_out_nested_assets_and_refuses_a_nested_folder(self, monkeypatch, tmp_path):
        calls = []

        def run(argv, **kwargs):
            calls.append(argv)
            (tmp_path / "ck").mkdir(exist_ok=True)
            (tmp_path / "ck" / "config.json").write_text("{}", encoding="utf-8")
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")

        monkeypatch.setattr(container.subprocess, "run", run)
        nested = [f"{ROOT}ck/inner/"]
        assert container.download_checkpoint_from_s3(SOURCE, "ck", tmp_path / "ck", nested) == str(tmp_path / "ck")
        assert calls[0][3] == f"{SOURCE}ck/" and calls[0][calls[0].index("--exclude") + 1] == "inner/*"
        with pytest.raises(ValueError, match="stored inside another asset"):
            container.download_checkpoint_from_s3(SOURCE, "ck/inner", tmp_path / "ck2", nested)
        assert len(calls) == 1

    def test_main_evaluates_with_the_nested_list_and_refuses_a_nested_checkpoint_folder(self, run_main):
        run_main.configure(manifest=MANIFEST, mode="evaluate",
                           gr00t_config={"datasetPath": "mine", "checkpointFolder": "gr00tOutput_x"})
        with pytest.raises(ValueError, match="checkpointFolder names a folder stored inside another asset"):
            container.main()
        assert run_main.uploads == []
