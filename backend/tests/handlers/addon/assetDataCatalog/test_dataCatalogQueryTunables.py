# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The values spike S4 (the session policy against Athena, Glue, the results bucket and the key) sets. Each lives in
ONE constant of ``dataCatalogQueryCredentials``, and the behaviour follows it: these tests change each one and check
the code reads it, so a spike result is a one-line change. The pinned values are the reviewed ones; a spike result
that changes one updates its line here in the same commit. The S1 values are in
test_dataCatalogQueryUnionTunables.py."""

import json

import pytest

from backend.backend.handlers.addon.assetDataCatalog import dataCatalogQueryCredentials as creds

pytestmark = pytest.mark.unit

REVIEWED = {
    "MAX_SESSION_POLICY_CHARS": 2048,
    "EXACT_PREFIX_LIMIT": 16,
    "EXACT_DATABASE_ASSETS": 4,
    "MIN_SESSION_SECONDS": 900,
    "MAX_CHAINED_SESSION_SECONDS": 3600,
    "SESSION_MARGIN_SECONDS": 300,
    "SESSION_ATHENA_ACTIONS": ("athena:StartQueryExecution", "athena:GetQueryExecution"),
    "SESSION_GLUE_ACTIONS": ("glue:GetDatabase", "glue:GetTable", "glue:GetPartition", "glue:GetPartitions"),
    "SESSION_DATA_OBJECT_ACTIONS": ("s3:GetObject", "s3:GetObjectVersion"),
    "SESSION_DATA_BUCKET_ACTIONS": ("s3:ListBucket",),
    "SESSION_DATA_BUCKET_LOCATION_ACTIONS": ("s3:GetBucketLocation",),
    "SESSION_RESULTS_OBJECT_ACTIONS": ("s3:GetObject", "s3:PutObject", "s3:AbortMultipartUpload",
                                       "s3:ListMultipartUploadParts"),
    "SESSION_RESULTS_BUCKET_ACTIONS": ("s3:ListBucket", "s3:GetBucketLocation", "s3:ListBucketMultipartUploads"),
    "SESSION_KMS_ACTIONS": ("kms:Decrypt", "kms:GenerateDataKey*"),
}

FIXED = dict(partition="aws", region="us-east-1", account="111122223333", workgroup="wg", glue_database="db",
             results=creds.S3Grant("results", "athena/"), kms_key_arn="arn:aws:kms:us-east-1:111122223333:key/k")
ONE = dict(glue_tables=["t"], s3=[creds.S3Grant("b", "a1/.vams-catalog/")])


@pytest.mark.parametrize("name", list(REVIEWED))
def test_the_value_is_the_reviewed_one(name):
    assert getattr(creds, name) == REVIEWED[name]


@pytest.mark.parametrize("name", [n for n in REVIEWED if n.startswith("SESSION_") and n.endswith("_ACTIONS")])
def test_each_action_constant_is_what_its_statement_grants(monkeypatch, name):
    marker = REVIEWED[name] + ("ec2:DescribeTags",)  # any extra action: it must show up in exactly one statement
    monkeypatch.setattr(creds, name, marker)
    statements = json.loads(creds.build_session_policy(**ONE, **FIXED))["Statement"]
    granted = [s for s in statements if s["Action"] == list(marker)]
    assert len(granted) == 1


def test_the_exact_prefix_limit_moves_the_ladder(monkeypatch):
    grants = [creds.S3Grant("b", f"{i}/.vams-catalog/") for i in range(4)]
    kwargs = dict(exact=grants, coarse=creds.coarse_catalog_grants(["b"]), exact_tables=["t"], coarse_tables=["t"],
                  **FIXED)
    monkeypatch.setattr(creds, "EXACT_PREFIX_LIMIT", 4)
    assert creds.ladder_policy(**kwargs)[1] == "exact"
    monkeypatch.setattr(creds, "EXACT_PREFIX_LIMIT", 3)
    assert creds.ladder_policy(**kwargs)[1] == "tables"  # the per-bucket wildcard, the tables still named


def test_the_size_limit_is_the_refusal_point(monkeypatch):
    text = creds.build_session_policy(**ONE, **FIXED)
    monkeypatch.setattr(creds, "MAX_SESSION_POLICY_CHARS", len(text))
    creds.build_session_policy(**ONE, **FIXED)
    monkeypatch.setattr(creds, "MAX_SESSION_POLICY_CHARS", len(text) - 1)
    with pytest.raises(creds.ScopedCredentialsUnavailable):
        creds.build_session_policy(**ONE, **FIXED)


def test_the_session_length_constants(monkeypatch):
    monkeypatch.setattr(creds, "SESSION_MARGIN_SECONDS", 600)
    monkeypatch.setattr(creds, "MAX_CHAINED_SESSION_SECONDS", 1800)
    monkeypatch.setattr(creds, "MIN_SESSION_SECONDS", 1000)
    assert creds.session_seconds(300) == 1000
    assert creds.session_seconds(600) == 1200
    assert creds.session_seconds(1800) == 1800
