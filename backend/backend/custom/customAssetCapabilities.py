# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""
Fork extension point. Upstream VAMS ships this file empty and does not modify it, so edits here do not
conflict on upgrade.

Asset capabilities a fork adds to the registry in ``common/assetCapabilities.py``, as core + add-on
(``common/addonAssetCapabilities.py``) + custom. Each entry has exactly the 13 keys of
``ASSET_CAPABILITY_KEYS`` and mirrors the entry in ``infra/common/customAssetCapabilities.ts`` without
its ``isAvailable`` predicate. ``requiredFeature`` is a ``CUSTOM_APP_FEATURES`` value whose resolver in
``infra/common/customAssetCapabilities.ts`` says, at synth, whether the feature is enabled; an entry with
no feature sets ``requiredFeature`` to ``None`` and ``coreAvailability`` to ``True``. A
broken rule raises at import, naming this file and the entry, so every Lambda and the backend tests
fail closed. The mirror test parses this file as text, so write each entry as one dict, ``{`` and
``},`` on their own lines, one ``"key": value`` per line, double-quoted strings.
"""

CUSTOM_ASSET_CAPABILITIES = [
]
