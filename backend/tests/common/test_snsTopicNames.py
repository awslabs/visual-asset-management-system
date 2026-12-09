# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Pin collision-free SNS topic naming for asset topics."""

import hashlib
import importlib
import re

import pytest

snsTopicNames = importlib.import_module("common.snsTopicNames")

MARKER = "/vams-core-us-east-1/resourceNames"
OTHER_MARKER = "/vams-other-us-east-1/resourceNames"


def _digest(marker: str, database_id: str, asset_id: str) -> str:
    def part(value: str) -> str:
        return f"{len(value.encode('utf-8'))}:{value}"
    material = "|".join(part(p) for p in (marker, database_id, asset_id))
    return hashlib.sha256(material.encode('utf-8')).hexdigest()[:20]


def _name(database_id, asset_id, marker=MARKER):
    return snsTopicNames.asset_sns_topic_name(database_id, asset_id, marker)


@pytest.mark.unit
class TestAssetSnsTopicName:
    def test_safe_ids_carry_the_digest(self):
        assert _name("db1", "asset_id-1") == f"AssetTopicdb1-asset_id-1-{_digest(MARKER, 'db1', 'asset_id-1')}"

    def test_disallowed_characters_become_hyphens(self):
        assert _name("db1", "x-r.1") == f"AssetTopicdb1-x-r-1-{_digest(MARKER, 'db1', 'x-r.1')}"

    def test_ids_that_differ_only_in_a_replaced_character_get_different_names(self):
        names = {_name("db1", a) for a in ("a.b", "a-b", "a b")}
        assert len(names) == 3

    def test_database_and_asset_ids_that_join_to_the_same_text_get_different_names(self):
        assert _name("abc", "d-x") != _name("abc-d", "x")

    def test_same_pair_in_two_deployments_gets_different_names(self):
        assert _name("db1", "a1", MARKER) != _name("db1", "a1", OTHER_MARKER)

    def test_marker_trailing_slash_is_ignored(self):
        assert _name("db1", "a1", MARKER + "/") == _name("db1", "a1", MARKER)

    def test_name_is_deterministic(self):
        assert _name("db1", "a1") == _name("db1", "a1")

    def test_long_periodic_asset_id_in_databases_that_differ_by_a_segment_gets_different_names(self):
        asset_id = "d-" * 140
        first = _name("abc", asset_id)
        second = _name("abc-d", asset_id)
        assert first != second
        assert len(first) <= 256 and len(second) <= 256

    @pytest.mark.parametrize("database_id,asset_id", [
        ("db1", "a" * 300),
        ("d" * 63, "x" * 256),
        ("db1", "é" * 200),
        ("db1", "a. b" * 100),
    ])
    def test_name_is_within_limit_and_charset_and_keeps_the_digest(self, database_id, asset_id):
        name = _name(database_id, asset_id)
        assert len(name) <= snsTopicNames.SNS_TOPIC_NAME_MAX_LEN
        assert re.fullmatch(r"AssetTopic[A-Za-z0-9_-]+", name)
        assert name.endswith(f"-{_digest(MARKER, database_id, asset_id)}")
        assert name.startswith(f"AssetTopic{database_id}-")

    def test_long_ids_with_a_shared_prefix_keep_distinct_names(self):
        first = _name("db1", "a" * 300 + "x")
        second = _name("db1", "a" * 300 + "y")
        assert first != second
        assert len(first) == len(second) == 256

    def test_marker_comes_from_the_environment(self, monkeypatch):
        monkeypatch.setenv("VAMS_RESOURCE_PARAM_PREFIX", MARKER + "/")
        assert snsTopicNames.asset_sns_topic_name("db1", "a1") == _name("db1", "a1")

    @pytest.mark.parametrize("value", ["", "/"])
    def test_missing_marker_raises(self, monkeypatch, value):
        monkeypatch.setenv("VAMS_RESOURCE_PARAM_PREFIX", value)
        with pytest.raises(ValueError):
            snsTopicNames.asset_sns_topic_name("db1", "a1")

    def test_unset_marker_raises(self, monkeypatch):
        monkeypatch.delenv("VAMS_RESOURCE_PARAM_PREFIX", raising=False)
        with pytest.raises(ValueError):
            snsTopicNames.asset_sns_topic_name("db1", "a1")
