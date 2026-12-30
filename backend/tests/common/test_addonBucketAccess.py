# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The add-on lane of the generated run-time bucket access (common/addonBucketAccess.py, #3315).

What each class pins:
- TestNoContribution: a deployment with no contribution generates the same statements as before the lane.
- TestContribution: statement shapes (resource per registration prefix, tag values, ACL condition only on
  PutObject, the delete of versions and the abort in statements of their own), Sids with the Vams prefix,
  the key statements shared per key, partitions, the role name prefix.
- TestRefused: values no policy may hold (wildcard-only suffixes, core tag keys, unknown actions, the ACL
  condition on an action without the key).
- TestValidationWarning: validation check 12 warns for a missing contributed statement only while the
  contribution is in the deployment context, that is while its add-on is on.
"""

import json

import pytest

from backend.backend.common import bucketAccessPolicy as bap
from backend.backend.common import addonBucketAccess as lane
from backend.tests.common.test_bucketAccessPolicy import ACCOUNT, KEY, STACK, deployment, row

CONTRIBUTION = {
    "id": "Example", "tagKey": "vams:assetBucketsExample",
    "objectStatements": [
        {"name": "Write", "tagValues": ["write"], "actions": ["s3:PutObject", "s3:PutObjectAcl"],
         "resourceSuffixes": ["*/example/*"], "requireBucketOwnerFullControl": True},
        {"name": "Abort", "tagValues": ["write", "stage"], "actions": ["s3:AbortMultipartUpload"],
         "resourceSuffixes": ["*/example/*"]},
        {"name": "Purge", "tagValues": ["write"], "actions": ["s3:DeleteObjectVersion"],
         "resourceSuffixes": ["*/example/*"]},
    ],
    "bucketStatements": [
        {"name": "Inspect", "tagValues": ["write", "stage"],
         "actions": ["s3:GetBucketVersioning", "s3:GetEncryptionConfiguration"]},
    ],
    "keyStatements": [{"name": "Write", "tagValues": ["write", "stage"], "actions": ["kms:GenerateDataKey*"]}],
}


def with_lane(**over):
    return deployment(addon_contributions=lane.parse_contributions([CONTRIBUTION]), **over)


def by_sid(statements, sid_start):
    found = [s for s in statements if s["Sid"].startswith(sid_start)]
    assert len(found) == 1, [s["Sid"] for s in statements]
    return found[0]


@pytest.mark.unit
class TestNoContribution:
    def test_statements_do_not_change(self):
        plain = bap.bucket_policy_statements(row(key=KEY), deployment())
        assert plain == bap.bucket_policy_statements(row(key=KEY), deployment(addon_contributions=()))
        assert not [s for s in plain if "Example" in s["Sid"]]
        assert len(bap.key_policy_statements(row(key=KEY), deployment())) == 2

    @pytest.mark.parametrize("raw", [None, []])
    def test_an_empty_context_value_is_none(self, raw):
        assert lane.parse_contributions(raw) == ()

    def test_the_environment_without_the_member_has_no_contribution(self):
        context = {"partition": "aws", "accountId": ACCOUNT, "stackName": STACK}
        d = bap.deployment_from_environment({bap.ENV_ACCESS_POLICY_CONTEXT: json.dumps(context)})
        assert d.addon_contributions == ()


@pytest.mark.unit
class TestContribution:
    def test_object_statements_are_on_the_registration_prefix_and_folder(self):
        statements = bap.bucket_policy_statements(row(), with_lane())
        write = by_sid(statements, "VamsExampleWrite")
        assert write["Resource"] == "arn:aws:s3:::team-data/projects/*/example/*"
        assert write["Effect"] == "Allow" and write["Action"] == ["s3:PutObject", "s3:PutObjectAcl"]
        assert write["Condition"]["StringEquals"] == {
            "aws:PrincipalAccount": ACCOUNT, f"aws:PrincipalTag/{bap.STACK_TAG}": STACK,
            "aws:PrincipalTag/vams:assetBucketsExample": "write", "s3:x-amz-acl": "bucket-owner-full-control"}
        assert write["Condition"]["ArnLike"] == {"aws:PrincipalArn": f"arn:aws:iam::{ACCOUNT}:role/*"}

    def test_a_root_registration_has_no_prefix_in_the_resource(self):
        write = by_sid(bap.bucket_policy_statements(row(prefix=""), with_lane()), "VamsExampleWrite")
        assert write["Resource"] == "arn:aws:s3:::team-data/*/example/*"

    def test_acl_condition_only_on_put_statements(self):
        statements = bap.bucket_policy_statements(row(), with_lane())
        for sid in ("VamsExampleAbort", "VamsExamplePurge", "VamsExampleInspect"):
            assert "s3:x-amz-acl" not in by_sid(statements, sid)["Condition"]["StringEquals"]
        assert by_sid(statements, "VamsExamplePurge")["Action"] == "s3:DeleteObjectVersion"

    def test_no_statement_grants_delete_object_or_the_whole_prefix(self):
        for statement in bap.bucket_policy_statements(row(), with_lane()):
            if "Example" in statement["Sid"]:
                assert "s3:DeleteObject" not in (statement["Action"] if isinstance(statement["Action"], list)
                                                 else [statement["Action"]])
                assert statement["Resource"] != "arn:aws:s3:::team-data/projects/*"

    def test_tag_values_list_when_more_than_one(self):
        abort = by_sid(bap.bucket_policy_statements(row(), with_lane()), "VamsExampleAbort")
        assert abort["Condition"]["StringEquals"]["aws:PrincipalTag/vams:assetBucketsExample"] == ["stage", "write"]

    def test_bucket_statement_is_on_the_bucket_and_shared_by_its_registrations(self):
        a = by_sid(bap.bucket_policy_statements(row(prefix="a/"), with_lane()), "VamsExampleInspect")
        b = by_sid(bap.bucket_policy_statements(row(prefix="b/"), with_lane()), "VamsExampleInspect")
        assert a == b and a["Resource"] == "arn:aws:s3:::team-data"

    def test_sids_are_unique_and_have_the_vams_prefix(self):
        sids = [s["Sid"] for s in bap.bucket_policy_statements(row(key=KEY), with_lane())]
        assert len(sids) == len(set(sids)) and all(s.startswith("Vams") for s in sids)

    def test_key_statement(self):
        statements = bap.key_policy_statements(row(key=KEY), with_lane())
        assert len(statements) == 3
        statement = by_sid(statements, "VamsKeyExampleWrite")
        assert statement["Principal"] == {"AWS": "*"} and statement["Action"] == "kms:GenerateDataKey*"
        assert statement["Condition"]["StringEquals"]["kms:ViaService"] == "s3.us-east-1.amazonaws.com"
        assert statement["Condition"]["StringEquals"]["kms:CallerAccount"] == ACCOUNT
        assert statement["Condition"]["StringEquals"]["aws:PrincipalTag/vams:assetBucketsExample"] == \
            ["stage", "write"]
        # shared by every registration on the key
        other = by_sid(bap.key_policy_statements(row(prefix="z/", key=KEY), with_lane()), "VamsKeyExampleWrite")
        assert other == statement

    def test_no_key_no_key_statement(self):
        assert bap.key_policy_statements(row(), with_lane()) == []

    def test_partition_and_role_prefix(self):
        d = with_lane(partition="aws-us-gov", role_name_prefix="vp")
        write = by_sid(bap.bucket_policy_statements(row(region="us-gov-west-1"), d), "VamsExampleWrite")
        assert write["Resource"].startswith("arn:aws-us-gov:s3:::")
        assert write["Condition"]["ArnLike"]["aws:PrincipalArn"] == f"arn:aws-us-gov:iam::{ACCOUNT}:role/vp*"

    def test_precreated_roles_ignore_the_prefix(self):
        d = with_lane(role_name_prefix="vp", precreated_roles=True)
        write = by_sid(bap.bucket_policy_statements(row(), d), "VamsExampleWrite")
        assert write["Condition"]["ArnLike"]["aws:PrincipalArn"].endswith(":role/*")

    def test_the_generated_policy_lists_the_ids_and_a_note(self):
        policy = bap.generate_access_policy(row(key=KEY), with_lane())
        assert "VamsExampleWrite" in "".join(policy["bucketPolicyStatementIds"])
        assert policy["bucketPolicyFits"] is True
        assert any("add-ons need more access" in note for note in policy["notes"])
        assert not any("add-ons need more access" in n for n in bap.generate_access_policy(row(), deployment())["notes"])

    def test_the_environment_value_carries_the_contribution(self):
        context = {"partition": "aws", "accountId": ACCOUNT, "stackName": STACK, "addonContributions": [CONTRIBUTION]}
        d = bap.deployment_from_environment({bap.ENV_ACCESS_POLICY_CONTEXT: json.dumps(context)})
        assert [c.id for c in d.addon_contributions] == ["Example"]


def _bad(**over):
    item = json.loads(json.dumps(CONTRIBUTION))
    item.update(over)
    return item


def _bad_statement(index, **over):
    item = json.loads(json.dumps(CONTRIBUTION))
    item["objectStatements"][index].update(over)
    return item


@pytest.mark.unit
class TestRefused:
    @pytest.mark.parametrize("item", [
        _bad(tagKey="vams:assetBucketsWrite"), _bad(tagKey="vams:assetBucketsRead"), _bad(tagKey="vams:stackname"),
        _bad(tagKey="aws:Example"), _bad(tagKey="Example"), _bad(id="example"), _bad(id="A*"),
        _bad_statement(0, resourceSuffixes=["*"]), _bad_statement(0, resourceSuffixes=["*/*"]),
        _bad_statement(0, resourceSuffixes=["*/../x/*"]), _bad_statement(0, resourceSuffixes=["/x"]),
        _bad_statement(0, resourceSuffixes=[]), _bad_statement(0, actions=["s3:*"]),
        _bad_statement(0, actions=["s3:PutBucketPolicy"]),
        _bad_statement(0, tagValues=["*"]), _bad_statement(0, tagValues=[]),
        # the ACL condition key does not exist for these actions
        _bad_statement(1, requireBucketOwnerFullControl=True), _bad_statement(2, requireBucketOwnerFullControl=True),
        _bad_statement(0, name="a b"),
    ])
    def test_a_value_no_policy_may_hold_is_refused(self, item):
        with pytest.raises(lane.AddonLaneError):
            lane.parse_contributions([item])

    def test_repeated_ids_and_names_are_refused(self):
        with pytest.raises(lane.AddonLaneError):
            lane.parse_contributions([CONTRIBUTION, CONTRIBUTION])
        item = _bad_statement(1, name="Write")
        with pytest.raises(lane.AddonLaneError):
            lane.parse_contributions([item])

    def test_key_and_bucket_actions_are_allow_listed(self):
        item = _bad()
        item["keyStatements"][0]["actions"] = ["kms:*"]
        with pytest.raises(lane.AddonLaneError):
            lane.parse_contributions([item])
        item = _bad()
        item["bucketStatements"][0]["actions"] = ["s3:PutBucketPolicy"]
        with pytest.raises(lane.AddonLaneError):
            lane.parse_contributions([item])

    def test_a_context_that_is_not_a_list_is_refused_as_an_access_policy_error(self):
        context = {"partition": "aws", "accountId": ACCOUNT, "stackName": STACK, "addonContributions": {"a": 1}}
        with pytest.raises(bap.AccessPolicyError):
            bap.deployment_from_environment({bap.ENV_ACCESS_POLICY_CONTEXT: json.dumps(context)})


@pytest.mark.unit
class TestValidationWarning:
    def test_a_policy_without_the_contributed_statement_is_missing_it_only_while_the_lane_is_on(self):
        # A bucket policy applied before the add-on was turned on.
        old = {"Version": "2012-10-17", "Statement": bap.bucket_policy_statements(row(), deployment())}
        text = json.dumps(old)
        on = bap.bucket_policy_statements(row(), with_lane())
        off = bap.bucket_policy_statements(row(), deployment())
        missing = bap.missing_statements(text, on)
        assert missing and all("Example" in sid for sid in missing)
        assert len(missing) == 4
        assert bap.missing_statements(text, off) == []

    def test_an_applied_regenerated_policy_is_complete(self):
        statements = bap.bucket_policy_statements(row(), with_lane())
        assert bap.missing_statements(json.dumps({"Version": "2012-10-17", "Statement": statements}),
                                      statements) == []
