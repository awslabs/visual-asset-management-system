#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""A checkpoint or environment package found by its path in the run's asset is a file of that asset itself.

``checkpointPath`` and ``customEnvironmentPath`` name a file by its path in the run's asset, and checkpoint
discovery picks a ``.pt``/``.pth`` file under the asset root. A file that one of the assets stored inside the
run's asset holds (the step manifest's ``assetNestedLocations``) is that asset's, so openPipeline refuses such
a path and discovery passes over such a file; when the manifest does not list those assets, a run that uses
one of these three routes is refused. A relative path must be a plain path to one file inside the asset, which
discovery's candidates are held to as well. The explicit ``policyS3Uri`` and ``customEnvironmentS3Uri`` addresses
must name a file of the run's own asset in the same way, and a custom environment package is taken only from the
pipeline's saved template. openPipeline names the fields it accepted in ``runAssetFiles``, which the container
checks again. Reuses the fixtures of ``test_isaaclab_stage_assets``."""

import json
import os
import sys
from unittest.mock import MagicMock, patch

import pytest

_LAMBDA_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _LAMBDA_DIR not in sys.path:
    sys.path.insert(0, _LAMBDA_DIR)

import test_isaaclab_stage_assets as stage  # noqa: E402

BUCKET, ROOT = stage._BUCKET, stage._ROOT
UNSET = object()

# A folder asset and a single-file asset (a checkpoint itself) stored inside the run's asset.
NESTED = [ROOT + "robots/", ROOT + "props/policy.pt"]

OBJECTS = {
    ROOT + "checkpoints/run1/model_100.pt": 10,
    ROOT + "envs/pkg.whl": 10,
    ROOT + "robots/ckpt/model_9999.pt": 10,                   # the nested folder asset's checkpoint
    ROOT + "robots/envs/pkg.whl": 10,
    ROOT + "props/policy.pt": 10,                             # the nested single-file asset
    ROOT + "props/policy.pt/v2/model_7777.pt": 10,            # its companion folder
}


def _manifest(nested=UNSET, root=ROOT, override_used=False):
    manifest = {"inputFiles": [{"bucket": BUCKET, "key": ROOT + "task.usd", "assetRootBucket": BUCKET,
                                "assetRootS3Key": root}]}
    if nested is UNSET:
        nested = [{"bucket": BUCKET, "assetRootS3Key": root, "locations": NESTED}]
    if nested is not None:
        manifest["assetNestedLocations"] = nested
    if override_used is not UNSET:
        manifest["customTemplateOverrideUsed"] = override_used
    return manifest


def _run(training, manifest=UNSET, objects=None, **event_overrides):
    """openPipeline on a run with ``training``: ``(job configuration or the ValueError, sfn, fake bucket)``."""
    mod = stage._load()
    fake = stage.FakeBucket(OBJECTS if objects is None else objects,
                            manifest=_manifest() if manifest is UNSET else manifest)
    get_object = fake.get_object
    fake.manifest_reads = 0

    def counted_get_object(Bucket, Key, **kwargs):
        fake.manifest_reads += f"s3://{Bucket}/{Key}" == stage._MANIFEST_URI
        return get_object(Bucket, Key, **kwargs)

    fake.get_object = counted_get_object
    event = stage._event(training, **event_overrides)
    sfn = MagicMock()
    with patch.object(mod, "s3_client", fake), patch.object(mod, "sfn_client", sfn):
        try:
            return json.loads(mod.lambda_handler(event, MagicMock())["definition"]), sfn, fake
        except ValueError as error:
            return error, sfn, fake


def _accepted(training, **kwargs):
    definition, _, _ = _run(training, **kwargs)
    assert isinstance(definition, dict), definition
    return definition


def _refused(training, reason, **kwargs):
    definition, sfn, fake = _run(training, **kwargs)
    assert isinstance(definition, ValueError), definition
    assert reason in str(definition)
    sfn.send_task_failure.assert_called_once()
    return fake


EVALUATE = {"mode": "evaluate"}
TRAIN = {"mode": "train"}
UNKNOWN_LISTS = [
    _manifest(nested=None),
    _manifest(nested=[{"bucket": BUCKET, "assetRootS3Key": ROOT, "locations": None}]),
    _manifest(nested={"bucket": BUCKET, "assetRootS3Key": ROOT, "locations": []}),
    _manifest(root="xother999/"),
]


@pytest.mark.unit
class TestCheckpointDiscoveryPassesOverNestedAssets:
    def test_the_own_checkpoint_is_discovered(self):
        definition = _accepted(EVALUATE)
        assert definition["trainingConfig"]["policyS3Uri"] == f"s3://{BUCKET}/{ROOT}checkpoints/run1/model_100.pt"
        assert definition["runAssetFiles"] == {"rootS3Uri": f"s3://{BUCKET}/{ROOT}", "fields": ["policyS3Uri"]}
        assert definition["inputManifestS3Location"] == stage._MANIFEST_URI

    def test_an_own_folder_whose_name_extends_a_nested_one_is_a_candidate(self):
        objects = {ROOT + "robots2/model_5.pt": 10, ROOT + "robots/ckpt/model_9999.pt": 10}
        definition = _accepted(EVALUATE, objects=objects)
        assert definition["trainingConfig"]["policyS3Uri"] == f"s3://{BUCKET}/{ROOT}robots2/model_5.pt"

    def test_with_only_nested_checkpoints_no_policy_is_found(self):
        objects = {k: v for k, v in OBJECTS.items() if k.startswith((ROOT + "robots/", ROOT + "props/"))}
        _refused(EVALUATE, "No policy file found", objects=objects)

    def test_many_nested_locations_are_passed_over(self):
        nested = [f"{ROOT}n{i:04d}/" for i in range(2000)]
        objects = {**{f"{ROOT}n{i:04d}/model_9.pt": 1 for i in range(2000)}, ROOT + "a/model_1.pt": 1}
        manifest = _manifest(nested=[{"bucket": BUCKET, "assetRootS3Key": ROOT, "locations": nested}])
        assert _accepted(EVALUATE, objects=objects, manifest=manifest)["trainingConfig"]["policyS3Uri"] == (
            f"s3://{BUCKET}/{ROOT}a/model_1.pt")

    def test_with_none_nested_discovery_is_unchanged(self):
        definition = _accepted(EVALUATE, manifest=_manifest(nested=[]))
        assert definition["trainingConfig"]["policyS3Uri"] == f"s3://{BUCKET}/{ROOT}robots/ckpt/model_9999.pt"

    @pytest.mark.parametrize("manifest", UNKNOWN_LISTS)
    def test_without_the_list_discovery_is_refused(self, manifest):
        _refused(EVALUATE, "Checkpoint discovery cannot be used", manifest=manifest)


@pytest.mark.unit
class TestACheckpointPathInsideANestedAssetIsRefused:
    @pytest.mark.parametrize("path", ["robots/ckpt/model_9999.pt", "props/policy.pt",
                                      "props/policy.pt/v2/model_7777.pt", "/robots/ckpt/model_9999.pt"])
    def test_refused(self, path):
        _refused({**EVALUATE, "checkpointPath": path}, "checkpointPath must name a file of the run's own asset")

    @pytest.mark.parametrize("path", ["checkpoints/run1/model_100.pt", "robots2/model_5.pt"])
    def test_an_own_checkpoint_is_accepted(self, path):
        definition = _accepted({**EVALUATE, "checkpointPath": path})
        assert definition["trainingConfig"]["policyS3Uri"] == f"s3://{BUCKET}/{ROOT}{path}"
        assert definition["runAssetFiles"]["fields"] == ["policyS3Uri"]

    @pytest.mark.parametrize("manifest", UNKNOWN_LISTS)
    def test_without_the_list_it_is_refused(self, manifest):
        _refused({**EVALUATE, "checkpointPath": "checkpoints/run1/model_100.pt"}, "checkpointPath cannot be used",
                 manifest=manifest)

    def test_with_none_nested_it_is_unchanged(self):
        definition = _accepted({**EVALUATE, "checkpointPath": "robots/ckpt/model_9999.pt"}, manifest=_manifest([]))
        assert definition["trainingConfig"]["policyS3Uri"] == f"s3://{BUCKET}/{ROOT}robots/ckpt/model_9999.pt"


@pytest.mark.unit
class TestACustomEnvironmentPathInsideANestedAssetIsRefused:
    @pytest.mark.parametrize("mode", [TRAIN, {**EVALUATE, "checkpointPath": "checkpoints/run1/model_100.pt"}])
    def test_refused(self, mode):
        _refused({**mode, "customEnvironmentPath": "robots/envs/pkg.whl"},
                 "customEnvironmentPath must name a file of the run's own asset")

    def test_an_own_package_is_accepted(self):
        definition = _accepted({**TRAIN, "customEnvironmentPath": "envs/pkg.whl"})
        assert definition["customEnvironmentS3Uri"] == f"s3://{BUCKET}/{ROOT}envs/pkg.whl"
        assert definition["runAssetFiles"] == {"rootS3Uri": f"s3://{BUCKET}/{ROOT}",
                                               "fields": ["customEnvironmentS3Uri"]}

    @pytest.mark.parametrize("manifest", UNKNOWN_LISTS)
    def test_without_the_list_it_is_refused(self, manifest):
        _refused({**TRAIN, "customEnvironmentPath": "envs/pkg.whl"}, "customEnvironmentPath cannot be used",
                 manifest=manifest)

    def test_both_relative_routes_are_named_and_the_manifest_is_read_once(self):
        definition, _, fake = _run({**EVALUATE, "checkpointPath": "checkpoints/run1/model_100.pt",
                                    "customEnvironmentPath": "envs/pkg.whl", "stageAssetPaths": ["envs/"]})
        assert definition["runAssetFiles"]["fields"] == ["customEnvironmentS3Uri", "policyS3Uri"]
        assert fake.manifest_reads == 1


SIBLING = "xsibling99/"   # another asset in the same bucket, whose location only sits beside the run's


@pytest.mark.unit
class TestAnExplicitAddressMustNameAFileOfTheRunAsset:
    """The explicit ``policyS3Uri`` / ``policyPath`` and ``customEnvironmentS3Uri`` name a file of the run's own
    asset, as their relative counterparts do, and the container checks them again."""

    @pytest.mark.parametrize("setting", ["policyS3Uri", "policyPath"])
    def test_an_own_checkpoint_is_accepted_and_named_for_the_container(self, setting):
        definition = _accepted({**EVALUATE, setting: f"s3://{BUCKET}/{ROOT}checkpoints/run1/model_100.pt"})
        assert definition["trainingConfig"]["policyS3Uri"] == f"s3://{BUCKET}/{ROOT}checkpoints/run1/model_100.pt"
        assert definition["runAssetFiles"] == {"rootS3Uri": f"s3://{BUCKET}/{ROOT}", "fields": ["policyS3Uri"]}

    def test_an_own_package_is_accepted_and_named_for_the_container(self):
        definition = _accepted({**TRAIN, "customEnvironmentS3Uri": f"s3://{BUCKET}/{ROOT}envs/pkg.whl"})
        assert definition["customEnvironmentS3Uri"] == f"s3://{BUCKET}/{ROOT}envs/pkg.whl"
        assert definition["runAssetFiles"]["fields"] == ["customEnvironmentS3Uri"]

    @pytest.mark.parametrize("uri", [f"s3://{BUCKET}/{ROOT}robots/ckpt/model_9999.pt",
                                     f"s3://{BUCKET}/{ROOT}props/policy.pt"])
    def test_a_nested_assets_checkpoint_is_refused(self, uri):
        _refused({**EVALUATE, "policyS3Uri": uri},
                 "policyS3Uri must name a file of the run's own asset, not of an asset stored inside it")

    @pytest.mark.parametrize("uri", [f"s3://{BUCKET}/{SIBLING}checkpoints/model_5.pt",
                                     f"s3://{BUCKET}/xid130a6x/model_5.pt",
                                     f"s3://other-bucket/{ROOT}checkpoints/run1/model_100.pt",
                                     f"s3://{BUCKET}//{ROOT}checkpoints/run1/model_100.pt",
                                     f"S3://{BUCKET}/{ROOT}checkpoints/run1/model_100.pt",
                                     f"https://{BUCKET}.s3.amazonaws.com/{ROOT}checkpoints/run1/model_100.pt",
                                     "checkpoints/run1/model_100.pt"])
    def test_an_address_outside_the_run_asset_is_refused(self, uri):
        fake = _refused({**EVALUATE, "policyS3Uri": uri}, "policyS3Uri must name a file of the run's own asset; copy")
        assert fake.manifest_reads == 0

    @pytest.mark.parametrize("relative, reason", [
        ("x/../robots/ckpt/model_9999.pt", "no '.', '..' or empty path segment"),
        ("checkpoints//run1/model_100.pt", "no '.', '..' or empty path segment"),
        ("checkpoints/run1/model_100.pt?versionId=1", "must not hold '?', '#'"),
        ("checkpoints/run1/model_100.pt#x", "must not hold '?', '#'"),
        ("checkpoints/run1\\model_100.pt", "backslashes"),
        ("x/%2e%2e/robots/ckpt/model_9999.pt", "encoded path syntax"),
        ("robots%2Fckpt/model_9999.pt", "encoded path syntax"),
        ("checkpoints%5Crun1/model_100.pt", "encoded path syntax"),
        ("", "must be a non-blank path"),
    ])
    def test_an_address_whose_path_in_the_asset_is_not_plain_is_refused(self, relative, reason):
        error, _, fake = _run({**EVALUATE, "policyS3Uri": f"s3://{BUCKET}/{ROOT}{relative}"})
        assert isinstance(error, ValueError) and str(error).startswith("policyS3Uri must") and reason in str(error)
        assert fake.manifest_reads == 0

    def test_a_package_in_another_asset_is_refused_with_the_relative_setting_named(self):
        _refused({**TRAIN, "customEnvironmentS3Uri": f"s3://{BUCKET}/{SIBLING}envs/pkg.whl"},
                 "customEnvironmentS3Uri must name a file of the run's own asset; copy the file into the asset, "
                 "or name it with customEnvironmentPath")

    def test_a_nested_assets_package_is_refused(self):
        _refused({**TRAIN, "customEnvironmentS3Uri": f"s3://{BUCKET}/{ROOT}robots/envs/pkg.whl"},
                 "customEnvironmentS3Uri must name a file of the run's own asset, not of an asset stored inside it")

    @pytest.mark.parametrize("manifest", UNKNOWN_LISTS)
    def test_without_the_list_an_explicit_address_is_refused(self, manifest):
        _refused({**EVALUATE, "policyS3Uri": f"s3://{BUCKET}/{ROOT}checkpoints/run1/model_100.pt"},
                 "policyS3Uri cannot be used", manifest=manifest)

    def test_a_run_without_these_settings_reads_no_manifest(self):
        definition, _, fake = _run(TRAIN, manifest=_manifest(nested=None))
        assert "runAssetFiles" not in definition and fake.manifest_reads == 0


@pytest.mark.unit
class TestACustomEnvironmentComesFromTheSavedTemplate:
    """A custom environment package's own code runs in the container, so only the pipeline's saved template
    names one: a customized configuration or a JSON input file that sets one is refused."""

    @pytest.mark.parametrize("setting, value", [("customEnvironmentPath", "envs/pkg.whl"),
                                                ("customEnvironmentS3Uri", f"s3://{BUCKET}/{ROOT}envs/pkg.whl")])
    def test_the_saved_template_may_name_one(self, setting, value):
        definition = _accepted({**TRAIN, setting: value}, manifest=_manifest(override_used=False))
        assert definition["customEnvironmentS3Uri"] == f"s3://{BUCKET}/{ROOT}envs/pkg.whl"

    @pytest.mark.parametrize("setting, value", [("customEnvironmentPath", "envs/pkg.whl"),
                                                ("customEnvironmentS3Uri", f"s3://{BUCKET}/{ROOT}envs/pkg.whl")])
    def test_a_customized_configuration_may_not(self, setting, value):
        _refused({**TRAIN, setting: value}, f"{setting} comes from the pipeline's saved template; a customized "
                 "configuration cannot set it", manifest=_manifest(override_used=True))

    @pytest.mark.parametrize("override_used", [UNSET, None, "false", 0])
    def test_without_a_recorded_source_it_is_refused(self, override_used):
        _refused({**TRAIN, "customEnvironmentPath": "envs/pkg.whl"},
                 "customEnvironmentPath cannot be used: VAMS did not record whether the run's configuration is "
                 "the pipeline's saved template", manifest=_manifest(override_used=override_used))

    @pytest.mark.parametrize("setting, value", [("customEnvironmentPath", "envs/pkg.whl"),
                                                ("customEnvironmentS3Uri", f"s3://{BUCKET}/{ROOT}envs/pkg.whl")])
    @pytest.mark.parametrize("mode", [TRAIN, {**EVALUATE, "checkpointPath": "checkpoints/run1/model_100.pt"}])
    def test_a_json_input_file_may_not(self, setting, value, mode):
        definition, sfn, _ = _run_with_input_file(mode, {"trainingConfig": {setting: value}})
        assert isinstance(definition, ValueError), definition
        assert f"{setting} comes from the pipeline's saved template; a JSON input file cannot set it" in str(definition)
        sfn.send_task_failure.assert_called_once()

    @pytest.mark.parametrize("section", [["customEnvironmentPath", "envs/pkg.whl"], "envs/pkg.whl"],
                             ids=["list", "string"])
    def test_a_json_input_file_section_that_is_not_an_object_sets_nothing(self, section):
        definition, sfn, _ = _run_with_input_file(TRAIN, {"trainingConfig": section})
        assert not isinstance(definition, Exception), definition
        assert definition["customEnvironmentS3Uri"] == ""
        sfn.send_task_failure.assert_not_called()

    @pytest.mark.parametrize("section", [["customEnvironmentPath", "envs/pkg.whl"], "envs/pkg.whl"],
                             ids=["list", "string"])
    def test_a_run_configuration_section_that_is_not_an_object_sets_nothing(self, section):
        definition = _accepted(section, manifest=_manifest(override_used=True))
        assert definition["customEnvironmentS3Uri"] == ""

    def test_a_json_input_file_still_sets_other_settings(self):
        definition, _, _ = _run_with_input_file(TRAIN, {"trainingConfig": {"numEnvs": 7}})
        assert definition["trainingConfig"]["numEnvs"] == 7

    def test_a_blank_package_setting_is_no_package(self):
        definition = _accepted({**TRAIN, "customEnvironmentPath": " ", "customEnvironmentS3Uri": ""},
                               manifest=_manifest(override_used=True))
        assert definition["customEnvironmentS3Uri"] == ""

    def test_a_customized_configuration_without_a_package_runs(self):
        definition = _accepted({**TRAIN, "numEnvs": 8}, manifest=_manifest(override_used=True))
        assert definition["trainingConfig"]["numEnvs"] == 8


def _run_with_input_file(training, file_config):
    """``_run`` for a run whose JSON input file holds ``file_config``."""
    mod = stage._load()
    with patch.object(mod, "load_config_from_s3", return_value=file_config):
        fake = stage.FakeBucket(OBJECTS, manifest=_manifest())
        event = stage._event(training)
        sfn = MagicMock()
        with patch.object(mod, "s3_client", fake), patch.object(mod, "sfn_client", sfn):
            try:
                return json.loads(mod.lambda_handler(event, MagicMock())["definition"]), sfn, fake
            except ValueError as error:
                return error, sfn, fake


@pytest.mark.unit
class TestTheListComesOnlyFromTheManifest:
    def test_a_list_in_the_run_settings_or_the_event_is_ignored(self):
        _refused({**EVALUATE, "assetNestedLocations": []}, "Checkpoint discovery cannot be used",
                 manifest=_manifest(nested=None), assetNestedLocations=[])

    def test_a_settings_list_cannot_clear_the_manifest_list(self):
        _refused({**EVALUATE, "checkpointPath": "robots/ckpt/model_9999.pt", "assetNestedLocations": []},
                 "checkpointPath must name a file of the run's own asset", assetNestedLocations=[])


# Paths that name no plain file of the asset: refused before they are resolved, so before the manifest is read.
NOT_A_FILE_PATH = [
    ("x/../robots/ckpt/model_9999.pt", "no '.', '..' or empty path segment"),
    ("./checkpoints/run1/model_100.pt", "no '.', '..' or empty path segment"),
    ("checkpoints//run1/model_100.pt", "no '.', '..' or empty path segment"),
    ("checkpoints/run1/", "no '.', '..' or empty path segment"),
    ("checkpoints/run1/model_100.pt?versionId=1", "must not hold '?', '#'"),
    ("checkpoints/run1/model_100.pt#robots", "must not hold '?', '#'"),
    ("s3://asset-bucket/xid130a6/checkpoints/run1/model_100.pt", "not a URI"),
    ("checkpoints\\run1\\model_100.pt", "must not hold '?', '#', backslashes"),
    ("checkpoints/run1/\x00model_100.pt", "control characters"),
    ("/", "must be a non-blank path"),
    ("a/" * 512 + "m.pt", "must be at most 1024 characters"),
]


@pytest.mark.unit
class TestARelativePathMustBeAPlainPathToAFileOfTheAsset:
    @staticmethod
    def _refused_unresolved(training, setting, reason, manifest_reads=0):
        error, sfn, fake = _run(training)
        assert isinstance(error, ValueError), error
        assert str(error).startswith(f"{setting} must") and reason in str(error), str(error)
        sfn.send_task_failure.assert_called_once()
        assert fake.manifest_reads == manifest_reads

    @pytest.mark.parametrize("path, reason", NOT_A_FILE_PATH)
    def test_a_checkpoint_path_is_refused_before_it_is_resolved(self, path, reason):
        self._refused_unresolved({**EVALUATE, "checkpointPath": path}, "checkpointPath", reason)

    @pytest.mark.parametrize("path, reason", NOT_A_FILE_PATH)
    def test_an_environment_path_is_refused_before_it_is_resolved(self, path, reason):
        # The manifest is read once, for whether the configuration is the saved template, before the path.
        self._refused_unresolved({**TRAIN, "customEnvironmentPath": path}, "customEnvironmentPath", reason,
                                 manifest_reads=1)

    @pytest.mark.parametrize("path", ["/checkpoints/run1/model_100.pt", " checkpoints/run1/model_100.pt "])
    def test_a_leading_slash_and_surrounding_spaces_are_dropped_as_for_staged_paths(self, path):
        definition = _accepted({**EVALUATE, "checkpointPath": path})
        assert definition["trainingConfig"]["policyS3Uri"] == f"s3://{BUCKET}/{ROOT}checkpoints/run1/model_100.pt"

    @pytest.mark.parametrize("key", ["zz/../model_5.pt", "zz/./model_5.pt", "zz//model_5.pt", "zz/run#1/model_5.pt",
                                     "zz/run?1/model_5.pt", "zz\\run/model_5.pt"])
    def test_discovery_passes_over_a_checkpoint_whose_path_would_be_refused(self, key):
        # The odd key's run folder sorts after the own one, so a discovery that kept it would choose it.
        objects = {ROOT + "checkpoints/run1/model_100.pt": 10, ROOT + key: 10}
        definition = _accepted(EVALUATE, objects=objects, manifest=_manifest(nested=[]))
        assert definition["trainingConfig"]["policyS3Uri"] == f"s3://{BUCKET}/{ROOT}checkpoints/run1/model_100.pt"


@pytest.mark.unit
class TestTheContainerAcceptsWhatTheLambdaSends:
    class _S3:
        def __init__(self, manifest):
            self.fake = stage.FakeBucket(OBJECTS, manifest=manifest)

        def client_for_bucket(self, bucket):
            return self.fake

    @pytest.mark.parametrize("training", [
        EVALUATE,
        {**EVALUATE, "checkpointPath": "robots2/model_5.pt", "customEnvironmentPath": "envs/pkg.whl"},
        {**TRAIN, "customEnvironmentPath": "envs/pkg.whl"},
        {**EVALUATE, "policyS3Uri": f"s3://{BUCKET}/{ROOT}robots2/model_5.pt",
         "customEnvironmentS3Uri": f"s3://{BUCKET}/{ROOT}envs/pkg.whl"},
    ])
    def test_the_job_configuration_passes_the_container_check(self, training):
        definition = _accepted(training)
        stage._container_staging().require_run_asset_files(self._S3(_manifest()), definition)

    def test_the_container_refuses_the_same_file_once_the_list_names_it(self):
        definition = _accepted({**EVALUATE, "checkpointPath": "robots2/model_5.pt"})
        manifest = _manifest(nested=[{"bucket": BUCKET, "assetRootS3Key": ROOT, "locations": [ROOT + "robots2/"]}])
        with pytest.raises(ValueError, match="policyS3Uri must name a file of the run's own asset"):
            stage._container_staging().require_run_asset_files(self._S3(manifest), definition)
