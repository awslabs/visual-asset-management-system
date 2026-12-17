# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The helpers behind a database's allowed and default capability lists, driven by synthetic probe entries:
`validate_database_capabilities`, `implicit_database_capabilities`, `resolve_new_database_capabilities` and
the tri-state `resolve_create_capabilities`."""

import sys

import pytest


class _Live:
    """The registered `common.assetCapabilities`, looked up on each use: the test harness registers the
    module again for each test, and the probe registry is installed on the current copy."""

    def __getattr__(self, name):
        return getattr(sys.modules["common.assetCapabilities"], name)


caps = _Live()
from tests.assetCapabilityProbes import ALPHA, BETA, DELTA, EPSILON, GAMMA, eligibility, install, probe

OK_BUCKET = {"bucketRegion": "us-east-1", "isVersioningEnabled": True}
FAR_BUCKET = {"bucketRegion": "eu-west-1", "isVersioningEnabled": True}
PLAIN_BUCKET = {"bucketRegion": "us-east-1", "isVersioningEnabled": False}


@pytest.fixture(autouse=True)
def registry(monkeypatch):
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    install(monkeypatch, registry=[
        probe(ALPHA, eligibility=eligibility(sameRegionBucketOnly=True), allowedOnNewDatabases=True),
        probe(BETA, eligibility=eligibility(versionedBucketOnly=True), allowedOnNewDatabases=True),
        probe(GAMMA, retired=True, allowedOnNewDatabases=True),
        probe(DELTA, allowedOnNewDatabases=True),
        probe(EPSILON),
    ])


def _code(call):
    try:
        call()
    except Exception as error:  # the class is the live module's; its code is what matters
        assert type(error).__name__ == "CapabilityNotAvailableError"
        return error.error_code
    raise AssertionError("no refusal")


class TestValidateDatabaseCapabilities:
    def test_effective_lists_are_the_requested_where_sent_and_the_stored_otherwise(self):
        assert caps.validate_database_capabilities(
            [BETA, ALPHA], None, [], [ALPHA], OK_BUCKET) == ([ALPHA, BETA], [ALPHA])
        assert caps.validate_database_capabilities(
            None, [], [ALPHA, BETA], [ALPHA], None) == ([ALPHA, BETA], [])

    def test_a_stored_unavailable_id_is_not_rechecked(self):
        assert caps.validate_database_capabilities([GAMMA, DELTA], None, [GAMMA, DELTA], [], None) == (
            [DELTA, GAMMA], [])

    def test_an_added_id_must_be_known_not_retired_and_available(self):
        for capability_id in ("unknownCap", GAMMA, DELTA):
            assert _code(lambda: caps.validate_database_capabilities(
                [capability_id], None, [], [], OK_BUCKET)) == "CAPABILITY_NOT_AVAILABLE"
        # a default is checked the same way
        assert _code(lambda: caps.validate_database_capabilities(
            None, [GAMMA], [GAMMA], [], None)) == "CAPABILITY_NOT_AVAILABLE"

    def test_the_bucket_rules_apply_to_an_added_allowed_id_only(self):
        assert _code(lambda: caps.validate_database_capabilities(
            [ALPHA], None, [], [], FAR_BUCKET)) == "CAPABILITY_NOT_AVAILABLE_FOR_DATABASE"
        assert _code(lambda: caps.validate_database_capabilities(
            [BETA], None, [], [], PLAIN_BUCKET)) == "CAPABILITY_NOT_AVAILABLE_FOR_DATABASE"
        # already stored and the bucket unchanged: not re-checked, no bucket needed
        assert caps.validate_database_capabilities([ALPHA], None, [ALPHA], [], None) == ([ALPHA], [])

    def test_a_bucket_change_checks_every_effective_allowed_id_the_registry_knows(self):
        assert _code(lambda: caps.validate_database_capabilities(
            None, None, [ALPHA], [], FAR_BUCKET, bucket_changed=True)) == "CAPABILITY_NOT_AVAILABLE_FOR_DATABASE"
        # an id the registry dropped cannot be evaluated and does not block the move
        assert caps.validate_database_capabilities(
            None, None, ["droppedCap", EPSILON], [], FAR_BUCKET, bucket_changed=True) == (
            ["droppedCap", EPSILON], [])

    def test_the_messages_name_the_rule_reason(self):
        with pytest.raises(Exception) as caught:
            caps.validate_database_capabilities([ALPHA], None, [], [], FAR_BUCKET)
        assert caught.value.message == (
            f"Capability {ALPHA} is not available for this database because its bucket is in another Region.")
        with pytest.raises(Exception) as caught:
            caps.validate_database_capabilities([BETA], None, [], [], PLAIN_BUCKET)
        assert caught.value.message == (
            f"Capability {BETA} is not available for this database because its bucket does not have S3 "
            "versioning enabled.")

    def test_a_needed_bucket_row_that_is_missing_fails_closed(self):
        with pytest.raises(ValueError):
            caps.validate_database_capabilities([ALPHA], None, [], [], None)

    def test_every_default_must_be_allowed(self):
        assert _code(lambda: caps.validate_database_capabilities(
            [ALPHA], [BETA], [], [], OK_BUCKET)) == "CAPABILITY_DEFAULT_NOT_ALLOWED"
        assert _code(lambda: caps.validate_database_capabilities(
            [ALPHA], None, [ALPHA, BETA], [BETA], OK_BUCKET)) == "CAPABILITY_DEFAULT_NOT_ALLOWED"

    def test_the_codes_are_forwardable(self):
        assert {"CAPABILITY_NOT_AVAILABLE_FOR_DATABASE", "CAPABILITY_DEFAULT_NOT_ALLOWED"} <= caps.CAPABILITY_ERROR_CODES


class TestNewDatabaseDefaults:
    def test_only_entries_that_allow_themselves_on_available_eligible_buckets(self):
        assert caps.implicit_database_capabilities(OK_BUCKET) == [ALPHA, BETA]
        assert caps.implicit_database_capabilities(FAR_BUCKET) == [BETA]
        assert caps.implicit_database_capabilities(PLAIN_BUCKET) == [ALPHA]

    def test_nothing_without_the_availability_variable(self, monkeypatch):
        monkeypatch.delenv(caps.AVAILABLE_ASSET_CAPABILITIES_ENV)
        assert caps.implicit_database_capabilities(OK_BUCKET) == []

    def test_an_omitted_allowed_list_gets_the_implicit_ids_and_no_default_assets(self):
        assert caps.resolve_new_database_capabilities(None, None, OK_BUCKET) == ([ALPHA, BETA], [])

    def test_a_named_list_is_validated_as_written(self):
        assert caps.resolve_new_database_capabilities([], None, OK_BUCKET) == ([], [])
        assert _code(lambda: caps.resolve_new_database_capabilities([ALPHA], None, FAR_BUCKET)) == (
            "CAPABILITY_NOT_AVAILABLE_FOR_DATABASE")

    def test_a_default_without_an_allowed_list_must_be_in_the_implicit_ids(self):
        assert caps.resolve_new_database_capabilities(None, [ALPHA], OK_BUCKET) == ([ALPHA, BETA], [ALPHA])
        assert _code(lambda: caps.resolve_new_database_capabilities(None, [EPSILON], OK_BUCKET)) == (
            "CAPABILITY_DEFAULT_NOT_ALLOWED")


class TestResolveCreateCapabilities:
    DB = {"databaseId": "db1", "allowedAssetCapabilities": [ALPHA, BETA, EPSILON],
          "defaultAssetCapabilities": [ALPHA, BETA, EPSILON]}

    def test_omitted_takes_the_defaults_that_pass(self):
        assert caps.resolve_create_capabilities(None, self.DB, OK_BUCKET, True, expected_root="a/") == [
            ALPHA, BETA, EPSILON]
        assert caps.resolve_create_capabilities(None, self.DB, FAR_BUCKET, False, expected_root="a/") == [
            BETA, EPSILON]

    def test_empty_is_none_and_a_list_is_validated(self):
        assert caps.resolve_create_capabilities([], self.DB, OK_BUCKET, True, expected_root="a/") == []
        assert caps.resolve_create_capabilities([EPSILON], self.DB, OK_BUCKET, True, expected_root="a/") == [EPSILON]
        assert _code(lambda: caps.resolve_create_capabilities(
            [DELTA], self.DB, OK_BUCKET, True, expected_root="a/")) == "CAPABILITY_NOT_AVAILABLE"

    def test_a_record_without_the_lists_gives_nothing(self):
        assert caps.resolve_create_capabilities(None, {"databaseId": "db1"}, OK_BUCKET, True, expected_root="a/") == []
        assert caps.resolve_create_capabilities(None, None, OK_BUCKET, True, expected_root="a/") == []
