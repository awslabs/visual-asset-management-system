# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""GET /buckets/{bucketId}/accessPolicy and the register answer's accessPolicy (#1735).

What each test pins:
- a caller with `bucket` PUT on a run-time registration gets the generated bucket policy, key-policy statements,
  EventBridge step and CORS rule, and the read is audited as bucketAccessPolicyGet;
- Tier 1 refused: 403; readable without PUT: 403 (a role that only reads registrations, such as the shipped
  database-admin template's, does not get the policy text); unreadable, missing or malformed: one 404; a row of
  the deployment configuration: 400; every refusal is the fixed text and nothing of the policy;
- a deployment value no policy may hold: 500 with the generic answer;
- the register answer carries the same accessPolicy, and None when it cannot be generated;
- the route is a RUNTIMEBUCKETS route with its audit action.
"""

import json
import os
from unittest.mock import MagicMock, patch

import pytest

from backend.backend.common import bucketAccessPolicy as bap
from backend.backend.common.apiRoutes import API_BUCKET_ACCESS_POLICY, BUCKET_ROUTES
from backend.backend.common.addonFeatures import CORE_FEATURE_RUNTIME_BUCKETS
from backend.backend.common.auditActions import audit_spec_for_route
from backend.backend.handlers.buckets import bucketService as service
from backend.tests.handlers.buckets._world import (
    DEPLOYMENT_ACCOUNT, RuleEnforcer, allow_all, bucket_row, event, world)

RUNTIME_ID = "22222222-2222-4222-8222-222222222222"
STATIC_ID = "11111111-1111-4111-8111-111111111111"
MISSING_ID = "44444444-4444-4444-8444-444444444444"
KMS_KEY = f"arn:aws:kms:us-east-1:{DEPLOYMENT_ACCOUNT}:key/0e2c1b3a-1d2e-4f5a-8b9c-0123456789ab"
STACK = "vams-core-example-us-east-1"
WEB_ORIGIN = "https://web.example.com"
CONTEXT = {"partition": "aws", "accountId": DEPLOYMENT_ACCOUNT, "stackName": STACK,
           "validationRoleArn": f"arn:aws:iam::{DEPLOYMENT_ACCOUNT}:role/vams-validation",
           "rulesRoleArn": f"arn:aws:iam::{DEPLOYMENT_ACCOUNT}:role/vams-rules", "roleNamePrefix": "",
           "precreatedRoles": False, "presignedAllowedIpRanges": [], "presignedAllowedVpceIds": []}
PATH = f"/buckets/{RUNTIME_ID}/accessPolicy"


def _context(context=None):
    return [patch.dict(os.environ, {bap.ENV_ACCESS_POLICY_CONTEXT: json.dumps(context or CONTEXT)}),
            patch.object(service, "_web_origin", lambda: WEB_ORIGIN)]


def _runtime(doubles, **attributes):
    row = bucket_row(RUNTIME_ID, "team-data", "projects/", source="runtime", status="pending",
                     bucketRegion="us-east-1", defaultSyncDatabaseId="team-db", bucketAccountId=DEPLOYMENT_ACCOUNT,
                     assetLayout="{databaseId}/{assetId}", **attributes)
    doubles["s3AssetBucketsStorage"].put_item(Item=row)
    return row


def _in_world(enforcer, body):
    patches = _context()
    for active in patches:
        active.start()
    try:
        with world(service, enforcer) as (call, doubles, audit):
            return body(call, doubles, audit)
    finally:
        for active in reversed(patches):
            active.stop()


@pytest.mark.unit
class TestAccessPolicyRoute:
    def test_a_caller_who_may_change_the_registration_gets_the_generated_access(self):
        def body(call, doubles, audit):
            row = _runtime(doubles, bucketKmsKeyArn=KMS_KEY)
            status, answer = call(event("GET", PATH, RUNTIME_ID))
            return row, status, answer, audit
        row, status, answer, audit = _in_world(RuleEnforcer(allow_all()), body)
        expected = bap.generate_access_policy(row, bap.deployment_from_environment(
            {bap.ENV_ACCESS_POLICY_CONTEXT: json.dumps(CONTEXT)}, WEB_ORIGIN))
        assert status == 200
        assert answer == expected
        assert answer["bucketPolicy"]["Statement"][1]["Resource"] == "arn:aws:s3:::team-data"
        assert len(answer["keyPolicyStatements"]) == 2
        assert answer["cors"]["corsRule"]["AllowedOrigins"] == [WEB_ORIGIN]
        assert audit.call_args.args[1] == "bucketAccessPolicyGet"
        assert audit.call_args.kwargs["entity_id"] == RUNTIME_ID

    def test_tier1_refusal_answers_403(self):
        def body(call, doubles, audit):
            _runtime(doubles)
            return call(event("GET", PATH, RUNTIME_ID)), audit
        (status, answer), audit = _in_world(RuleEnforcer(allow_all(), api=False), body)
        assert status == 403 and "bucketPolicy" not in answer
        assert not audit.called

    def test_a_caller_who_may_only_read_the_registration_is_refused(self):
        rules = allow_all()
        rules[("bucket", "PUT")] = lambda obj: False
        enforcer = RuleEnforcer(rules)

        def body(call, doubles, audit):
            _runtime(doubles)
            return call(event("GET", PATH, RUNTIME_ID)), audit
        (status, answer), audit = _in_world(enforcer, body)
        assert status == 403 and "bucketPolicy" not in json.dumps(answer)
        assert [(d[0], d[1]) for d in enforcer.denials()] == [("bucket", "PUT")]
        assert not audit.called

    def test_unreadable_missing_and_malformed_answer_one_404(self):
        rules = allow_all()
        rules[("bucket", "GET")] = lambda obj: obj["bucketId"] != RUNTIME_ID
        enforcer = RuleEnforcer(rules)

        def body(call, doubles, audit):
            _runtime(doubles)
            return [call(event("GET", PATH, RUNTIME_ID)),
                    call(event("GET", f"/buckets/{MISSING_ID}/accessPolicy", MISSING_ID)),
                    call(event("GET", "/buckets/not-a-uuid/accessPolicy", "not-a-uuid"))]
        answers = _in_world(enforcer, body)
        assert answers == [(404, {"message": service.MSG_NOT_FOUND})] * 3

    def test_a_configuration_row_answers_400(self):
        def body(call, doubles, audit):
            doubles["s3AssetBucketsStorage"].put_item(Item=bucket_row(STATIC_ID, "team-data", "/"))
            return call(event("GET", f"/buckets/{STATIC_ID}/accessPolicy", STATIC_ID))
        assert _in_world(RuleEnforcer(allow_all()), body) == (400, {"message": service.MSG_STATIC})

    def test_a_deployment_value_no_policy_may_hold_answers_500_with_the_generic_text(self):
        patches = _context({**CONTEXT, "stackName": "bad*name"})
        for active in patches:
            active.start()
        try:
            with world(service, RuleEnforcer(allow_all())) as (_call, doubles, audit):
                _runtime(doubles)
                response = service.lambda_handler(event("GET", PATH, RUNTIME_ID), MagicMock())
        finally:
            for active in reversed(patches):
                active.stop()
        assert response["statusCode"] == 500
        assert "bad*name" not in response["body"] and "Statement" not in response["body"]
        assert not audit.called


@pytest.mark.unit
class TestRegisterAnswer:
    REGISTER = {"bucketName": "team-data", "baseAssetsPrefix": "projects/", "bucketRegion": "us-east-1",
                "defaultSyncDatabaseId": "team-db"}

    def test_the_register_answer_carries_the_generated_access(self):
        def body(call, doubles, audit):
            doubles["databaseStorage"].put_item(Item={"databaseId": "team-db", "description": "db"})
            return call(event("POST", "/buckets/register", body=self.REGISTER))
        status, answer = _in_world(RuleEnforcer(allow_all()), body)
        assert status == 201
        policy = answer["accessPolicy"]
        assert policy["bucketId"] == answer["bucket"]["bucketId"]
        assert policy["baseAssetsPrefix"] == "projects/"
        assert any(s["Sid"].startswith("VamsWriteObjects") for s in policy["bucketPolicy"]["Statement"])
        assert any("accessPolicy" in step for step in answer["nextSteps"])

    def test_without_the_deployment_values_the_answer_names_the_route_instead(self):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, _audit):
            doubles["databaseStorage"].put_item(Item={"databaseId": "team-db", "description": "db"})
            with patch.dict(os.environ, {bap.ENV_ACCESS_POLICY_CONTEXT: ""}), \
                    patch.object(service, "_web_origin", lambda: None):
                status, answer = call(event("POST", "/buckets/register", body=self.REGISTER))
        assert status == 201 and answer["accessPolicy"] is None
        assert any("/buckets/{bucketId}/accessPolicy" in step for step in answer["nextSteps"])


@pytest.mark.unit
def test_the_route_is_a_runtime_buckets_route_with_its_audit_action():
    assert API_BUCKET_ACCESS_POLICY in BUCKET_ROUTES
    assert API_BUCKET_ACCESS_POLICY.addon_feature == CORE_FEATURE_RUNTIME_BUCKETS
    assert API_BUCKET_ACCESS_POLICY.methods == ("GET",)
    assert audit_spec_for_route(API_BUCKET_ACCESS_POLICY.path, "GET").action == "bucketAccessPolicyGet"
