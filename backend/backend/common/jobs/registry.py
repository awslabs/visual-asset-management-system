# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The job kind registry: core, add-on and custom lanes merged, fail closed.

``build_registry`` is pure so a test can merge any three lists. ``get_registry`` merges the shipped
lanes once per process. A kind registers under its lane's prefix only (``core.``, ``addon.``,
``custom.``); a repeated id, a malformed entry or a kind in the wrong lane raises at import, so a
bad lane entry fails the build and never serves a request. An add-on kind is left out while its
feature switch is off (``common/addonFeatures.py``), which hides its jobs and refuses its creates.
The shipped registry fails closed: it offers an add-on kind only when the deployment's switch list
(``ADDON_FEATURES_ENABLED``, set on the jobs service by the core stack) names its switch, so a
function that was not told the switches offers no add-on kind.
"""

from typing import Callable, Dict, Iterable, Optional

from common.jobs.kinds import LANE_ADDON, LANE_CORE, LANE_CUSTOM, JobKind, JobKindError, validate_kind

_UNSET = object()


def switch_listed(feature: Optional[str]) -> bool:
    """Whether the deployment's switch list names ``feature``; false when the list is absent.

    ``common.addonFeatures.addon_feature_deployed`` answers True for every switch when the
    ``ADDON_FEATURES_ENABLED`` variable is absent (the local server, a route listing). For a job kind
    that reading would offer and accept every add-on kind of a deployment that did not turn the add-on
    on, so here an absent variable means no add-on is on. The core stack sets the variable on the jobs
    service; ``infra/test/addon/addonFeatureListings.test.ts`` and ``infra/test/jobs`` pin it.
    """
    from common.addonFeatures import deployed_addon_features

    deployed = deployed_addon_features()
    return bool(feature) and deployed is not None and feature in deployed


def build_registry(core: Iterable = (), addon: Iterable = (), custom: Iterable = (),
                   feature_deployed: Optional[Callable[[Optional[str]], bool]] = None
                   ) -> Dict[str, JobKind]:
    """Merge the three lanes in the order core, add-on, custom.

    ``feature_deployed`` answers whether an add-on switch is on; ``None`` offers every add-on kind.
    """
    registry: Dict[str, JobKind] = {}
    for lane, entries in ((LANE_CORE, core), (LANE_ADDON, addon), (LANE_CUSTOM, custom)):
        for entry in entries:
            kind = validate_kind(entry)
            if kind.lane != lane:
                raise JobKindError(f"Job kind {kind.id} is in the {lane} lane but its id names {kind.lane}")
            if kind.id in registry:
                raise JobKindError(f"Job kind {kind.id} is registered twice")
            if lane == LANE_ADDON and feature_deployed is not None and not feature_deployed(kind.feature):
                # Registered ids still count for the duplicate check, but the kind is not offered.
                registry[kind.id] = None  # type: ignore[assignment]
                continue
            registry[kind.id] = kind
    return {kind_id: kind for kind_id, kind in registry.items() if kind is not None}


def all_kind_ids(core: Iterable = (), addon: Iterable = (), custom: Iterable = ()) -> frozenset:
    """Every id the lanes declare, whether or not its switch is on (to tell a hidden add-on kind
    from an unknown one)."""
    return frozenset(entry.id for entry in (*core, *addon, *custom))


_registry_cache = _UNSET


def switch_listed(feature: Optional[str]) -> bool:
    """Whether the deployment's switch list names ``feature``; false when the list is absent."""
    from common.addonFeatures import deployed_addon_features

    deployed = deployed_addon_features()
    return bool(feature) and deployed is not None and feature in deployed


def get_registry() -> Dict[str, JobKind]:
    """The registry of this deployment, merged once per process."""
    global _registry_cache
    if _registry_cache is _UNSET:
        from common.addonJobKinds import ADDON_JOB_KINDS
        from common.jobKinds import CORE_JOB_KINDS
        from custom.customJobKinds import CUSTOM_JOB_KINDS
        _registry_cache = build_registry(CORE_JOB_KINDS, ADDON_JOB_KINDS, CUSTOM_JOB_KINDS,
                                         switch_listed)
    return _registry_cache


def reset_registry_cache() -> None:
    """For tests: drop the merged registry so the next call merges again."""
    global _registry_cache
    _registry_cache = _UNSET
