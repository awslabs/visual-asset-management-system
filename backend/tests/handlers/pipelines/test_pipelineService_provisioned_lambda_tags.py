# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A Lambda function VAMS creates for a pipeline carries its pipeline in its tags (#1685).

No stack owns such a function, and archiving the pipeline keeps it (a re-create reuses it). Without tags an
administrator could not tell which functions VAMS made, for which pipeline, after the pipeline was archived or
the deployment removed. The function is created with `VAMS:pipelineId`, `VAMS:databaseId`, `VAMS:createdBy`
and, when the deployment names it, `VAMS:stack`; the v2.6 to v2.7 migration report lists every such function.
"""

from unittest.mock import MagicMock, patch

import pytest

import backend.backend.handlers.pipelines.pipelineService as ps

PROVISIONING = dict(
    lambda_role_to_attach="arn:aws:iam::1:role/r",
    lambda_pipeline_sample_function_bucket="artefacts",
    lambda_pipeline_sample_function_key="sample.zip",
    lambda_python_version="python3.12",
    subnet_ids=[], security_group_ids=[],
)


def _provision(stack="vams-core-t1-us-east-1", pipeline_id="my-pipe", database_id="db1"):
    client = MagicMock()
    with patch.multiple(ps, lambda_client=client, vams_stack_name=stack, **PROVISIONING):
        config = ps._provision_lambda_for_pipeline({"executionType": "Lambda"}, pipeline_id, database_id)
    return client, config


@pytest.mark.unit
class TestProvisionedFunctionTags:
    def test_the_function_is_created_with_its_pipeline_tags(self):
        client, config = _provision()
        tags = client.create_function.call_args.kwargs["Tags"]
        assert tags == {"VAMS:pipelineId": "my-pipe", "VAMS:databaseId": "db1",
                        "VAMS:createdBy": "VAMS pipeline", "VAMS:stack": "vams-core-t1-us-east-1"}
        assert config["lambda"]["isProvided"] is False

    def test_no_stack_tag_when_the_deployment_names_none(self):
        client, _ = _provision(stack="")
        assert "VAMS:stack" not in client.create_function.call_args.kwargs["Tags"]

    def test_a_value_a_tag_refuses_is_cleaned(self):
        assert ps._tag_value("db#1!") == "db1"
        assert len(ps._tag_value("x" * 300)) == 256

    def test_a_referenced_function_is_neither_created_nor_tagged(self):
        client = MagicMock()
        with patch.multiple(ps, lambda_client=client, **PROVISIONING):
            ps._provision_lambda_for_pipeline(
                {"executionType": "Lambda", "lambda": {"resourceId": "customer-fn"}}, "p", "db1")
        client.create_function.assert_not_called()
