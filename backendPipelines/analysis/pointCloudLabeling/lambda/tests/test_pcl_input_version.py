#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The input's launch version travels from the manifest to the Batch container.

vamsExecute resolves inputVersionId from the manifest's first input file and reads the size check at it;
openPipeline forwards it in the state-machine input; constructPipeline puts it on the stage's
inputFile.versionId. An event without one reads the current object and writes no versionId field."""

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pcl_test_support as support  # noqa: E402

VERSION = "3HL4kqtJlcpXroDTDmJ.rmSpXd3dIbrHY"


@pytest.mark.unit
class TestVamsExecute:
    @pytest.mark.parametrize("version_id", [VERSION, "null"])
    def test_the_payload_and_the_size_check_carry_the_manifest_version(self, version_id):
        mod = support.load("vamsExecutePointCloudLabelingPipeline.py")
        _, invoke, _, head = support.run_vams_execute(mod, manifest_doc=support.manifest(versionId=version_id))
        assert support.invoked_payload(invoke)["inputVersionId"] == version_id
        assert head.head_object.call_args.kwargs["VersionId"] == version_id

    @pytest.mark.parametrize("version_id", ["", None])
    def test_no_version_sends_an_empty_value_and_no_version_on_the_head(self, version_id):
        mod = support.load("vamsExecutePointCloudLabelingPipeline.py")
        _, invoke, _, head = support.run_vams_execute(mod, manifest_doc=support.manifest(versionId=version_id))
        assert support.invoked_payload(invoke)["inputVersionId"] == ""
        assert "VersionId" not in head.head_object.call_args.kwargs

    def test_a_deleted_version_fails_the_run_naming_the_file_and_version(self):
        from botocore.exceptions import ClientError
        mod = support.load("vamsExecutePointCloudLabelingPipeline.py")
        error = ClientError({"Error": {"Code": "404", "Message": "Not Found"}}, "HeadObject")
        resp, invoke, send_failure, _ = support.run_vams_execute(
            mod, manifest_doc=support.manifest(versionId=VERSION), head=support.head_client(error=error))
        assert resp["statusCode"] == 500
        invoke.assert_not_called()
        cause = send_failure.call_args.kwargs["cause"]
        assert "scan.laz" in cause and VERSION in cause

    def test_any_other_head_error_keeps_its_own_message(self):
        from botocore.exceptions import ClientError
        mod = support.load("vamsExecutePointCloudLabelingPipeline.py")
        error = ClientError({"Error": {"Code": "AccessDenied", "Message": "nope"}}, "HeadObject")
        _, _, send_failure, _ = support.run_vams_execute(mod, head=support.head_client(error=error))
        assert "AccessDenied" in send_failure.call_args.kwargs["cause"]


@pytest.mark.unit
class TestOpenPipeline:
    def test_the_state_machine_input_carries_the_version(self):
        mod = support.load("openPipeline.py")
        _, start, _, _ = support.run_open_pipeline(mod, support.open_event(inputVersionId=VERSION))
        assert json.loads(start.call_args.kwargs["input"])["inputVersionId"] == VERSION

    def test_an_event_from_an_older_lambda_forwards_an_empty_version(self):
        mod = support.load("openPipeline.py")
        _, start, _, _ = support.run_open_pipeline(mod, support.open_event())
        assert json.loads(start.call_args.kwargs["input"])["inputVersionId"] == ""


@pytest.mark.unit
class TestConstructPipeline:
    def test_the_stage_input_carries_the_version(self):
        mod = support.load("constructPipeline.py")
        _, definition, _ = support.run_construct(mod, support.construct_event(inputVersionId=VERSION))
        assert definition["stages"][0]["inputFile"]["versionId"] == VERSION

    def test_an_event_without_one_writes_no_version_field(self):
        mod = support.load("constructPipeline.py")
        _, definition, _ = support.run_construct(mod, support.construct_event())
        assert "versionId" not in definition["stages"][0]["inputFile"]
        _, definition, _ = support.run_construct(mod, support.construct_event(inputVersionId=""))
        assert "versionId" not in definition["stages"][0]["inputFile"]
