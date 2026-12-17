# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""executionRecords.manifest_input_assets: the manifest's `inputAssets`, one record per distinct input asset
with its name and whether VAMS would hand out its content, so a pipeline reads neither the asset table nor the
compliance state table. A read that fails leaves its values None and never fails the launch or the step.
"""

import pytest

from backend.backend.common.workflows import executionRecords as er

pytestmark = pytest.mark.unit


def _entry(database_id, asset_id, path="/x.usd"):
    return {"databaseId": database_id, "assetId": asset_id, "relativePath": path}


ASSETS = {
    ("db1", "a1"): {"assetName": "Pump", "isDistributable": True},
    ("db1", "a2"): {"assetName": "Valve", "isDistributable": False},
    ("db2", "a3"): {"assetName": "Bolt"},
}


def _read_asset(database_id, asset_id):
    return ASSETS.get((database_id, asset_id))


def test_one_record_per_distinct_input_asset_in_entry_order():
    entries = [_entry("db1", "a2"), _entry("db1", "a1"), _entry("db1", "a2", "/y.usd"), _entry("db2", "a3")]
    blocked = {("db1", "a1"): True}
    asked = []

    def read_quarantine(database_id, asset_id):
        asked.append((database_id, asset_id))
        return blocked.get((database_id, asset_id), False)

    records = er.manifest_input_assets(entries, _read_asset, read_quarantine)

    assert records == [
        {"databaseId": "db1", "assetId": "a2", "assetName": "Valve", "isDistributable": False,
         "quarantineBlocked": False},
        {"databaseId": "db1", "assetId": "a1", "assetName": "Pump", "isDistributable": True,
         "quarantineBlocked": True},
        # A record without the attribute is not distributable, as the download routes read it.
        {"databaseId": "db2", "assetId": "a3", "assetName": "Bolt", "isDistributable": False,
         "quarantineBlocked": False},
    ]
    assert asked == [("db1", "a2"), ("db1", "a1"), ("db2", "a3")]


def test_entries_without_an_asset_and_assets_not_in_the_table_have_no_record():
    entries = [{"databaseId": "", "assetId": "", "relativePath": "/out.usd"}, _entry("db1", "gone"),
               _entry("db1", ""), None]
    assert er.manifest_input_assets(entries, _read_asset, lambda d, a: False) == []
    assert er.manifest_input_assets([], _read_asset, lambda d, a: False) == []


def test_a_read_that_fails_leaves_its_values_none_and_is_reported():
    warnings = []

    def failing_asset(database_id, asset_id):
        if asset_id == "a1":
            raise RuntimeError("throttled")
        return _read_asset(database_id, asset_id)

    def failing_quarantine(database_id, asset_id):
        raise RuntimeError("throttled")

    records = er.manifest_input_assets([_entry("db1", "a1"), _entry("db1", "a2")], failing_asset,
                                       failing_quarantine, warn=warnings.append)

    assert records == [
        {"databaseId": "db1", "assetId": "a1", "assetName": None, "isDistributable": None,
         "quarantineBlocked": None},
        {"databaseId": "db1", "assetId": "a2", "assetName": "Valve", "isDistributable": False,
         "quarantineBlocked": None},
    ]
    assert len(warnings) == 2 and all("RuntimeError" in w and "throttled" not in w for w in warnings)


def test_the_envelope_writes_the_field_only_when_given():
    base = dict(input_files=[], input_metadata_s3_location="", outputs={}, aux_bucket="aux", aux_temp_prefix="t/")
    assert "inputAssets" not in er.build_manifest_envelope(**base)
    records = [{"databaseId": "db1", "assetId": "a1", "assetName": "Pump", "isDistributable": True,
                "quarantineBlocked": False}]
    assert er.build_manifest_envelope(**base, input_assets=records)["inputAssets"] == records
    assert er.build_manifest_envelope(**base, input_assets=[])["inputAssets"] == []
