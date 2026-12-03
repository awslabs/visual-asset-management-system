# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The EDH tables' resource-name keys live in the add-on lane and resolve like every other handler table.

``AddonResourceKeys`` (``common/addonResourceNames.py``) declares the session table and the AMI recipe
table under ``addon/dynamoTables/``, mirrored by ``infra/common/addonResourceParamKeys.ts``. An EDH handler
resolves them with ``get_table_name`` at import, so the break-glass environment override is what lets the
tests collect without an SSM sweep.
"""

import os

import boto3
import pytest
from moto import mock_aws

PREFIX = "/vams-test/resourceNames"
# Each EDH key: its attribute, SSM key suffix and break-glass environment variable.
EDH_KEYS = (
    ("EDH_SESSION_STORAGE_TABLE", "addon/dynamoTables/edhSessionStorage", "EDH_SESSION_STORAGE_TABLE_NAME"),
    ("EDH_AMI_RECIPE_STORAGE_TABLE", "addon/dynamoTables/edhAmiRecipeStorage",
     "EDH_AMI_RECIPE_STORAGE_TABLE_NAME"),
)

# The read budget the `rn` fixture gives a lookup. These tests check what a lookup returns, not how
# long it takes, and each one builds its SSM client inside the budget: on a busy test worker one
# garbage collection during that build can outlast the shipped 4 seconds and fail the lookup with
# ResourceNameUnavailableError. The budget itself is tested on fake clocks in
# tests/common/test_resourceNames_throttled_sweep.py and tests/common/test_resourceNames_chunks.py.
RESOLUTION_TEST_BUDGET_SECONDS = 120.0

# A client build just past the shipped 4-second budget: the length that reproduces the CI failure.
SLOW_CLIENT_BUILD_SECONDS = 4.1


@pytest.fixture
def rn(monkeypatch):
    """The resourceNames module with the prefix set, the EDH overrides cleared, its caches emptied and
    its read budget raised to RESOLUTION_TEST_BUDGET_SECONDS."""
    monkeypatch.setenv("VAMS_RESOURCE_PARAM_PREFIX", PREFIX)
    for _attribute, _param_key, env_var in EDH_KEYS:
        monkeypatch.delenv(env_var, raising=False)
    import common.resourceNames as resourceNames
    for name, value in (("_cache", {}), ("_cache_fetched_at", 0.0), ("_ssm_client", None),
                        ("_missing_keys", {}), ("_failed_sweeps", 0), ("_sweep_retry_after", 0.0),
                        ("_window_logged_for", None)):
        monkeypatch.setattr(resourceNames, name, value, raising=False)
    monkeypatch.setattr(resourceNames, "SWEEP_BUDGET_SECONDS", RESOLUTION_TEST_BUDGET_SECONDS)
    return resourceNames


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


@pytest.fixture
def keys():
    from common.addonResourceNames import AddonResourceKeys
    return AddonResourceKeys


@pytest.mark.unit
class TestEdhResourceKeys:
    @pytest.mark.parametrize("attribute, param_key, env_var", EDH_KEYS)
    def test_declares_the_add_on_key_and_its_env_alias(self, keys, attribute, param_key, env_var):
        key = getattr(keys, attribute)
        assert key.param_key == param_key
        assert key.env_var_names == (env_var,)

    @pytest.mark.parametrize("attribute, _param_key, _env_var", EDH_KEYS)
    def test_the_key_is_not_a_core_key(self, rn, attribute, _param_key, _env_var):
        assert not hasattr(rn.ResourceKeys, attribute)
        # Control: the core class is the real one.
        assert hasattr(rn.ResourceKeys, "ASSET_STORAGE_TABLE")

    @pytest.mark.parametrize("attribute, _param_key, env_var", EDH_KEYS)
    def test_env_override_wins_without_reaching_ssm(self, rn, keys, monkeypatch, attribute, _param_key, env_var):
        monkeypatch.setenv(env_var, "edh-override")
        monkeypatch.setattr(
            rn, "_refresh_cache",
            lambda: (_ for _ in ()).throw(RuntimeError("ssm must not be swept")),
        )
        assert rn.get_table_name(getattr(keys, attribute)) == "edh-override"

    @mock_aws
    @pytest.mark.parametrize("attribute, param_key, _env_var", EDH_KEYS)
    def test_resolves_from_ssm_when_no_override(self, rn, keys, attribute, param_key, _env_var):
        ssm = boto3.client("ssm", region_name=os.environ.get("AWS_DEFAULT_REGION", "us-east-1"))
        ssm.put_parameter(Name=f"{PREFIX}/{param_key}", Value="ssm-edh-table", Type="String")
        assert rn.get_table_name(getattr(keys, attribute)) == "ssm-edh-table"

    @mock_aws
    def test_resolves_when_the_client_build_outlasts_the_shipped_budget(self, rn, keys, monkeypatch):
        # The fixture's budget leaves room for a pause inside the SSM client build.
        attribute, param_key, _env_var = EDH_KEYS[0]
        ssm = boto3.client("ssm", region_name=os.environ.get("AWS_DEFAULT_REGION", "us-east-1"))
        ssm.put_parameter(Name=f"{PREFIX}/{param_key}", Value="ssm-edh-table", Type="String")
        _slow_client_build(rn, monkeypatch)
        assert rn.get_table_name(getattr(keys, attribute)) == "ssm-edh-table"

    @pytest.mark.parametrize("attribute, _param_key, env_var", EDH_KEYS)
    def test_the_edh_conftest_seeds_the_break_glass_name(self, keys, monkeypatch, attribute, _param_key, env_var):
        # The EDH modules resolve these tables at import, so collection is satisfied by the env override
        # the EDH conftest seeds rather than by an SSM sweep. The process environment is read as the
        # conftests left it (no `rn`, which clears the alias).
        import common.resourceNames as resourceNames

        seeded = os.environ.get(env_var)
        assert seeded
        monkeypatch.setattr(
            resourceNames, "_refresh_cache",
            lambda: (_ for _ in ()).throw(RuntimeError("ssm must not be swept")),
        )
        assert resourceNames.get_table_name(getattr(keys, attribute)) == seeded
