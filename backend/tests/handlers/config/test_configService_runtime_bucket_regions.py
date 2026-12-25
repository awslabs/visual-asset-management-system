# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""GET /secure-config answers the Regions a bucket registered at run time may be in (#1735), so the
Bucket Management wizard offers them as a list: the deployment Region first, then
app.assetBuckets.runtimeRegistration.regions, each once; none with run-time registration off. The bucket
routes still refuse any other Region (`bucketService._allowed_regions`)."""

import json
from unittest.mock import MagicMock, patch

import pytest

from backend.backend.handlers.config import configService


def _secure_config(environment):
    paginator = MagicMock()
    paginator.paginate.return_value.build_full_result.return_value = {"Items": []}
    dynamodb_client = MagicMock(**{"get_paginator.return_value": paginator})
    enforcer = MagicMock(**{"enforceAPI.return_value": True})
    event = {"requestContext": {"http": {"method": "GET", "path": "/secure-config"}},
             "queryStringParameters": {}, "headers": {"authorization": "Bearer test-token"}}
    unset = {"AWS_REGION": "", "RUNTIME_BUCKET_REGISTRATION_ENABLED": "", "RUNTIME_BUCKET_REGIONS": ""}
    with patch.dict("os.environ", {**unset, **environment}), \
            patch.object(configService, "dynamodb_client", dynamodb_client), \
            patch.object(configService, "CasbinEnforcer", return_value=enforcer), \
            patch.object(configService, "request_to_claims", return_value={"tokens": ["u"], "roles": []}), \
            patch.object(configService, "location_service_api_key_arn_ssm_param", None), \
            patch.object(configService, "web_deployed_url_ssm_param", None):
        response = configService.lambda_handler(event, MagicMock())
    assert response["statusCode"] == 200
    return json.loads(response["body"])


@pytest.mark.unit
class TestRuntimeBucketRegions:
    def test_the_deployment_region_first_then_the_configured_ones_each_once(self):
        body = _secure_config({"AWS_REGION": "us-east-1", "RUNTIME_BUCKET_REGISTRATION_ENABLED": "true",
                               "RUNTIME_BUCKET_REGIONS": "eu-west-1, us-east-1,ap-southeast-2"})
        assert body["runtimeBucketRegions"] == ["us-east-1", "eu-west-1", "ap-southeast-2"]

    def test_only_the_deployment_region_when_no_other_is_configured(self):
        body = _secure_config({"AWS_REGION": "us-gov-west-1", "RUNTIME_BUCKET_REGISTRATION_ENABLED": "true"})
        assert body["runtimeBucketRegions"] == ["us-gov-west-1"]

    def test_none_with_run_time_registration_off(self):
        body = _secure_config({"AWS_REGION": "us-east-1", "RUNTIME_BUCKET_REGIONS": "eu-west-1"})
        assert body["runtimeBucketRegions"] == []
        # Control: the other fields are answered as before.
        assert body["webDeployedUrl"] == "" and body["featuresEnabled"] == ""
