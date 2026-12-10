#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""``stageAssetPaths`` stages only files of the run's own asset, not files of assets stored inside its folder.

VAMS writes the stored locations of the assets nested in each input asset's location into the step's
manifest (``assetNestedLocations``) when the execution starts. openPipeline leaves out every key one of them
holds (a folder location: every key under it; a single file: its key, its companion folder and its
previews), so those keys neither count toward the file and byte limits nor match a path, and refuses the
run when the manifest does not list them. The list is read only from the manifest, never from the run's
settings. A run that stages nothing does not read the manifest. Reuses the fixtures of
``test_isaaclab_stage_assets`` and ``test_manifest_refactor``."""

import json
import os
import sys
from unittest.mock import MagicMock, patch

import pytest

_LAMBDA_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _LAMBDA_DIR not in sys.path:
    sys.path.insert(0, _LAMBDA_DIR)

import test_isaaclab_stage_assets as stage  # noqa: E402
import test_manifest_refactor as refactor  # noqa: E402

BUCKET, ROOT = stage._BUCKET, stage._ROOT
UNSET = object()

# Locations of other assets stored inside the run's asset: a folder at depth 1, a folder at depth 3 and a
# single file (whose companion folder and previews are that asset's too).
NESTED = [ROOT + "robots/", ROOT + "scenes/city/blocks/", ROOT + "props/crate.usd"]

OBJECTS = {
    ROOT: 0,
    ROOT + "task.usd": 10,
    ROOT + "scenes/city/plan.usd": 20,                       # own file beside a nested folder
    ROOT + "scenes/city/blocks2/b.usd": 30,                  # own folder whose name extends a nested one
    ROOT + "scenes/city/blocks": 35,                         # own file named like a nested folder
    ROOT + "robots2/r.usd": 40,                              # own folder whose name extends a nested one
    ROOT + "props/other.usd": 50,
    ROOT + "props/crate.usd2": 60,                           # own file whose name extends a nested file
    ROOT + "robots/": 0,
    ROOT + "robots/arm.usd": 1_000,
    ROOT + "robots/parts/gripper.usd": 1_000,
    ROOT + "scenes/city/blocks/a.usd": 1_000,
    ROOT + "scenes/city/blocks/deep/x/y.usd": 1_000,
    ROOT + "props/crate.usd": 1_000,
    ROOT + "props/crate.usd/textures/wood.png": 1_000,       # the nested file's companion folder
    ROOT + "props/crate.usd.previewFile.png": 1_000,
    "xid130a6x/sibling.usd": 1_000,                          # a sibling asset sharing the root's prefix
}

OWN = {"task.usd": 10, "scenes/city/plan.usd": 20, "scenes/city/blocks2/b.usd": 30, "scenes/city/blocks": 35,
       "robots2/r.usd": 40, "props/other.usd": 50, "props/crate.usd2": 60}


def _manifest(nested=UNSET, root=ROOT, bucket=BUCKET, entry_root=None, entry_bucket=None):
    manifest = {"inputFiles": [{"bucket": BUCKET, "key": ROOT + "task.usd",
                                "assetRootBucket": entry_bucket or bucket,
                                "assetRootS3Key": root if entry_root is None else entry_root}]}
    if nested is UNSET:
        nested = [{"bucket": bucket, "assetRootS3Key": root, "locations": NESTED}]
    if nested is not None:
        manifest["assetNestedLocations"] = nested
    return manifest


def _run(paths, manifest=UNSET, objects=None, training_extra=None, **event_overrides):
    """openPipeline on a run that stages ``paths``: ``(definition or the ValueError, sfn, fake bucket)``."""
    mod = stage._load()
    fake = stage.FakeBucket(OBJECTS if objects is None else objects,
                            manifest=_manifest() if manifest is UNSET else manifest)
    get_object = fake.get_object
    fake.manifest_reads = 0

    def counted_get_object(Bucket, Key, **kwargs):
        fake.manifest_reads += f"s3://{Bucket}/{Key}" == stage._MANIFEST_URI
        return get_object(Bucket, Key, **kwargs)

    fake.get_object = counted_get_object
    config = {"mode": "train", **({"stageAssetPaths": paths} if paths is not None else {}), **(training_extra or {})}
    event = stage._event(config, **event_overrides)
    sfn = MagicMock()
    with patch.object(mod, "s3_client", fake), patch.object(mod, "sfn_client", sfn):
        try:
            return json.loads(mod.lambda_handler(event, MagicMock())["definition"]), sfn, fake
        except ValueError as error:
            return error, sfn, fake


def _staged(paths, **kwargs):
    definition, _, _ = _run(paths, **kwargs)
    assert isinstance(definition, dict), definition
    return definition["stageAssetFiles"]


def _keys(paths, root=ROOT, objects=None, nested=NESTED):
    """The files the listing selects, asset-relative."""
    mod = stage._load()
    with patch.object(mod, "s3_client", stage.FakeBucket(OBJECTS if objects is None else objects)):
        files = mod.list_stage_asset_files(BUCKET, root, [mod.normalize_stage_asset_path(p) for p in paths],
                                           frozenset(nested))
    return {k[len(root):]: v for k, v in files.items()}


def _refused(result, reason):
    definition, sfn, fake = result
    assert isinstance(definition, ValueError), definition
    assert reason in str(definition)
    sfn.send_task_failure.assert_called_once()
    return fake


@pytest.mark.unit
class TestFilesOfANestedAssetAreLeftOut:
    def test_the_whole_asset_stages_its_own_files_only(self):
        block = _staged(["/"])
        assert block["fileCount"] == len(OWN)
        assert block["totalBytes"] == sum(OWN.values())

    def test_the_listing_keeps_every_own_file_and_no_nested_one(self):
        assert _keys(["/"]) == OWN

    @pytest.mark.parametrize("path", [
        "robots/", "robots", "robots/parts/",                 # a nested folder at depth 1, and inside it
        "scenes/city/blocks/", "scenes/city/blocks/deep/",    # a nested folder at depth 3
        "props/crate.usd/", "props/crate.usd/textures/",      # a nested file's companion folder
    ])
    def test_a_path_naming_only_a_nested_asset_names_no_file(self, path):
        _refused(_run([path]), "names no file in the asset")

    def test_a_nested_single_file_is_not_staged_but_the_own_file_of_its_name_is(self):
        # "props/crate.usd" names the nested file and its companion folder: both are another asset's.
        _refused(_run(["props/crate.usd"]), "names no file in the asset")
        assert _keys(["props/crate.usd2"]) == {"props/crate.usd2": 60}

    def test_a_bare_path_naming_an_own_file_and_a_nested_folder_stages_the_own_file(self):
        assert _keys(["scenes/city/blocks"]) == {"scenes/city/blocks": 35}

    def test_an_own_folder_keeps_its_files_beside_a_nested_folder(self):
        assert _keys(["scenes/"]) == {"scenes/city/plan.usd": 20, "scenes/city/blocks2/b.usd": 30,
                                      "scenes/city/blocks": 35}

    def test_folders_whose_names_extend_a_nested_location_are_the_assets_own(self):
        assert _keys(["robots2/", "props/"]) == {"robots2/r.usd": 40, "props/other.usd": 50,
                                                 "props/crate.usd2": 60}

    def test_a_sibling_asset_sharing_the_roots_prefix_is_not_listed(self):
        assert not any("sibling" in key for key in _keys(["/"]))

    def test_a_mixed_selection_stages_the_own_files_and_counts_them_once(self):
        block = _staged(["props/", "scenes/city/blocks", "task.usd", "/"])
        assert block["fileCount"] == len(OWN) and block["totalBytes"] == sum(OWN.values())

    def test_trailing_and_leading_slashes_in_the_manifest_do_not_change_the_answer(self):
        nested = [{"bucket": BUCKET, "assetRootS3Key": "/" + ROOT, "locations": NESTED}]
        block = _staged(["/"], manifest=_manifest(nested=nested, entry_root="/" + ROOT))
        assert block["fileCount"] == len(OWN)

    def test_a_nested_location_written_with_a_leading_slash_is_still_left_out(self):
        nested = [{"bucket": BUCKET, "assetRootS3Key": ROOT, "locations": ["/" + loc for loc in NESTED]}]
        assert _staged(["/"], manifest=_manifest(nested=nested))["fileCount"] == len(OWN)


@pytest.mark.unit
class TestTheLimitsCountOnlyTheOwnFiles:
    def test_nested_files_do_not_count_toward_the_file_limit(self):
        mod = stage._load()
        objects = {**{f"{ROOT}own/f{i}.usd": 1 for i in range(5)},
                   **{f"{ROOT}robots/n{i}.usd": 1 for i in range(50)}}
        with patch.object(mod, "MAX_STAGED_ASSET_FILES", 5), \
                patch.object(mod, "s3_client", stage.FakeBucket(objects)):
            assert len(mod.list_stage_asset_files(BUCKET, ROOT, [""], frozenset(NESTED))) == 5
        objects[f"{ROOT}own/f5.usd"] = 1
        with patch.object(mod, "MAX_STAGED_ASSET_FILES", 5), \
                patch.object(mod, "s3_client", stage.FakeBucket(objects)), \
                pytest.raises(ValueError, match="more than 5 files"):
            mod.list_stage_asset_files(BUCKET, ROOT, [""], frozenset(NESTED))

    def test_nested_files_do_not_count_toward_the_byte_limit(self):
        mod = stage._load()
        objects = {f"{ROOT}own.usd": 600, f"{ROOT}robots/huge.usd": 10 ** 12}
        with patch.object(mod, "MAX_STAGED_ASSET_BYTES", 1_000), \
                patch.object(mod, "s3_client", stage.FakeBucket(objects)):
            assert mod.list_stage_asset_files(BUCKET, ROOT, [""], frozenset(NESTED)) == {f"{ROOT}own.usd": 600}

    def test_many_nested_locations_are_left_out(self):
        nested = [f"{ROOT}n{i:04d}/" for i in range(2000)]
        objects = {**{f"{ROOT}n{i:04d}/f.usd": 1 for i in range(2000)}, **{f"{ROOT}own{i}.usd": 2 for i in range(3)}}
        manifest = _manifest(nested=[{"bucket": BUCKET, "assetRootS3Key": ROOT, "locations": nested}])
        block = _staged(["/"], manifest=manifest, objects=objects)
        assert (block["fileCount"], block["totalBytes"]) == (3, 6)


@pytest.mark.unit
class TestASingleFileRunAsset:
    ROOT_FILE = "xidS/scan.usd"

    def _objects(self):
        root = self.ROOT_FILE
        return {root: 5, root + "/textures/wood.png": 7, root + "/inner/n.usd": 1_000,
                root + "2/other.usd": 1_000}

    def test_its_companion_folder_is_staged_without_the_asset_stored_inside_it(self):
        root = self.ROOT_FILE
        manifest = _manifest(nested=[{"bucket": BUCKET, "assetRootS3Key": root, "locations": [root + "/inner/"]}],
                             root=root)
        definition, _, _ = _run(["/"], manifest=manifest, objects=self._objects(), inputAssetLocationKey=root)
        assert definition["stageAssetFiles"]["rootS3Uri"] == f"s3://{BUCKET}/{root}/"
        assert (definition["stageAssetFiles"]["fileCount"], definition["stageAssetFiles"]["totalBytes"]) == (1, 7)

    def test_with_none_nested_its_companion_folder_is_staged_as_before(self):
        root = self.ROOT_FILE
        definition, _, _ = _run(["/"], manifest=_manifest(nested=[], root=root), objects=self._objects(),
                                inputAssetLocationKey=root)
        assert definition["stageAssetFiles"]["fileCount"] == 2


@pytest.mark.unit
class TestWithoutTheListNothingIsStaged:
    @pytest.mark.parametrize("manifest", [
        _manifest(nested=None),                                                        # predates the field
        _manifest(nested=[{"bucket": BUCKET, "assetRootS3Key": ROOT, "locations": None}]),  # VAMS could not read
        _manifest(nested=[{"bucket": BUCKET, "assetRootS3Key": ROOT, "locations": ROOT + "robots/"}]),
        _manifest(nested=[{"bucket": BUCKET, "assetRootS3Key": ROOT, "locations": [7]}]),
        _manifest(nested={"bucket": BUCKET, "assetRootS3Key": ROOT, "locations": []}),  # the field is not a list
        _manifest(entry_root="xother999/"),                     # no input file of the manifest has this root
        _manifest(entry_bucket="other-bucket"),                 # nor in this bucket
        {"assetNestedLocations": []},                           # a manifest with no input files
    ])
    def test_refused_before_any_listing(self, manifest):
        fake = _refused(_run(["Isaac/"], manifest=manifest), "VAMS could not list the assets stored")
        assert fake.pages_read == 0

    def test_a_run_with_no_manifest_location_is_refused(self):
        fake = _refused(_run(["Isaac/"], inputManifestS3Location=""), "VAMS could not list the assets stored")
        assert fake.manifest_reads == 0

    def test_an_empty_list_stages_the_asset_as_before(self):
        definition, _, _ = _run(["Isaac/Robots/", "Isaac/Sensors/"], manifest=_manifest(nested=[]),
                                objects=stage._OBJECTS)
        assert definition["stageAssetFiles"] == {"rootS3Uri": f"s3://{BUCKET}/{ROOT}",
                                                 "paths": ["Isaac/Robots/", "Isaac/Sensors/"],
                                                 "fileCount": 3, "totalBytes": 4_204 + 1_000 + 2_000}

    @pytest.mark.parametrize("record", [{"bucket": BUCKET, "assetRootS3Key": "xother999/", "locations": NESTED},
                                        {"bucket": "other-bucket", "assetRootS3Key": ROOT, "locations": NESTED}])
    def test_a_record_for_another_root_does_not_apply(self, record):
        # No record for the run's root is how VAMS writes "none nested", so the asset stages as before.
        definition, _, _ = _run(["Isaac/"], manifest=_manifest(nested=[record]), objects=stage._OBJECTS)
        assert definition["stageAssetFiles"]["fileCount"] == 4

    def test_a_run_that_stages_nothing_and_names_no_file_does_not_need_the_list(self):
        definition, _, fake = _run(None, manifest=_manifest(nested=None), objects=stage._OBJECTS,
                                   training_extra={"mode": "train"})
        assert "stageAssetFiles" not in definition and "inputManifestS3Location" not in definition
        assert fake.manifest_reads == 0

    def test_an_explicit_checkpoint_address_needs_the_list(self):
        # An explicit address is held to the run asset's own files too, so it reads the list like checkpointPath.
        _refused(_run(None, manifest=_manifest(nested=None), objects=stage._OBJECTS,
                      training_extra={"mode": "evaluate",
                                      "policyS3Uri": f"s3://{BUCKET}/{ROOT}checkpoints/E1/model_9.pt"}),
                 "policyS3Uri cannot be used: VAMS could not list the assets stored")


@pytest.mark.unit
class TestTheListComesOnlyFromTheManifest:
    def test_a_list_in_the_run_settings_or_the_event_is_ignored(self):
        _refused(_run(["/"], manifest=_manifest(nested=None), training_extra={"assetNestedLocations": []},
                      assetNestedLocations=[]), "VAMS could not list the assets stored")

    def test_a_settings_list_cannot_clear_the_manifest_list(self):
        block = _staged(["/"], training_extra={"assetNestedLocations": []}, assetNestedLocations=[])
        assert block["fileCount"] == len(OWN)

    def test_the_manifest_location_reaches_the_container(self):
        definition, _, _ = _run(["/"])
        assert definition["inputManifestS3Location"] == stage._MANIFEST_URI
        assert "assetNestedLocations" not in json.dumps(definition)

    def test_vams_execute_hands_the_manifest_location_to_open_pipeline(self):
        base = refactor.TestVamsExecute()
        mod = base._load()
        start = MagicMock(return_value={"executionArn": "arn:aws:states:us-east-1:1:execution:IsaacLab:x"})
        with patch.object(mod, "s3_client", base._s3_for(base._manifest(), {"trainingConfig": {}})), \
                patch.object(mod.sfn_client, "start_execution", start), \
                patch.object(mod.events_client, "put_events", MagicMock()):
            assert mod.lambda_handler({"body": json.dumps(base._body())}, MagicMock())["statusCode"] == 200
        sfn_input = json.loads(start.call_args.kwargs["input"])
        assert sfn_input["inputManifestS3Location"] == base._body()["inputManifestS3Location"]
        assert "assetNestedLocations" not in sfn_input
