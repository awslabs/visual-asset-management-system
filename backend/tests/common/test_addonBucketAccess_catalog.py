# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Asset Data Catalog's contribution to the run-time bucket access policy (#3315).

The contribution is read from backend/tests/fixtures/catalogRuntimeBucketContribution.json, which
infra/test/addon/assetDataCatalog/catalogRuntimeBucketAccess.test.ts keeps equal to the CDK's entry, so the policy
built here is the policy a deployment with the add-on on generates. Pinned:
- every Sid is unique and starts with Vams; every object resource is `<bucket>/<registration prefix>*/.vams-catalog/...`;
- the ACL condition is on the PutObject statements and on no other statement; no statement grants DeleteObject;
  DeleteObjectVersion appears once, for the write tier only;
- every statement carries the account, the stack tag and the catalog tag, so a role without the catalog tag (a
  read-only role with the read tag only) matches none of them;
- the key statement is shared per key and names GenerateDataKey for the writing tiers only;
- a policy applied before the add-on was turned on is reported as missing the catalog statements.
"""

import json
import os

import pytest

from backend.backend.common import addonBucketAccess as lane
from backend.backend.common import bucketAccessPolicy as bap
from backend.tests.common.test_bucketAccessPolicy import ACCOUNT, KEY, STACK, deployment, row

FIXTURE = os.path.join(os.path.dirname(os.path.dirname(__file__)), "fixtures", "catalogRuntimeBucketContribution.json")
TAG = "aws:PrincipalTag/vams:assetBucketsCatalog"


def contribution():
    with open(FIXTURE) as handle:
        return json.load(handle)


def with_catalog(**over):
    return deployment(addon_contributions=lane.parse_contributions([contribution()]), **over)


def catalog_statements(**kw):
    return [s for s in bap.bucket_policy_statements(row(**kw), with_catalog()) if s["Sid"].startswith("VamsCatalog")]


def actions(statement):
    return statement["Action"] if isinstance(statement["Action"], list) else [statement["Action"]]


@pytest.mark.unit
class TestCatalogContribution:
    def test_the_fixture_is_a_valid_contribution(self):
        parsed = lane.parse_contributions([contribution()])
        assert [c.id for c in parsed] == ["Catalog"] and parsed[0].tag_key == "vams:assetBucketsCatalog"

    def test_sids_are_unique_and_prefixed(self):
        statements = bap.bucket_policy_statements(row(key=KEY), with_catalog())
        sids = [s["Sid"] for s in statements] + [s["Sid"] for s in bap.key_policy_statements(row(key=KEY), with_catalog())]
        assert len(sids) == len(set(sids)) and all(s.startswith("Vams") for s in sids)

    def test_object_resources_stay_inside_catalog_folders_of_the_registration(self):
        for statement in catalog_statements():
            if statement["Resource"] == "arn:aws:s3:::team-data":
                continue
            resources = statement["Resource"] if isinstance(statement["Resource"], list) else [statement["Resource"]]
            for resource in resources:
                assert resource in ("arn:aws:s3:::team-data/projects/*/.vams-catalog/*",
                                    "arn:aws:s3:::team-data/projects/*/.vams-catalog/tables/*",
                                    "arn:aws:s3:::team-data/projects/*/.vams-catalog/ros2/*",
                                    "arn:aws:s3:::team-data/projects/*/.vams-catalog/schema.json"), resource

    def test_a_root_registration_has_no_prefix(self):
        writes = [s for s in catalog_statements(prefix="") if s["Sid"].startswith("VamsCatalogWrite")]
        assert len(writes) == 2
        for statement in writes:
            assert statement["Resource"] == "arn:aws:s3:::team-data/*/.vams-catalog/*"

    def test_acl_condition_only_on_put_object(self):
        for statement in catalog_statements():
            acl = statement["Condition"]["StringEquals"].get("s3:x-amz-acl")
            if acl is not None:
                assert acl == "bucket-owner-full-control" and actions(statement) == ["s3:PutObject"]
            if "s3:PutObject" in actions(statement):
                assert acl == "bucket-owner-full-control", statement["Sid"]

    def test_no_delete_object_and_one_version_delete_for_the_write_tier(self):
        deletes = []
        for statement in catalog_statements():
            assert "s3:DeleteObject" not in actions(statement) and "s3:PutObjectAcl" not in actions(statement)
            if "s3:DeleteObjectVersion" in actions(statement):
                deletes.append(statement)
        assert len(deletes) == 1
        assert deletes[0]["Condition"]["StringEquals"][TAG] == "write"
        assert deletes[0]["Resource"] == "arn:aws:s3:::team-data/projects/*/.vams-catalog/*"

    def test_every_statement_needs_the_account_the_stack_and_a_catalog_tier(self):
        for statement in catalog_statements():
            equals = statement["Condition"]["StringEquals"]
            assert equals["aws:PrincipalAccount"] == ACCOUNT
            assert equals[f"aws:PrincipalTag/{bap.STACK_TAG}"] == STACK
            assert TAG in equals
            # the core tags are not what admits a role to a catalog statement
            assert f"aws:PrincipalTag/{bap.READ_TAG}" not in equals and f"aws:PrincipalTag/{bap.WRITE_TAG}" not in equals
            assert statement["Condition"]["ArnLike"]["aws:PrincipalArn"] == f"arn:aws:iam::{ACCOUNT}:role/*"

    def test_tiers_per_statement(self):
        by = {s["Sid"][len("VamsCatalog"):-8]: s["Condition"]["StringEquals"][TAG] for s in catalog_statements()}
        assert by["Stage"] == "stage" and by["StageAbort"] == "stage"
        assert by["Write"] == "write" and by["WriteAbort"] == "write" and by["PurgeVersions"] == "write"
        assert by["Ros2"] == "ros2" and by["Ros2Abort"] == "ros2" and by["Schema"] == "schema"
        assert sorted(by["Inspect"]) == ["gate", "stage", "write"]

    def test_inspect_is_bucket_wide_and_read_only(self):
        inspect = [s for s in catalog_statements() if s["Sid"].startswith("VamsCatalogInspect")]
        assert len(inspect) == 1 and inspect[0]["Resource"] == "arn:aws:s3:::team-data"
        assert sorted(actions(inspect[0])) == ["s3:GetBucketVersioning", "s3:GetEncryptionConfiguration"]

    def test_key_statement(self):
        statements = [s for s in bap.key_policy_statements(row(key=KEY), with_catalog()) if "Catalog" in s["Sid"]]
        assert len(statements) == 1 and statements[0]["Action"] == "kms:GenerateDataKey*"
        assert statements[0]["Condition"]["StringEquals"][TAG] == ["ros2", "schema", "stage", "write"]
        assert statements[0]["Condition"]["StringEquals"]["kms:ViaService"] == "s3.us-east-1.amazonaws.com"
        assert bap.key_policy_statements(row(), with_catalog()) == []

    def test_add_on_off_generates_the_core_policy(self):
        assert bap.bucket_policy_statements(row(key=KEY), deployment()) == [
            s for s in bap.bucket_policy_statements(row(key=KEY), with_catalog()) if "Catalog" not in s["Sid"]]

    def test_an_old_policy_misses_the_catalog_statements_only_while_the_add_on_is_on(self):
        old = json.dumps({"Version": "2012-10-17", "Statement": bap.bucket_policy_statements(row(), deployment())})
        missing = bap.missing_statements(old, bap.bucket_policy_statements(row(), with_catalog()))
        assert missing and all(sid.startswith("VamsCatalog") for sid in missing)
        assert bap.missing_statements(old, bap.bucket_policy_statements(row(), deployment())) == []

    def test_a_policy_with_the_pre_rename_catalog_statements_is_reported_missing(self):
        # A bucket policy applied from a build that named the folder `catalog/` grants nothing on `.vams-catalog/`:
        # the validation's bucketPolicy check reports it, and a catalog run that hits the denial points there.
        current = bap.bucket_policy_statements(row(), with_catalog())
        old = json.loads(json.dumps(current).replace("/.vams-catalog/", "/catalog/"))
        missing = bap.missing_statements(json.dumps({"Version": "2012-10-17", "Statement": old}), current)
        assert missing and all(sid.startswith("VamsCatalog") for sid in missing)
