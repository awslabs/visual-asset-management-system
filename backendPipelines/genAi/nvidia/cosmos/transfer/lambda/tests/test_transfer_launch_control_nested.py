#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Cosmos Transfer: a control path must be a file of the run's own asset, not of an asset stored inside
its folder.

VAMS writes the stored locations of the assets nested in each input asset's location into the step's
manifest (``assetNestedLocations``). ``vamsExecute`` refuses a control path one of them holds, and every
control path when the manifest does not list them, before ``openPipeline`` is invoked. The list is read
only from the manifest. Reuses the fixtures of ``test_manifest_refactor`` and
``test_cosmos_transfer_bucket_regions`` (same directory; the suite runs alone)."""

import json
import os
import sys
from unittest.mock import MagicMock, patch

import pytest

_LAMBDA_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _LAMBDA_DIR not in sys.path:
    sys.path.insert(0, _LAMBDA_DIR)

import test_manifest_refactor as refactor  # noqa: E402
import test_cosmos_transfer_bucket_regions as regions  # noqa: E402

ROOT = "xidM/"
NESTED = ["xidM/inner/", "xidM/scans/clip.mp4"]
UNSET = object()


def _nested(locations, root=ROOT, bucket="abkt"):
    return [{"bucket": bucket, "assetRootS3Key": root, "locations": locations}]


def _handle(control_path, nested=UNSET, root=ROOT, root_bucket="abkt", config_extra=None, body_extra=None):
    base = refactor.TestVamsExecute()
    mod = base._load()
    manifest = base._manifest()
    manifest["inputFiles"][0]["assetRootS3Key"] = root
    if root_bucket:
        manifest["inputFiles"][0]["assetRootBucket"] = root_bucket
    if nested is UNSET:
        nested = _nested(NESTED, root=root)
    if nested is None:
        manifest.pop("assetNestedLocations", None)
    else:
        manifest["assetNestedLocations"] = nested
    s3 = regions._s3_router(manifest, base._metadata_envelope(control_path=control_path),
                            {"DISABLE_GUARDRAILS": "true", **(config_extra or {})})
    body = base._body()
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
        "inner/edge.mp4", "inner/deeper/edge.mp4", "scans/clip.mp4", "scans/clip.mp4/edge.mp4",
        "scans/clip.mp4.previewFile.mp4", "/inner/edge.mp4",
    ])
    def test_refused_before_the_run_is_opened(self, value):
        _refused(*_handle(value), "not of an asset stored inside its folder")

    @pytest.mark.parametrize("value", ["edge.mp4", "inner2/edge.mp4", "inner", "scans/clip.mp42.mp4"])
    def test_a_file_of_the_run_asset_is_forwarded(self, value):
        resp, invoke, failure = _handle(value)
        assert resp["statusCode"] == 200, resp
        assert json.loads(invoke.call_args.kwargs["Payload"].decode("utf-8"))["controlPath"] == value
        failure.assert_not_called()

    @pytest.mark.parametrize("value", ["other/../inner/edge.mp4", "./inner/edge.mp4", "../xidM2/edge.mp4"])
    def test_path_tricks_around_a_nested_location_are_refused(self, value):
        _refused(*_handle(value), "must name a file in the asset")

    def test_a_single_file_run_asset(self):
        root = "vams/scan.mp4"
        nested = _nested(["vams/scan.mp4/inner/"], root=root)
        resp, _, _ = _handle("controls/edge.mp4", nested=nested, root=root)
        assert resp["statusCode"] == 200
        _refused(*_handle("inner/edge.mp4", nested=nested, root=root), "not of an asset stored inside")

    def test_an_entry_without_a_root_bucket_takes_its_own_bucket(self):
        _refused(*_handle("inner/edge.mp4", root_bucket=""), "not of an asset stored inside")
        resp, _, _ = _handle("edge.mp4", root_bucket="")
        assert resp["statusCode"] == 200


@pytest.mark.unit
class TestWithoutTheListNoControlPathIsAvailable:
    @pytest.mark.parametrize("nested", [None, _nested(None), _nested("xidM/inner/"), _nested([None]), {}])
    def test_refused(self, nested):
        _refused(*_handle("edge.mp4", nested=nested), "could not list")

    def test_a_run_with_no_control_path_does_not_need_the_list(self):
        resp, invoke, _ = _handle("", nested=None)
        assert resp["statusCode"] == 200
        invoke.assert_called_once()


@pytest.mark.unit
class TestTheListComesOnlyFromTheManifest:
    def test_a_list_in_the_run_settings_or_the_payload_is_ignored(self):
        _refused(*_handle("edge.mp4", nested=None, config_extra={"assetNestedLocations": []},
                          body_extra={"assetNestedLocations": []}), "could not list")
        _refused(*_handle("inner/edge.mp4", config_extra={"assetNestedLocations": []},
                          body_extra={"assetNestedLocations": []}), "not of an asset stored inside")

    def test_the_manifest_location_reaches_open_pipeline(self):
        resp, invoke, _ = _handle("edge.mp4")
        payload = json.loads(invoke.call_args.kwargs["Payload"].decode("utf-8"))
        assert payload["inputManifestS3Location"] == refactor.TestVamsExecute()._body()["inputManifestS3Location"]
        assert "assetNestedLocations" not in payload

    def test_construct_pipeline_puts_the_manifest_location_on_the_definition(self):
        construct = regions.TestConstructPipelineMapsBucketsToRegions()
        definition = construct._definition(construct._event(inputManifestS3Location="s3://abkt/m.json"))
        assert definition["inputManifestS3Location"] == "s3://abkt/m.json"
