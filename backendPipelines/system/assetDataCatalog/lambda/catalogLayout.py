# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Where the catalog pipeline puts things inside an asset. Pure: standard library only.

The asset root is always the asset's stored folder location (``assetLocation.Key`` without leading slashes), never
a root built from a bucket prefix and an asset id: a bucket's layout may be ``{databaseId}/{assetId}``, and core
puts the stored key, nothing derived, into a run's manifest as ``assetRootS3Key``.

An Athena Location is passed raw: an Athena probe (2026-12-11, engine version 3) read a Location holding a space,
a quote, a non-ASCII character, ``+``, ``%`` and ``#`` only when it was not percent-encoded, and an encoded Location
read as an empty table. Names below a Location that start with ``_`` or ``.`` are hidden by Athena; the root of an
asset may hold such a segment.
"""

from typing import Any, Dict, Optional

FILE_INDEX_TABLE = "file_index"
CATALOG_FOLDER = ".vams-catalog/"
TABLES_FOLDER = ".vams-catalog/tables/"
SCHEMA_KEY = ".vams-catalog/schema.json"

# The probe's ``locationEncoding``: the Location is the raw key, never percent-encoded.
LOCATION_ENCODING = "raw"


def nested_location_in_catalog_folder(root: str, locations: Any) -> bool:
    """True when one of the nested asset ``locations`` lies inside the asset's own ``.vams-catalog/`` folder under ``root``."""
    folder = root + CATALOG_FOLDER
    return any(isinstance(location, str) and location.startswith(folder) for location in (locations or []))


def asset_root(asset_row: Dict[str, Any]) -> str:
    """The asset's stored folder location without leading slashes. Raises ``ValueError`` when the row has none or
    when it is not a folder key (a single-file location does not end in ``/``)."""
    key = ((asset_row.get("assetLocation") or {}).get("Key") or "").lstrip("/")
    if not key or not key.endswith("/"):
        raise ValueError("the asset has no stored folder location")
    return key


def catalog_object_key(asset_root_key: str, relative: str) -> str:
    """The S3 key of an asset-relative path under the asset root. Raises ``ValueError`` for a ``..`` or ``.``
    segment, a leading ``/`` or an empty segment."""
    if not asset_root_key.endswith("/"):
        raise ValueError("the asset root must be a folder key")
    body = relative[:-1] if relative.endswith("/") else relative
    if any(segment in ("", ".", "..") for segment in body.split("/")):
        raise ValueError("invalid asset-relative path")
    return asset_root_key + relative


def run_folder(table: str, run_key: str) -> str:
    """``.vams-catalog/tables/{table}/{runKey}/``, the Location of a rebuilt table's run."""
    return f"{TABLES_FOLDER}{table}/{run_key}/"


def byo_location(table: str) -> str:
    """``.vams-catalog/tables/{table}/``, the Location of a user-provided table."""
    return f"{TABLES_FOLDER}{table}/"


def part_name(source_key: str, number: int) -> str:
    return f"part-{source_key}-{number:05d}.parquet"


def has_hidden_segment(path: str) -> bool:
    """True when a ``/``-separated segment of ``path`` starts with ``_`` or ``.``, a name Athena hides below a
    Location."""
    return any(segment.startswith(("_", ".")) for segment in path.split("/"))


# Characters the probe recorded as unreadable in a raw Location. None: it read a space, a quote, a non-ASCII
# character, "+", "%" and "#". Equal to the backend's UNSUPPORTED_LOCATION_CHARACTERS (a test compares them).
UNSUPPORTED_LOCATION_CHARACTERS = ()


def has_unsupported_location_character(path: str) -> bool:
    """True when ``path`` holds a character the probe recorded as unreadable in a Location."""
    return any(character in path for character in UNSUPPORTED_LOCATION_CHARACTERS)


def registration_is_active(bucket_row: Optional[Dict[str, Any]]) -> bool:
    """The pipeline-side form of ``bucketRegistrations.bucket_status(row) == "active"``: a retired registration is
    not active; a ``runtime`` registration is active only while its ``status`` is ``active``; every other
    registration, and a missing row, is active."""
    if not bucket_row:
        return True
    if bucket_row.get("retired") is True:
        return False
    if bucket_row.get("source") == "runtime":
        return bucket_row.get("status") == "active"
    return True


def location_uri(bucket: str, asset_root_key: str, relative_folder: str) -> str:
    """The raw ``s3://`` Location of a folder under the asset root."""
    return f"s3://{bucket}/{asset_root_key}{relative_folder}"
