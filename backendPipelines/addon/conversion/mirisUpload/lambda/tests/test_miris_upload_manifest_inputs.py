#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0
"""vamsExecuteMirisUpload takes the asset's name, whether it may be distributed and the assets nested in
it from the step's manifest (`inputAssets`, `assetNestedLocations`), which VAMS writes when the step
starts, and reads no VAMS table.

Every DynamoDB resource or client the module asks boto3 for is recorded, and any call on one fails the
test, so a table read anywhere in the launch shows up here.
"""
import importlib
import io
import json
import os
from unittest.mock import MagicMock, patch

import pytest

from miris_upload_fakes import input_asset, patch_inputs, run_manifest

pytestmark = pytest.mark.unit

os.environ.setdefault("AWS_REGION", "us-east-1")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

FP = "f" * 64
ROOT = "vams/data/a1"
AUX = "s3://vams-aux-bucket/pipelines/miris-upload/exec-aaaa1111/"


class _NoTable:
    """A DynamoDB resource or client: any use fails the test."""

    def __getattr__(self, name):
        raise AssertionError(f"the Miris upload launch used DynamoDB ({name})")


@pytest.fixture
def launch(monkeypatch):
    """(module, the DynamoDB handles it asked boto3 for)."""
    monkeypatch.setenv("OPEN_PIPELINE_FUNCTION_NAME", "open-fn")
    monkeypatch.setenv("MIRIS_UPLOAD_GATE_FUNCTION_NAME", "gate-fn")
    asked = []

    def handle(service, *args, **kwargs):
        if service == "dynamodb":
            asked.append(service)
            return _NoTable()
        return MagicMock()

    import boto3
    with patch.object(boto3, "resource", side_effect=handle), \
         patch.object(boto3, "client", side_effect=handle):
        import vamsExecuteMirisUpload
        module = importlib.reload(vamsExecuteMirisUpload)
    return module, asked


def _resolved():
    return {
        "assetId": "a1",
        "databaseId": "db1",
        "inputS3AssetFilePath": f"s3://b/{ROOT}/model.usd",
        "outputS3AssetFilesPath": f"s3://b/{ROOT}/",
        "outputS3AssetPreviewPath": "",
        "outputS3AssetMetadataPath": "",
        "inputOutputS3AssetAuxiliaryFilesPath": AUX,
        "inputMetadataS3Location": "",
        "inputConfigurationS3Location": "s3://b/cfg.json",
        "orchestrationEventPrefix": "",
        "inputFiles": [{"assetId": "a1", "databaseId": "db1", "bucket": "b",
                        "assetRootS3Key": ROOT, "assetRootBucket": "b"}],
        "manifestUsed": True,
        "inputVersionId": "",
    }


def _gate_proceeds():
    return {"StatusCode": 200, "Payload": MagicMock(read=lambda: json.dumps(
        {"gate": "proceed", "claimFingerprint": FP}).encode())}


def _run(handler, manifest):
    """Run the launch on `manifest`; returns (response, invoke mock, sfn mock, s3 mock)."""
    s3 = MagicMock()
    s3.get_object.side_effect = Exception("NoSuchKey")
    with patch_inputs(handler, _resolved(), manifest), \
         patch.object(handler, "s3_client", s3), \
         patch.object(handler, "sfn_client") as sfn, \
         patch.object(handler, "lambda_client") as lc:
        lc.invoke.side_effect = [_gate_proceeds(), {"StatusCode": 200}]
        response = handler.lambda_handler({"body": json.dumps(
            {"TaskToken": "tok-1", "executingUserName": "SYSTEM_USER"})}, None)
    return response, lc.invoke, sfn, s3


def _gate_body(invoke):
    return json.loads(json.loads(invoke.call_args_list[0].kwargs["Payload"].decode())["body"])


def test_the_launch_reads_no_vams_table(launch):
    handler, asked = launch
    response, invoke, sfn, _ = _run(handler, run_manifest())

    assert asked == []
    assert response["statusCode"] == 200
    sfn.send_task_failure.assert_not_called()
    # The Miris asset is named from the manifest's record.
    assert _gate_body(invoke)["mirisAssetName"] == "Pump Housing"
    assert invoke.call_count == 2


def test_the_launch_source_names_no_table():
    source = open(os.path.join(os.path.dirname(__file__), "..", "vamsExecuteMirisUpload.py"),
                  encoding="utf-8").read()
    for word in ("dynamodb", "TABLE_NAME", "COMPLIANCE_"):
        assert word not in source, word


NOT_DISTRIBUTABLE = "The asset is not distributable, so its files are not sent to Miris."
QUARANTINED = "The asset is quarantined, so its files are not sent to Miris."
STATE_UNKNOWN = ("VAMS could not read the asset's state when the workflow step started, so its files are not "
                 "sent to Miris. Run the upload again.")
_NO_STATE = {"databaseId": "db1", "assetId": "a1", "assetName": None}


@pytest.mark.parametrize("manifest, cause", [
    (run_manifest([input_asset(distributable=False)]), NOT_DISTRIBUTABLE),
    (run_manifest([input_asset(distributable=False, quarantine_blocked=None)]), NOT_DISTRIBUTABLE),
    (run_manifest([input_asset(quarantine_blocked=True)]), QUARANTINED),
    # A value VAMS could not read when the step started names no state the asset may not have.
    (run_manifest([input_asset(distributable=None)]), STATE_UNKNOWN),
    (run_manifest([input_asset(quarantine_blocked=None)]), STATE_UNKNOWN),
    (run_manifest([input_asset(distributable=None, quarantine_blocked=None)]), STATE_UNKNOWN),
    (run_manifest([_NO_STATE]), STATE_UNKNOWN),
    (run_manifest([]), "The asset was not found, so its files are not sent to Miris."),
    (run_manifest([input_asset(asset_id="a2")]), "The asset was not found, so its files are not sent to Miris."),
    ({"assetNestedLocations": []},
     "The workflow manifest does not say whether the asset may be distributed, so its files are not sent to "
     "Miris."),
], ids=["not-distributable", "not-distributable-quarantine-unknown", "quarantined", "distributable-unknown",
        "quarantine-unknown", "both-unknown", "no-state-fields", "no-record", "another-assets-record",
        "no-input-assets"])
def test_an_asset_vams_would_not_serve_fails_before_anything_is_claimed(launch, manifest, cause):
    handler, asked = launch
    response, invoke, sfn, s3 = _run(handler, manifest)

    assert asked == []
    assert response["statusCode"] == 500
    # Refused before the gate: nothing is claimed, nothing reaches the container or Miris.
    invoke.assert_not_called()
    s3.put_object.assert_not_called()
    sfn.send_task_failure.assert_called_once()
    # The whole reason reaches the workflow, within the 256-character cause.
    assert sfn.send_task_failure.call_args.kwargs["cause"] == cause
    assert len(cause) <= 256


def test_the_nested_locations_of_the_asset_root_reach_the_gate_and_the_container(launch):
    handler, asked = launch
    manifest = run_manifest(nested_locations=[
        {"bucket": "b", "assetRootS3Key": ROOT, "locations": [f"{ROOT}/parts/", f"{ROOT}/scan.e57"]},
        # Another root's record is not this asset's.
        {"bucket": "b", "assetRootS3Key": "vams/data/other", "locations": ["vams/data/other/x/"]},
    ])
    written = {}
    s3 = MagicMock()
    s3.get_object.side_effect = Exception("NoSuchKey")
    s3.put_object.side_effect = lambda Bucket, Key, Body, **_: written.update({(Bucket, Key): Body})
    with patch_inputs(handler, _resolved(), manifest), \
         patch.object(handler, "s3_client", s3), \
         patch.object(handler, "sfn_client"), \
         patch.object(handler, "lambda_client") as lc:
        lc.invoke.side_effect = [_gate_proceeds(), {"StatusCode": 200}]
        response = handler.lambda_handler({"body": json.dumps({"TaskToken": "tok-1"})}, None)

    assert asked == []
    assert response["statusCode"] == 200
    uri = _gate_body(lc.invoke)["nestedLocationsS3Uri"]
    assert uri == "s3://vams-aux-bucket/pipelines/miris-upload/nested-locations/exec-aaaa1111.json"
    open_payload = json.loads(lc.invoke.call_args_list[1].kwargs["Payload"].decode())
    assert open_payload["nestedLocationsS3Uri"] == uri
    body = written[("vams-aux-bucket", "pipelines/miris-upload/nested-locations/exec-aaaa1111.json")]
    assert json.load(io.BytesIO(body)) == {"nestedLocations": [f"{ROOT}/parts/", f"{ROOT}/scan.e57"]}


def test_a_root_with_no_record_has_no_nested_asset(launch):
    handler, _ = launch
    response, invoke, _, s3 = _run(handler, run_manifest(nested_locations=[]))

    assert response["statusCode"] == 200
    assert _gate_body(invoke)["nestedLocationsS3Uri"] == ""
    s3.put_object.assert_not_called()


@pytest.mark.parametrize("nested", [
    None,
    [{"bucket": "b", "assetRootS3Key": ROOT, "locations": None}],
    [{"bucket": "b", "assetRootS3Key": ROOT, "locations": "parts/"}],
], ids=["no-field", "locations-unknown", "locations-not-a-list"])
def test_nested_locations_vams_could_not_list_fail_before_anything_is_claimed(launch, nested):
    handler, asked = launch
    manifest = {"inputAssets": [input_asset()]}
    if nested is not None:
        manifest["assetNestedLocations"] = nested
    response, invoke, sfn, _ = _run(handler, manifest)

    assert asked == []
    assert response["statusCode"] == 500
    invoke.assert_not_called()
    assert "could not list the assets stored inside" in sfn.send_task_failure.call_args.kwargs["cause"]
