#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The run's asset root and step manifest reach the container, and a run that cannot list the assets stored
inside its asset is refused before its GPU job is queued.

The chain is vamsExecute -> openPipeline -> (Step Functions) -> constructPipeline -> container argv. Each
function enumerates the fields it forwards (see test_mode_threading.py), so each hop is pinned on its own.
The container reads the nested locations from the manifest it is pointed at, never from the definition."""

import json
import os
import sys
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from test_base_model_allowlist import TASK_TOKEN, _Harness  # noqa: E402

# openPipeline reads these at import time, so they must exist before it is imported.
os.environ.setdefault("STATE_MACHINE_ARN", "arn:aws:states:us-west-2:1:stateMachine:test")
os.environ.setdefault("ORCHESTRATION_BUS_NAME", "test-bus")
os.environ.setdefault("STATE_MACHINE_LOG_GROUP_NAME", "test-lg")
os.environ.setdefault("STATE_MACHINE_LOG_GROUP_ARN", "arn:aws:logs:us-west-2:1:log-group:test-lg")

MANIFEST_LOCATION = "s3://abkt/pipelines/workflowExecutionInputs/E1/pipeline1/manifest.json"
ROOT_FIELDS = {
    "inputAssetRootBucket": "abkt",
    "inputAssetRootS3Key": "xidM/",
    "inputManifestS3Location": MANIFEST_LOCATION,
}
RECORD = {"bucket": "abkt", "assetRootS3Key": "xidM/", "locations": ["xidM/inner/", "xidM/scans/m.glb"]}


class _Launch(_Harness):
    """The handler with a chosen manifest nested-locations field and input folder."""

    nested = [RECORD]
    input_key = "xidM/asset/"
    drop_field = False

    def _manifest(self):
        manifest = super()._manifest()
        manifest["inputFiles"][0]["key"] = self.input_key
        manifest["inputFiles"][0]["assetRootBucket"] = "abkt"
        if not self.drop_field:
            manifest["assetNestedLocations"] = self.nested
        else:
            manifest.pop("assetNestedLocations", None)
        return manifest

    def launch(self):
        response, invoke, sfn = self.run()
        return response, invoke, sfn


@pytest.mark.unit
class TestVamsExecuteForwardsTheRootAndTheManifest(_Launch):
    def test_the_payload_carries_the_asset_root_and_the_manifest_location(self):
        response, invoke, sfn = self.launch()
        self.assert_launched(response, invoke, sfn)
        payload = json.loads(invoke.call_args.kwargs["Payload"].decode("utf-8"))
        for field, value in ROOT_FIELDS.items():
            assert payload[field] == value

    def test_the_list_itself_is_not_forwarded(self):
        response, invoke, sfn = self.launch()
        payload = json.loads(invoke.call_args.kwargs["Payload"].decode("utf-8"))
        assert "assetNestedLocations" not in payload and "inner" not in json.dumps(payload)


@pytest.mark.unit
class TestTheRunIsRefusedWhenTheNestedAssetsCannotBeListed(_Launch):
    def assert_refused(self):
        response, invoke, sfn = self.launch()
        self.assert_rejected(response, invoke, sfn)
        cause = sfn.send_task_failure.call_args.kwargs["cause"]
        assert len(cause) <= 256
        return cause

    def test_a_manifest_without_the_field(self):
        self.drop_field = True
        assert "could not list the assets stored inside" in self.assert_refused()

    def test_a_record_whose_locations_are_unknown(self):
        self.nested = [{**RECORD, "locations": None}]
        cause = self.assert_refused()
        assert "assetLocationIndex" in cause and "run again" in cause and "2,000" in cause

    def test_the_field_is_not_a_list(self):
        self.nested = "[]"
        self.assert_refused()

    def test_an_input_folder_stored_inside_a_nested_asset(self):
        self.nested = [{**RECORD, "locations": ["xidM/asset/"]}]
        assert "stored inside another asset" in self.assert_refused()

    def test_a_root_with_no_record_has_no_nested_asset_and_launches(self):
        self.nested = []
        response, invoke, sfn = self.launch()
        self.assert_launched(response, invoke, sfn)

    def test_a_root_with_an_empty_list_launches(self):
        self.nested = [{**RECORD, "locations": []}]
        response, invoke, sfn = self.launch()
        self.assert_launched(response, invoke, sfn)

    def test_a_sibling_whose_name_shares_the_input_folders_prefix_does_not_block_it(self):
        self.nested = [{**RECORD, "locations": ["xidM/asset2/", "xidM/asset.txt"]}]
        response, invoke, sfn = self.launch()
        self.assert_launched(response, invoke, sfn)


@pytest.mark.unit
class TestOpenPipelineForwardsTheRootAndTheManifest:
    BASE = {"inputS3AssetPath": "s3://abkt/xidM/", "inputOutputS3AssetAuxiliaryFilesPath": "s3://aux/x/"}

    def _sfn_input(self, event, monkeypatch):
        import openPipeline
        captured = {}

        class _Sfn:
            def start_execution(self, **kwargs):
                captured["input"] = json.loads(kwargs["input"])
                return {"executionArn": "arn:aws:states:::execution:x:y"}

        monkeypatch.setattr(openPipeline, "sfn", _Sfn())
        monkeypatch.setattr(openPipeline, "STATE_MACHINE_ARN", "arn:aws:states:::stateMachine:x")
        monkeypatch.setattr(openPipeline, "emit_orchestration_event", lambda *a, **k: None, raising=False)
        openPipeline.lambda_handler({**self.BASE, **event}, None)
        return captured["input"]

    def test_the_fields_reach_the_state_machine_input(self, monkeypatch):
        sfn_input = self._sfn_input(ROOT_FIELDS, monkeypatch)
        for field, value in ROOT_FIELDS.items():
            assert sfn_input[field] == value

    def test_an_older_caller_without_them_sends_empty_values(self, monkeypatch):
        sfn_input = self._sfn_input({}, monkeypatch)
        assert {field: sfn_input[field] for field in ROOT_FIELDS} == {field: "" for field in ROOT_FIELDS}


@pytest.mark.unit
class TestConstructPipelineForwardsTheRootAndTheManifest:
    def _definition(self, event):
        import constructPipeline
        result = constructPipeline.lambda_handler({"inputS3AssetPath": "s3://abkt/xidM/", **event}, None)
        return json.loads(result["definition"][2])

    def test_the_fields_reach_the_container_definition(self):
        definition = self._definition(ROOT_FIELDS)
        for field, value in ROOT_FIELDS.items():
            assert definition[field] == value

    def test_an_older_event_without_them_sends_empty_values(self):
        definition = self._definition({})
        assert {field: definition[field] for field in ROOT_FIELDS} == {field: "" for field in ROOT_FIELDS}

    def test_a_list_in_the_event_is_not_forwarded(self):
        definition = self._definition({**ROOT_FIELDS, "assetNestedLocations": [RECORD]})
        assert "assetNestedLocations" not in definition
