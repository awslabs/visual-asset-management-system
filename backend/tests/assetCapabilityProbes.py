# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Synthetic asset capabilities for the tests of the generic capability mechanism.

Core ships no real capability and names none, so every test drives the mechanism with the test-only
entries below, installed through the registry's test seam (patching ``ASSET_CAPABILITIES``, the
availability variable and the location-check lane):

* ``probeAlpha``: same-Region bucket only; governed by a route (``POST /probe/.../run``).
* ``probeBeta``: versioned bucket and derived root only; no route.
* ``probeGamma``: retired.
* ``probeDelta``: in the registry, never enabled in the deployment (unavailable).
* ``probeEpsilon``: no eligibility rule, a registered location check.

Available system-wide in ``install``: alpha, beta, gamma (retired, so never offered) and epsilon.
"""

import sys
from unittest.mock import MagicMock

import common.assetCapabilities as caps

ALPHA, BETA, GAMMA, DELTA, EPSILON = "probeAlpha", "probeBeta", "probeGamma", "probeDelta", "probeEpsilon"
ALPHA_ROUTE = "/probe/database/{databaseId}/assets/{assetId}/run"


def probe(capability_id, **overrides):
    entry = {
        "id": capability_id,
        "kind": "optIn",
        "requiredFeature": None,
        "coreAvailability": True,
        "governingRoute": None,
        "eligibility": {rule: False for rule in caps.ASSET_CAPABILITY_ELIGIBILITY_RULES},
        "label": f"{capability_id} label",
        "description": f"{capability_id} description",
        "filesConsidered": ["files"],
        "produces": ["output"],
        "systemWorkflowIds": ["probe-workflow"],
        "removalEffect": "Removal effect.",
        "retired": False,
        "allowedOnNewDatabases": False,
    }
    entry.update(overrides)
    return entry


def eligibility(**rules):
    return {rule: rules.get(rule, False) for rule in caps.ASSET_CAPABILITY_ELIGIBILITY_RULES}


def probe_registry():
    return [
        probe(ALPHA, eligibility=eligibility(sameRegionBucketOnly=True),
              governingRoute={"method": "POST", "pathTemplate": ALPHA_ROUTE}),
        probe(BETA, eligibility=eligibility(versionedBucketOnly=True, derivedRootOnly=True)),
        probe(GAMMA, retired=True),
        probe(DELTA),
        probe(EPSILON),
    ]


def install(monkeypatch, registry=None, available=(ALPHA, BETA, GAMMA, EPSILON), location_checks=None,
            namespace=None):
    """Install the probe registry, the availability variable and a mock logger. Returns the logger.

    The backend test harness registers `common.assetCapabilities` again for each test, so a handler module
    that was loaded earlier holds the functions of an older copy. Pass `namespace=` the `__globals__` of one
    of the handler's imported helpers (for example `module.validate_added_capabilities.__globals__`) to patch
    the copy that handler really calls; by default the current registered module is patched."""
    ns = namespace if namespace is not None else vars(sys.modules["common.assetCapabilities"])
    logger = MagicMock()
    monkeypatch.setitem(ns, "ASSET_CAPABILITIES", registry if registry is not None else probe_registry())
    monkeypatch.setitem(ns, "ADDON_ASSET_CAPABILITY_LOCATION_CHECKS", dict(location_checks or {}))
    monkeypatch.setitem(ns, "logger", logger)
    monkeypatch.setenv(caps.AVAILABLE_ASSET_CAPABILITIES_ENV, ",".join(available))
    return logger


def logged_text(logger):
    """Everything the logger was asked to write at info level or above, as one string."""
    parts = []
    for method in ("info", "warning", "error", "exception"):
        for call in getattr(logger, method).call_args_list:
            parts.append(" ".join(str(arg) for arg in call.args))
            parts.append(str(call.kwargs))
    return "\n".join(parts)


# A bucket in the deployment's Region with versioning on: eligible for every probe rule.
GOOD_BUCKET = {"bucketRegion": "us-east-1", "isVersioningEnabled": True}
FACTS = {"location": "a1/", "isStored": True, "isDerived": True, "indexReady": True, "coOwners": [],
         "hasLocationAttributes": True, "pendingMove": False}
