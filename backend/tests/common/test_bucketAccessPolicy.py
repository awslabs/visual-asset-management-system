# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The generated access of a bucket registered at run time (common/bucketAccessPolicy.py, #1735).

What each class pins:
- TestBucketPolicy: the statements of root and prefixed registrations (strict list condition on the prefix,
  none at the root; uploads and location bucket-wide on the read tag; object read and write on the prefix;
  inspect actions for the validation and rules roles' ARNs only; no s3:PutObjectAcl), the principal
  conditions (account, stack tag, read or write tag; the role name prefix only when set and never with
  pre-created roles), unique Sids with the Vams prefix, and the size answer.
- TestPresignedAndAdditional: the presigned-URL network deny and the additional statement only when the
  deployment sets them, on the registration's keys.
- TestKeyPolicy: the read and write key statements only with a key, with kms:CallerAccount and
  kms:ViaService of the bucket's Region; one pair, Sids included, for every registration of a deployment on
  one key (another key or deployment gets another pair), so a key policy does not grow with the
  registrations; the step and the remove note say the pair is shared.
- TestPartitions: ARNs and kms:ViaService built from the partition and Region (AWS GovCloud (US), AWS
  European Sovereign Cloud).
- TestConditionKeys: every service-specific condition key of every generated statement is one the Service
  Authorization Reference lists for every action of that statement, so no document S3 or AWS KMS refuses
  ("Conditions do not apply to combination of actions and resources") can be generated.
- TestEventBridgeAndCors: the notification step keeps existing entries; the CORS rule names the web origin
  only; no rule without a web app.
- TestMissingStatements: the comparison validation check 12 uses.
- TestDeploymentContext: the environment value is checked before any value reaches a policy.
"""

import json

import pytest

from backend.backend.common import bucketAccessPolicy as bap

ACCOUNT = "111122223333"
STACK = "vams-core-example-us-east-1"
VALIDATION_ROLE = f"arn:aws:iam::{ACCOUNT}:role/vams-validation"
RULES_ROLE = f"arn:aws:iam::{ACCOUNT}:role/vams-rules"
KEY_ID = "0e2c1b3a-1d2e-4f5a-8b9c-0123456789ab"
KEY = f"arn:aws:kms:us-east-1:{ACCOUNT}:key/{KEY_ID}"


def deployment(**over):
    values = dict(partition="aws", account_id=ACCOUNT, stack_name=STACK, validation_role_arn=VALIDATION_ROLE,
                  rules_role_arn=RULES_ROLE, web_origin="https://web.example.com")
    values.update(over)
    return bap.AccessPolicyDeployment(**values)


def row(prefix="projects/", region="us-east-1", key="", bucket="team-data"):
    return {"bucketId": "22222222-2222-4222-8222-222222222222", "bucketName": bucket, "baseAssetsPrefix": prefix,
            "bucketRegion": region, "bucketKmsKeyArn": key}


def by_sid(statements, start):
    found = [s for s in statements if s["Sid"].startswith(start)]
    assert len(found) == 1, [s["Sid"] for s in statements]
    return found[0]


def as_list(value):
    return value if isinstance(value, list) else [value]


@pytest.mark.unit
class TestBucketPolicy:
    def test_a_prefixed_registration_lists_its_prefix_only(self):
        statements = bap.bucket_policy_statements(row("projects/"), deployment())
        listing = by_sid(statements, "VamsList")
        assert listing["Action"] == ["s3:ListBucket", "s3:ListBucketVersions"]
        assert listing["Resource"] == "arn:aws:s3:::team-data"
        assert listing["Condition"]["StringLike"] == {"s3:prefix": "projects/*"}
        # No IfExists form anywhere: a list without a prefix is refused.
        assert not any("IfExists" in op for s in statements if s["Effect"] == "Allow" for op in s["Condition"])

    def test_a_root_registration_has_no_prefix_condition(self):
        statements = bap.bucket_policy_statements(row("/"), deployment())
        listing = by_sid(statements, "VamsList")
        assert "StringLike" not in listing["Condition"]
        assert by_sid(statements, "VamsReadObjects")["Resource"] == "arn:aws:s3:::team-data/*"

    def test_object_statements_cover_the_prefix_with_the_read_and_the_write_tag(self):
        statements = bap.bucket_policy_statements(row("a/b/"), deployment())
        read = by_sid(statements, "VamsReadObjects")
        write = by_sid(statements, "VamsWriteObjects")
        assert read["Resource"] == write["Resource"] == "arn:aws:s3:::team-data/a/b/*"
        assert read["Condition"]["StringEquals"] == {
            "aws:PrincipalAccount": ACCOUNT, "aws:PrincipalTag/vams:stackname": STACK,
            "aws:PrincipalTag/vams:assetBucketsRead": "true"}
        assert write["Condition"]["StringEquals"]["aws:PrincipalTag/vams:assetBucketsWrite"] == "true"
        assert "aws:PrincipalTag/vams:assetBucketsRead" not in write["Condition"]["StringEquals"]
        assert set(read["Action"]) == {"s3:GetObject", "s3:GetObjectVersion", "s3:GetObjectTagging",
                                       "s3:GetObjectVersionTagging"}
        assert {"s3:AbortMultipartUpload", "s3:ListMultipartUploadParts", "s3:PutObject",
                "s3:DeleteObjectVersion"} <= set(write["Action"])
        every_action = {a for s in statements for a in as_list(s["Action"])}
        assert "s3:PutObjectAcl" not in every_action

    def test_uploads_are_listed_bucket_wide_on_the_read_tag_only(self):
        uploads = by_sid(bap.bucket_policy_statements(row(), deployment()), "VamsBucketRead")
        assert uploads["Action"] == ["s3:GetBucketLocation", "s3:ListBucketMultipartUploads"]
        # No prefix condition (S3 does not support s3:prefix on ListBucketMultipartUploads): the tags, the
        # account and the role pattern only.
        assert set(uploads["Condition"]) == {"StringEquals", "ArnLike"}
        assert "s3:prefix" not in str(uploads["Condition"])
        assert uploads["Condition"]["StringEquals"]["aws:PrincipalTag/vams:assetBucketsRead"] == "true"

    def test_inspect_actions_name_the_two_role_arns_and_no_tag(self):
        statements = bap.bucket_policy_statements(row(), deployment())
        inspect = by_sid(statements, "VamsValidationInspect")
        rules = by_sid(statements, "VamsRulesInspect")
        assert inspect["Condition"] == {"StringEquals": {"aws:PrincipalAccount": ACCOUNT,
                                                         "aws:PrincipalArn": VALIDATION_ROLE}}
        assert "s3:GetBucketPolicy" in inspect["Action"] and "s3:GetBucketCORS" in inspect["Action"]
        assert rules["Condition"]["StringEquals"]["aws:PrincipalArn"] == RULES_ROLE
        assert rules["Action"] == "s3:GetBucketNotification"
        assert inspect["Principal"] == rules["Principal"] == "*"
        # [control] without the role ARNs the statements are left out.
        sids = [s["Sid"] for s in bap.bucket_policy_statements(row(), deployment(validation_role_arn="",
                                                                                 rules_role_arn=""))]
        assert not any("Inspect" in sid for sid in sids)

    def test_every_allow_requires_the_account_and_either_the_tags_or_an_exact_role(self):
        for statement in bap.bucket_policy_statements(row(), deployment()):
            if statement["Effect"] != "Allow":
                continue
            equals = statement["Condition"]["StringEquals"]
            assert equals["aws:PrincipalAccount"] == ACCOUNT
            assert statement["Principal"] == "*"
            tagged = equals.get("aws:PrincipalTag/vams:stackname") == STACK and (
                "aws:PrincipalTag/vams:assetBucketsRead" in equals or "aws:PrincipalTag/vams:assetBucketsWrite" in equals)
            assert tagged or equals.get("aws:PrincipalArn") in (VALIDATION_ROLE, RULES_ROLE), statement["Sid"]
            # A tag grant admits IAM roles of the account only, never an IAM user that tags itself.
            if tagged:
                assert statement["Condition"]["ArnLike"] == {"aws:PrincipalArn": f"arn:aws:iam::{ACCOUNT}:role/*"}, \
                    statement["Sid"]

    def test_the_role_name_prefix_narrows_the_role_condition_unless_the_roles_are_precreated(self):
        with_prefix = bap.bucket_policy_statements(row(), deployment(role_name_prefix="vamsprod"))
        tagged = [s for s in with_prefix if s["Effect"] == "Allow" and "Inspect" not in s["Sid"]]
        assert tagged and all(s["Condition"]["ArnLike"] == {"aws:PrincipalArn": f"arn:aws:iam::{ACCOUNT}:role/vamsprod*"}
                              for s in tagged)
        for d in (deployment(), deployment(role_name_prefix="vamsprod", precreated_roles=True)):
            tagged = [s for s in bap.bucket_policy_statements(row(), d)
                      if s["Effect"] == "Allow" and "Inspect" not in s["Sid"]]
            assert tagged and all(s["Condition"]["ArnLike"] == {"aws:PrincipalArn": f"arn:aws:iam::{ACCOUNT}:role/*"}
                                  for s in tagged)
        # The exact-role statements and the denies carry no role pattern.
        for s in bap.bucket_policy_statements(row(), deployment()):
            if s["Effect"] == "Deny" or "Inspect" in s["Sid"]:
                assert "ArnLike" not in s["Condition"], s["Sid"]

    def test_the_role_condition_names_the_partition(self):
        d = deployment(partition="aws-us-gov",
                       validation_role_arn=f"arn:aws-us-gov:iam::{ACCOUNT}:role/v",
                       rules_role_arn=f"arn:aws-us-gov:iam::{ACCOUNT}:role/r")
        gov_key = f"arn:aws-us-gov:kms:us-east-1:{ACCOUNT}:key/{KEY_ID}"
        statements = bap.bucket_policy_statements(row(), d) + bap.key_policy_statements(row(key=gov_key), d)
        patterns = [s["Condition"]["ArnLike"] for s in statements if "ArnLike" in s["Condition"]]
        assert len(patterns) == 6  # List, BucketRead, ReadObjects, WriteObjects, KeyRead, KeyWrite
        assert all(p == {"aws:PrincipalArn": f"arn:aws-us-gov:iam::{ACCOUNT}:role/*"} for p in patterns)

    def test_sids_are_unique_alphanumeric_and_differ_between_prefixes_of_one_bucket(self):
        first = [s["Sid"] for s in bap.bucket_policy_statements(row("a/"), deployment())]
        second = [s["Sid"] for s in bap.bucket_policy_statements(row("b/"), deployment())]
        assert len(set(first)) == len(first)
        assert all(sid.startswith("Vams") and sid.isalnum() for sid in first)
        # The prefix statements differ, the bucket-wide ones are the same (they merge into one policy).
        assert {s for s in first if s.startswith(("VamsList", "VamsReadObjects", "VamsWriteObjects"))}.isdisjoint(second)
        assert {s for s in first if s.startswith(("VamsDeny", "VamsBucketRead", "VamsValidation"))} <= set(second)

    def test_the_answer_says_the_size_and_the_limit(self):
        answer = bap.generate_access_policy(row(), deployment())
        assert answer["bucketPolicySizeLimitBytes"] == 20480
        assert answer["bucketPolicySizeBytes"] == bap.compact_size(answer["bucketPolicy"]) < 20480
        assert answer["bucketPolicyFits"] is True
        assert answer["bucketPolicyStatementIds"] == [s["Sid"] for s in answer["bucketPolicy"]["Statement"]]
        assert answer["baseAssetsPrefix"] == "projects/"

    def test_an_oversized_policy_is_reported(self):
        huge = {"Effect": "Deny", "Principal": "*", "Action": "s3:*",
                "Condition": {"NotIpAddress": {"aws:SourceIp": [f"10.{i // 250}.{i % 250}.0/24" for i in range(1500)]}}}
        answer = bap.generate_access_policy(row(), deployment(additional_statement=huge))
        assert answer["bucketPolicyFits"] is False and bap.NOTE_TOO_LARGE in answer["notes"]

    def test_the_remove_note_names_the_statements_two_registrations_share(self):
        """The statements whose Sid differs between two registrations of one bucket are the ones the note calls
        this registration's; the ones that are equal are the ones it says to keep until the last one goes."""
        d = deployment(presigned_allowed_ip_ranges=("192.0.2.0/24",),
                       additional_statement={"Effect": "Deny", "Principal": "*", "Action": "s3:PutObject"})
        first = bap.generate_access_policy(row("a/", key=KEY), d)
        second = bap.generate_access_policy(row("b/", key=KEY), d)
        sids = lambda answer: set(answer["bucketPolicyStatementIds"]) | {
            s["Sid"] for s in answer["keyPolicyStatements"]}
        own = sids(first) - sids(second)
        shared = sids(first) & sids(second)
        # Every Sid but the TLS deny ends with an 8-character hash.
        name = lambda sid: sid if sid == "VamsDenyInsecureTransport" else sid[:-8]
        assert bap.NOTE_REMOVE in first["notes"] and bap.NOTE_REMOVE_KEY in first["notes"]
        own_part, shared_part = bap.NOTE_REMOVE.split("The bucket statements", 1)
        key_part = bap.NOTE_REMOVE_KEY
        for sid in own:
            assert name(sid) in own_part, sid
            assert not sid.startswith("VamsKey"), sid
        for sid in shared:
            if sid.startswith("VamsKey"):
                assert name(sid) in key_part and name(sid) not in bap.NOTE_REMOVE, sid
            else:
                assert name(sid) in shared_part, sid
        assert "last registration" in shared_part and "CORS rule" in shared_part
        assert first["cors"]["corsRule"]["ID"] == second["cors"]["corsRule"]["ID"]

    def test_notes_name_the_residuals(self):
        answer = bap.generate_access_policy(row(), deployment())
        assert bap.NOTE_UPLOADS in answer["notes"] and bap.NOTE_HEAD_BUCKET in answer["notes"]
        assert bap.NOTE_NO_ROLE_PREFIX in answer["notes"] and bap.NOTE_REMOVE in answer["notes"]
        root = bap.generate_access_policy(row("/"), deployment(role_name_prefix="p", precreated_roles=True))
        assert bap.NOTE_HEAD_BUCKET not in root["notes"] and bap.NOTE_PRECREATED in root["notes"]


@pytest.mark.unit
class TestPresignedAndAdditional:
    def test_neither_without_the_settings(self):
        sids = [s["Sid"] for s in bap.bucket_policy_statements(row(), deployment())]
        assert not any(s.startswith(("VamsDenyPresigned", "VamsAdditional")) for s in sids)

    # getConfig() accepts allowedIpRanges or allowedVpceIds, not both, so each is its own case (public
    # documentation ranges only).
    def test_the_ip_presigned_deny_matches_the_vams_owned_buckets_statement_on_the_prefix(self):
        statement = by_sid(bap.bucket_policy_statements(row(), deployment(
            presigned_allowed_ip_ranges=("192.0.2.0/24", "198.51.100.0/24"))),
            "VamsDenyPresignedUrlOutsideAllowedNetworks")
        assert statement["Effect"] == "Deny" and statement["Action"] == "s3:*"
        assert statement["Resource"] == "arn:aws:s3:::team-data/projects/*"
        assert statement["Condition"] == {
            "StringEquals": {"s3:authType": "REST-QUERY-STRING"},
            "BoolIfExists": {"aws:ViaAWSService": "false"},
            "NotIpAddressIfExists": {"aws:SourceIp": ["192.0.2.0/24", "198.51.100.0/24"]},
        }

    def test_the_vpce_presigned_deny_matches_the_vams_owned_buckets_statement_on_the_prefix(self):
        vpce = "vpce-0a1b2c3d4e5f60718"
        statement = by_sid(bap.bucket_policy_statements(row(), deployment(presigned_allowed_vpce_ids=(vpce,))),
                           "VamsDenyPresignedUrlOutsideAllowedNetworks")
        assert statement["Resource"] == "arn:aws:s3:::team-data/projects/*"
        assert statement["Condition"] == {
            "StringEquals": {"s3:authType": "REST-QUERY-STRING"},
            "BoolIfExists": {"aws:ViaAWSService": "false"},
            "StringNotEqualsIfExists": {"aws:SourceVpce": [vpce]},
        }

    def test_the_additional_statement_gets_a_vams_sid_and_the_registration_resources(self):
        additional = {"Sid": "OwnerSid", "Effect": "Deny", "Principal": "*", "Action": "s3:PutObject",
                      "Resource": "arn:aws:s3:::elsewhere/*",
                      "Condition": {"StringNotEquals": {"s3:x-amz-server-side-encryption": "aws:kms"}}}
        statement = by_sid(bap.bucket_policy_statements(row(), deployment(additional_statement=additional)),
                           "VamsAdditional")
        assert statement["Resource"] == ["arn:aws:s3:::team-data/projects/*", "arn:aws:s3:::team-data"]
        assert statement["Condition"] == additional["Condition"] and statement["Sid"] != "OwnerSid"
        # The deployment's statement itself is not changed.
        assert additional["Resource"] == "arn:aws:s3:::elsewhere/*"

    def test_an_omitted_additional_statement_is_noted(self):
        answer = bap.generate_access_policy(row(), deployment(additional_statement_omitted=True))
        assert bap.NOTE_ADDITIONAL_OMITTED in answer["notes"]


@pytest.mark.unit
class TestKeyPolicy:
    def test_no_statement_without_a_key(self):
        answer = bap.generate_access_policy(row(), deployment())
        assert answer["keyPolicyStatements"] == [] and answer["keyPolicySteps"] == []

    def test_read_and_write_statements_with_a_key(self):
        statements = bap.key_policy_statements(row(key=KEY), deployment(role_name_prefix="vamsprod"))
        read, write = by_sid(statements, "VamsKeyRead"), by_sid(statements, "VamsKeyWrite")
        assert read["Action"] == "kms:Decrypt" and write["Action"] == "kms:GenerateDataKey*"
        assert read["Principal"] == {"AWS": "*"} and read["Resource"] == "*"
        assert read["Condition"]["StringEquals"] == {
            "kms:CallerAccount": ACCOUNT, "kms:ViaService": "s3.us-east-1.amazonaws.com",
            "aws:PrincipalAccount": ACCOUNT, "aws:PrincipalTag/vams:stackname": STACK,
            "aws:PrincipalTag/vams:assetBucketsRead": "true"}
        assert write["Condition"]["StringEquals"]["aws:PrincipalTag/vams:assetBucketsWrite"] == "true"
        assert read["Condition"]["ArnLike"] == {"aws:PrincipalArn": f"arn:aws:iam::{ACCOUNT}:role/vamsprod*"}
        # Without a prefix the key statements admit roles of the account only.
        for s in bap.key_policy_statements(row(key=KEY), deployment()):
            assert s["Condition"]["ArnLike"] == {"aws:PrincipalArn": f"arn:aws:iam::{ACCOUNT}:role/*"}
        # No encryption context condition: its value depends on S3 Bucket Keys.
        assert not any("EncryptionContext" in key for s in statements for op in s["Condition"].values() for key in op)

    def test_via_service_follows_the_bucket_region(self):
        statements = bap.key_policy_statements(row(key=KEY.replace("us-east-1", "us-west-2"), region="us-west-2"),
                                               deployment())
        assert {s["Condition"]["StringEquals"]["kms:ViaService"] for s in statements} == {"s3.us-west-2.amazonaws.com"}

    def test_every_registration_on_one_key_gets_the_same_statements_and_sids(self):
        """The key statements name no bucket and no prefix, so the registrations of one deployment on one key
        share one pair: other prefixes, other buckets and other settings give the same statements, Sids
        included."""
        d = deployment()
        answers = [bap.generate_access_policy({**row(prefix, key=KEY, bucket=bucket), "bucketId": bucket_id}, d)
                   for prefix, bucket, bucket_id in (
                       ("a/", "team-data", "11111111-1111-4111-8111-111111111111"),
                       ("b/deep/", "team-data", "22222222-2222-4222-8222-222222222222"),
                       ("/", "other-bucket", "33333333-3333-4333-8333-333333333333"))]
        first = answers[0]["keyPolicyStatements"]
        assert [s["Sid"] for s in first] == [f"VamsKeyRead{first[0]['Sid'][-8:]}", f"VamsKeyWrite{first[0]['Sid'][-8:]}"]
        for answer in answers[1:]:
            assert answer["keyPolicyStatements"] == first
        # The bucket statements of the same registrations still differ per prefix.
        assert len({json.dumps(a["bucketPolicyStatementIds"]) for a in answers}) == 3
        # The Sid's hash is not the location hash of any of the registrations.
        location_sids = {sid for a in answers for sid in a["bucketPolicyStatementIds"] if sid.startswith("VamsList")}
        assert not any(sid.endswith(first[0]["Sid"][-8:]) for sid in location_sids)

    def test_two_keys_give_two_pairs_and_two_deployments_on_one_key_differ(self):
        other_key = KEY.replace(KEY_ID, "1f3d2c4b-2e3f-4a6b-9cad-123456789abc")
        d = deployment()
        one = bap.key_policy_statements(row("a/", key=KEY), d)
        two = bap.key_policy_statements(row("a/", key=other_key), d)
        assert len(one) == len(two) == 2
        assert {s["Sid"] for s in one}.isdisjoint({s["Sid"] for s in two})
        # The content is the same (it names no key): only the Sid tells the pairs of two keys apart, so each
        # key policy gets its own pair and neither replaces the other's.
        strip = lambda statements: [{k: v for k, v in s.items() if k != "Sid"} for s in statements]
        assert strip(one) == strip(two)
        # Another deployment (another stack, or another account with the same stack name) on the same key gets
        # another pair, so following its steps never replaces this deployment's statements.
        for other in (deployment(stack_name="vams-core-other-us-east-1"), deployment(account_id="444455556666")):
            theirs = bap.key_policy_statements(row("a/", key=KEY), other)
            assert {s["Sid"] for s in one}.isdisjoint({s["Sid"] for s in theirs})
            assert strip(one) != strip(theirs)
        # The same Sid always holds the same statement: a Region the bucket names differently changes both.
        west = bap.key_policy_statements(row("a/", key=KEY, region="us-west-2"), d)
        assert {s["Sid"] for s in one}.isdisjoint({s["Sid"] for s in west}) and strip(one) != strip(west)

    def test_the_key_statements_stay_one_pair_however_many_registrations_use_the_key(self):
        """Following the steps for every registration (add each statement, replace an older copy of the same
        Sid) leaves one pair in the key policy, so its size does not grow with the registrations; 250
        registrations (the largest maxBuckets) fit the AWS KMS key policy limit of 32 KB."""
        d = deployment()
        root = {"Sid": "Enable IAM User Permissions", "Effect": "Allow",
                "Principal": {"AWS": f"arn:aws:iam::{ACCOUNT}:root"}, "Action": "kms:*", "Resource": "*"}
        policy = {"Version": "2012-10-17", "Statement": [root]}
        sizes = []
        for n in range(250):
            answer = bap.generate_access_policy(row(f"p{n}/", key=KEY, bucket=f"team-data-{n % 7}"), d)
            for statement in answer["keyPolicyStatements"]:
                held = [s for s in policy["Statement"] if s.get("Sid") != statement["Sid"]]
                policy["Statement"] = held + [statement]
            sizes.append(len(json.dumps(policy, indent=4)))
        assert len(policy["Statement"]) == 3
        assert len(set(sizes)) == 1
        assert sizes[-1] < 32 * 1024

    def test_the_answer_says_the_key_statements_are_shared_and_may_be_in_place(self):
        """The key step says another registration on the key may have added the statements already; the
        remove note keeps them while another registration on the key remains and lets them go with the last
        one. Neither appears without a key."""
        d = deployment()
        first = bap.generate_access_policy(row("a/", key=KEY), d)
        second = bap.generate_access_policy(row("b/", key=KEY), d)
        for answer in (first, second):
            assert bap.NOTE_REMOVE_KEY in answer["notes"]
            assert answer["notes"].index(bap.NOTE_REMOVE_KEY) == answer["notes"].index(bap.NOTE_REMOVE) + 1
            add_step = answer["keyPolicySteps"][1]
            assert "another registration on the key added them they are already in place" in add_step
            assert "replace an older copy of the same Sid" in add_step
        note = bap.NOTE_REMOVE_KEY
        assert "VamsKeyRead" in note and "VamsKeyWrite" in note
        assert "shared by every registration" in note
        assert "keep them while another registration on the key is pending, active or disabled" in note
        assert "remove them with the last one" in note
        # The registration's own statements no longer include the key statements.
        own_part = bap.NOTE_REMOVE.split("The bucket statements", 1)[0]
        assert "key" not in own_part.lower()
        plain = bap.generate_access_policy(row("a/"), d)
        assert bap.NOTE_REMOVE_KEY not in plain["notes"] and bap.NOTE_REMOVE in plain["notes"]


PARTITIONS = [
    ("aws", "us-east-1"),
    ("aws-us-gov", "us-gov-west-1"),
    ("aws-eusc", "eusc-de-east-1"),
]


@pytest.mark.unit
class TestPartitions:
    @pytest.mark.parametrize("partition, region", PARTITIONS)
    def test_arns_and_via_service_come_from_the_partition_and_region(self, partition, region):
        d = deployment(partition=partition, validation_role_arn=f"arn:{partition}:iam::{ACCOUNT}:role/v",
                       rules_role_arn=f"arn:{partition}:iam::{ACCOUNT}:role/r", role_name_prefix="vp")
        key = f"arn:{partition}:kms:{region}:{ACCOUNT}:key/{KEY_ID}"
        answer = bap.generate_access_policy(row(region=region, key=key), d)
        text = json.dumps(answer["bucketPolicy"]) + json.dumps(answer["keyPolicyStatements"])
        assert f"arn:{partition}:s3:::team-data" in text
        assert f"arn:{partition}:iam::{ACCOUNT}:role/vp*" in text
        arns = [v for v in json.dumps(answer).replace('"', " ").split() if v.startswith("arn:")]
        assert arns and all(v.startswith(f"arn:{partition}:") for v in arns), arns
        assert {s["Condition"]["StringEquals"]["kms:ViaService"] for s in answer["keyPolicyStatements"]} == {
            f"s3.{region}.amazonaws.com"}


# Service-specific condition keys of the actions the generator uses, from the Service Authorization Reference
# (read 2026-12-23): Amazon S3 https://docs.aws.amazon.com/service-authorization/latest/reference/list_amazons3.html
# and AWS Key Management Service
# https://docs.aws.amazon.com/service-authorization/latest/reference/list_awskeymanagementservice.html.
# Only the keys a statement here could use are listed; global keys (aws:*) apply to every action. An action that
# is not in the table fails the test, so a new action needs its row first. s3:prefix is supported by ListBucket
# and ListBucketVersions and NOT by ListBucketMultipartUploads (the owner probe's first run: MalformedPolicy).
S3_COMMON = {"s3:authType", "s3:signatureAge", "s3:signatureversion", "s3:TlsVersion", "s3:x-amz-content-sha256",
             "s3:ResourceAccount"}
SUPPORTED_SERVICE_KEYS = {
    "s3:ListBucket": S3_COMMON | {"s3:prefix", "s3:delimiter", "s3:max-keys"},
    "s3:ListBucketVersions": S3_COMMON | {"s3:prefix", "s3:delimiter", "s3:max-keys"},
    "s3:ListBucketMultipartUploads": S3_COMMON,
    "s3:GetBucketLocation": S3_COMMON,
    "s3:GetObject": S3_COMMON | {"s3:ExistingObjectTag/<key>"},
    "s3:GetObjectVersion": S3_COMMON | {"s3:ExistingObjectTag/<key>", "s3:versionid"},
    "s3:GetObjectTagging": S3_COMMON | {"s3:ExistingObjectTag/<key>"},
    "s3:GetObjectVersionTagging": S3_COMMON | {"s3:ExistingObjectTag/<key>", "s3:versionid"},
    "s3:PutObject": S3_COMMON | {"s3:x-amz-server-side-encryption", "s3:x-amz-server-side-encryption-aws-kms-key-id",
                                 "s3:x-amz-acl", "s3:RequestObjectTag/<key>"},
    "s3:PutObjectTagging": S3_COMMON | {"s3:ExistingObjectTag/<key>", "s3:RequestObjectTag/<key>"},
    "s3:PutObjectVersionTagging": S3_COMMON | {"s3:ExistingObjectTag/<key>", "s3:RequestObjectTag/<key>",
                                               "s3:versionid"},
    "s3:DeleteObject": S3_COMMON,
    "s3:DeleteObjectVersion": S3_COMMON | {"s3:versionid"},
    "s3:AbortMultipartUpload": S3_COMMON,
    "s3:ListMultipartUploadParts": S3_COMMON,
    "s3:GetBucketCORS": S3_COMMON,
    "s3:GetBucketLogging": S3_COMMON,
    "s3:GetBucketNotification": S3_COMMON,
    "s3:GetBucketObjectLockConfiguration": S3_COMMON,
    "s3:GetBucketPolicy": S3_COMMON,
    "s3:GetBucketPolicyStatus": S3_COMMON,
    "s3:GetBucketVersioning": S3_COMMON,
    "s3:GetEncryptionConfiguration": S3_COMMON,
    # A wildcard action: S3 evaluates a key only for the actions that support it, as on the buckets VAMS owns.
    "s3:*": S3_COMMON,
    "kms:Decrypt": {"kms:CallerAccount", "kms:ViaService", "kms:EncryptionAlgorithm", "kms:EncryptionContextKeys",
                    "kms:EncryptionContext:<key>", "kms:RecipientAttestation:ImageSha384"},
    # Every action the wildcard covers (GenerateDataKey, GenerateDataKeyPair, GenerateDataKeyPairWithoutPlaintext,
    # GenerateDataKeyWithoutPlaintext) lists these.
    "kms:GenerateDataKey*": {"kms:CallerAccount", "kms:ViaService", "kms:EncryptionContextKeys",
                             "kms:EncryptionContext:<key>"},
}


def _every_generated_statement():
    cells = []
    for prefix in ("/", "projects/"):
        for d in (deployment(), deployment(role_name_prefix="vamsprod"),
                  deployment(role_name_prefix="vamsprod", precreated_roles=True),
                  deployment(presigned_allowed_ip_ranges=("192.0.2.0/24",)),
                  deployment(presigned_allowed_vpce_ids=("vpce-0a1b2c3d4e5f60718",))):
            answer = bap.generate_access_policy(row(prefix, key=KEY), d)
            cells += answer["bucketPolicy"]["Statement"] + answer["keyPolicyStatements"]
    return cells


@pytest.mark.unit
class TestConditionKeys:
    def test_every_service_condition_key_is_supported_by_every_action_of_its_statement(self):
        for statement in _every_generated_statement():
            keys = {key for operator in statement["Condition"].values() for key in operator}
            service_keys = {key for key in keys if not key.startswith("aws:")}
            for action in as_list(statement["Action"]):
                assert action in SUPPORTED_SERVICE_KEYS, f"{action} has no row in the reference table"
                assert service_keys <= SUPPORTED_SERVICE_KEYS[action], (statement["Sid"], action, service_keys)

    def test_the_table_refuses_the_combination_s3_refused_in_the_probe(self):
        # [control] the first probe run's statement: s3:prefix on ListBucketMultipartUploads.
        assert "s3:prefix" not in SUPPORTED_SERVICE_KEYS["s3:ListBucketMultipartUploads"]
        assert "s3:prefix" in SUPPORTED_SERVICE_KEYS["s3:ListBucket"]

    def test_only_global_keys_carry_principal_conditions(self):
        for statement in _every_generated_statement():
            for operator, keys in statement["Condition"].items():
                for key in keys:
                    if key.startswith("aws:"):
                        assert key in {"aws:PrincipalAccount", "aws:PrincipalArn", "aws:SecureTransport",
                                       "aws:SourceIp", "aws:SourceVpce", "aws:ViaAWSService"} \
                            or key.startswith("aws:PrincipalTag/vams:"), key


@pytest.mark.unit
class TestEventBridgeAndCors:
    def test_the_notification_step_keeps_existing_entries(self):
        steps = bap.generate_access_policy(row(), deployment())["eventBridge"]
        assert steps["notificationConfigurationEntry"] == {"EventBridgeConfiguration": {}}
        text = " ".join(steps["steps"])
        assert "get-bucket-notification-configuration" in text and "replaces the whole notification" in text
        assert "keep every entry" in text and f"--expected-bucket-owner {ACCOUNT}" in text

    def test_the_cors_rule_names_the_web_origin_only(self):
        cors = bap.generate_access_policy(row(), deployment())["cors"]
        rule = cors["corsRule"]
        assert rule["AllowedOrigins"] == ["https://web.example.com"]
        assert rule["AllowedMethods"] == ["GET", "PUT", "HEAD"]
        assert "ETag" in rule["ExposeHeaders"]
        assert not any("*" in origin for origin in rule["AllowedOrigins"])

    def test_no_cors_rule_without_a_web_app(self):
        cors = bap.generate_access_policy(row(), deployment(web_origin=None))["cors"]
        assert cors == {"corsRule": None, "steps": [bap.CORS_NO_WEB]}


@pytest.mark.unit
class TestMissingStatements:
    def test_a_policy_holding_every_statement_misses_none_whatever_its_sids_and_spelling(self):
        expected = bap.bucket_policy_statements(row(), deployment())
        stored = []
        for statement in expected:
            copy = json.loads(json.dumps(statement))
            copy["Sid"] = "Renamed" + copy["Sid"]
            if copy["Principal"] == "*":
                copy["Principal"] = {"AWS": ["*"]}
            if isinstance(copy["Action"], list):
                copy["Action"] = list(reversed(copy["Action"]))
            stored.append(copy)
        stored.append({"Sid": "OwnersOwn", "Effect": "Allow", "Principal": {"AWS": f"arn:aws:iam::{ACCOUNT}:root"},
                       "Action": "s3:GetObject", "Resource": "arn:aws:s3:::team-data/other/*"})
        assert bap.missing_statements(json.dumps({"Statement": stored}), expected) == []

    def test_a_changed_statement_is_missing(self):
        expected = bap.bucket_policy_statements(row(), deployment())
        stored = json.loads(json.dumps(expected))
        listing = by_sid(stored, "VamsList")
        listing["Condition"]["StringLikeIfExists"] = listing["Condition"].pop("StringLike")
        assert bap.missing_statements(json.dumps({"Statement": stored}), expected) == [listing["Sid"]]

    def test_no_policy_misses_every_statement(self):
        expected = bap.bucket_policy_statements(row(), deployment())
        assert bap.missing_statements("", expected) == [s["Sid"] for s in expected]


@pytest.mark.unit
class TestDeploymentContext:
    def _env(self, **over):
        context = {"partition": "aws", "accountId": ACCOUNT, "stackName": STACK, "validationRoleArn": VALIDATION_ROLE,
                   "rulesRoleArn": RULES_ROLE, "roleNamePrefix": "", "precreatedRoles": False,
                   "presignedAllowedIpRanges": [], "presignedAllowedVpceIds": []}
        context.update(over)
        return {bap.ENV_ACCESS_POLICY_CONTEXT: json.dumps(context)}

    def test_the_environment_value_is_read(self):
        d = bap.deployment_from_environment(self._env(roleNamePrefix="vp", precreatedRoles=True,
                                                      presignedAllowedIpRanges=["192.0.2.0/24"]), "https://w")
        assert (d.role_name_prefix, d.precreated_roles, d.presigned_allowed_ip_ranges, d.web_origin) == (
            "vp", True, ("192.0.2.0/24",), "https://w")

    @pytest.mark.parametrize("over", [
        {"partition": "aws*"}, {"accountId": "12"}, {"stackName": "a*"}, {"stackName": ""},
        {"validationRoleArn": f"arn:aws:iam::{ACCOUNT}:user/x"}, {"roleNamePrefix": "a*"},
    ])
    def test_a_value_no_policy_may_hold_is_refused(self, over):
        with pytest.raises(bap.AccessPolicyError):
            bap.deployment_from_environment(self._env(**over))

    def test_a_missing_value_is_refused(self):
        with pytest.raises(bap.AccessPolicyError):
            bap.deployment_from_environment({})

    @pytest.mark.parametrize("bad", [{"bucketName": "Bad*"}, {"baseAssetsPrefix": "a*/"}, {"bucketRegion": "x"}])
    def test_a_row_value_no_policy_may_hold_is_refused(self, bad):
        with pytest.raises(bap.AccessPolicyError):
            bap.generate_access_policy({**row(), **bad}, deployment())
