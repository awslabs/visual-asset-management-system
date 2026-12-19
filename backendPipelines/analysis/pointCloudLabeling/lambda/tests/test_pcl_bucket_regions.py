#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The asset buckets' Regions travel from the manifest to the Batch container.

vamsExecute resolves inputBucketRegion / outputBucketRegion and passes them to openPipeline, which forwards
them in the state-machine input; constructPipeline turns them into the definition's bucketRegions map
(bucket name -> Region, deployment-Region buckets left out). The input's HeadObject size check is sent
through the client for the input bucket's Region."""

import json
import os
import sys

from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pcl_test_support as support  # noqa: E402

REGION = "eu-west-1"


@pytest.mark.unit
class TestVamsExecuteResolvesBucketRegions:
    def test_the_payload_carries_the_manifest_regions(self):
        mod = support.load("vamsExecutePointCloudLabelingPipeline.py")
        manifest = support.manifest(bucketRegion=REGION)
        manifest["outputs"]["bucketRegion"] = REGION
        _, invoke, _, _ = support.run_vams_execute(mod, manifest_doc=manifest)
        payload = support.invoked_payload(invoke)
        assert (payload["inputBucketRegion"], payload["outputBucketRegion"]) == (REGION, REGION)

    def test_a_manifest_without_regions_sends_empty_regions(self):
        mod = support.load("vamsExecutePointCloudLabelingPipeline.py")
        _, invoke, _, _ = support.run_vams_execute(mod)
        payload = support.invoked_payload(invoke)
        assert (payload["inputBucketRegion"], payload["outputBucketRegion"]) == ("", "")

    def test_the_size_check_uses_the_client_for_the_input_region(self):
        mod = support.load("vamsExecutePointCloudLabelingPipeline.py")
        factory = MagicMock(return_value=support.head_client())
        with patch.object(mod.manifestHelper, "s3_client_for_region", factory):
            mod.check_input_size("abkt", "xidM/a.laz", "", REGION, 10 ** 12)
        factory.assert_called_once_with(REGION)


@pytest.mark.unit
class TestOpenPipelineForwardsBucketRegions:
    def test_the_state_machine_input_carries_the_regions(self):
        mod = support.load("openPipeline.py")
        event = support.open_event(inputBucketRegion=REGION, outputBucketRegion="us-west-2")
        _, start, _, _ = support.run_open_pipeline(mod, event)
        sfn_input = json.loads(start.call_args.kwargs["input"])
        assert (sfn_input["inputBucketRegion"], sfn_input["outputBucketRegion"]) == (REGION, "us-west-2")

    def test_an_event_from_an_older_lambda_forwards_empty_regions(self):
        mod = support.load("openPipeline.py")
        _, start, _, _ = support.run_open_pipeline(mod, support.open_event())
        sfn_input = json.loads(start.call_args.kwargs["input"])
        assert (sfn_input["inputBucketRegion"], sfn_input["outputBucketRegion"]) == ("", "")


@pytest.mark.unit
class TestConstructPipelineMapsBucketsToRegions:
    def _regions(self, **overrides):
        mod = support.load("constructPipeline.py")
        _, definition, _ = support.run_construct(mod, support.construct_event(**overrides))
        return definition["bucketRegions"]

    def test_each_asset_bucket_maps_to_its_region(self):
        assert self._regions(inputBucketRegion=REGION, outputBucketRegion="us-west-2") == {
            "in-bkt": REGION, "out-bkt": "us-west-2"}

    def test_deployment_region_buckets_and_the_auxiliary_bucket_are_left_out(self):
        assert self._regions(inputBucketRegion="", outputBucketRegion="us-west-2") == {"out-bkt": "us-west-2"}
        assert self._regions() == {}

    def test_one_bucket_for_input_and_output_maps_once(self):
        regions = self._regions(outputS3AssetFilesPath="s3://in-bkt/pipelines/p1/J/output/E1/files/",
                                inputBucketRegion=REGION, outputBucketRegion=REGION)
        assert regions == {"in-bkt": REGION}
