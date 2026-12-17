# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A governing route must not sit under a broad prefix the shipped role templates already allow.

The Tier 1 probe of a capability's governing route adds a permission check on top of the asset permission.
Casbin API-route rules match by prefix, so a route under `/database/...` is allowed to every role whose
template grants a broad `/database` prefix, and the probe then adds nothing for those roles. This guard reads
the shipped permission templates and flags a registry route that one of their `api` constraints already covers
for the route's method. It runs over the merged registry, so the first lane entry with a route is checked
without any change here; the controls below prove the detector with synthetic routes.
"""

import json
import os

import pytest

import common.assetCapabilities as caps

pytestmark = pytest.mark.unit

TEMPLATES = os.path.join(
    os.path.dirname(__file__), "..", "..", "..", "documentation", "permissionsTemplates")


def _api_prefix_grants():
    """(template, method, prefix) for every `starts_with` route__path allow of an `api` constraint."""
    grants = []
    for name in sorted(os.listdir(TEMPLATES)):
        if not name.endswith(".json"):
            continue
        with open(os.path.join(TEMPLATES, name)) as handle:
            template = json.load(handle)
        for constraint in template.get("constraints", []):
            if constraint.get("objectType") != "api":
                continue
            prefixes = [c["value"] for c in constraint.get("criteriaAnd", []) + constraint.get("criteriaOr", [])
                        if c.get("field") == "route__path" and c.get("operator") == "starts_with"]
            for permission in constraint.get("groupPermissions", []):
                if permission.get("type") == "allow":
                    grants.extend((name, permission["action"], prefix) for prefix in prefixes)
    return grants


def _covering_grants(method, path_template):
    """Shipped grants whose prefix covers the route, with the placeholders left in place (a prefix that
    names a fixed segment before the first placeholder covers the route; one past it cannot)."""
    fixed = path_template.split("{", 1)[0]
    return [(name, prefix) for name, action, prefix in _api_prefix_grants()
            if action == method and fixed.startswith(prefix)]


def test_no_registry_governing_route_is_covered_by_a_broad_shipped_prefix():
    for entry in caps.ASSET_CAPABILITIES:
        route = entry["governingRoute"]
        if route is not None:
            covering = _covering_grants(route["method"], route["pathTemplate"])
            assert covering == [], (
                f"{entry['id']}: governing route {route['method']} {route['pathTemplate']} is already allowed "
                f"by a shipped role template prefix {covering}; pick a route outside broad prefixes such as "
                "/database, or the probe adds nothing for those roles")


def test_the_detector_flags_a_route_under_a_broad_prefix():
    # Controls: the templates are read, a broad /database grant exists, and it is found.
    assert _api_prefix_grants(), "no shipped template grants were read"
    assert _covering_grants("GET", "/database/{databaseId}/assets/{assetId}/run")
    assert _covering_grants("POST", "/database/{databaseId}/assets/{assetId}/run")


def test_the_detector_passes_a_route_no_shipped_template_covers():
    assert _covering_grants("POST", "/probeOnly/database/{databaseId}/assets/{assetId}/run") == []
