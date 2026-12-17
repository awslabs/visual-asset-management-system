# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""
Asset capabilities the optional add-ons contribute to the registry in ``common/assetCapabilities.py``.
Upstream-owned; an add-on adds one entry per capability here and nowhere in core. The Asset Data Catalog
add-on registers ``dataCatalogued``.

The merge in ``common/assetCapabilities.py`` checks every rule and raises at import, naming this file
and the entry. Each entry has exactly the 14 keys of ``ASSET_CAPABILITY_KEYS`` and mirrors the entry
in ``infra/common/addonAssetCapabilities.ts`` without its ``isAvailable`` predicate;
``infra/test/common/assetCapabilitiesMirror.test.ts`` parses this file as text, so the literal format
is fixed: one dict per entry, ``{`` and ``},`` on their own lines, one ``"key": value`` per line,
double-quoted strings, and a nested dict or list written on its field's line.

The location-check lane sits below the list: an add-on may register one pure function per capability id
that refuses an asset whose stored location the capability cannot use. This module imports only
``typing``, so the backend test harness can load it by path.
"""

from typing import Any, Callable, Dict, Optional, Tuple

# The id of the one capability the Asset Data Catalog add-on registers. Backend consumers import it from
# here; pipeline code uses the vendored ``dataCatalogKeys`` copy. The entry's ``"id"`` line below stays a
# literal, because the mirror test parses each field line as JSON; a test binds the two.
DATA_CATALOG_INDEXABLE_CAPABILITY_ID = "dataCatalogued"

ADDON_ASSET_CAPABILITIES = [
    {
        "id": "dataCatalogued",
        "kind": "optIn",
        "requiredFeature": "ASSET_DATA_CATALOG_ADDON",
        "coreAvailability": False,
        "governingRoute": {"method": "POST", "pathTemplate": "/addon/data-catalog/database/{databaseId}/assets/{assetId}/reprocess"},
        "eligibility": {"sameRegionBucketOnly": True, "versionedBucketOnly": True, "derivedRootOnly": False},
        "label": "Data Catalog",
        "description": "Builds a queryable catalog of this asset's data files in its catalog/ folder and registers it with AWS Glue, so the files can be queried with Amazon Athena from the Data tab, the CLI and the MCP server.",
        "filesConsidered": ["Parquet (.parquet)", "CSV (.csv)", "JSON Lines (.jsonl, .ndjson)", "MCAP (.mcap)", "ROS 1 bag (.bag)", "catalog/schema.json", "Every other file, for the file index"],
        "produces": ["catalog/schema.json, inferred when absent", "Parquet tables under catalog/tables/ for MCAP, bag and mixed folders", "AWS Glue tables and a file index entry", "data-catalog-catalog-report.json in each execution's results, and execution.outputs.json listing the files written directly into the asset"],
        "systemWorkflowIds": ["system-asset-data-catalog"],
        "removalEffect": "Queries are blocked and Glue registrations are removed. Files under catalog/ are kept.",
        "retired": False,
        "allowedOnNewDatabases": True,
    },
]

# The facts the create and update handlers build once per request from core data only (the key the
# asset is or will be stored at and what the location index says about it). A check reads nothing else.
AssetLocationFacts = Dict[str, Any]


# Location rules of the Asset Data Catalog (spec 7.3 and 17.2). The catalog's key arithmetic works on a
# folder root only, so a location is refused when it is not stored, is a single file, is being moved or is
# shared with another asset. The S0a Athena Location sandbox (2026-12-11, us-east-1, engine version 3) settled the
# two other rules: a root with a leading ``_`` or ``.`` segment reads (only names below a Location are hidden),
# and Athena reads every character it tried (space, quote, non-ASCII, plus, percent, hash) when the Location is
# given raw. So the hidden-segment refusal is lifted and no character is refused. The two names stay so the
# check can be switched back, and a test compares them with ``catalogLayout``.
HIDDEN_ROOT_SEGMENTS_SUPPORTED = True
UNSUPPORTED_LOCATION_CHARACTERS: Tuple[str, ...] = ()


def has_hidden_root_segment(location: str) -> bool:
    """True when a ``/``-separated segment of the location starts with ``_`` or ``.``. The S0a sandbox showed
    Athena reads such a root, so ``data_catalog_location_refusal`` consults this only while
    ``HIDDEN_ROOT_SEGMENTS_SUPPORTED`` is switched back to ``False``; the pipeline's ``catalogLayout.has_hidden_segment``
    keeps the same definition for names below a table Location, which Athena does hide."""
    return any(segment.startswith(("_", ".")) for segment in location.split("/"))


def data_catalog_location_refusal(facts: AssetLocationFacts) -> Optional[str]:
    """The first reason the Data Catalog cannot use the asset's location, or None. Pure: it reads only
    ``facts`` and makes no AWS call."""
    location = facts["location"]
    if not facts["isStored"]:
        return "locationNotStored"
    if not location.endswith("/"):
        return "locationNotFolder"
    if facts["pendingMove"]:
        return "locationPendingMove"
    if not HIDDEN_ROOT_SEGMENTS_SUPPORTED and has_hidden_root_segment(location):
        return "locationHiddenSegment"
    if any(character in location for character in UNSUPPORTED_LOCATION_CHARACTERS):
        return "locationUnsupportedCharacter"
    if facts["coOwners"]:
        return "locationShared"
    if not facts["isDerived"] and not (facts["indexReady"] or facts["hasLocationAttributes"]):
        return "locationIndexNotReady"
    return None


# Capability id -> a pure function of the facts. It returns None to pass or a reason to refuse. It reads
# no table and makes no AWS call. Core treats the reason as opaque text, logs it and never returns it.
ADDON_ASSET_CAPABILITY_LOCATION_CHECKS: Dict[str, Callable[[AssetLocationFacts], Optional[str]]] = {
    DATA_CATALOG_INDEXABLE_CAPABILITY_ID: data_catalog_location_refusal,
}
