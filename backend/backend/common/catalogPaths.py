# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Where an asset's catalog folder sits in its bucket, and the asset-relative path of an object key.

An asset's files live under its stored location (``assetLocation.Key``), which a bucket registration's layout
or an existing key fixed when the asset was created. These helpers answer three questions from the asset's
row and its bucket registration row, never from a base prefix, so every layout (flat, by database, an
existing folder in an external bucket) gives the right key:

- ``asset_root_key``: the key of the asset's root, as stored.
- ``catalog_key``: the key of ``.vams-catalog/<relative>`` inside the asset.
- ``canonical_relative_key``: the asset-relative path of an object key, with nothing removed beyond the root.

Pure: no client, no logger, no feature name. The location rules are those of ``common.assetLocations``.

Rows without a stored location. A row that carries no ``assetLocation.Key`` (one read before the location
backfill) and a single-file location both have no catalog folder, so ``catalog_key`` raises and
``canonical_relative_key`` answers None for them. The module keeps no logger, so it cannot count them:
``location_state`` names which of the three cases a row is in, and a caller counts and logs the skipped rows
(a counted warning, never silence) and runs its catalog work only after the location backfill is complete.

Writes. ``catalog_key`` is the one source of a catalog write target. The key it composes sits under the asset's
own root, but the root of another asset can sit inside ``<root>/.vams-catalog/`` (a nested location), and the IAM
grant of the catalog role is not asset-exact (it covers every key with a ``.vams-catalog/`` folder segment in the
bucket). A caller that writes or deletes a version passes the asset's ``NestedLocations``
(``fileAttribution.nested_locations_of_asset(..., include_shared=True)``) so a key held by another asset is
refused here, before any request is made.
"""

from typing import Any, Dict, Optional

from common import assetLocations
from common import fileAttribution

# The longest S3 object key, in bytes.
MAX_KEY_BYTES = 1024

LOCATION_FOLDER = "folder"
LOCATION_SINGLE_FILE = "singleFile"
LOCATION_MISSING = "missing"


class CatalogPathError(ValueError):
    """The asset has no folder location to put a catalog folder in, or the relative path is not a plain
    relative path, or the key is held by another asset."""


def _stored_key(asset_row: Optional[Dict[str, Any]]) -> Optional[str]:
    return ((asset_row or {}).get("assetLocation") or {}).get("Key")


def location_state(asset_row: Optional[Dict[str, Any]]) -> str:
    """``folder`` when the row stores a folder location, ``singleFile`` when it stores a single-file
    location, ``missing`` when it stores none. Only a ``folder`` row has a catalog folder."""
    stored = assetLocations.normalize_location(_stored_key(asset_row))
    if not stored:
        return LOCATION_MISSING
    return LOCATION_FOLDER if stored.endswith("/") else LOCATION_SINGLE_FILE


def asset_root_key(asset_row: Optional[Dict[str, Any]], registration: Optional[Dict[str, Any]]) -> str:
    """The stored root of the asset without leading slashes: where its files are. It refuses nothing; a caller
    that walks the root tests ``assetLocations.is_folder_location`` on it first."""
    return fileAttribution.stored_location(asset_row, registration)


def _plain_segment(segment: str) -> bool:
    return segment not in ("", ".", "..") and not any(ord(c) < 0x20 or ord(c) == 0x7F or c == "\\" for c in segment)


def catalog_key(asset_row: Optional[Dict[str, Any]], relative: str,
                registration: Optional[Dict[str, Any]], nested: Any) -> str:
    """The object key of ``.vams-catalog/<relative>`` in the asset.

    Raises CatalogPathError when the stored location is not a folder (a single-file asset, or a row with no
    stored location: see ``location_state``); when ``relative`` is empty, starts with ``/``, or has an empty,
    ``.`` or ``..`` segment, a backslash or a control character; when the key is over MAX_KEY_BYTES; when
    ``nested`` was built for another location than the asset's own root; and when the key is held by another
    asset. ``nested`` is required: pass the asset's ``NestedLocations``, or an explicit ``None`` only for a
    caller that has no nested lookup (a read path that writes nothing)."""
    if location_state(asset_row) != LOCATION_FOLDER:
        raise CatalogPathError("the asset's stored location is not a folder")
    if not isinstance(relative, str) or not relative or relative.startswith("/") \
            or not all(_plain_segment(part) for part in relative.split("/")):
        raise CatalogPathError("the catalog path must be a plain relative path")
    key = assetLocations.object_key_for_path(asset_root_key(asset_row, registration), "/.vams-catalog/" + relative)
    if not key:
        raise CatalogPathError("the catalog path names no key")
    if len(key.encode("utf-8")) > MAX_KEY_BYTES:
        raise CatalogPathError("the catalog key is longer than an S3 key can be")
    if nested is not None:
        if nested.location != assetLocations.normalize_location(asset_root_key(asset_row, registration)):
            raise CatalogPathError("the nested locations were built for another location")
        if nested.holder(key) is not None:
            raise CatalogPathError("the catalog key is held by another asset")
    return key


def canonical_relative_key(asset_row: Optional[Dict[str, Any]], key: str,
                           registration: Optional[Dict[str, Any]]) -> Optional[str]:
    """The asset-relative path (leading ``/``) of an object key, or None when the key is outside the asset or
    the asset's stored location is not a folder (see ``location_state``).

    It removes nothing beyond the root: the key ``a1//x`` under the root ``a1/`` is the path ``//x``, never
    ``/x``. A caller skips a returned path that contains ``//`` (such a file is not cataloged) and names its
    own reason; this module names none."""
    if location_state(asset_row) != LOCATION_FOLDER:
        return None
    return assetLocations.relative_path_in(asset_root_key(asset_row, registration), key)
