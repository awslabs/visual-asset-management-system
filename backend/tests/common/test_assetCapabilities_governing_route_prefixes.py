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


def _covering_grants(method, path_template, grants=None):
    """Shipped grants whose prefix covers the route, with the placeholders left in place (a prefix that
    names a fixed segment before the first placeholder covers the route; one past it cannot)."""
    fixed = path_template.split("{", 1)[0]
    return [(name, prefix) for name, action, prefix in (_api_prefix_grants() if grants is None else grants)
            if action == method and fixed.startswith(prefix)]


def _own_namespace(path_template):
    """The route's own add-on namespace (`/addon/<name>/`), or None for a route outside `/addon/`."""
    parts = path_template.split("/")
    if len(parts) > 3 and parts[1] == "addon" and parts[2] and "{" not in parts[2]:
        return f"/addon/{parts[2]}/"
    return None


def _is_own_template(template_name, namespace):
    """Whether a shipped template file belongs to the add-on that owns the namespace: its file name holds the
    namespace's name between hyphens (`asset-data-catalog-user.json` for `/addon/data-catalog/`)."""
    slug = namespace.strip("/").split("/", 1)[1]
    return f"-{slug}-" in f"-{template_name[:-len('.json')] if template_name.endswith('.json') else template_name}-"


def _broad_covering_grants(method, path_template, grants=None):
    """`_covering_grants` without the grants the add-on's own template makes inside the route's own namespace.
    That grant is deliberate: the role the template describes is meant to hold the governing route, and every
    other role is still probed. A grant of the same prefix by any other template, or a prefix shorter than the
    namespace, stays flagged."""
    namespace = _own_namespace(path_template)
    return [(name, prefix) for name, prefix in _covering_grants(method, path_template, grants)
            if not (namespace and prefix.startswith(namespace) and _is_own_template(name, namespace))]


def test_no_registry_governing_route_is_covered_by_a_broad_shipped_prefix():
    for entry in caps.ASSET_CAPABILITIES:
        route = entry["governingRoute"]
        if route is not None:
            covering = _broad_covering_grants(route["method"], route["pathTemplate"])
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


OWN = "/addon/data-catalog/database/{databaseId}/assets/{assetId}/reprocess"


def test_the_namespace_and_template_ownership_rules():
    assert _own_namespace(OWN) == "/addon/data-catalog/"
    assert _own_namespace("/database/{databaseId}/assets/{assetId}/run") is None
    assert _own_namespace("/addon/{databaseId}/run") is None
    assert _is_own_template("asset-data-catalog-user.json", "/addon/data-catalog/")
    assert not _is_own_template("database-user.json", "/addon/data-catalog/")
    assert not _is_own_template("admin.json", "/addon/data-catalog/")


def test_the_shipped_add_on_template_covers_the_route_but_is_not_broad():
    covering = _covering_grants("POST", OWN)
    assert covering and all(_is_own_template(name, "/addon/data-catalog/") for name, _ in covering)
    assert _broad_covering_grants("POST", OWN) == []


@pytest.mark.parametrize("template,prefix", [
    ("database-user.json", "/addon/data-catalog/"),   # another template granting the add-on's namespace
    ("asset-data-catalog-user.json", "/addon/"),      # the add-on's own template, but every add-on
    ("asset-data-catalog-user.json", "/"),            # the add-on's own template, but everything
    ("database-user.json", "/"),                      # a core template granting everything
    ("global-admin.json", "/addon/"),                 # a core template granting every add-on
])
def test_a_foreign_or_broader_grant_stays_flagged(template, prefix):
    grants = [(template, "POST", prefix)]
    assert _broad_covering_grants("POST", OWN, grants) == [(template, prefix)]


def test_the_own_template_grant_inside_the_namespace_is_ignored_only_for_that_template():
    own = ("asset-data-catalog-user.json", "POST", "/addon/data-catalog/")
    foreign = ("database-user.json", "POST", "/addon/data-catalog/")
    assert _broad_covering_grants("POST", OWN, [own]) == []
    assert _broad_covering_grants("POST", OWN, [own, foreign]) == [("database-user.json", "/addon/data-catalog/")]
