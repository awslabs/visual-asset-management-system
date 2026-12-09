#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The container checks again that a checkpoint or environment package openPipeline found by its path in the
run's asset is a file of that asset itself, before anything is downloaded or installed.

openPipeline names those fields in ``runAssetFiles`` (``policyS3Uri`` from ``checkpointPath`` or discovery,
``customEnvironmentS3Uri`` from ``customEnvironmentPath``) with the asset root. The container reads the stored
locations of the assets nested in the run's asset from the step's manifest (``inputManifestS3Location``) and
refuses a field outside the asset root, one a nested asset holds, or any field when the manifest does not list
those assets. A list in the job configuration is never used. Reuses the fixtures of ``test_isaaclab_staging``."""

import importlib.util
import json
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
NESTED = [ROOT + "robots/", ROOT + "props/policy.pt"]


def _manifest(nested=UNSET, root=ROOT):
    manifest = {"inputFiles": [{"bucket": BUCKET, "key": ROOT + "task.usd", "assetRootBucket": BUCKET,
                                "assetRootS3Key": root}]}
    if nested is UNSET:
        nested = [{"bucket": BUCKET, "assetRootS3Key": root, "locations": NESTED}]
    if nested is not None:
        manifest["assetNestedLocations"] = nested
    return manifest


def _job_config(policy=None, environment=None, fields=None, root_uri=ROOT_URI, manifest_uri=base._MANIFEST_URI,
                **extra):
    config = {"jobName": "job1", "trainingConfig": {"mode": "evaluate", "policyS3Uri": policy},
              "customEnvironmentS3Uri": environment or "", "inputManifestS3Location": manifest_uri, **extra}
    if fields is None:
        fields = [f for f, v in (("customEnvironmentS3Uri", environment), ("policyS3Uri", policy)) if v]
    config["runAssetFiles"] = {"rootS3Uri": root_uri, "fields": fields}
    return config


def _check(job_config, manifest=UNSET):
    client = base.FakeClient(base._OBJECTS, manifest=_manifest() if manifest is UNSET else manifest)
    reads = []
    original = client.get_object

    def counted(Bucket, Key):
        reads.append(Key)
        return original(Bucket, Key)

    client.get_object = counted
    try:
        staging.require_run_asset_files(base.FakeS3(client), job_config)
        return None, reads
    except ValueError as error:
        return error, reads


@pytest.mark.unit
class TestAFileOfANestedAssetIsRefused:
    @pytest.mark.parametrize("policy", [f"{ROOT_URI}robots/ckpt/model_9.pt", f"{ROOT_URI}props/policy.pt",
                                        f"{ROOT_URI}props/policy.pt/v2/model_7.pt"])
    def test_a_nested_checkpoint_is_refused(self, policy):
        error, _ = _check(_job_config(policy=policy))
        assert "policyS3Uri must name a file of the run's own asset" in str(error)

    def test_a_nested_environment_package_is_refused(self):
        error, _ = _check(_job_config(environment=f"{ROOT_URI}robots/envs/pkg.whl"))
        assert "customEnvironmentS3Uri must name a file of the run's own asset" in str(error)

    @pytest.mark.parametrize("policy", [f"{ROOT_URI}checkpoints/model_1.pt", f"{ROOT_URI}robots2/model_5.pt",
                                        f"{ROOT_URI}props/policy.pt2"])
    def test_an_own_file_is_accepted(self, policy):
        error, reads = _check(_job_config(policy=policy, environment=f"{ROOT_URI}envs/pkg.whl"))
        assert error is None and len(reads) == 1

    def test_with_none_nested_every_own_path_is_accepted(self):
        error, _ = _check(_job_config(policy=f"{ROOT_URI}robots/ckpt/model_9.pt"), manifest=_manifest(nested=[]))
        assert error is None


@pytest.mark.unit
class TestWithoutTheListTheFilesAreRefused:
    @pytest.mark.parametrize("manifest", [
        _manifest(nested=None),
        _manifest(nested=[{"bucket": BUCKET, "assetRootS3Key": ROOT, "locations": None}]),
        _manifest(nested={"bucket": BUCKET, "assetRootS3Key": ROOT, "locations": []}),
        _manifest(root="xother999/"),
    ])
    def test_refused(self, manifest):
        error, _ = _check(_job_config(policy=f"{ROOT_URI}checkpoints/model_1.pt"), manifest=manifest)
        assert "policyS3Uri cannot be used: VAMS could not list the assets stored inside the run's asset" in str(error)

    @pytest.mark.parametrize("location", [None, "", "https://example.com/m.json"])
    def test_a_job_without_a_manifest_location_is_refused(self, location):
        error, _ = _check(_job_config(environment=f"{ROOT_URI}envs/pkg.whl", manifest_uri=location))
        assert "customEnvironmentS3Uri cannot be used" in str(error)


@pytest.mark.unit
class TestTheBlockIsCheckedAsWritten:
    def test_a_job_without_the_block_checks_nothing_and_reads_no_manifest(self):
        config = _job_config(policy=f"{ROOT_URI}robots/ckpt/model_9.pt")
        del config["runAssetFiles"]
        assert _check(config) == (None, [])

    @pytest.mark.parametrize("policy", ["s3://other-bucket/xid130a6/checkpoints/model_1.pt",
                                        "s3://asset-bucket/xother999/model_1.pt", ROOT_URI, "", None])
    def test_a_named_field_outside_the_asset_root_is_refused(self, policy):
        error, _ = _check(_job_config(policy=policy, fields=["policyS3Uri"]))
        assert "policyS3Uri must name a file of the run's own asset" in str(error)

    @pytest.mark.parametrize("block", [["policyS3Uri"], {"rootS3Uri": "asset-bucket/xid130a6/", "fields": []},
                                       {"rootS3Uri": "s3://asset-bucket/xid130a6", "fields": []},
                                       {"rootS3Uri": ROOT_URI, "fields": "policyS3Uri"}])
    def test_a_malformed_block_is_refused(self, block):
        config = _job_config(policy=f"{ROOT_URI}checkpoints/model_1.pt")
        config["runAssetFiles"] = block
        error, _ = _check(config)
        assert "runAssetFiles must name the asset root" in str(error)

    @pytest.mark.parametrize("relative, reason", [
        ("x/../robots/ckpt/model_9.pt", "no '.', '..' or empty path segment"),
        ("./checkpoints/model_1.pt", "no '.', '..' or empty path segment"),
        ("checkpoints//model_1.pt", "no '.', '..' or empty path segment"),
        ("/checkpoints/model_1.pt", "no '.', '..' or empty path segment"),
        ("checkpoints/model_1.pt?versionId=1", "must not hold '?', '#'"),
        ("checkpoints/model_1.pt#robots", "must not hold '?', '#'"),
        ("checkpoints\\model_1.pt", "must not hold '?', '#', backslashes"),
        ("checkpoints/\x01model_1.pt", "control characters"),
        ("a/" * 512 + "m.pt", "must be at most 1024 characters"),
        ("x/%2e%2e/robots/ckpt/model_9.pt", "encoded path syntax"),
        ("robots%2Fckpt/model_9.pt", "encoded path syntax"),
        ("checkpoints%5cmodel_1.pt", "encoded path syntax"),
    ])
    def test_a_path_in_the_asset_that_is_not_a_plain_file_path_is_refused(self, relative, reason):
        error, reads = _check(_job_config(policy=ROOT_URI + relative), manifest=_manifest(nested=[]))
        assert str(error).startswith("policyS3Uri must") and reason in str(error), str(error)
        assert reads == []

    @pytest.mark.parametrize("field", ["policyS3Uri", "customEnvironmentS3Uri"])
    def test_an_explicit_address_of_another_asset_in_the_bucket_is_refused(self, field):
        address = "s3://asset-bucket/xother999/checkpoints/model_1.pt"
        config = _job_config(policy=address) if field == "policyS3Uri" else _job_config(environment=address)
        error, reads = _check(config)
        assert f"{field} must name a file of the run's own asset" in str(error) and reads == []

    def test_a_field_written_with_a_different_root_spelling_is_refused(self):
        error, _ = _check(_job_config(policy=f"s3://{BUCKET}//{ROOT}checkpoints/model_1.pt"))
        assert "policyS3Uri must name a file of the run's own asset" in str(error)

    def test_an_unknown_field_is_refused(self):
        error, _ = _check(_job_config(policy=f"{ROOT_URI}checkpoints/model_1.pt", fields=["inputS3AssetFilePath"]))
        assert "runAssetFiles names an unknown field" in str(error)

    def test_a_list_in_the_job_configuration_is_ignored(self):
        error, _ = _check(_job_config(policy=f"{ROOT_URI}robots/ckpt/model_9.pt", assetNestedLocations=[]))
        assert "must name a file of the run's own asset" in str(error)


@pytest.mark.unit
class TestTheRunChecksBeforeAnyDownload:
    def test_a_nested_environment_package_fails_the_run_before_it_is_installed(self, tmp_path, monkeypatch):
        spec = importlib.util.spec_from_file_location(
            "isaaclab_container_main_run_asset_files", os.path.join(os.path.dirname(_TESTS_DIR), "__main__.py"))
        main_module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(main_module)
        installs = []
        client = base.FakeClient(base._OBJECTS, manifest=_manifest())
        monkeypatch.setattr(main_module, "S3Client", lambda: base.FakeS3(client))
        monkeypatch.setattr(main_module, "download_and_install_custom_environment",
                            lambda s3, uri: installs.append(uri))
        config = _job_config(environment=f"{ROOT_URI}robots/envs/pkg.whl")
        config.update(trainingConfig={"mode": "train", "task": "Vams-Nav-v0", "rlLibrary": "rsl_rl"},
                      outputS3AssetFilesPath=base._OUTPUT_PREFIX)
        monkeypatch.setattr(sys, "argv", ["__main__.py", json.dumps(config)])
        with pytest.raises(ValueError, match="customEnvironmentS3Uri must name a file of the run's own asset"):
            main_module.run_pipeline()
        assert installs == [] and client.downloads == []
