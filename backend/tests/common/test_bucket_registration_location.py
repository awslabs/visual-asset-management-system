# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""How a run-time registration's location is compared (#1735).

The register route refuses a prefix that equals, contains or sits inside a stored registration of the
same bucket, using the same prefix rules the deploy-time table populator uses for configured entries.
The populator is inline Python inside a CDK construct and cannot import backend code, so its
`canonical_prefix` and `prefixes_overlap` are read out of its source here and compared with the
backend copies on the same inputs. `location_prefix` adds the one normalization the route needs on top:
a leading '/' names the same S3 keys as none.
"""

import os
import re

import pytest

from backend.backend.common import bucketRegistrations as registrations

POPULATOR = os.path.abspath(os.path.join(
    os.path.dirname(__file__), "..", "..", "..", "infra", "lib", "nestedStacks", "storage", "customResources",
    "populateS3AssetBucketsTable.ts"))

PREFIXES = ["", "/", "//", "assets", "assets/", "assets//", "/assets/", "assets/a", "assets/a/", "asset/",
            "assets2/", "a/b/c/", "a/"]


def _populator_function(name):
    with open(POPULATOR, encoding="utf-8") as handle:
        source = handle.read()
    match = re.search(rf"^def {name}\(.*?(?=^def |\Z)", source, re.MULTILINE | re.DOTALL)
    assert match, f"{name} not found in the populator source"
    namespace = {}
    exec(match.group(0), namespace)  # noqa: S102 -- the repository's own inline handler source
    return namespace[name]


@pytest.mark.unit
class TestLocationParity:
    def test_canonical_prefix_matches_the_populator(self):
        populator = _populator_function("canonical_prefix")
        for prefix in PREFIXES:
            assert registrations.canonical_prefix(prefix) == populator(prefix), prefix

    def test_prefixes_overlap_matches_the_populator(self):
        populator = _populator_function("prefixes_overlap")
        canonical = sorted({registrations.canonical_prefix(prefix) for prefix in PREFIXES})
        for first in canonical:
            for second in canonical:
                assert registrations.prefixes_overlap(first, second) == populator(first, second), (first, second)


@pytest.mark.unit
class TestLocationPrefix:
    @pytest.mark.parametrize("prefix, expected", [
        (None, "/"), ("", "/"), ("/", "/"), ("//", "/"), ("assets", "assets/"), ("/assets/", "assets/"),
        ("assets//", "assets/"), ("a/b", "a/b/"),
    ])
    def test_one_form_per_location(self, prefix, expected):
        assert registrations.location_prefix(prefix) == expected

    @pytest.mark.parametrize("first, second, overlap", [
        ("projects/", "projects/", True),
        ("projects/a/", "projects/", True),
        ("projects/", "projects/a/", True),
        ("/", "projects/", True),
        ("proj/", "projects/", False),
        ("projects/a/", "projects/b/", False),
    ])
    def test_overlap(self, first, second, overlap):
        assert registrations.prefixes_overlap(first, second) is overlap


@pytest.mark.unit
class TestValidationSettingsHash:
    ROW = {"bucketName": "team-data", "baseAssetsPrefix": "projects/", "bucketRegion": "us-east-1",
           "bucketAccountId": "123456789012", "assetLayout": "{assetId}"}  # public-text: fixture

    def test_the_spelling_of_the_prefix_does_not_change_it(self):
        assert (registrations.validation_settings_hash(self.ROW)
                == registrations.validation_settings_hash({**self.ROW, "baseAssetsPrefix": "/projects"}))

    @pytest.mark.parametrize("field, value", [
        ("bucketName", "other"), ("baseAssetsPrefix", "other/"), ("bucketRegion", "us-west-2"),
        ("bucketKmsKeyArn", "arn:aws:kms:us-east-1:123456789012:key/x"),  # public-text: fixture
        ("assetLayout", "{databaseId}/{assetId}"),
    ])
    def test_a_setting_the_checks_read_changes_it(self, field, value):
        assert (registrations.validation_settings_hash(self.ROW)
                != registrations.validation_settings_hash({**self.ROW, field: value}))

    def test_a_setting_the_checks_do_not_read_leaves_it(self):
        assert (registrations.validation_settings_hash(self.ROW)
                == registrations.validation_settings_hash({**self.ROW, "defaultSyncDatabaseId": "x",
                                                           "description": "y", "status": "active"}))
