#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""A control video path is read only within the run's asset, and it is checked where the run starts.

``COSMOS3_CONTROL_PATH`` entries are ``s3://bucket/key`` URIs. ``vamsExecute`` accepts an entry only
when it names the bucket and a key under the asset root of manifest entry 0 (``assetRootBucket`` and
``assetRootS3Key``), and fails the run before ``openPipeline`` is invoked otherwise, so no GPU job is
scheduled. A run whose entry names no asset root has no control path available. Reuses the fixtures of
``test_manifest_refactor`` (same directory)."""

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


def _handle(control_path, root=ROOT, bucket="abkt", task_mode="transfer", variant="nano"):
    base = refactor.TestVamsExecuteCosmos3Pipeline()
    mod = base._load()
    manifest = base._manifest()
    entry = manifest["inputFiles"][0]
    entry["assetRootS3Key"] = root
    if bucket:
        entry["assetRootBucket"] = bucket
    envelope = {"schemaVersion": 1, "metadata": {"VAMS": {"assetMetadata": {
        "COSMOS3_CONTROL_PATH": control_path}, "fileMetadata": {}}}}
    config = {"MODEL_VARIANT": variant, "TASK_MODE": task_mode}
    s3 = base._s3_reader(manifest, envelope, config)
    body = base._body()
    body.pop("inputParameters", None)
    body.pop("inputMetadata", None)
    invoke = MagicMock(return_value={"StatusCode": 200})
    failure = MagicMock()
    with patch.object(mod, "s3_client", s3), patch.object(mod.lambda_client, "invoke", invoke), \
            patch.object(mod.sfn_client, "send_task_failure", failure):
        resp = mod.lambda_handler({"body": json.dumps(body)}, MagicMock())
    return resp, invoke, failure


@pytest.mark.unit
class TestControlPathIsCheckedWhereTheRunStarts:
    @pytest.mark.parametrize("value", [
        "s3://abkt/vams/xidM/controls/edge.mp4",
        "s3://abkt/vams/xidM/a/b/c.mp4",
        ",s3://abkt/vams/xidM/controls/blur.mp4",
        "",
    ])
    def test_a_path_in_the_asset_is_forwarded(self, value):
        resp, invoke, failure = _handle(value)
        assert resp["statusCode"] == 200, resp
        assert json.loads(invoke.call_args.kwargs["Payload"].decode("utf-8"))["cosmosControlPath"] == value
        failure.assert_not_called()

    @pytest.mark.parametrize("value", [
        "s3://abkt/vams/xidOTHER/edge.mp4",
        "s3://abkt/vams/xidM2/edge.mp4",
        "s3://abkt/vams/xidM/",
        "s3://abkt/vams/xidM/../xidOTHER/edge.mp4",
        "s3://abkt/vams/xidM/%2e%2e/xidOTHER/edge.mp4",
        "s3://abkt/vams/xidM/%2E%2E/xidOTHER/edge.mp4",
        "s3://abkt/vams/xidM%2fedge.mp4",
        "s3://abkt/vams/xidM/./edge.mp4",
        "s3://abkt/vams//xidM/edge.mp4",
        "s3://abkt/vams/xidM/edge.mp4?versionId=1",
        "s3://abkt/vams/xidm/edge.mp4",
        "s3://ABKT/vams/xidM/edge.mp4",
        "s3://other-bkt/vams/xidM/edge.mp4",
        "vams/xidM/edge.mp4",
        "s3://abkt/vams/xidM/edge\x07.mp4",
        "s3://abkt/vams/xidM/ok.mp4,s3://abkt/vams/xidOTHER/edge.mp4",
    ])
    def test_any_other_value_fails_the_run_before_it_is_opened(self, value):
        resp, invoke, failure = _handle(value)
        assert resp["statusCode"] == 500
        invoke.assert_not_called()
        failure.assert_called_once()
        assert "within the run's asset" in failure.call_args.kwargs["cause"]

    @pytest.mark.parametrize("root,bucket", [("", "abkt"), ("/", "abkt"), (ROOT, ""), ("vams/../", "abkt")])
    def test_a_run_whose_entry_names_no_asset_root_has_no_control_path(self, root, bucket):
        resp, invoke, failure = _handle("s3://abkt/vams/xidM/controls/edge.mp4", root=root, bucket=bucket)
        assert resp["statusCode"] == 500
        invoke.assert_not_called()
        assert "no asset root" in failure.call_args.kwargs["cause"]

    def test_a_run_with_no_control_path_needs_no_asset_root(self):
        resp, invoke, _ = _handle("", root="")
        assert resp["statusCode"] == 200
        invoke.assert_called_once()

    def test_a_mode_other_than_transfer_is_unaffected(self):
        resp, invoke, _ = _handle("s3://other-bkt/x.mp4", task_mode="text2video")
        assert resp["statusCode"] == 200
        invoke.assert_called_once()


def _container_entrypoint():
    import importlib.util
    container_dir = os.path.normpath(os.path.join(_LAMBDA_DIR, "..", "container"))
    saved = {n: sys.modules.get(n) for n in ("inference", "model_manager", "manifest_io")}
    sys.path.insert(0, container_dir)
    try:
        for n in saved:
            sys.modules.pop(n, None)
        spec = importlib.util.spec_from_file_location(
            "cosmos3_container_agreement", os.path.join(container_dir, "__main__.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(container_dir)
        for n, prev in saved.items():
            if prev is None:
                sys.modules.pop(n, None)
            else:
                sys.modules[n] = prev
    return module


AGREEMENT_ROOT_KEY = "base/asset1/"
AGREEMENT_VALUES = [
    "s3://abkt/base/asset1/controls/edge.mp4",
    "s3://abkt/base/asset1/a/b.mp4",
    "s3://abkt/base/asset10/edge.mp4",
    "s3://abkt/base/asset1",
    "s3://abkt/base/asset1/",
    "s3://abkt/base/asset1/controls/",
    "s3://abkt/base/asset1//edge.mp4",
    "s3://abkt//base/asset1/edge.mp4",
    "s3://abkt/base//asset1/edge.mp4",
    "s3://abkt/base/Asset1/edge.mp4",
    "s3://ABKT/base/asset1/edge.mp4",
    "s3://abkt2/base/asset1/edge.mp4",
    "s3://abkt./base/asset1/edge.mp4",
    "s3://abkt/base/asset1/../asset2/edge.mp4",
    "s3://abkt/base/asset1/./edge.mp4",
    "s3://abkt/base/asset1/..",
    "s3://abkt/base/asset1/%2e%2e/edge.mp4",
    "s3://abkt/base/asset1/%2E%2E/edge.mp4",
    "s3://abkt/base/asset1%2fedge.mp4",
    "s3://abkt/base/asset1/%5cedge.mp4",
    "s3://abkt/base/asset1/a\\b.mp4",
    "s3://abkt/base/asset1/edge.mp4?x=1",
    "s3://abkt/base/asset1/edge.mp4#f",
    "s3://abkt/base/asset1/edge\x07.mp4",
    "S3://abkt/base/asset1/edge.mp4",
    "https://abkt/base/asset1/edge.mp4",
    "s3://abkt",
    "s3://abkt/",
    "s3://",
]


@pytest.mark.unit
class TestLaunchCheckAgreesWithTheContainer:
    @pytest.mark.parametrize("value", AGREEMENT_VALUES)
    def test_both_accept_or_both_refuse(self, value):
        base = refactor.TestVamsExecuteCosmos3Pipeline()
        mod = base._load()
        container = _container_entrypoint()
        launch_ok = mod.control_path_root_error(value, "abkt", AGREEMENT_ROOT_KEY, []) is None
        try:
            container.validate_control_s3_uri(
                value, {"abkt", "abkt2", "ABKT", "abkt."}, root_bucket="abkt", root_key=AGREEMENT_ROOT_KEY,
                nested_locations=[])
            container_ok = True
        except ValueError:
            container_ok = False
        assert launch_ok == container_ok, value

    @pytest.mark.parametrize("root", ["", "/", "base/../", "base//asset1/", "base/asset1/..", "./", "../"])
    def test_both_refuse_a_root_that_is_not_a_plain_folder(self, root):
        base = refactor.TestVamsExecuteCosmos3Pipeline()
        mod = base._load()
        container = _container_entrypoint()
        assert mod.control_path_root_error("s3://abkt/base/asset1/e.mp4", "abkt", root) is not None
        croot_bucket, croot_key = container.control_root(
            {"inputAssetRootBucket": "abkt", "inputAssetRootS3Key": root})
        assert croot_key is None

    def test_a_path_ending_in_a_slash_is_refused_at_launch(self):
        resp, invoke, failure = _handle("s3://abkt/vams/xidM/controls/")
        assert resp["statusCode"] == 500
        invoke.assert_not_called()
