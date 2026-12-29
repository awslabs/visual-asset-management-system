# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""How a run-time registration's location is compared (#1735).

The register route refuses a prefix that equals, contains or sits inside a stored registration of the
same bucket, using the same prefix rules the deploy-time table populator uses for configured entries.
The populator (`handlers/buckets/crPopulateS3AssetBucketsTable.py`) imports `canonical_prefix` and
`prefixes_overlap` from `common/bucketRegistrations.py`, so there is one copy of each rule.
`location_prefix` adds the one normalization the route and adoption need on top: a leading '/' names
the same S3 keys as none.
"""

import inspect

import pytest

from backend.backend.common import bucketRegistrations as registrations
from backend.backend.handlers.buckets import crPopulateS3AssetBucketsTable as populator

PREFIXES = ["", "/", "//", "assets", "assets/", "assets//", "/assets/", "assets/a", "assets/a/", "asset/",
            "assets2/", "a/b/c/", "a/"]


@pytest.mark.unit
class TestLocationParity:
    def test_the_populator_uses_the_shared_prefix_rules(self):
        # The handler imports `common.bucketRegistrations` as the Lambda does, the test the package path,
        # so the two are compared by the file and name they come from.
        for name in ("canonical_prefix", "prefixes_overlap"):
            used, shared = getattr(populator, name), getattr(registrations, name)
            assert inspect.getsourcefile(used) == inspect.getsourcefile(shared), name
            assert used.__qualname__ == shared.__qualname__ == name

    def test_canonical_prefix_keeps_a_leading_slash_and_one_trailing_slash(self):
        expected = {"": "/", "/": "/", "//": "/", "assets": "assets/", "assets/": "assets/",
                    "assets//": "assets/", "/assets/": "/assets/", "assets/a": "assets/a/"}
        for prefix, canonical in expected.items():
            assert registrations.canonical_prefix(prefix) == canonical, prefix

    def test_prefixes_overlap_is_equal_nested_or_root(self):
        canonical = sorted({registrations.canonical_prefix(prefix) for prefix in PREFIXES})
        for first in canonical:
            for second in canonical:
                expected = (first == "/" or second == "/" or first.startswith(second)
                            or second.startswith(first))
                assert registrations.prefixes_overlap(first, second) is expected, (first, second)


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
