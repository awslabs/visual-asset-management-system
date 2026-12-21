# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Execute warns about a pipelineExecutionParameters key that names no pipeline of the workflow (#2667).

Parameters are read only by the id of each of the workflow's pipelines, so a mistyped key, or the
workflow id used where the pipeline id belongs, was dropped with no sign. The run still starts; the
response `warnings` name each such key. A key that matches a pipeline gives no such warning.
"""

import json

import pytest

from backend.tests.handlers.workflows import test_executeWorkflow as t
from backend.tests.handlers.workflows.test_executeWorkflow_bucket_tags_folders import BODY, _execute

ewv2 = t.ewv2


def _message(key):
    return (f"pipelineExecutionParameters names '{key}', which is not a pipeline of this workflow; "
            "its parameters were not used.")


@pytest.mark.unit
class TestUnusedPipelineParameterHelper:
    RECORDS = [{"databaseId": "db1", "pipelineId": "pipe1"}, {"databaseId": "db2", "pipelineId": "pipe2"}]

    def test_one_warning_per_key_that_names_no_pipeline_in_request_order(self):
        params = {"wf1": {"templateId": "a"}, "pipe1": {"templateId": "b"}, "pipe-1": {}}
        assert ewv2._unused_pipeline_parameter_warnings(self.RECORDS, params) == [
            _message("wf1"), _message("pipe-1")]

    def test_keys_that_name_the_workflows_pipelines_give_no_warning(self):
        assert ewv2._unused_pipeline_parameter_warnings(
            self.RECORDS, {"pipe1": {}, "pipe2": {"templateId": "t"}}) == []

    def test_no_parameters_give_no_warning(self):
        assert ewv2._unused_pipeline_parameter_warnings(self.RECORDS, {}) == []
        assert ewv2._unused_pipeline_parameter_warnings(self.RECORDS, None) == []


@pytest.mark.unit
class TestUnusedPipelineParameterLaunch:
    def test_a_key_that_names_no_pipeline_warns_and_the_run_starts(self):
        body = dict(BODY, pipelineExecutionParameters={"wf1": {"templateId": "tpl"}})
        response, sfn = _execute(body)
        assert response["statusCode"] == 200, response["body"]
        sfn.start_execution.assert_called_once()
        assert json.loads(response["body"])["message"]["warnings"] == [_message("wf1")]

    def test_a_key_that_names_the_pipeline_gives_no_such_warning(self):
        body = dict(BODY, pipelineExecutionParameters={"pipe1": {}})
        response, _sfn = _execute(body)
        assert response["statusCode"] == 200, response["body"]
        assert not json.loads(response["body"])["message"]["warnings"]
