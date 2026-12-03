# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

import os
import re
from pathlib import Path

import pytest
import boto3
from moto import mock_aws

PREFIX = "/vams-test/resourceNames"

ALL_OVERRIDE_ENV_VARS = [
    "ASSET_STORAGE_TABLE_NAME", "DATABASE_STORAGE_TABLE_NAME", "AUTH_TABLE_NAME",
    "AUTH_ENTITIES_TABLE", "TAG_STORAGE_TABLE_NAME", "TAGS_STORAGE_TABLE_NAME",
    "S3_ASSET_AUXILIARY_BUCKET", "ASSET_AUXILIARY_BUCKET_NAME",
    "S3_ASSETAUXILIARY_STORAGE_BUCKET", "AUDIT_LOG_AUTHENTICATION",
    "VECTOR_EMBEDDINGS_STORAGE_TABLE_NAME",
    "WORKFLOW_EXECUTION_LOCKS_STORAGE_TABLE_NAME",
]

# The read budget the `rn` fixture gives a lookup. These tests check what a lookup returns, not how
# long it takes, and each one builds its SSM client inside the budget: on a busy test worker one
# garbage collection during that build can outlast the shipped 4 seconds and fail the lookup with
# ResourceNameUnavailableError. The budget itself is tested on fake clocks, with its shipped value, in
# test_resourceNames_throttled_sweep.py and test_resourceNames_chunks.py.
RESOLUTION_TEST_BUDGET_SECONDS = 120.0

# A client build just past the shipped 4-second budget: the length that reproduces the CI failure.
SLOW_CLIENT_BUILD_SECONDS = 4.1


@pytest.fixture
def rn(monkeypatch):
    """Fresh resourceNames module with prefix set, known overrides cleared and the read budget raised
    to RESOLUTION_TEST_BUDGET_SECONDS."""
    monkeypatch.setenv("VAMS_RESOURCE_PARAM_PREFIX", PREFIX)
    for var in ALL_OVERRIDE_ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    import common.resourceNames as resourceNames
    # Reset module state instead of reloading (reload doesn't work with import_module_from_path),
    # through monkeypatch so the next test gets the module back as it was. The negative record is
    # reset with the positive cache because it carries its own timestamp, and the back-off state
    # because a failed sweep would otherwise refuse the next test's lookups for its window.
    for name, value in (("_cache", {}), ("_cache_fetched_at", 0.0), ("_ssm_client", None),
                        ("_missing_keys", {}), ("_failed_sweeps", 0), ("_sweep_retry_after", 0.0),
                        ("_window_logged_for", None), ("_cache_complete", True)):
        monkeypatch.setattr(resourceNames, name, value, raising=False)
    monkeypatch.setattr(resourceNames, "SWEEP_BUDGET_SECONDS", RESOLUTION_TEST_BUDGET_SECONDS)
    return resourceNames


def _put(ssm, key, value):
    ssm.put_parameter(Name=f"{PREFIX}/{key}", Value=value, Type="String")


def _slow_client_build(rn, monkeypatch, seconds=SLOW_CLIENT_BUILD_SECONDS):
    """Make building the module's SSM client take ``seconds`` on its clock, without sleeping: the clock
    jumps while the client is built, as it does when a long garbage collection lands inside the build.
    The SSM calls stay instant."""
    real_monotonic = rn._monotonic
    real_build = rn._get_ssm_client
    jumped = [0.0]

    def build():
        if rn._ssm_client is None:
            jumped[0] += seconds
        return real_build()

    monkeypatch.setattr(rn, "_monotonic", lambda: real_monotonic() + jumped[0])
    monkeypatch.setattr(rn, "_get_ssm_client", build)


@pytest.mark.unit
class TestEnvOverride:
    def test_env_var_override_wins_over_ssm(self, rn, monkeypatch):
        monkeypatch.setenv("ASSET_STORAGE_TABLE_NAME", "override-table")
        assert rn.get_table_name(rn.ResourceKeys.ASSET_STORAGE_TABLE) == "override-table"

    def test_alias_order_first_nonempty_wins(self, rn, monkeypatch):
        monkeypatch.setenv("TAG_STORAGE_TABLE_NAME", "tag-primary")
        monkeypatch.setenv("TAGS_STORAGE_TABLE_NAME", "tag-alias")
        assert rn.get_table_name(rn.ResourceKeys.TAG_STORAGE_TABLE) == "tag-primary"

    def test_alias_fallback_to_second_name(self, rn, monkeypatch):
        monkeypatch.setenv("TAGS_STORAGE_TABLE_NAME", "tag-alias")
        assert rn.get_table_name(rn.ResourceKeys.TAG_STORAGE_TABLE) == "tag-alias"


@pytest.mark.unit
@mock_aws
class TestSsmResolution:
    def test_fetches_from_ssm_when_no_override(self, rn):
        ssm = boto3.client("ssm", region_name=os.environ.get("AWS_DEFAULT_REGION", "us-east-1"))
        _put(ssm, "dynamoTables/assetStorage", "ssm-asset-table")
        assert rn.get_table_name(rn.ResourceKeys.ASSET_STORAGE_TABLE) == "ssm-asset-table"

    def test_batched_fetch_caches_sibling_keys(self, rn):
        ssm = boto3.client("ssm", region_name=os.environ.get("AWS_DEFAULT_REGION", "us-east-1"))
        _put(ssm, "dynamoTables/assetStorage", "a")
        _put(ssm, "dynamoTables/databaseStorage", "b")
        rn.get_table_name(rn.ResourceKeys.ASSET_STORAGE_TABLE)
        assert rn._cache["dynamoTables/databaseStorage"] == "b"

    def test_pagination_beyond_ten_parameters(self, rn):
        ssm = boto3.client("ssm", region_name=os.environ.get("AWS_DEFAULT_REGION", "us-east-1"))
        for i in range(15):
            _put(ssm, f"dynamoTables/tbl{i}", f"v{i}")
        _put(ssm, "dynamoTables/assetStorage", "paged")
        assert rn.get_table_name(rn.ResourceKeys.ASSET_STORAGE_TABLE) == "paged"
        assert len(rn._cache) == 16

    def test_missing_key_after_refresh_raises(self, rn):
        boto3.client("ssm", region_name=os.environ.get("AWS_DEFAULT_REGION", "us-east-1"))
        with pytest.raises(Exception):
            rn.get_table_name(rn.ResourceKeys.ASSET_STORAGE_TABLE)

    def test_ttl_expiry_triggers_refresh(self, rn):
        ssm = boto3.client("ssm", region_name=os.environ.get("AWS_DEFAULT_REGION", "us-east-1"))
        _put(ssm, "dynamoTables/assetStorage", "v1")
        assert rn.get_table_name(rn.ResourceKeys.ASSET_STORAGE_TABLE) == "v1"
        ssm.put_parameter(Name=f"{PREFIX}/dynamoTables/assetStorage", Value="v2",
                          Type="String", Overwrite=True)
        rn._cache_fetched_at = 0.0
        assert rn.get_table_name(rn.ResourceKeys.ASSET_STORAGE_TABLE) == "v2"

    def test_stale_served_when_refresh_fails(self, rn, monkeypatch):
        ssm = boto3.client("ssm", region_name=os.environ.get("AWS_DEFAULT_REGION", "us-east-1"))
        _put(ssm, "dynamoTables/assetStorage", "v1")
        assert rn.get_table_name(rn.ResourceKeys.ASSET_STORAGE_TABLE) == "v1"
        rn._cache_fetched_at = 0.0
        monkeypatch.setattr(rn, "_refresh_cache", lambda: (_ for _ in ()).throw(RuntimeError("ssm down")))
        assert rn.get_table_name(rn.ResourceKeys.ASSET_STORAGE_TABLE) == "v1"


@pytest.mark.unit
@mock_aws
class TestMissingKeyNegativeCache:
    """A parameter absent from a completed sweep must not re-sweep on every call."""

    def _region(self):
        return os.environ.get("AWS_DEFAULT_REGION", "us-east-1")

    def _counting_refresh(self, rn, monkeypatch):
        """Wrap _refresh_cache so sweeps can be counted while still doing real work."""
        real_refresh = rn._refresh_cache
        sweeps = []

        def counted():
            sweeps.append(1)
            real_refresh()

        monkeypatch.setattr(rn, "_refresh_cache", counted)
        return sweeps

    def test_repeated_lookups_of_a_missing_key_sweep_ssm_once(self, rn, monkeypatch):
        # No parameters published under the prefix, so every key is genuinely absent.
        boto3.client("ssm", region_name=self._region())
        sweeps = self._counting_refresh(rn, monkeypatch)

        for _ in range(5):
            with pytest.raises(KeyError):
                rn.get_table_name(rn.ResourceKeys.ASSET_STORAGE_TABLE)

        assert len(sweeps) == 1
        assert "dynamoTables/assetStorage" in rn._missing_keys

    def test_second_missing_key_is_recorded_separately(self, rn, monkeypatch):
        boto3.client("ssm", region_name=self._region())
        sweeps = self._counting_refresh(rn, monkeypatch)

        for key in (rn.ResourceKeys.ASSET_STORAGE_TABLE, rn.ResourceKeys.DATABASE_STORAGE_TABLE):
            for _ in range(3):
                with pytest.raises(KeyError):
                    rn.get_table_name(key)

        # One sweep per distinct missing key, not one per call: the second key was unknown
        # to the negative record, so it re-checks SSM once and is then remembered too.
        assert len(sweeps) == 2
        assert {"dynamoTables/assetStorage", "dynamoTables/databaseStorage"} <= set(rn._missing_keys)

    def test_present_key_still_resolves_after_a_sibling_miss(self, rn):
        # Positive control: the negative record is per key and must not shadow a published one.
        ssm = boto3.client("ssm", region_name=self._region())
        _put(ssm, "dynamoTables/assetStorage", "ssm-asset-table")
        with pytest.raises(KeyError):
            rn.get_table_name(rn.ResourceKeys.DATABASE_STORAGE_TABLE)
        assert rn.get_table_name(rn.ResourceKeys.ASSET_STORAGE_TABLE) == "ssm-asset-table"

    def test_env_override_still_wins_after_a_recorded_miss(self, rn, monkeypatch):
        # Positive control: the break-glass override is checked before any cache.
        boto3.client("ssm", region_name=self._region())
        with pytest.raises(KeyError):
            rn.get_table_name(rn.ResourceKeys.ASSET_STORAGE_TABLE)
        monkeypatch.setenv("ASSET_STORAGE_TABLE_NAME", "break-glass")
        assert rn.get_table_name(rn.ResourceKeys.ASSET_STORAGE_TABLE) == "break-glass"

    def test_late_published_parameter_resolves_once_the_record_expires(self, rn):
        ssm = boto3.client("ssm", region_name=self._region())
        with pytest.raises(KeyError):
            rn.get_table_name(rn.ResourceKeys.ASSET_STORAGE_TABLE)
        _put(ssm, "dynamoTables/assetStorage", "published-late")
        # Age the negative record past MISSING_KEY_TTL_SECONDS.
        rn._missing_keys["dynamoTables/assetStorage"] = 0.0
        assert rn.get_table_name(rn.ResourceKeys.ASSET_STORAGE_TABLE) == "published-late"
        assert "dynamoTables/assetStorage" not in rn._missing_keys

    def test_ssm_failure_is_not_recorded_as_a_missing_key(self, rn, monkeypatch):
        # A failed sweep says nothing about whether the parameter exists: it is not reported as a
        # KeyError, leaves no negative record, and the first sweep after the back-off window resolves it.
        ssm = boto3.client("ssm", region_name=self._region())
        _put(ssm, "dynamoTables/assetStorage", "v1")
        clock = {"now": 1000.0}
        monkeypatch.setattr(rn, "_monotonic", lambda: clock["now"], raising=False)
        real_refresh = rn._refresh_cache
        state = {"fail": True}

        def flaky():
            if state["fail"]:
                state["fail"] = False
                raise TimeoutError("ssm did not answer within the sweep budget")
            real_refresh()

        monkeypatch.setattr(rn, "_refresh_cache", flaky)
        with pytest.raises(rn.ResourceNameUnavailableError) as failed:
            rn.get_table_name(rn.ResourceKeys.ASSET_STORAGE_TABLE)
        assert not isinstance(failed.value, KeyError)
        assert isinstance(failed.value.__cause__, TimeoutError)
        assert "dynamoTables/assetStorage" not in rn._missing_keys

        clock["now"] += rn.SWEEP_BACKOFF_MAX_SECONDS + 1
        assert rn.get_table_name(rn.ResourceKeys.ASSET_STORAGE_TABLE) == "v1"

    def test_negative_record_raises_the_same_error_as_a_fresh_miss(self, rn):
        boto3.client("ssm", region_name=self._region())
        with pytest.raises(KeyError) as first:
            rn.get_table_name(rn.ResourceKeys.ASSET_STORAGE_TABLE)
        with pytest.raises(KeyError) as cached:
            rn.get_table_name(rn.ResourceKeys.ASSET_STORAGE_TABLE)
        assert str(cached.value) == str(first.value)


@pytest.mark.unit
@mock_aws
class TestSlowClientBuild:
    """The `rn` fixture's budget leaves room for an SSM client build longer than the shipped budget, so
    a pause inside the build cannot fail a resolution test."""

    def _region(self):
        return os.environ.get("AWS_DEFAULT_REGION", "us-east-1")

    def test_a_published_key_resolves(self, rn, monkeypatch):
        ssm = boto3.client("ssm", region_name=self._region())
        _put(ssm, "dynamoTables/assetStorage", "ssm-asset-table")
        _slow_client_build(rn, monkeypatch)
        assert rn.get_table_name(rn.ResourceKeys.ASSET_STORAGE_TABLE) == "ssm-asset-table"

    def test_a_missing_key_is_reported_as_missing(self, rn, monkeypatch):
        boto3.client("ssm", region_name=self._region())
        _slow_client_build(rn, monkeypatch)
        with pytest.raises(KeyError):
            rn.get_table_name(rn.ResourceKeys.ASSET_STORAGE_TABLE)
        assert "dynamoTables/assetStorage" in rn._missing_keys

    def test_control_a_budget_shorter_than_the_build_fails_the_lookup(self, rn, monkeypatch):
        # The CI failure: the budget runs out before the first SSM call.
        ssm = boto3.client("ssm", region_name=self._region())
        _put(ssm, "dynamoTables/assetStorage", "ssm-asset-table")
        monkeypatch.setattr(rn, "SWEEP_BUDGET_SECONDS", SLOW_CLIENT_BUILD_SECONDS - 0.1)
        _slow_client_build(rn, monkeypatch)
        with pytest.raises(rn.ResourceNameUnavailableError) as failed:
            rn.get_table_name(rn.ResourceKeys.ASSET_STORAGE_TABLE)
        assert isinstance(failed.value.__cause__, TimeoutError)
        assert "did not finish within" in str(failed.value.__cause__)


# Canonical SSM key registry that ResourceKeys in common/resourceNames.py mirrors.
CANONICAL_KEYS_TS = (
    Path(__file__).resolve().parents[3] / "infra" / "common" / "resourceParamKeys.ts"
)

# Categories only deployment and data-migration tooling resolves (through
# infra/deploymentDataMigration/tools/ssm_resource_lookup.py) or an externally owned pipeline bridge
# stack reads at its own deploy time (integration/), so no handler mirrors them.
TOOLING_ONLY_PREFIXES = ("lambdaFunctions/", "integration/")

# The deploy-time values (OpenSearch endpoint and index names, web URL, map key ARN): mirrored by
# common/deployTimeValues.py, not ResourceKeys (tests/common/test_deployTimeValues.py compares them).
DEPLOY_TIME_PREFIXES = ("openSearch/", "web/", "location/")

# Deprecated tables whose only consumer is a migration script. Named one by one rather than by
# the dynamoTables/legacy/ prefix: a legacy key added upstream must be classified deliberately,
# not excused for sitting under that prefix.
TOOLING_ONLY_LEGACY_KEYS = {
    "dynamoTables/legacy/assetVersionsStorageV1",
    "dynamoTables/legacy/assetFileVersionsStorageV1",
    "dynamoTables/legacy/assetLinksStorage",
    "dynamoTables/legacy/metadataStorage",
    "dynamoTables/legacy/metadataSchemaStorage",
    "dynamoTables/legacy/commentStorageV1",
    "dynamoTables/legacy/subscriptionsStorageV1",
}

# Legacy keys the mirror carries. No handler resolves either one -- the per-database tag
# namespacing migration reads them through ssm_resource_lookup.py -- so in ResourceKeys they are
# declared but unused. They stay mirrored because dropping them is a three-way contract change
# (registry, mirror, migration lookup) and an owner decision, not a cleanup.
MIRRORED_LEGACY_KEYS = {
    "dynamoTables/legacy/tagStorage",
    "dynamoTables/legacy/tagTypeStorage",
}

# A `name: "value"` entry in a TypeScript object literal.
TS_ASSIGNMENT = re.compile(r'[A-Za-z][A-Za-z0-9_]*\s*:\s*"([^"]+)"')
# A param key suffix: two or more '/'-joined alphanumeric segments.
PARAM_KEY_SHAPE = re.compile(r"^[A-Za-z0-9]+(?:/[A-Za-z0-9]+)+$")


def _canonical_param_keys():
    """Every param key published by infra/common/resourceParamKeys.ts.

    Reads the registry's values without naming its categories, so a category added upstream (a
    `sqsQueues` block, say) is compared against the mirror rather than skipped.
    """
    source = CANONICAL_KEYS_TS.read_text(encoding="utf-8")
    source = re.sub(r"/\*.*?\*/", "", source, flags=re.DOTALL)
    source = re.sub(r"//[^\n]*", "", source)
    return {v for v in TS_ASSIGNMENT.findall(source) if PARAM_KEY_SHAPE.match(v)}


def _canonical_categories(keys):
    """Leading path segment of each key -- the registry's category names."""
    return {key.split("/", 1)[0] for key in keys}


def _is_tooling_only(key):
    return key.startswith(TOOLING_ONLY_PREFIXES) or key in TOOLING_ONLY_LEGACY_KEYS


def _is_mirrored_elsewhere(key):
    return _is_tooling_only(key) or key.startswith(DEPLOY_TIME_PREFIXES)


def _mirror_keys(rn):
    """Every ResourceParamKey declared on ResourceKeys."""
    return [v for v in vars(rn.ResourceKeys).values() if isinstance(v, rn.ResourceParamKey)]


@pytest.mark.unit
class TestConstantsCompleteness:
    def test_all_keys_have_param_key_and_env_names(self, rn):
        keys = _mirror_keys(rn)
        assert keys
        assert all(k.param_key and k.env_var_names for k in keys)

    def test_param_keys_are_unique(self, rn):
        keys = _mirror_keys(rn)
        # Checked on its own: a duplicated constant leaves the set comparison below intact.
        assert len({k.param_key for k in keys}) == len(keys)

    def test_canonical_registry_reads_as_a_multi_category_union(self):
        canonical = _canonical_param_keys()
        # Control for one side of the comparison below: a parser that stops matching, or one that
        # reads a single category, would make the set equality trivially satisfiable.
        assert len(canonical) > 50
        categories = _canonical_categories(canonical)
        assert len(categories) >= 4
        assert {"dynamoTables", "s3Buckets", "cloudwatchLogGroups"} <= categories
        assert TOOLING_ONLY_PREFIXES[0].rstrip("/") in categories
        # Named samples across the mirrored categories, so the floor above cannot be met by one
        # block of the registry alone.
        assert {
            "dynamoTables/assetStorage",
            "s3Buckets/assetAuxiliary",
            "cloudwatchLogGroups/auditErrors",
        } <= canonical

    def test_mirrors_the_canonical_param_key_registry(self, rn):
        canonical = _canonical_param_keys()
        mirrored = {k.param_key for k in _mirror_keys(rn)}
        # A parser or an attribute filter that stops matching would compare two empty sets and
        # report success, so floor both sides before comparing them.
        assert len(canonical) > 50
        assert len(mirrored) > 50
        assert mirrored == {key for key in canonical if not _is_mirrored_elsewhere(key)}

    def test_omitted_keys_are_tooling_only_and_still_published(self, rn):
        canonical = _canonical_param_keys()
        omitted = {key for key in canonical if _is_tooling_only(key)}
        # A stale omission entry (renamed or deleted upstream) is itself drift.
        assert TOOLING_ONLY_LEGACY_KEYS <= canonical
        assert MIRRORED_LEGACY_KEYS <= canonical
        # Every prefix-based exclusion must still cover a live key, or it excuses nothing.
        for prefix in TOOLING_ONLY_PREFIXES + DEPLOY_TIME_PREFIXES:
            assert any(key.startswith(prefix) for key in canonical)
        assert not {key for key in canonical if key.startswith(DEPLOY_TIME_PREFIXES)} & {
            k.param_key for k in _mirror_keys(rn)}
        assert omitted
        assert omitted < canonical
        assert not omitted & {k.param_key for k in _mirror_keys(rn)}

    def test_mirrors_both_legacy_tag_keys(self, rn):
        # Pinned rather than derived: no handler resolves them (see MIRRORED_LEGACY_KEYS), so
        # removing them is a deliberate registry + mirror + ssm_resource_lookup.py change.
        assert MIRRORED_LEGACY_KEYS <= {k.param_key for k in _mirror_keys(rn)}


@pytest.mark.unit
class TestVectorEmbeddingsStorageKey:
    """ResourceKeys.VECTOR_EMBEDDINGS_STORAGE_TABLE: the SSM suffix the storage stack registers
    and the single env override the break-glass path honours."""

    def test_names_its_ssm_suffix_and_override(self, rn):
        key = rn.ResourceKeys.VECTOR_EMBEDDINGS_STORAGE_TABLE
        assert key.param_key == "dynamoTables/vectorEmbeddingsStorage"
        assert key.env_var_names == ("VECTOR_EMBEDDINGS_STORAGE_TABLE_NAME",)

    def test_env_override_wins(self, rn, monkeypatch):
        monkeypatch.setenv("VECTOR_EMBEDDINGS_STORAGE_TABLE_NAME", "vectors-override")
        assert rn.get_table_name(rn.ResourceKeys.VECTOR_EMBEDDINGS_STORAGE_TABLE) == "vectors-override"

    @mock_aws
    def test_resolves_from_ssm_without_an_override(self, rn):
        ssm = boto3.client("ssm", region_name=os.environ.get("AWS_DEFAULT_REGION", "us-east-1"))
        _put(ssm, "dynamoTables/vectorEmbeddingsStorage", "ssm-vectors")
        assert rn.get_table_name(rn.ResourceKeys.VECTOR_EMBEDDINGS_STORAGE_TABLE) == "ssm-vectors"


@pytest.mark.unit
class TestWorkflowExecutionLocksStorageKey:
    """ResourceKeys.WORKFLOW_EXECUTION_LOCKS_STORAGE_TABLE: the lock table the perAsset, perInputFile
    and perInputFileVersion restrictions write; resolved like every other table."""

    def test_names_its_ssm_suffix_and_override(self, rn):
        key = rn.ResourceKeys.WORKFLOW_EXECUTION_LOCKS_STORAGE_TABLE
        assert key.param_key == "dynamoTables/workflowExecutionLocksStorage"
        assert key.env_var_names == ("WORKFLOW_EXECUTION_LOCKS_STORAGE_TABLE_NAME",)

    def test_env_override_wins(self, rn, monkeypatch):
        monkeypatch.setenv("WORKFLOW_EXECUTION_LOCKS_STORAGE_TABLE_NAME", "locks-override")
        assert rn.get_table_name(rn.ResourceKeys.WORKFLOW_EXECUTION_LOCKS_STORAGE_TABLE) == "locks-override"

    @mock_aws
    def test_resolves_from_ssm_without_an_override(self, rn):
        ssm = boto3.client("ssm", region_name=os.environ.get("AWS_DEFAULT_REGION", "us-east-1"))
        _put(ssm, "dynamoTables/workflowExecutionLocksStorage", "ssm-locks")
        assert rn.get_table_name(rn.ResourceKeys.WORKFLOW_EXECUTION_LOCKS_STORAGE_TABLE) == "ssm-locks"


@pytest.mark.unit
class TestToolingOnlyLambdaKeys:
    def test_vector_reindexer_key_is_published_but_not_mirrored(self, rn):
        # lambdaFunctions/* names are published by the search stack for the data-migration tooling
        # (SsmResourceLookup); no handler resolves them, so ResourceKeys must not carry the key.
        canonical = _canonical_param_keys()
        assert "lambdaFunctions/vectorReindexer" in canonical
        assert "lambdaFunctions/crOsReindexer" in canonical
        mirrored = {k.param_key for k in _mirror_keys(rn)}
        assert "lambdaFunctions/vectorReindexer" not in mirrored
        assert "lambdaFunctions/crOsReindexer" not in mirrored
