#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The container stages only files of the run's own asset, not files of assets stored inside its folder.

openPipeline passes the step's manifest location (``inputManifestS3Location``); the container reads the
stored locations of the assets nested in the run's asset from that manifest (``assetNestedLocations``),
leaves out every key one of them holds when it lists the selection again, and stages nothing when the
manifest does not list them. A list in the job configuration itself is never used. Reuses the fixtures of
``test_isaaclab_staging``."""

import importlib.util
import os
import sys

import pytest

_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

import test_isaaclab_staging as base  # noqa: E402
from utils.aws import staging  # noqa: E402

BUCKET, ROOT, ROOT_URI = base._BUCKET, base._ROOT, base._ROOT_URI
UNSET = object()

NESTED = [ROOT + "robots/", ROOT + "scenes/city/blocks/", ROOT + "props/crate.usd"]

OBJECTS = {
    ROOT: b"",
    ROOT + "task.usd": b"own",
    ROOT + "scenes/city/plan.usd": b"own plan",
    ROOT + "scenes/city/blocks2/b.usd": b"own b",
    ROOT + "scenes/city/blocks": b"own file",
    ROOT + "robots2/r.usd": b"own r",
    ROOT + "props/other.usd": b"own other",
    ROOT + "props/crate.usd2": b"own crate2",
    ROOT + "robots/": b"",
    ROOT + "robots/arm.usd": b"nested",
    ROOT + "robots/parts/gripper.usd": b"nested",
    ROOT + "scenes/city/blocks/a.usd": b"nested",
    ROOT + "scenes/city/blocks/deep/x/y.usd": b"nested",
    ROOT + "props/crate.usd": b"nested",
    ROOT + "props/crate.usd/textures/wood.png": b"nested",
    ROOT + "props/crate.usd.previewFile.png": b"nested",
    "xid130a6x/sibling.usd": b"sibling asset",
}

OWN = ["props/crate.usd2", "props/other.usd", "robots2/r.usd", "scenes/city/blocks", "scenes/city/blocks2/b.usd",
       "scenes/city/plan.usd", "task.usd"]


def _manifest(nested=UNSET, root=ROOT, entry_root=None, entry_bucket=None, bucket=BUCKET):
    manifest = {"inputFiles": [{"bucket": BUCKET, "key": ROOT + "task.usd",
                                "assetRootBucket": entry_bucket or bucket,
                                "assetRootS3Key": root if entry_root is None else entry_root}]}
    if nested is UNSET:
        nested = [{"bucket": bucket, "assetRootS3Key": root, "locations": NESTED}]
    if nested is not None:
        manifest["assetNestedLocations"] = nested
    return manifest


def _stage(tmp_path, paths, manifest=UNSET, objects=None, root_uri=ROOT_URI, manifest_s3_uri=base._MANIFEST_URI,
           block_extra=None):
    client = base.FakeClient(OBJECTS if objects is None else objects,
                             manifest=_manifest() if manifest is UNSET else manifest)
    local_root = str(tmp_path / "assets")
    block = {"rootS3Uri": root_uri, "paths": paths, **(block_extra or {})}
    try:
        staged = staging.stage_asset_files(base.FakeS3(client), block, local_root, manifest_s3_uri=manifest_s3_uri)
    except ValueError as error:
        return error, client, local_root
    return staged, client, local_root


def _own(local_root):
    return base._files_under(local_root) if os.path.exists(local_root) else []


@pytest.mark.unit
class TestFilesOfANestedAssetAreNotStaged:
    def test_the_whole_asset_stages_its_own_files_only(self, tmp_path):
        staged, client, local_root = _stage(tmp_path, ["/"])
        assert _own(local_root) == OWN
        assert staged["files"] == len(OWN)
        assert staged["bytes"] == sum(len(OBJECTS[ROOT + key]) for key in OWN)
        assert not any(key.startswith(ROOT + "robots/") for key in client.downloads)

    @pytest.mark.parametrize("path", ["robots/", "robots", "scenes/city/blocks/", "scenes/city/blocks/deep/",
                                      "props/crate.usd", "props/crate.usd/"])
    def test_a_path_naming_only_a_nested_asset_names_no_file(self, tmp_path, path):
        result, client, _ = _stage(tmp_path, [path])
        assert isinstance(result, ValueError) and "names no file in the asset" in str(result)
        assert client.downloads == []

    def test_own_files_beside_and_named_like_nested_locations_are_staged(self, tmp_path):
        _, _, local_root = _stage(tmp_path, ["scenes/", "robots2/", "props/"])
        assert _own(local_root) == ["props/crate.usd2", "props/other.usd", "robots2/r.usd", "scenes/city/blocks",
                                    "scenes/city/blocks2/b.usd", "scenes/city/plan.usd"]

    def test_a_nested_location_written_with_a_leading_slash_is_still_left_out(self, tmp_path):
        nested = [{"bucket": BUCKET, "assetRootS3Key": ROOT, "locations": ["/" + loc for loc in NESTED]}]
        _, _, local_root = _stage(tmp_path, ["/"], manifest=_manifest(nested=nested))
        assert _own(local_root) == OWN

    def test_a_single_file_run_asset_stages_its_companion_folder_without_the_asset_inside_it(self, tmp_path):
        root = ROOT + "scan.usd"       # under the fixture's root, which its fake client checks downloads against
        objects = {root: b"scan", root + "/textures/wood.png": b"own", root + "/inner/n.usd": b"nested",
                   root + "2/other.usd": b"other asset"}
        manifest = _manifest(nested=[{"bucket": BUCKET, "assetRootS3Key": root, "locations": [root + "/inner/"]}],
                             root=root)
        staged, _, local_root = _stage(tmp_path, ["/"], manifest=manifest, objects=objects,
                                       root_uri=f"s3://{BUCKET}/{root}/")
        assert _own(local_root) == ["textures/wood.png"] and staged["files"] == 1

    def test_the_file_limit_counts_only_the_own_files(self, tmp_path, monkeypatch):
        monkeypatch.setattr(staging, "MAX_STAGED_ASSET_FILES", len(OWN))
        staged, _, _ = _stage(tmp_path, ["/"])
        assert staged["files"] == len(OWN)

    def test_the_byte_limit_counts_only_the_own_files(self, tmp_path, monkeypatch):
        objects = {ROOT + "own.usd": b"x" * 10, ROOT + "robots/huge.usd": b"x" * 1_000}
        monkeypatch.setattr(staging, "MAX_STAGED_ASSET_BYTES", 100)
        staged, _, local_root = _stage(tmp_path, ["/"], objects=objects)
        assert _own(local_root) == ["own.usd"] and staged["bytes"] == 10

    def test_many_nested_locations_are_left_out(self, tmp_path):
        nested = [f"{ROOT}n{i:04d}/" for i in range(2000)]
        objects = {**{f"{ROOT}n{i:04d}/f.usd": b"n" for i in range(2000)}, ROOT + "own.usd": b"own"}
        manifest = _manifest(nested=[{"bucket": BUCKET, "assetRootS3Key": ROOT, "locations": nested}])
        _, _, local_root = _stage(tmp_path, ["/"], manifest=manifest, objects=objects)
        assert _own(local_root) == ["own.usd"]


@pytest.mark.unit
class TestWithoutTheListNothingIsStaged:
    @pytest.mark.parametrize("manifest", [
        _manifest(nested=None),
        _manifest(nested=[{"bucket": BUCKET, "assetRootS3Key": ROOT, "locations": None}]),
        _manifest(nested=[{"bucket": BUCKET, "assetRootS3Key": ROOT, "locations": [None]}]),
        _manifest(nested={"bucket": BUCKET, "assetRootS3Key": ROOT, "locations": []}),
        _manifest(entry_root="xother999/"),
        _manifest(entry_bucket="other-bucket"),
        {"assetNestedLocations": []},
    ])
    def test_refused_before_any_download(self, tmp_path, manifest):
        result, client, local_root = _stage(tmp_path, ["/"], manifest=manifest)
        assert isinstance(result, ValueError) and "VAMS could not list the assets stored" in str(result)
        assert client.downloads == [] and not os.path.exists(local_root)

    @pytest.mark.parametrize("location", [None, "", "run-bucket/manifest.json", "https://example.com/m.json"])
    def test_a_job_without_a_manifest_location_is_refused(self, tmp_path, location):
        result, client, _ = _stage(tmp_path, ["/"], manifest_s3_uri=location)
        assert isinstance(result, ValueError) and "VAMS could not list the assets stored" in str(result)
        assert client.downloads == []

    def test_a_manifest_that_cannot_be_read_fails_the_run(self, tmp_path):
        client = base.FakeClient(OBJECTS, manifest=_manifest())

        def broken(Bucket, Key):
            raise OSError("connection reset")

        client.get_object = broken
        with pytest.raises(RuntimeError, match="Could not read the run's manifest"):
            staging.stage_asset_files(base.FakeS3(client), {"rootS3Uri": ROOT_URI, "paths": ["/"]},
                                      str(tmp_path / "assets"), manifest_s3_uri=base._MANIFEST_URI)
        assert client.downloads == []

    def test_an_empty_list_stages_the_asset_as_before(self, tmp_path):
        _, _, local_root = _stage(tmp_path, ["Isaac/"], manifest=_manifest(nested=[]), objects=base._OBJECTS)
        assert _own(local_root) == ["Isaac/Robots/NVIDIA/NovaCarter/Parts/wheel.usd",
                                    "Isaac/Robots/NVIDIA/NovaCarter/nova_carter.usd",
                                    "Isaac/Sensors/HESAI/XT-32.usd"]


@pytest.mark.unit
class TestTheListComesOnlyFromTheManifest:
    def test_a_list_in_the_job_configuration_is_ignored(self, tmp_path):
        result, _, _ = _stage(tmp_path, ["/"], manifest=_manifest(nested=None),
                              block_extra={"assetNestedLocations": []})
        assert isinstance(result, ValueError) and "VAMS could not list the assets stored" in str(result)

    def test_a_configuration_list_cannot_clear_the_manifest_list(self, tmp_path):
        _, _, local_root = _stage(tmp_path, ["/"], block_extra={"assetNestedLocations": []})
        assert _own(local_root) == OWN

    def test_the_run_reads_the_manifest_the_job_configuration_names(self, tmp_path, monkeypatch):
        spec = importlib.util.spec_from_file_location(
            "isaaclab_container_main_nested", os.path.join(os.path.dirname(_TESTS_DIR), "__main__.py"))
        main_module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(main_module)
        seen = {}

        def fake_stage(s3, block, local_root=None, manifest_s3_uri=None):
            seen["manifest"] = manifest_s3_uri
            return {"path": str(tmp_path), "files": 0, "bytes": 0, "seconds": 0}

        monkeypatch.setattr(main_module, "stage_asset_files", fake_stage)
        config = main_module.PipelineConfig.from_dict({"trainingConfig": {"mode": "train"},
                                                       "stageAssetFiles": {"rootS3Uri": ROOT_URI, "paths": ["/"]}})
        main_module.stage_assets(base.FakeS3(base.FakeClient(OBJECTS)), config, base._MANIFEST_URI)
        assert seen["manifest"] == base._MANIFEST_URI
