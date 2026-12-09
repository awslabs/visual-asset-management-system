# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""
Asset capabilities the optional add-ons contribute to the registry in ``common/assetCapabilities.py``.
Upstream-owned; an add-on adds one entry per capability here and nowhere in core. Ships empty until an
add-on registers its first capability.

The merge in ``common/assetCapabilities.py`` checks every rule and raises at import, naming this file
and the entry. Each entry has exactly the 12 keys of ``ASSET_CAPABILITY_KEYS`` and mirrors the entry
in ``infra/common/addonAssetCapabilities.ts`` without its ``isAvailable`` predicate;
``infra/test/common/assetCapabilitiesMirror.test.ts`` parses this file as text, so the literal format
is fixed: one dict per entry, ``{`` and ``},`` on their own lines, one ``"key": value`` per line,
double-quoted strings, and a nested dict or list written on its field's line.

The location-check lane sits below the list: an add-on may register one pure function per capability id
that refuses an asset whose stored location the capability cannot use. This module imports only
``typing``, so the backend test harness can load it by path.
"""

from typing import Any, Callable, Dict, Optional

ADDON_ASSET_CAPABILITIES = [
]

# The facts the create and update handlers build once per request from core data only (the key the
# asset is or will be stored at and what the location index says about it). A check reads nothing else.
AssetLocationFacts = Dict[str, Any]

# Capability id -> a pure function of the facts. It returns None to pass or a reason to refuse. It reads
# no table and makes no AWS call. Core treats the reason as opaque text, logs it and never returns it.
ADDON_ASSET_CAPABILITY_LOCATION_CHECKS: Dict[str, Callable[[AssetLocationFacts], Optional[str]]] = {}
