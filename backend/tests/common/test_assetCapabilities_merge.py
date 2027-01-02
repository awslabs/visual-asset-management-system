# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The asset capability registry lanes: merge order, every merge rule, and the empty shipped lanes.

Every entry in this file is a synthetic probe. Core names no real capability, so these tests prove the
mechanism, not a capability.
"""

import ast
import os
import re

import pytest

import common.addonAssetCapabilities as addon_lane
import common.assetCapabilities as caps
from common.assetCapabilities import (
    ADDON_ASSET_CAPABILITIES_SOURCE,
    ASSET_CAPABILITIES,
    ASSET_CAPABILITY_ELIGIBILITY_RULES,
    ASSET_CAPABILITY_KEYS,
    CORE_ASSET_CAPABILITIES,
    CORE_ASSET_CAPABILITIES_SOURCE,
    CUSTOM_ASSET_CAPABILITIES_SOURCE,
    AssetCapabilityExtensionError,
    merge_asset_capability_lanes,
)

pytestmark = pytest.mark.unit

CORE_SRC = CORE_ASSET_CAPABILITIES_SOURCE
ADDON_SRC = ADDON_ASSET_CAPABILITIES_SOURCE
CUSTOM_SRC = CUSTOM_ASSET_CAPABILITIES_SOURCE


def probe(capability_id, **overrides):
    entry = {
        "id": capability_id,
        "kind": "optIn",
        "requiredFeature": None,
        "coreAvailability": True,
        "governingRoute": None,
        "eligibility": {rule: False for rule in ASSET_CAPABILITY_ELIGIBILITY_RULES},
        "label": "x",
        "description": "x",
        "filesConsidered": ["x"],
        "produces": ["x"],
        "systemWorkflowIds": ["x"],
        "removalEffect": "x",
        "retired": False,
        "allowedOnNewDatabases": False,
    }
    entry.update(overrides)
    return entry


def test_the_core_and_custom_lanes_ship_empty_and_the_registry_is_the_add_on_lane():
    import custom.customAssetCapabilities as custom_lane
    assert CORE_ASSET_CAPABILITIES == [] and custom_lane.CUSTOM_ASSET_CAPABILITIES == []
    assert addon_lane.ADDON_ASSET_CAPABILITIES  # anti-vacuous: the add-on lane holds its entries
    assert ASSET_CAPABILITIES == addon_lane.ADDON_ASSET_CAPABILITIES


def test_the_registry_has_fourteen_keys_and_three_rules():
    assert len(ASSET_CAPABILITY_KEYS) == 14
    assert set(ASSET_CAPABILITY_ELIGIBILITY_RULES) == {
        "sameRegionBucketOnly", "versionedBucketOnly", "derivedRootOnly"}


def test_the_location_check_lane_holds_one_pure_check_per_registered_entry_and_imports_only_typing():
    checks = addon_lane.ADDON_ASSET_CAPABILITY_LOCATION_CHECKS
    registered = {entry["id"] for entry in ASSET_CAPABILITIES}
    assert checks and set(checks) <= registered
    assert all(callable(check) for check in checks.values())
    assert caps.ADDON_ASSET_CAPABILITY_LOCATION_CHECKS is addon_lane.ADDON_ASSET_CAPABILITY_LOCATION_CHECKS
    tree = ast.parse(open(addon_lane.__file__).read())
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module)
    assert imported == {"typing"}


def test_probe_entries_merge_in_core_addon_custom_order():
    merged = merge_asset_capability_lanes([
        (CORE_SRC, [probe("coreProbe")]),
        (ADDON_SRC, [probe("addonProbe")]),
        (CUSTOM_SRC, [probe("customProbe")]),
    ])
    assert [entry["id"] for entry in merged] == ["coreProbe", "addonProbe", "customProbe"]


def test_merge_does_not_modify_its_inputs():
    lane = [probe("aProbe")]
    before = [dict(entry) for entry in lane]
    merge_asset_capability_lanes([(CORE_SRC, lane)])
    assert lane == before


_BROKEN = [
    ("bad-id-pattern", probe("Ab")),
    ("id-starts-upper", probe("Probe1")),
    ("id-too-long", probe("a" * 65)),
    ("bad-kind", probe("probeTwo", kind="optional")),
    ("retired-not-bool", probe("probeTwo", retired="no")),
    ("allowed-on-new-databases-not-bool", probe("probeTwo", allowedOnNewDatabases="yes")),
    ("eligibility-member-not-bool", probe("probeTwo", eligibility={
        "sameRegionBucketOnly": 1, "versionedBucketOnly": False, "derivedRootOnly": False})),
    ("eligibility-member-missing", probe("probeTwo", eligibility={
        "sameRegionBucketOnly": False, "versionedBucketOnly": False})),
    ("eligibility-member-unknown", probe("probeTwo", eligibility={
        "sameRegionBucketOnly": False, "versionedBucketOnly": False, "derivedRootOnly": False,
        "extraRule": False})),
    ("required-feature-empty", probe("probeTwo", requiredFeature="")),
    ("no-feature-and-no-core-availability", probe("probeTwo", coreAvailability=False)),
    ("feature-and-core-availability", probe("probeTwo", requiredFeature="SOME_FEATURE", coreAvailability=True)),
    ("core-availability-not-a-bool", probe("probeTwo", coreAvailability="yes")),
    ("route-bad-method", probe("probeTwo", governingRoute={"method": "PATCH", "pathTemplate": "/x"})),
    ("route-template-no-slash", probe("probeTwo", governingRoute={
        "method": "POST", "pathTemplate": "x/{assetId}"})),
    ("route-bad-placeholder", probe("probeTwo", governingRoute={
        "method": "POST", "pathTemplate": "/q/{queryId}"})),
    ("label-empty", probe("probeTwo", label="")),
    ("files-considered-empty-string", probe("probeTwo", filesConsidered=[""])),
    ("produces-not-list", probe("probeTwo", produces="x")),
    ("removal-effect-empty", probe("probeTwo", removalEffect="")),
]


@pytest.mark.parametrize("name,entry", _BROKEN, ids=[name for name, _ in _BROKEN])
def test_rule_violation_names_the_lane_file_and_entry(name, entry):
    with pytest.raises(AssetCapabilityExtensionError, match=rf"^{re.escape(ADDON_SRC)}: entry ") as caught:
        merge_asset_capability_lanes([(ADDON_SRC, [entry])])
    assert repr(entry["id"]) in str(caught.value)


def test_a_missing_key_and_an_unknown_key_are_refused():
    missing = probe("probeTwo")
    del missing["removalEffect"]
    unknown = dict(probe("probeThree"), extra="x")
    for entry in (missing, unknown):
        with pytest.raises(AssetCapabilityExtensionError, match=rf"^{re.escape(ADDON_SRC)}: entry "):
            merge_asset_capability_lanes([(ADDON_SRC, [entry])])


def test_a_case_insensitive_duplicate_across_lanes_is_refused():
    with pytest.raises(AssetCapabilityExtensionError, match=rf"^{re.escape(ADDON_SRC)}: entry 'probeone'"):
        merge_asset_capability_lanes([(CORE_SRC, [probe("probeOne")]), (ADDON_SRC, [probe("probeone")])])


def test_a_duplicate_inside_one_lane_is_refused():
    with pytest.raises(AssetCapabilityExtensionError, match=rf"^{re.escape(CUSTOM_SRC)}: entry "):
        merge_asset_capability_lanes([(CUSTOM_SRC, [probe("probeOne"), probe("probeOne")])])


def test_an_entry_without_an_id_is_named_as_missing():
    entry = probe("probeOne")
    del entry["id"]
    with pytest.raises(AssetCapabilityExtensionError, match=r"entry '<missing id>'"):
        merge_asset_capability_lanes([(ADDON_SRC, [entry])])


def test_the_registry_size_is_bounded():
    from common.assetCapabilities import MAX_ASSET_CAPABILITIES
    entries = [probe(f"probe{i:04d}") for i in range(MAX_ASSET_CAPABILITIES)]
    assert len(merge_asset_capability_lanes([(CORE_SRC, entries)])) == MAX_ASSET_CAPABILITIES
    with pytest.raises(AssetCapabilityExtensionError, match="more than"):
        merge_asset_capability_lanes([(CORE_SRC, entries + [probe("probeLast")])])


def test_an_entry_with_a_feature_and_one_that_declares_core_availability_both_merge():
    merged = merge_asset_capability_lanes([(ADDON_SRC, [
        probe("probeFeature", requiredFeature="SOME_FEATURE", coreAvailability=False),
        probe("probeCore")])])
    assert [entry["id"] for entry in merged] == ["probeFeature", "probeCore"]


def test_a_valid_route_with_both_placeholders_and_a_feature_merges():
    merged = merge_asset_capability_lanes([(ADDON_SRC, [probe(
        "probeRoute", requiredFeature="SOME_FEATURE", coreAvailability=False,
        governingRoute={"method": "POST", "pathTemplate": "/probe/database/{databaseId}/assets/{assetId}/run"})])])
    assert merged[0]["governingRoute"]["method"] == "POST"


def test_the_core_module_names_no_real_capability_or_add_on():
    """The generic mechanism: core source text names no capability id and no add-on."""
    source = open(caps.__file__).read().lower()
    for forbidden in ("datacatalog", "data catalog", "data-catalog", "physna", "garnet", "miris", "workstation"):
        assert forbidden not in source
    assert os.path.getsize(caps.__file__) > 500
