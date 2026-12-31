# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A workflow's `systemConfig.launchRate`: accepted on create and update, refused when malformed, and
absent by default."""

import pytest
from aws_lambda_powertools.utilities.parser import parse
from pydantic import ValidationError

from models.workflows import CreateWorkflowRequestModel, UpdateWorkflowRequestModel
from common.workflows.workflowRecords import build_workflow_system_config


def _create(system_config):
    return parse({
        "databaseId": "db1", "workflowName": "W",
        "specifiedPipelines": [{"pipelineDatabaseId": "GLOBAL", "pipelineId": "pipe1"}],
        "systemConfig": system_config}, model=CreateWorkflowRequestModel)


@pytest.mark.unit
class TestLaunchRateModel:
    def test_a_workflow_without_the_block_is_what_it_was(self):
        assert "launchRate" not in _create({}).systemConfig
        assert "launchRate" not in build_workflow_system_config()

    def test_both_limits_are_accepted_and_stored_as_sent(self):
        block = {"perAssetPerMinute": 10, "perWorkflowPerMinute": 120}
        assert _create({"launchRate": block}).systemConfig["launchRate"] == block

    def test_update_accepts_and_refuses_the_same_values(self):
        body = {"systemConfig": {"launchRate": {"perAssetPerMinute": 3}}}
        assert parse(body, model=UpdateWorkflowRequestModel).systemConfig["launchRate"] == {"perAssetPerMinute": 3}
        with pytest.raises(ValidationError):
            parse({"systemConfig": {"launchRate": {"perAssetPerMinute": -3}}}, model=UpdateWorkflowRequestModel)

    @pytest.mark.parametrize("block", ["fast", {"perAssetPerMinute": "5"}, {"perAssetPerMinute": 6001},
                                       {"burst": 1}, {"perWorkflowPerMinute": 1.5}])
    def test_a_malformed_block_is_refused(self, block):
        with pytest.raises(ValidationError):
            _create({"launchRate": block})


@pytest.mark.unit
class TestPipelinesRefuseTheKey:
    def test_a_pipeline_system_config_does_not_accept_launch_rate(self):
        from models.pipelines import validate_system_config_keys
        with pytest.raises(ValueError):
            validate_system_config_keys({"launchRate": {"perAssetPerMinute": 3}})
        validate_system_config_keys({"launchRate": {}}, extra_keys=("launchRate",))
