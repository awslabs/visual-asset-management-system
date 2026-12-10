# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Where an asset's catalog folder sits in its bucket, and the asset-relative path of an object key.

An asset's files live under its stored location (``assetLocation.Key``), which a bucket registration's layout
or an existing key fixed when the asset was created. These helpers answer three questions from the asset's
row and its bucket registration row, never from a base prefix, so every layout (flat, by database, an
existing folder in an external bucket) gives the right key:

- ``asset_root_key``: the key of the asset's root, as stored.
- ``catalog_key``: the key of ``catalog/<relative>`` inside the asset.
- ``canonical_relative_key``: the asset-relative path of an object key, with nothing removed beyond the root.

Pure: no client, no logger, no feature name. The location rules are those of ``common.assetLocations``.
"""

from typing import Any, Dict, Optional

from common import assetLocations
from common import fileAttribution


class CatalogPathError(ValueError):
    """The asset has no folder location to put a catalog folder in, or the relative path is not a plain
    relative path."""


def _stored_key(asset_row: Optional[Dict[str, Any]]) -> Optional[str]:
    return ((asset_row or {}).get("assetLocation") or {}).get("Key")


def asset_root_key(asset_row: Optional[Dict[str, Any]], registration: Optional[Dict[str, Any]]) -> str:
    """The stored root of the asset without leading slashes: where its files are. It refuses nothing; a caller
    that walks the root tests ``assetLocations.is_folder_location`` on it first."""
    return fileAttribution.stored_location(asset_row, registration)


def catalog_key(asset_row: Optional[Dict[str, Any]], relative: str,
                registration: Optional[Dict[str, Any]]) -> str:
    """The object key of ``catalog/<relative>`` in the asset.

    Raises CatalogPathError when the stored location is not a folder (a single-file asset, or a row with no
    stored location), and when ``relative`` is empty, starts with ``/``, or has an empty or ``..`` segment."""
    if not assetLocations.is_folder_location(_stored_key(asset_row)):
        raise CatalogPathError("the asset's stored location is not a folder")
    if not relative or relative.startswith("/") or any(part in ("", "..") for part in relative.split("/")):
        raise CatalogPathError("the catalog path must be a plain relative path")
    key = assetLocations.object_key_for_path(asset_root_key(asset_row, registration), "/catalog/" + relative)
    if not key:
        raise CatalogPathError("the catalog path names no key")
    return key


def canonical_relative_key(asset_row: Optional[Dict[str, Any]], key: str,
                           registration: Optional[Dict[str, Any]]) -> Optional[str]:
    """The asset-relative path (leading ``/``) of an object key, or None when the key is outside the asset or
    the asset's stored location is not a folder.

    It removes nothing beyond the root: the key ``a1//x`` under the root ``a1/`` is the path ``//x``, never
    ``/x``. A caller skips a returned path that contains ``//`` (such a file is not cataloged) and names its
    own reason; this module names none."""
    if not assetLocations.is_folder_location(_stored_key(asset_row)):
        return None
    return assetLocations.relative_path_in(asset_root_key(asset_row, registration), key)
