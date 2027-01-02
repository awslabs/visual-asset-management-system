# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Session-scoped credentials for the query start (#3188): the policy builder, the prefix ladder, the size bound,
and the start route failing closed (503, no slot, no record, no Athena call) when no session can be had."""

import json
from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError

from backend.backend.handlers.addon.assetDataCatalog import dataCatalogKeys as keys
from backend.backend.handlers.addon.assetDataCatalog import dataCatalogQueryCredentials as creds
from backend.backend.handlers.addon.assetDataCatalog import dataCatalogQueryService as svc

from .query_lifecycle_world import A, BUCKET, D, a4, a6, make_world

pytestmark = pytest.mark.unit

FIXED = dict(partition="aws", region="us-east-1", account="111122223333", workgroup="vams-dc-wg",
             glue_database="vams_data_catalog_0123456789ab", results=creds.S3Grant("results-bkt", "athena/"),
             kms_key_arn="arn:aws:kms:us-east-1:111122223333:key/0000aaaa-bbbb-cccc-dddd-eeeeffff0000")
ROLE_ARN = "arn:aws:iam::111122223333:role/vams-dataCatalogQueryService-us-east-1"


def statements(text):
    return json.loads(text)["Statement"]


# ---- the builder ------------------------------------------------------------------------------------------------

def test_the_policy_names_only_what_the_statement_reads():
    text = creds.build_session_policy(glue_tables=["a_x_imu"], s3=[creds.S3Grant("bkt", "a1/.vams-catalog/")], **FIXED)
    st = statements(text)
    objects = next(s for s in st if s["Action"] == ["s3:GetObject", "s3:GetObjectVersion"])
    assert objects["Resource"] == ["arn:aws:s3:::bkt/a1/.vams-catalog/*"]
    listing = next(s for s in st if s.get("Condition"))
    assert listing["Resource"] == "arn:aws:s3:::bkt"
    assert listing["Condition"] == {"StringLike": {"s3:prefix": ["a1/.vams-catalog/*"]}}
    glue = next(s for s in st if "glue:GetTable" in s["Action"])
    assert "arn:aws:glue:us-east-1:111122223333:table/vams_data_catalog_0123456789ab/a_x_imu" in glue["Resource"]
    assert not any(r.endswith("table/vams_data_catalog_0123456789ab/*") for r in glue["Resource"])
    assert any(s["Action"] == ["kms:Decrypt", "kms:GenerateDataKey*"] for s in st)
    assert all(s["Effect"] == "Allow" for s in st) and "\"*\"" not in text


def test_no_key_means_no_kms_statement_and_partition_is_used():
    text = creds.build_session_policy(glue_tables=["t"], s3=[creds.S3Grant("bkt", "a1/.vams-catalog/")],
                                      **{**FIXED, "kms_key_arn": None, "partition": "aws-us-gov"})
    assert "kms:" not in text and "arn:aws-us-gov:s3:::bkt" in text and "arn:aws:" not in text


@pytest.mark.parametrize("bucket,prefix", [("", "a/"), ("b/c", "a/"), ("b*", "a/"), ("b", "/a/")])
def test_a_bad_grant_is_refused(bucket, prefix):
    with pytest.raises(creds.ScopedCredentialsUnavailable):
        creds.S3Grant(bucket, prefix)


def test_nothing_to_grant_is_refused():
    with pytest.raises(creds.ScopedCredentialsUnavailable):
        creds.build_session_policy(glue_tables=["t"], s3=[], **FIXED)


def test_the_worst_exact_case_fits_or_falls_to_the_coarse_rung():
    exact = [creds.S3Grant("vams-asset-bucket-123456789012-us-east-1", f"assets/recording-{i:04d}/.vams-catalog/")
             for i in range(creds.EXACT_PREFIX_LIMIT)]
    tables = [f"a_{'f' * 32}_imu_{i}" for i in range(creds.EXACT_PREFIX_LIMIT)]
    coarse = creds.coarse_catalog_grants(["vams-asset-bucket-123456789012-us-east-1"], "imu")
    text, rung = creds.ladder_policy(exact=exact, coarse=coarse, exact_tables=tables, coarse_tables=["a_*_imu"],
                                     **FIXED)
    assert len(text) <= creds.MAX_SESSION_POLICY_CHARS
    # Neither 16 exact prefixes nor the per-bucket wildcard with 16 tables named fit with the fixed statements.
    assert rung == "coarse"
    assert "/*/.vams-catalog/tables/imu/*" in text and "a_*_imu" in text


def test_over_the_exact_limit_goes_coarse_even_when_short():
    exact = [creds.S3Grant("b", f"{i}/.vams-catalog/") for i in range(creds.EXACT_PREFIX_LIMIT + 1)]
    text, rung = creds.ladder_policy(exact=exact, coarse=creds.coarse_catalog_grants(["b"]), exact_tables=["t"],
                                     coarse_tables=["t"], **FIXED)
    assert rung == "tables" and "arn:aws:s3:::b/*/.vams-catalog/*" in text


def test_a_small_exact_case_stays_exact():
    _text, rung = creds.ladder_policy(exact=[creds.S3Grant("b", "a1/.vams-catalog/")],
                                      coarse=creds.coarse_catalog_grants(["b"]),
                                      exact_tables=["t"], coarse_tables=["t"], **FIXED)
    assert rung == "exact"


def test_even_the_coarse_rung_has_a_ceiling():
    coarse = creds.coarse_catalog_grants([f"bucket-{i:03d}-with-a-long-name-for-the-test" for i in range(40)])
    with pytest.raises(creds.ScopedCredentialsUnavailable):
        creds.ladder_policy(exact=[], coarse=coarse, exact_tables=["t"], coarse_tables=["t"], **FIXED)


# The real text arithmetic of the exact rung, with deployment-shaped names: a CDK-named asset bucket, the 32-hex
# asset key, an asset root of 36 characters, the workgroup, Glue database and results bucket of a deployment.
SHAPED = dict(partition="aws", region="us-east-1", account="111122223333",
              workgroup="vams-core-demo-us-east-1-data-catalog", glue_database="vams_data_catalog_0123456789ab",
              results=creds.S3Grant("vams-core-demo-us-east-1-dataccatalogresults-0123456789ab", "athena-results/"))
SHAPED_BUCKET = "vams-core-demo-us-east-1-assetbucket1d025086-0123456789ab"


def _branches(n, table="imu"):
    """``n`` assets' exact grants and Glue tables: a union branch each (``table``), or ``file_index`` (``None``)."""
    exact = [creds.asset_catalog_grant(SHAPED_BUCKET, f"{'x' * 32}{i:03d}/", table) for i in range(n)]
    tables = [f"a_{'f' * 29}{i:03d}_{table}" for i in range(n)] if table else ["file_index"]
    return exact, tables


@pytest.mark.parametrize("table,most", [("imu", 2), (None, creds.EXACT_DATABASE_ASSETS)])
@pytest.mark.parametrize("kms", [None, FIXED["kms_key_arn"]])
def test_the_exact_rung_capacity_is_the_text_arithmetic(kms, table, most):
    """fixed + n * per_asset <= MAX_SESSION_POLICY_CHARS decides how many assets the exact rung holds, and the ladder
    agrees with the arithmetic at n and n + 1. A union branch also names its Glue table, so it costs more."""
    sizes = []
    for n in (1, 2):
        exact, tables = _branches(n, table)
        sizes.append(len(creds.build_session_policy(glue_tables=tables, s3=exact, kms_key_arn=kms, **SHAPED)))
    per_asset = sizes[1] - sizes[0]
    fixed = sizes[0] - per_asset
    fits = (creds.MAX_SESSION_POLICY_CHARS - fixed) // per_asset
    assert per_asset > 0 and 1 <= fits <= most <= creds.EXACT_DATABASE_ASSETS
    coarse = creds.coarse_catalog_grants([SHAPED_BUCKET], table)
    coarse_tables = [f"a_*_{table}"] if table else ["file_index"]
    for n, rung in ((fits, "exact"), (fits + 1, "tables")):
        exact, tables = _branches(n, table)
        assert creds.ladder_policy(exact=exact, coarse=coarse, exact_tables=tables, coarse_tables=coarse_tables,
                                   kms_key_arn=kms, **SHAPED)[1] == rung, n


def test_the_ladder_order_is_exact_then_tables_then_coarse():
    exact, tables = _branches(1)
    coarse = creds.coarse_catalog_grants([SHAPED_BUCKET], "imu")
    policies = creds.ladder_policies(exact=exact, coarse=coarse, exact_tables=tables, coarse_tables=["a_*_imu"],
                                     kms_key_arn=None, **SHAPED)
    assert [rung for _text, rung in policies] == ["exact", "tables", "coarse"]
    assert all(len(text) <= creds.MAX_SESSION_POLICY_CHARS for text, _rung in policies)


@pytest.mark.parametrize("root,table", [("a*/", "imu"), ("a?/", "imu"), ("a/", "im*"), ("", "imu")])
def test_an_asset_catalog_grant_refuses_wildcards(root, table):
    with pytest.raises(creds.ScopedCredentialsUnavailable):
        creds.asset_catalog_grant("b", root, table)


@pytest.mark.parametrize("runtime,seconds", [(30, 900), (600, 900), (1800, 2100), (5000, 3600)])
def test_session_length_covers_the_runtime_cap(runtime, seconds):
    assert creds.session_seconds(runtime) == seconds


@pytest.mark.parametrize("uri,expected", [
    ("s3://bkt/a1/data/", creds.S3Grant("bkt", "a1/data/")),
    ("s3://bkt/a1/data", creds.S3Grant("bkt", "a1/data/")),
    ("s3://bkt/a*/", None), ("https://x/y", None), ("", None), (None, None)])
def test_s3_location(uri, expected):
    assert creds.s3_location(uri) == expected


class FakeSts:
    def __init__(self, error=None):
        self.error = error
        self.calls = []

    def assume_role(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return {"Credentials": {"AccessKeyId": "AK", "SecretAccessKey": "SK", "SessionToken": "ST"}}


def test_assume_names_the_query_not_the_user():
    sts = FakeSts()
    creds.assume_scoped(sts, role_arn=ROLE_ARN, policy="{}", query_id="q" * 32, duration_seconds=900)
    assert sts.calls[0]["RoleSessionName"] == "dcq-" + "q" * 32
    assert sts.calls[0]["RoleArn"] == ROLE_ARN and sts.calls[0]["DurationSeconds"] == 900


@pytest.mark.parametrize("error", [ClientError({"Error": {"Code": "AccessDenied", "Message": "m"}}, "AssumeRole"),
                                   EndpointConnectionError(endpoint_url="https://sts")])
def test_assume_failures_are_unavailable(error):
    with pytest.raises(creds.ScopedCredentialsUnavailable):
        creds.assume_scoped(FakeSts(error), role_arn=ROLE_ARN, policy="{}", query_id="q", duration_seconds=900)


# ---- the start route --------------------------------------------------------------------------------------------

UNAVAILABLE_STATUS = 503
SENSOR = [("relative_key", "string"), ("version_id", "string"), ("log_time_ns", "bigint"), ("i", "bigint")]


@pytest.fixture
def world(monkeypatch):
    with make_world(monkeypatch) as w:
        w.sts = FakeSts()
        w.athena_clients = []

        def client(service, **kwargs):
            assert service == "athena"
            w.athena_clients.append({k: v for k, v in kwargs.items() if k != "config"})
            return w.athena

        monkeypatch.setattr(svc, "SCOPED_CREDENTIALS_ON", True)
        monkeypatch.setattr(svc, "sts_client", w.sts)
        monkeypatch.setattr(svc, "boto3", SimpleNamespace(client=client))
        monkeypatch.setenv("DATA_CATALOG_QUERY_ROLE_ARN", ROLE_ARN)
        monkeypatch.setenv("DATA_CATALOG_QUERY_RESULTS_LOCATION", "s3://results-bkt/athena/")
        monkeypatch.setenv("AWS_REGION", "us-east-1")
        monkeypatch.delenv("DATA_CATALOG_QUERY_KMS_KEY_ARN", raising=False)
        yield w


def policy_of(world):
    return json.loads(world.sts.calls[-1]["Policy"])


def object_resources(policy):
    return next(s for s in policy["Statement"] if s["Action"] == ["s3:GetObject", "s3:GetObjectVersion"])["Resource"]


def test_an_asset_catalog_table_starts_with_its_catalog_folder_only(world):
    world.asset()
    world.table(A, "imu", columns=SENSOR)
    response = world.run(a4({"table": "imu", "select": [{"kind": "column", "ref": {"column": "i"}}]}))
    assert response["statusCode"] == 200, response["body"]
    assert object_resources(policy_of(world)) == [f"arn:aws:s3:::{BUCKET}/{A}/.vams-catalog/*"]
    assert world.athena_clients == [{"aws_access_key_id": "AK", "aws_secret_access_key": "SK",
                                     "aws_session_token": "ST"}]
    assert len(world.athena.started) == 1


def test_an_in_place_table_also_gets_its_data_folder(world):
    world.asset()
    world.table(A, "frames", source="inPlace", columns=[("x", "bigint")])
    name = f"a_{keys.asset_key(D, A)}_frames"
    world.glue.tables[name]["StorageDescriptor"]["Location"] = f"s3://{BUCKET}/{A}/frames/"
    response = world.run(a4({"table": "frames", "select": [{"kind": "column", "ref": {"column": "x"}}]}))
    assert response["statusCode"] == 200, response["body"]
    assert object_resources(policy_of(world)) == [f"arn:aws:s3:::{BUCKET}/{A}/.vams-catalog/*",
                                                  f"arn:aws:s3:::{BUCKET}/{A}/frames/*"]


@pytest.mark.parametrize("folder", ["frames/", "data/csv/", "deep/er/jsonl/"])
def test_in_place_tables_in_any_sub_folder_keep_working(world, folder):
    """The case that broke a static narrowing to .vams-catalog/: CSV, Parquet and JSON Lines tables read in place."""
    world.asset()
    world.table(A, "frames", source="inPlace", columns=[("x", "bigint")])
    name = f"a_{keys.asset_key(D, A)}_frames"
    world.glue.tables[name]["StorageDescriptor"]["Location"] = f"s3://{BUCKET}/{A}/{folder}"
    response = world.run(a4({"table": "frames", "select": [{"kind": "column", "ref": {"column": "x"}}]}))
    assert response["statusCode"] == 200, response["body"]
    assert f"arn:aws:s3:::{BUCKET}/{A}/{folder}*" in object_resources(policy_of(world))


def test_a_catalog_table_reads_only_the_catalog_folder(world):
    world.asset()
    world.table(A, "user_parquet", source="catalog", columns=[("x", "bigint")])
    response = world.run(a4({"table": "user_parquet", "select": [{"kind": "column", "ref": {"column": "x"}}]}))
    assert response["statusCode"] == 200, response["body"]
    assert object_resources(policy_of(world)) == [f"arn:aws:s3:::{BUCKET}/{A}/.vams-catalog/*"]


def test_an_in_place_location_outside_the_asset_fails_closed(world):
    world.asset()
    world.table(A, "frames", source="inPlace", columns=[("x", "bigint")])
    name = f"a_{keys.asset_key(D, A)}_frames"
    world.glue.tables[name]["StorageDescriptor"]["Location"] = f"s3://{BUCKET}/other-asset/frames/"
    response = world.run(a4({"table": "frames", "select": [{"kind": "column", "ref": {"column": "x"}}]}))
    assert response["statusCode"] == UNAVAILABLE_STATUS
    assert world.sts.calls == [] and world.athena.started == []
    assert world.rows("SLOT#") == [] and world.rows("QUERY#") == []


def listing_prefixes(policy):
    return next(s for s in policy["Statement"] if s.get("Condition"))["Condition"]["StringLike"]["s3:prefix"]


def test_a_database_file_index_query_over_two_assets_names_their_own_catalog_folders(world):
    """P-3 (live): the database query named ``<bucket>/*/.vams-catalog/*``. Two assets fit the exact rung."""
    world.asset()
    world.asset("a2")
    response = world.run(a6())
    assert response["statusCode"] == 200, response["body"]
    policy = policy_of(world)
    assert object_resources(policy) == [f"arn:aws:s3:::{BUCKET}/{A}/.vams-catalog/*", f"arn:aws:s3:::{BUCKET}/a2/.vams-catalog/*"]
    assert listing_prefixes(policy) == [f"{A}/.vams-catalog/*", "a2/.vams-catalog/*"]
    assert "/*/" not in json.dumps(policy)
    glue = next(s for s in policy["Statement"] if "glue:GetTable" in s["Action"])["Resource"]
    assert glue[-1].endswith("/file_index")


def test_a_union_over_two_assets_names_their_own_table_folders(world):
    """P-3 (live): the union named ``<bucket>/*/.vams-catalog/tables/<table>/*``; two branches fit the exact rung."""
    for asset_id in ("r1", "r2"):
        world.asset(asset_id)
        world.table(asset_id, "imu", columns=SENSOR)
    response = world.run(a6({"table": "imu", "select": [{"kind": "column", "ref": {"column": "i"}}]}))
    assert response["statusCode"] == 200, response["body"]
    policy = policy_of(world)
    assert object_resources(policy) == [f"arn:aws:s3:::{BUCKET}/r1/.vams-catalog/tables/imu/*",
                                        f"arn:aws:s3:::{BUCKET}/r2/.vams-catalog/tables/imu/*"]
    assert listing_prefixes(policy) == ["r1/.vams-catalog/tables/imu/*", "r2/.vams-catalog/tables/imu/*"]
    assert "/*/" not in json.dumps(policy)
    glue = next(s for s in policy["Statement"] if "glue:GetTable" in s["Action"])["Resource"]
    assert sum(1 for r in glue if r.endswith("_imu")) == 2 and not any("a_*_" in r for r in glue)


def test_a_union_too_large_for_the_exact_rung_names_its_branch_tables_on_the_bucket_wildcard(world):
    names = [f"recording-{i:02d}" for i in range(creds.EXACT_DATABASE_ASSETS + 1)]
    for asset_id in names:
        world.asset(asset_id)
        world.table(asset_id, "imu", columns=SENSOR)
    response = world.run(a6({"table": "imu", "select": [{"kind": "column", "ref": {"column": "i"}}]}))
    assert response["statusCode"] == 200, response["body"]
    policy = policy_of(world)
    assert object_resources(policy) == [f"arn:aws:s3:::{BUCKET}/*/.vams-catalog/tables/imu/*"]
    glue = next(s for s in policy["Statement"] if "glue:GetTable" in s["Action"])["Resource"]
    assert sum(1 for r in glue if r.endswith("_imu")) == len(names) and not any("a_*_" in r for r in glue)


def test_assets_whose_prefixes_do_not_fit_fall_to_the_bucket_wildcard(world):
    for asset_id in [f"recording-{'x' * 120}-{i}" for i in range(creds.EXACT_DATABASE_ASSETS)]:
        world.asset(asset_id)
        world.table(asset_id, "imu", columns=SENSOR)
    response = world.run(a6({"table": "imu", "select": [{"kind": "column", "ref": {"column": "i"}}]}))
    assert response["statusCode"] == 200, response["body"]
    assert object_resources(policy_of(world)) == [f"arn:aws:s3:::{BUCKET}/*/.vams-catalog/tables/imu/*"]


def test_the_exact_database_assets_bound_decides_when_rows_are_read(world, monkeypatch):
    """EXACT_DATABASE_ASSETS is read at call time: with 1, a union over two assets reads no rows for the exact rung."""
    for asset_id in ("r1", "r2"):
        world.asset(asset_id)
        world.table(asset_id, "imu", columns=SENSOR)
    monkeypatch.setattr(creds, "EXACT_DATABASE_ASSETS", 1)
    response = world.run(a6({"table": "imu", "select": [{"kind": "column", "ref": {"column": "i"}}]}))
    assert response["statusCode"] == 200, response["body"]
    assert object_resources(policy_of(world)) == [f"arn:aws:s3:::{BUCKET}/*/.vams-catalog/tables/imu/*"]


def test_an_asset_query_never_has_a_wildcard_asset_segment(world):
    world.asset()
    world.table(A, "imu", columns=SENSOR)
    response = world.run(a4({"table": "imu", "select": [{"kind": "column", "ref": {"column": "i"}}]}))
    assert response["statusCode"] == 200, response["body"]
    policy = policy_of(world)
    assert listing_prefixes(policy) == [f"{A}/.vams-catalog/*"]
    assert "/*/" not in json.dumps(policy)


def test_an_asset_query_has_no_wider_rung_to_fall_to():
    """The asset grant is the same on every rung, so no rung of an asset query holds a wildcard asset segment."""
    exact = [creds.S3Grant("b", "a1/.vams-catalog/")]
    policies = creds.ladder_policies(exact=exact, coarse=exact, exact_tables=["t"], coarse_tables=["t"], **FIXED)
    assert [rung for _text, rung in policies] == ["exact"]


PACKED = ClientError({"Error": {"Code": "PackedPolicyTooLarge", "Message": "m"}}, "AssumeRole")


class RefusingSts(FakeSts):
    """Refuses the first ``refusals`` policies for their packed size, then answers."""

    def __init__(self, refusals):
        super().__init__()
        self.refusals = refusals

    def assume_role(self, **kwargs):
        self.calls.append(kwargs)
        if len(self.calls) <= self.refusals:
            raise PACKED
        return {"Credentials": {"AccessKeyId": "AK", "SecretAccessKey": "SK", "SessionToken": "ST"}}


def test_a_packed_size_refusal_is_its_own_error():
    with pytest.raises(creds.SessionPolicyTooLarge):
        creds.assume_scoped(FakeSts(PACKED), role_arn=ROLE_ARN, policy="{}", query_id="q", duration_seconds=900)


def test_a_packed_size_refusal_moves_to_the_next_rung(world, monkeypatch):
    for asset_id in ("r1", "r2"):
        world.asset(asset_id)
        world.table(asset_id, "imu", columns=SENSOR)
    sts = RefusingSts(1)
    monkeypatch.setattr(svc, "sts_client", sts)
    response = world.run(a6({"table": "imu", "select": [{"kind": "column", "ref": {"column": "i"}}]}))
    assert response["statusCode"] == 200, response["body"]
    first, second = (json.loads(call["Policy"]) for call in sts.calls)
    assert object_resources(first)[0].endswith("/r1/.vams-catalog/tables/imu/*")
    assert object_resources(second) == [f"arn:aws:s3:::{BUCKET}/*/.vams-catalog/tables/imu/*"]


def test_a_packed_size_refusal_of_every_rung_fails_closed(world, monkeypatch):
    world.asset()
    world.table(A, "imu", columns=SENSOR)
    sts = RefusingSts(10)
    monkeypatch.setattr(svc, "sts_client", sts)
    response = world.run(a4({"table": "imu", "select": [{"kind": "column", "ref": {"column": "i"}}]}))
    assert response["statusCode"] == UNAVAILABLE_STATUS
    assert len(sts.calls) == 1  # an asset query has one rung, so it is not retried wider
    assert world.athena.started == [] and world.rows("SLOT#") == [] and world.rows("QUERY#") == []


@pytest.mark.parametrize("error", [ClientError({"Error": {"Code": "AccessDenied", "Message": "m"}}, "AssumeRole"),
                                   ClientError({"Error": {"Code": "Throttling", "Message": "m"}}, "AssumeRole"),
                                   EndpointConnectionError(endpoint_url="https://sts")])
def test_no_session_fails_closed_with_nothing_left(world, error):
    world.asset()
    world.sts.error = error
    response = world.run(a4({"table": "file_index", "select": [{"kind": "column", "ref": {"column": "file_name"}}]}))
    assert response["statusCode"] == UNAVAILABLE_STATUS
    assert "AccessDenied" not in response["body"] and "Throttling" not in response["body"]
    assert world.athena.started == [] and world.athena_clients == []
    assert world.rows("SLOT#") == [] and world.rows("QUERY#") == []


@pytest.mark.parametrize("env", ["DATA_CATALOG_QUERY_ROLE_ARN", "DATA_CATALOG_QUERY_RESULTS_LOCATION"])
def test_missing_settings_fail_closed(world, monkeypatch, env):
    world.asset()
    monkeypatch.delenv(env)
    response = world.run(a6())
    assert response["statusCode"] == UNAVAILABLE_STATUS
    assert world.sts.calls == [] and world.athena.started == []


def test_mode_off_starts_with_the_function_client_and_no_session(world, monkeypatch):
    monkeypatch.setattr(svc, "SCOPED_CREDENTIALS_ON", False)
    world.asset()
    assert world.run(a6())["statusCode"] == 200
    assert world.sts.calls == [] and world.athena_clients == [] and len(world.athena.started) == 1


@pytest.mark.parametrize("value,on", [(None, True), ("", True), ("enforce", True), ("Off", True), ("of", True),
                                      ("off", False), (" off ", False)])
def test_only_off_turns_scoped_sessions_off(value, on):
    assert creds.mode_enforces(value) is on


# ---- review Q3, Q7 ----------------------------------------------------------------------------------------------

def test_get_bucket_location_is_granted_without_the_prefix_condition():
    """A GetBucketLocation request carries no s3:prefix, so under the listing's condition it would be denied."""
    grants = [creds.S3Grant("bkt", "a1/.vams-catalog/"), creds.S3Grant("bkt2", "a2/.vams-catalog/")]
    text = creds.build_session_policy(glue_tables=["t"], s3=grants, **FIXED)
    st = statements(text)
    location = [s for s in st if "s3:GetBucketLocation" in s["Action"] and "Condition" not in s]
    data_location = [s for s in location if "arn:aws:s3:::results-bkt" not in json.dumps(s)]
    assert data_location and data_location[0]["Resource"] == ["arn:aws:s3:::bkt", "arn:aws:s3:::bkt2"]
    conditioned = [s for s in st if s.get("Condition")]
    assert all("s3:GetBucketLocation" not in s["Action"] for s in conditioned)
    assert all(s["Action"] == ["s3:ListBucket"] for s in conditioned)


@pytest.mark.parametrize("prefix", ["a?/.vams-catalog/", "a$/.vams-catalog/", "${aws:username}/.vams-catalog/", "a*/.vams-catalog/"])
def test_a_wildcard_or_variable_in_a_prefix_is_refused(prefix):
    with pytest.raises(creds.ScopedCredentialsUnavailable):
        creds.S3Grant("bkt", prefix)


@pytest.mark.parametrize("bucket", ["b?", "b$x", "b*"])
def test_a_wildcard_in_a_bucket_is_refused(bucket):
    with pytest.raises(creds.ScopedCredentialsUnavailable):
        creds.S3Grant(bucket, "a/")


def test_only_the_coarse_rung_writes_a_star():
    assert creds.coarse_catalog_grants(["b"])[0].prefix == "*/.vams-catalog/"


@pytest.mark.parametrize("name", ["t?", "t$", "${aws:userid}"])
def test_a_table_name_with_a_wildcard_or_variable_is_refused(name):
    with pytest.raises(creds.ScopedCredentialsUnavailable):
        creds.build_session_policy(glue_tables=[name], s3=[creds.S3Grant("b", "a1/.vams-catalog/")], **FIXED)


def test_the_coarse_table_pattern_is_still_accepted():
    creds.build_session_policy(glue_tables=["a_*_imu"], s3=creds.coarse_catalog_grants(["b"], "imu"), **FIXED)


@pytest.mark.parametrize("uri", ["s3://b/a$/", "s3://b/${x}/"])
def test_a_location_with_a_variable_is_not_a_grant(uri):
    assert creds.s3_location(uri) is None


@pytest.mark.parametrize("root", ["a?b/", "a$b/", "a*b/"])
def test_an_asset_root_with_a_wildcard_fails_closed(world, root):
    world.asset(A, assetLocation={"Key": root})
    world.table(A, "imu", columns=SENSOR)
    response = world.run(a4({"table": "imu", "select": [{"kind": "column", "ref": {"column": "i"}}]}))
    assert response["statusCode"] == UNAVAILABLE_STATUS
    assert world.sts.calls == [] and world.athena.started == []


def test_the_rung_is_counted_as_an_embedded_metric(capsys):
    creds.emit_rung_metric("coarse", deployment="dep")
    line = json.loads(capsys.readouterr().out.strip())
    metric = line["_aws"]["CloudWatchMetrics"][0]
    assert metric["Namespace"] == "VAMS/AssetDataCatalog" and metric["Dimensions"] == [["Deployment", "Rung"]]
    assert line["Rung"] == "coarse" and line["Deployment"] == "dep" and line["ScopedQuerySessions"] == 1
