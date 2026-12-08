#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""A control video path must be a file of the run's own asset, not of an asset stored inside its folder.

VAMS writes the stored locations of the assets nested in each input asset's location into the step's
manifest (``assetNestedLocations``) when the execution starts. ``vamsExecute`` refuses a control path that
one of them holds (a folder location: every key under it; a single file: its key, its companion folder and
its previews), and refuses every control path when the manifest does not list them. The list is read only
from the manifest, never from the run's settings. Reuses the fixtures of ``test_manifest_refactor``."""

import json
import os
import sys
from unittest.mock import MagicMock, patch

import pytest

_LAMBDA_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _LAMBDA_DIR not in sys.path:
    sys.path.insert(0, _LAMBDA_DIR)

import test_manifest_refactor as refactor  # noqa: E402

ROOT = "vams/xidM/"
NESTED = ["vams/xidM/inner/", "vams/xidM/scans/clip.mp4"]
UNSET = object()


def _nested(locations, root=ROOT, bucket="abkt"):
    return [{"bucket": bucket, "assetRootS3Key": root, "locations": locations}]


def _handle(control_path, nested=UNSET, root=ROOT, config_extra=None, body_extra=None):
    base = refactor.TestVamsExecuteCosmos3Pipeline()
    mod = base._load()
    manifest = base._manifest()
    manifest["inputFiles"][0].update(assetRootS3Key=root, assetRootBucket="abkt")
    if nested is UNSET:
        nested = _nested(NESTED, root=root)
    if nested is None:
        manifest.pop("assetNestedLocations", None)
    else:
        manifest["assetNestedLocations"] = nested
    envelope = {"schemaVersion": 1, "metadata": {"VAMS": {"assetMetadata": {
        "COSMOS3_CONTROL_PATH": control_path, "assetNestedLocations": "[]"}, "fileMetadata": {}}}}
    config = {"MODEL_VARIANT": "nano", "TASK_MODE": "transfer", **(config_extra or {})}
    s3 = base._s3_reader(manifest, envelope, config)
    body = base._body()
    body.pop("inputParameters", None)
    body.pop("inputMetadata", None)
    body.update(body_extra or {})
    invoke = MagicMock(return_value={"StatusCode": 200})
    failure = MagicMock()
    with patch.object(mod, "s3_client", s3), patch.object(mod.lambda_client, "invoke", invoke), \
            patch.object(mod.sfn_client, "send_task_failure", failure):
        resp = mod.lambda_handler({"body": json.dumps(body)}, MagicMock())
    return resp, invoke, failure


def _refused(resp, invoke, failure, reason):
    assert resp["statusCode"] == 500, resp
    invoke.assert_not_called()
    failure.assert_called_once()
    assert reason in failure.call_args.kwargs["cause"]


@pytest.mark.unit
class TestAFileOfANestedAssetIsRefused:
    @pytest.mark.parametrize("value", [
        "s3://abkt/vams/xidM/inner/edge.mp4",               # under a nested folder location
        "s3://abkt/vams/xidM/inner/deeper/edge.mp4",
        "s3://abkt/vams/xidM/scans/clip.mp4",               # exactly a nested single-file location
        "s3://abkt/vams/xidM/scans/clip.mp4/edge.mp4",      # that file's companion folder
        "s3://abkt/vams/xidM/scans/clip.mp4.previewFile.mp4",  # that file's preview
        "s3://abkt/vams/xidM/ok.mp4,s3://abkt/vams/xidM/inner/edge.mp4",  # the second of two
    ])
    def test_refused_before_the_run_is_opened(self, value):
        _refused(*_handle(value), "within the run's asset")

    @pytest.mark.parametrize("value", [
        "s3://abkt/vams/xidM/edge.mp4",                     # beside the nested folder
        "s3://abkt/vams/xidM/inner2/edge.mp4",              # a folder whose name extends the nested one
        "s3://abkt/vams/xidM/inner",                        # a file named like the nested folder
        "s3://abkt/vams/xidM/scans/clip.mp42.mp4",          # a file whose name extends the nested file
        "s3://abkt/vams/xidM/scans/other.mp4",
        ",s3://abkt/vams/xidM/controls/blur.mp4",
    ])
    def test_a_file_of_the_run_asset_is_forwarded(self, value):
        resp, invoke, failure = _handle(value)
        assert resp["statusCode"] == 200, resp
        assert json.loads(invoke.call_args.kwargs["Payload"].decode("utf-8"))["cosmosControlPath"] == value
        failure.assert_not_called()

    @pytest.mark.parametrize("value", [
        "s3://abkt/vams/xidM/other/../inner/edge.mp4",
        "s3://abkt/vams/xidM/./inner/edge.mp4",
        "s3://abkt/vams/xidM2/edge.mp4",                    # a sibling asset sharing the root's prefix
    ])
    def test_path_tricks_around_a_nested_location_are_refused(self, value):
        _refused(*_handle(value), "within the run's asset")

    def test_a_single_file_run_asset(self):
        """The root of a single-file asset is its key; a control path is read from its companion folder,
        and an asset stored in that folder is not the run's."""
        root = "vams/scan.mp4"
        nested = _nested(["vams/scan.mp4/inner/"], root=root)
        resp, invoke, _ = _handle("s3://abkt/vams/scan.mp4/controls/edge.mp4", nested=nested, root=root)
        assert resp["statusCode"] == 200
        _refused(*_handle("s3://abkt/vams/scan.mp4/inner/edge.mp4", nested=nested, root=root),
                 "within the run's asset")

    def test_a_record_for_another_root_does_not_apply(self):
        nested = _nested(["vams/xidOTHER/inner/"], root="vams/xidOTHER/")
        resp, _, _ = _handle("s3://abkt/vams/xidM/inner/edge.mp4", nested=nested)
        assert resp["statusCode"] == 200

    def test_a_record_for_the_root_in_another_bucket_does_not_apply(self):
        resp, _, _ = _handle("s3://abkt/vams/xidM/inner/edge.mp4", nested=_nested(NESTED, bucket="other"))
        assert resp["statusCode"] == 200


@pytest.mark.unit
class TestWithoutTheListNoControlPathIsAvailable:
    @pytest.mark.parametrize("nested", [
        None,                                                       # a manifest that predates the field
        _nested(None),                                              # VAMS could not read them
        _nested("vams/xidM/inner/"),                                # not a list
        _nested([7]),
        {"bucket": "abkt", "assetRootS3Key": ROOT, "locations": []},  # the field is not a list
    ])
    def test_refused(self, nested):
        _refused(*_handle("s3://abkt/vams/xidM/edge.mp4", nested=nested), "could not list")

    def test_a_run_with_no_control_path_does_not_need_the_list(self):
        resp, invoke, _ = _handle("", nested=None)
        assert resp["statusCode"] == 200
        invoke.assert_called_once()

    def test_a_mode_other_than_transfer_does_not_need_the_list(self):
        resp, invoke, _ = _handle("s3://abkt/vams/xidM/inner/edge.mp4", nested=None,
                                  config_extra={"TASK_MODE": "text2video"})
        assert resp["statusCode"] == 200


@pytest.mark.unit
class TestTheListComesOnlyFromTheManifest:
    def test_a_list_in_the_run_settings_or_the_payload_is_ignored(self):
        """The metadata (assetMetadata.assetNestedLocations), the input configuration and the Step Functions
        payload all carry a field of the same name; none of them stands in for the manifest's."""
        resp, invoke, failure = _handle(
            "s3://abkt/vams/xidM/edge.mp4", nested=None,
            config_extra={"assetNestedLocations": []}, body_extra={"assetNestedLocations": []})
        _refused(resp, invoke, failure, "could not list")

    def test_a_settings_list_cannot_clear_the_manifest_list(self):
        resp, invoke, failure = _handle(
            "s3://abkt/vams/xidM/inner/edge.mp4",
            config_extra={"assetNestedLocations": []}, body_extra={"assetNestedLocations": []})
        _refused(resp, invoke, failure, "within the run's asset")

    def test_the_manifest_location_reaches_open_pipeline(self):
        resp, invoke, _ = _handle("s3://abkt/vams/xidM/edge.mp4")
        assert resp["statusCode"] == 200
        payload = json.loads(invoke.call_args.kwargs["Payload"].decode("utf-8"))
        assert payload["inputManifestS3Location"] == refactor.TestVamsExecuteCosmos3Pipeline()._body()[
            "inputManifestS3Location"]
        assert "assetNestedLocations" not in payload
