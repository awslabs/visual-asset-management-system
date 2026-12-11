# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The generic asset capability helpers, driven only by synthetic probe capabilities.

Covers the separate outcomes: unknown, retired/unavailable (system-wide), not allowed by the asset's
database, ineligible asset, and a refused location check. The availability side is the system-wide
setting; the database side is the allowed list the caller passes in (missing or empty allows none).
"""

from unittest.mock import MagicMock

import pytest

import common.assetCapabilities as caps
from common.assetCapabilities import (
    CapabilityNotAvailableError,
    available_capability_ids,
    capability_by_id,
    capability_error_body,
    database_allowed_ids,
    denied_governing_route,
    governing_route,
    location_facts,
    normalize_capabilities,
    render_governing_route,
    resolve_added_capabilities,
    secure_config_entries,
    validate_added_capabilities,
    validate_allowed_in_database,
    validate_capability_id_list,
)
from functools import partial

from tests.assetCapabilityProbes import (
    ALPHA, ALPHA_ROUTE, BETA, DELTA, EPSILON, FACTS, GAMMA, GOOD_BUCKET, logged_text, probe,
)
from tests.assetCapabilityProbes import install as _install

# The harness registers common.assetCapabilities again for each test; patch the copy these imports use.
install = partial(_install, namespace=validate_added_capabilities.__globals__)

pytestmark = pytest.mark.unit

ALL_ALLOWED = [ALPHA, BETA, GAMMA, DELTA, EPSILON]


@pytest.fixture(autouse=True)
def _region(monkeypatch):
    monkeypatch.setenv("AWS_REGION", "us-east-1")


def _validate(requested, stored=(), bucket=GOOD_BUCKET, derived=True, allowed=ALL_ALLOWED, root="a1/",
              facts=None):
    validate_added_capabilities(requested, stored, bucket, derived, database_allowed=allowed,
                                expected_root=root, location_facts=facts)


def _refused(requested, **kwargs):
    with pytest.raises(CapabilityNotAvailableError) as caught:
        _validate(requested, **kwargs)
    return caught.value


class TestAvailability:
    def test_missing_variable_is_an_empty_set(self, monkeypatch):
        monkeypatch.delenv(caps.AVAILABLE_ASSET_CAPABILITIES_ENV, raising=False)
        assert available_capability_ids() == frozenset()

    def test_the_variable_is_parsed_with_whitespace_and_empty_parts(self, monkeypatch):
        monkeypatch.setenv(caps.AVAILABLE_ASSET_CAPABILITIES_ENV, " a ,b, ,")
        assert available_capability_ids() == frozenset({"a", "b"})

    def test_a_lambda_without_the_variable_refuses_every_added_id(self, monkeypatch):
        install(monkeypatch)
        monkeypatch.delenv(caps.AVAILABLE_ASSET_CAPABILITIES_ENV)
        assert _refused([ALPHA]).error_code == "CAPABILITY_NOT_AVAILABLE"

    def test_normalize_sorts_dedupes_and_keeps_ids_the_registry_dropped(self):
        assert normalize_capabilities(["b", "a", "b", "goneCap"]) == ["a", "b", "goneCap"]
        assert normalize_capabilities(None) == []

    def test_id_list_validator(self):
        assert validate_capability_id_list(None) is None
        assert validate_capability_id_list(["abc", "probeAlpha"]) == ["abc", "probeAlpha"]
        for bad in (["Bad"], ["ab"], ["abc", "abc"], ["a" * 65], [1]):
            with pytest.raises(ValueError):
                validate_capability_id_list(bad)


class TestOutcomes:
    def test_unknown_id_is_generic_and_the_text_goes_to_the_log_only(self, monkeypatch):
        logger = install(monkeypatch)
        error = _refused(["unknownCap"])
        assert error.error_code == "CAPABILITY_NOT_AVAILABLE"
        assert error.message == "A requested capability is not available in this deployment."
        assert "unknownCap" in logged_text(logger)
        assert "unknownCap" not in error.message

    @pytest.mark.parametrize("capability_id", [GAMMA, DELTA])
    def test_retired_and_unavailable_use_the_same_generic_message_as_an_unknown_id(self, monkeypatch, capability_id):
        logger = install(monkeypatch)
        error = _refused([capability_id])
        assert error.error_code == "CAPABILITY_NOT_AVAILABLE"
        assert error.message == "A requested capability is not available in this deployment."
        assert capability_id not in error.message
        assert capability_id in logged_text(logger)

    def test_not_allowed_in_database_is_its_own_code_and_leaks_no_database_id(self, monkeypatch):
        logger = install(monkeypatch)
        for allowed in ([], None, [BETA]):
            with pytest.raises(CapabilityNotAvailableError) as caught:
                validate_added_capabilities(
                    [ALPHA], [], GOOD_BUCKET, True, database_allowed=allowed, expected_root="a1/",
                    database_id="secret-db-1")
            assert caught.value.error_code == "CAPABILITY_NOT_ALLOWED_IN_DATABASE"
            assert caught.value.message == f"Capability {ALPHA} is not allowed in this database."
            assert "secret-db-1" not in caught.value.message
        assert "secret-db-1" in logged_text(logger)

    def test_availability_is_checked_before_the_database_list(self, monkeypatch):
        install(monkeypatch)
        assert _refused([DELTA], allowed=[]).error_code == "CAPABILITY_NOT_AVAILABLE"
        assert _refused(["unknownCap"], allowed=[]).error_code == "CAPABILITY_NOT_AVAILABLE"

    def test_an_id_must_pass_both_sides_of_the_intersection(self, monkeypatch):
        install(monkeypatch)
        _validate([ALPHA, EPSILON], allowed=[ALPHA, EPSILON])
        assert _refused([ALPHA], allowed=[]).error_code == "CAPABILITY_NOT_ALLOWED_IN_DATABASE"
        assert _refused([DELTA], allowed=[DELTA]).error_code == "CAPABILITY_NOT_AVAILABLE"

    def test_other_region_bucket_is_refused_for_the_asset(self, monkeypatch):
        logger = install(monkeypatch)
        error = _refused([ALPHA], bucket={**GOOD_BUCKET, "bucketRegion": "eu-west-1"})
        assert error.error_code == "CAPABILITY_NOT_AVAILABLE_FOR_ASSET"
        assert error.message == (
            f"Capability {ALPHA} is not available for this asset because its bucket is in another Region.")
        assert "eu-west-1" not in error.message
        assert "sameRegionBucketOnly" in logged_text(logger)

    def test_a_bucket_without_a_region_reads_as_the_deployment_region(self, monkeypatch):
        install(monkeypatch)
        _validate([ALPHA], bucket={"isVersioningEnabled": True})

    @pytest.mark.parametrize("bucket", [{"isVersioningEnabled": False}, {}, {"isVersioningEnabled": "true"}, None])
    def test_unversioned_bucket_is_refused_fail_closed(self, monkeypatch, bucket):
        install(monkeypatch)
        error = _refused([BETA], bucket=bucket)
        assert error.error_code == "CAPABILITY_NOT_AVAILABLE_FOR_ASSET"
        assert error.message.endswith("because its bucket does not have S3 versioning enabled.")

    def test_a_non_derived_root_is_refused_and_the_root_goes_to_the_log_only(self, monkeypatch):
        logger = install(monkeypatch)
        error = _refused([BETA], derived=False, root="assets/a1/")
        assert error.message.endswith("because its location is not under the asset's default folder.")
        assert "assets/a1/" in logged_text(logger)
        assert "assets/a1/" not in error.message
        assert _refused([BETA], derived=False, root=None).error_code == "CAPABILITY_NOT_AVAILABLE_FOR_ASSET"

    def test_controls_pass(self, monkeypatch):
        install(monkeypatch)
        _validate([ALPHA, BETA])

    def test_a_capability_with_no_eligibility_rule_accepts_any_asset(self, monkeypatch):
        install(monkeypatch)
        _validate([EPSILON], bucket={"bucketRegion": "eu-west-1"}, derived=False)

    def test_only_the_added_ids_are_checked(self, monkeypatch):
        install(monkeypatch)
        # Stored ids that are retired, unavailable, unknown or ineligible survive an unchanged save.
        _validate([GAMMA, DELTA, "goneCap", ALPHA], stored=[GAMMA, DELTA, "goneCap", ALPHA],
                  bucket={"bucketRegion": "eu-west-1"}, allowed=[])

    def test_the_first_failing_id_in_sorted_order_is_reported(self, monkeypatch):
        install(monkeypatch)
        assert _refused([ALPHA, "aaaUnknown"], allowed=[]).error_code == "CAPABILITY_NOT_AVAILABLE"

    def test_not_a_value_error(self):
        assert not issubclass(CapabilityNotAvailableError, ValueError)

    def test_error_body_carries_the_code_the_cli_reads(self, monkeypatch):
        install(monkeypatch)
        body = capability_error_body(_refused(["unknownCap"]))
        assert body == {"message": "A requested capability is not available in this deployment.",
                        "code": "CAPABILITY_NOT_AVAILABLE"}


class TestEligibilityTableIsTheOnlyPlaceARuleIsKnown:
    def test_a_new_rule_in_the_table_applies_to_an_entry_that_enables_it(self, monkeypatch):
        install(monkeypatch)
        rules = dict(caps.ASSET_CAPABILITY_ELIGIBILITY_RULES)
        rules["probeRuleOnly"] = (lambda bucket, derived: False, "of a probe rule.")
        monkeypatch.setattr(caps, "ASSET_CAPABILITY_ELIGIBILITY_RULES", rules)
        entry = probe("probeRuled", eligibility={**{name: False for name in rules}, "probeRuleOnly": True})
        monkeypatch.setattr(caps, "ASSET_CAPABILITIES", [entry])
        monkeypatch.setenv(caps.AVAILABLE_ASSET_CAPABILITIES_ENV, "probeRuled")
        error = _refused(["probeRuled"], allowed=["probeRuled"])
        assert error.message == "Capability probeRuled is not available for this asset because of a probe rule."


class TestLocationChecks:
    def test_a_check_that_returns_a_reason_refuses_with_the_generic_message(self, monkeypatch):
        logger = install(monkeypatch, location_checks={EPSILON: lambda facts: "probeReason"})
        error = _refused([EPSILON], facts=FACTS)
        assert error.error_code == "CAPABILITY_NOT_AVAILABLE_FOR_ASSET"
        assert error.message == (
            f"Capability {EPSILON} is not available for this asset because its location is not supported.")
        assert "probeReason" in logged_text(logger)
        assert "probeReason" not in error.message

    def test_a_check_that_returns_none_passes_and_receives_the_facts(self, monkeypatch):
        check = MagicMock(return_value=None)
        install(monkeypatch, location_checks={EPSILON: check})
        _validate([EPSILON], facts=FACTS)
        assert check.call_args.args == (FACTS,)

    def test_a_check_that_raises_refuses_fail_closed(self, monkeypatch):
        logger = install(monkeypatch, location_checks={EPSILON: MagicMock(side_effect=KeyError("x"))})
        error = _refused([EPSILON], facts=FACTS)
        assert error.error_code == "CAPABILITY_NOT_AVAILABLE_FOR_ASSET"
        assert logger.exception.called

    def test_an_id_with_no_registered_check_passes(self, monkeypatch):
        other = MagicMock(return_value="never")
        install(monkeypatch, location_checks={ALPHA: other})
        _validate([EPSILON], facts=FACTS)
        other.assert_not_called()

    def test_no_facts_runs_no_check(self, monkeypatch):
        check = MagicMock(return_value="reason")
        install(monkeypatch, location_checks={EPSILON: check})
        _validate([EPSILON], facts=None)
        check.assert_not_called()

    def test_a_rule_refusal_comes_before_the_location_check(self, monkeypatch):
        check = MagicMock(return_value=None)
        install(monkeypatch, location_checks={BETA: check})
        error = _refused([BETA], bucket={"isVersioningEnabled": False}, facts=FACTS)
        assert error.message.endswith("versioning enabled.")
        check.assert_not_called()

    def test_has_location_check(self, monkeypatch):
        install(monkeypatch, location_checks={EPSILON: lambda facts: None})
        assert caps.has_location_check([ALPHA, EPSILON]) is True
        assert caps.has_location_check([ALPHA]) is False
        assert caps.has_location_check([]) is False

    def test_location_facts_has_exactly_the_seven_keys(self):
        facts = location_facts(location="a/", is_stored=True, is_derived=False, index_ready=True,
                               co_owners=["b"], has_location_attributes=True, pending_move=False)
        assert set(facts) == {"location", "isStored", "isDerived", "indexReady", "coOwners",
                              "hasLocationAttributes", "pendingMove"}
        assert facts["coOwners"] == ["b"]


class TestDatabaseSide:
    def test_missing_database_attribute_and_empty_list_allow_none(self):
        assert database_allowed_ids(None) == frozenset()
        assert database_allowed_ids({}) == frozenset()
        assert database_allowed_ids({"allowedAssetCapabilities": []}) == frozenset()
        assert database_allowed_ids({"allowedAssetCapabilities": None}) == frozenset()
        assert database_allowed_ids({"allowedAssetCapabilities": ["a", "b"]}) == frozenset({"a", "b"})

    def test_validate_allowed_in_database(self, monkeypatch):
        install(monkeypatch)
        validate_allowed_in_database([ALPHA], {"databaseId": "d1", "allowedAssetCapabilities": [ALPHA]})
        with pytest.raises(CapabilityNotAvailableError) as caught:
            validate_allowed_in_database([ALPHA], {"databaseId": "d1"})
        assert caught.value.error_code == "CAPABILITY_NOT_ALLOWED_IN_DATABASE"
        with pytest.raises(CapabilityNotAvailableError) as caught:
            validate_allowed_in_database(["unknownCap"], {"allowedAssetCapabilities": ["unknownCap"]})
        assert caught.value.error_code == "CAPABILITY_NOT_AVAILABLE"

    def test_resolve_reads_the_allowed_list_from_the_database_record(self, monkeypatch):
        install(monkeypatch)
        record = {"databaseId": "d1", "allowedAssetCapabilities": [BETA, ALPHA]}
        assert resolve_added_capabilities([BETA, ALPHA, BETA], [], record, GOOD_BUCKET, True,
                                          expected_root="a1/") == [ALPHA, BETA]
        for missing in (None, {}, {"allowedAssetCapabilities": []}):
            with pytest.raises(CapabilityNotAvailableError) as caught:
                resolve_added_capabilities([ALPHA], [], missing, GOOD_BUCKET, True, expected_root="a1/")
            assert caught.value.error_code == "CAPABILITY_NOT_ALLOWED_IN_DATABASE"


class TestGoverningRoutes:
    def test_route_lookup_and_rendering(self, monkeypatch):
        install(monkeypatch)
        assert governing_route(ALPHA) == ("POST", ALPHA_ROUTE)
        assert governing_route(BETA) is None
        assert governing_route("unknownCap") is None
        assert render_governing_route(ALPHA, "d1", "a1") == ("POST", "/probe/database/d1/assets/a1/run")
        assert render_governing_route(BETA, "d1", "a1") is None

    def test_denied_governing_route_probes_each_route_and_skips_ids_without_one(self, monkeypatch):
        install(monkeypatch)
        enforcer = MagicMock()
        enforcer.enforceAPIPath.return_value = True
        audit = {"requestContext": {}}
        assert denied_governing_route(enforcer, [BETA, ALPHA, "unknownCap"], "d1", "a1", audit) is None
        assert enforcer.enforceAPIPath.call_args.args == ("/probe/database/d1/assets/a1/run", "POST", audit)
        enforcer.enforceAPIPath.return_value = False
        assert denied_governing_route(enforcer, [BETA, ALPHA], "d1", "a1") == ALPHA

    def test_a_denied_probe_stops_at_the_first_sorted_id(self, monkeypatch):
        registry = [probe("probeOne", governingRoute={"method": "GET", "pathTemplate": "/one"}),
                    probe("probeTwo", governingRoute={"method": "PUT", "pathTemplate": "/two"})]
        install(monkeypatch, registry=registry, available=("probeOne", "probeTwo"))
        enforcer = MagicMock()
        enforcer.enforceAPIPath.return_value = False
        assert denied_governing_route(enforcer, ["probeTwo", "probeOne"], "d", "a") == "probeOne"
        assert enforcer.enforceAPIPath.call_count <= 1


class TestSecureConfig:
    def test_lists_available_and_unavailable_and_omits_retired(self, monkeypatch):
        install(monkeypatch)
        entries = {entry["id"]: entry for entry in secure_config_entries()}
        assert set(entries) == {ALPHA, BETA, DELTA, EPSILON}
        assert entries[ALPHA]["available"] is True and entries[DELTA]["available"] is False
        assert set(entries[ALPHA]) == {"id", "kind", "label", "description", "filesConsidered", "produces",
                                       "removalEffect", "available"}

    def test_an_empty_registry_lists_nothing(self, monkeypatch):
        install(monkeypatch, registry=[], available=())
        assert secure_config_entries() == []
        assert capability_by_id("anything") is None
