# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The generated access of a run-time bucket admits the pre-created roles by the tags their plan gives them (#1735).

With app.iamRoleConfig.useCustomVamsStackRoles, VAMS creates no role: `vams-iam-roles plan` copies the tags the synth
lists for each role (`vams:stackname`, `vams:assetBucketsRead`, `vams:assetBucketsWrite`) into the plan, and `apply`
sets them. A bucket registered at run time admits the deployment's roles only through the bucket and key policy that
common/bucketAccessPolicy.py generates, keyed on those tags. This test reads the plan of the tool's golden cell
`commercial-runtime-buckets` (a reduced real synth with app.assetBuckets.runtimeRegistration on, pre-created roles in
discovery mode) and evaluates the principal conditions of every generated Allow statement against each planned role:

- the read statements (list, bucket read, object read, key read) admit exactly the roles the plan tags for reading;
- the write statements (object write, key write) admit exactly the roles the plan tags for writing;
- the bucket settings statements admit exactly the planned validation and rules reconcile roles;
- an untagged role of the account and a tagged role of another account are admitted by none.

So a change to the tag keys or values on either side (the synth's bundle and the tool's plan, or the generator's
conditions) fails here. The live synth side, in every partition, is infra/test/security/iamRoleBundleRuntimeBucketTags.test.ts.
"""

import fnmatch
import json
import re
from pathlib import Path

import pytest

from backend.backend.common import bucketAccessPolicy as bap

GOLDEN_PLAN = (Path(__file__).resolve().parents[3] / "tools" / "VamsIamRoles" / "tests" / "fixtures" / "golden"
               / "commercial-runtime-buckets" / "expected" / "plan.json")
KEY_ID = "0e2c1b3a-1d2e-4f5a-8b9c-0123456789ab"

READ_SIDS = ("VamsList", "VamsBucketRead", "VamsReadObjects", "VamsKeyRead")
WRITE_SIDS = ("VamsWriteObjects", "VamsKeyWrite")
# Condition keys that describe the request, not the caller: any value of them is taken as met here.
REQUEST_KEYS = {"s3:prefix", "kms:ViaService"}


def _plan():
    return json.loads(GOLDEN_PLAN.read_text(encoding="utf-8"))


def _role_arn(plan, name):
    return f"arn:{plan['generatedFrom']['partition']}:iam::{plan['generatedFrom']['account']}:role/{name}"


def _one(plan, suffix):
    found = [r for r in plan["roles"] if r["path"].endswith(suffix)]
    assert len(found) == 1, suffix
    return found[0]


def _principal_value(key, caller):
    if key in ("aws:PrincipalAccount", "kms:CallerAccount"):
        return caller["account"]
    if key == "aws:PrincipalArn":
        return caller["arn"]
    if key.startswith("aws:PrincipalTag/"):
        return caller["tags"].get(key[len("aws:PrincipalTag/"):])
    raise AssertionError(f"condition key {key} is neither a caller key this test evaluates nor a request key")


def _admits(statement, caller):
    """Whether the Allow statement's conditions hold for the caller (a role session of `caller`)."""
    assert statement["Effect"] == "Allow" and statement["Principal"] in ("*", {"AWS": "*"}), statement["Sid"]
    for operator, keys in statement.get("Condition", {}).items():
        for key, expected in keys.items():
            if key in REQUEST_KEYS:
                continue
            actual = _principal_value(key, caller)
            values = expected if isinstance(expected, list) else [expected]
            if operator == "StringEquals":
                ok = actual in values
            elif operator == "ArnLike":
                ok = actual is not None and any(fnmatch.fnmatchcase(actual, v) for v in values)
            else:
                raise AssertionError(f"{statement['Sid']}: operator {operator} on {key} is not one this test evaluates")
            if not ok:
                return False
    return True


@pytest.fixture(scope="module")
def setup():
    plan = _plan()
    validation, rules = _one(plan, "/bucketValidation/ServiceRole"), _one(plan, "/runtimeBucketRules/ServiceRole")
    deployment = bap.AccessPolicyDeployment(
        partition=plan["generatedFrom"]["partition"], account_id=plan["generatedFrom"]["account"],
        # The core stack: what the CDK passes the API as the stack name (the stack that holds the validation role).
        stack_name=validation["path"].split("/", 1)[0],
        validation_role_arn=_role_arn(plan, validation["name"]), rules_role_arn=_role_arn(plan, rules["name"]),
        precreated_roles=True, web_origin="https://web.example.com")
    region = plan["generatedFrom"]["region"]
    row = {"bucketId": "22222222-2222-4222-8222-222222222222", "bucketName": "team-data", "baseAssetsPrefix": "projects/",
           "bucketRegion": region,
           "bucketKmsKeyArn": f"arn:{deployment.partition}:kms:{region}:{deployment.account_id}:key/{KEY_ID}"}
    statements = [s for s in bap.bucket_policy_statements(row, deployment) + bap.key_policy_statements(row, deployment)
                  if s["Effect"] == "Allow"]
    callers = {r["path"]: {"account": deployment.account_id, "arn": _role_arn(plan, r["name"]), "tags": r.get("tags", {})}
               for r in plan["roles"]}
    return plan, deployment, statements, callers, validation, rules


def _admitted(statements, sid, callers):
    found = [s for s in statements if s["Sid"].startswith(sid)]
    assert len(found) == 1, (sid, [s["Sid"] for s in statements])
    return {path for path, caller in callers.items() if _admits(found[0], caller)}


@pytest.mark.unit
class TestPrecreatedRolesGolden:
    def test_control_the_plan_tags_readers_and_writers(self, setup):
        plan, _d, _s, callers, _v, _r = setup
        readers = {p for p, c in callers.items() if c["tags"].get("vams:assetBucketsRead") == "true"}
        writers = {p for p, c in callers.items() if c["tags"].get("vams:assetBucketsWrite") == "true"}
        assert plan["generatedFrom"]["mappedReport"] is False
        assert writers and readers and writers < readers

    def test_every_generated_allow_is_one_this_test_classifies(self, setup):
        _p, _d, statements, _c, _v, _r = setup
        known = READ_SIDS + WRITE_SIDS + ("VamsValidationInspect", "VamsRulesInspect")
        assert sorted(re.sub(r"[0-9a-f]{8}$", "", s["Sid"]) for s in statements) == sorted(known)

    def test_the_read_statements_admit_exactly_the_read_tagged_roles(self, setup):
        _p, _d, statements, callers, _v, _r = setup
        readers = {p for p, c in callers.items() if c["tags"].get("vams:assetBucketsRead") == "true"}
        for sid in READ_SIDS:
            assert _admitted(statements, sid, callers) == readers, sid

    def test_the_write_statements_admit_exactly_the_write_tagged_roles(self, setup):
        _p, _d, statements, callers, _v, _r = setup
        writers = {p for p, c in callers.items() if c["tags"].get("vams:assetBucketsWrite") == "true"}
        for sid in WRITE_SIDS:
            assert _admitted(statements, sid, callers) == writers, sid

    def test_the_bucket_settings_statements_admit_the_planned_validation_and_rules_roles_only(self, setup):
        _p, _d, statements, callers, validation, rules = setup
        assert _admitted(statements, "VamsValidationInspect", callers) == {validation["path"]}
        assert _admitted(statements, "VamsRulesInspect", callers) == {rules["path"]}

    def test_an_untagged_role_and_a_tagged_role_of_another_account_are_admitted_by_none(self, setup):
        _p, deployment, statements, callers, validation, _r = setup
        writer_tags = callers[validation["path"]]["tags"]
        strangers = {
            "untagged": {"account": deployment.account_id, "tags": {},
                         "arn": f"arn:{deployment.partition}:iam::{deployment.account_id}:role/someone"},
            "other account": {"account": "444455556666", "tags": dict(writer_tags),
                              "arn": f"arn:{deployment.partition}:iam::444455556666:role/someone"},
            "other stack": {"account": deployment.account_id,
                            "tags": {**writer_tags, "vams:stackname": "vams-core-other-us-east-1"},
                            "arn": f"arn:{deployment.partition}:iam::{deployment.account_id}:role/someone"},
        }
        for label, caller in strangers.items():
            assert [s["Sid"] for s in statements if _admits(s, caller)] == [], label
