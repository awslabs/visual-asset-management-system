# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Key derivation for the Asset Data Catalog (spec 4.5). Pure: standard library only, no AWS import, so the
catalog pipeline vendors this file byte for byte (``backendPipelines/system/assetDataCatalog/lambda/
dataCatalogKeys.py``) and a parity test keeps the two equal.

A file's path in its asset (``relativeFileKey``) is ``"/"`` plus the S3 key after the asset's folder
location. The arithmetic is a prefix slice and never strips, folds or decodes: key ``a1//x.csv`` under root
``a1/`` is the path ``//x.csv``, a different file from ``/x.csv``. A path with an empty segment is not
cataloged; its consumer skips it with ``EMPTY_SEGMENT_REASON`` first, and every key function here refuses it.
Nothing in this module calls ``lstrip``, ``strip`` or a segment-filtering join on a relative path.
"""

import copy
import hashlib
import json
import re

# The capability id, repeated here because the pipeline vendors this module and cannot import the backend. A
# test ties it to ``common/addonAssetCapabilities.DATA_CATALOG_INDEXABLE_CAPABILITY_ID``.
DATA_CATALOG_INDEXABLE_CAPABILITY_ID = "dataCatalogued"

# The ``sourceKey`` of the asset's ``file_index`` partition; ``source_key`` never returns it (12 hex).
FILE_INDEX_SOURCE_KEY = "all"

EMPTY_SEGMENT_REASON = "emptySegment"

_SCHEMA_HASH = re.compile(r"^[0-9a-f]{64}\Z")


class NonCanonicalKeyError(ValueError):
    """A key or path is not in the canonical form the catalog hashes."""


def _sha1_hex(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()  # nosec B324 - an identifier, not a secret


def _sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def has_empty_segment(relative_file_key: str) -> bool:
    """``"/x"`` is false; ``"//x"``, ``"///x"`` and ``"/a//b"`` are true."""
    return "//" in relative_file_key


def is_canonical_relative_key(value: str) -> bool:
    """A leading ``/``, longer than one character, no trailing ``/``, no empty segment and no ``.`` or ``..``
    segment."""
    if not isinstance(value, str) or len(value) <= 1 or not value.startswith("/") or value.endswith("/"):
        return False
    if has_empty_segment(value):
        return False
    return not any(segment in (".", "..") for segment in value[1:].split("/"))


def canonical_relative_key(asset_root: str, s3_key: str) -> str:
    """The path of ``s3_key`` in the asset whose stored folder location (no leading ``/``) is ``asset_root``.
    Raises ``NonCanonicalKeyError`` when the root is not a folder key or the key is outside it. Nothing is
    stripped or decoded; the root itself gives ``"/"``."""
    if not asset_root.endswith("/") or not s3_key.startswith(asset_root):
        raise NonCanonicalKeyError(s3_key)
    return "/" + s3_key[len(asset_root):]


def object_key(asset_root: str, relative_file_key: str) -> str:
    """The inverse of ``canonical_relative_key``: the root plus the path with exactly one ``/`` removed."""
    if not relative_file_key.startswith("/"):
        raise NonCanonicalKeyError(relative_file_key)
    return asset_root + relative_file_key[1:]


def _require_canonical(relative_file_key: str) -> str:
    if not is_canonical_relative_key(relative_file_key):
        raise NonCanonicalKeyError(relative_file_key)
    return relative_file_key


def _require_version_id(version_id: str) -> str:
    if not isinstance(version_id, str) or version_id == "":
        raise ValueError("version_id must be a non-empty string")
    return version_id


def db_key(database_id: str) -> str:
    return _sha256_hex(database_id)[:32]


def asset_key(database_id: str, asset_id: str) -> str:
    if "#" in database_id or "#" in asset_id:
        raise ValueError("database and asset ids never contain #")
    return _sha256_hex(database_id + "#" + asset_id)[:32]


def source_key(relative_file_key: str) -> str:
    # 12 hex characters (48 bits) of SHA-1 name a source folder. The names only have to differ inside one asset's
    # catalog folder: with 10,000 source files in an asset the chance that two share a name is about
    # 10,000^2 / 2^49, roughly 1 in 5.6 million, and a collision ends the item as ``partNameCollision`` (a skip the
    # run reports), never a silent overwrite. The folder name is not a security boundary.
    return _sha1_hex(_require_canonical(relative_file_key))[:12]


def run_key(run_source: str) -> str:
    """12 hex of the workflow execution id, or of ``prune-{uuid4}`` for a prune commit or a compensating
    rebuild. It takes a run source, not a key."""
    if not isinstance(run_source, str) or run_source == "":
        raise ValueError("run_source must be a non-empty string")
    return _sha1_hex(run_source)[:12]


def file_record_key(relative_file_key: str, version_id: str) -> str:
    return f"FILE#{_sha1_hex(_require_canonical(relative_file_key))}#{_require_version_id(version_id)}"


def file_record_prefix(relative_file_key: str) -> str:
    """The prefix every ``FILE#`` row of one path starts with (``FILE#{sha1(path)}#``), whatever the version."""
    return f"FILE#{_sha1_hex(_require_canonical(relative_file_key))}#"


def claim_record_key(relative_file_key: str, version_id: str, schema_hash: str) -> str:
    if not isinstance(schema_hash, str) or not _SCHEMA_HASH.fullmatch(schema_hash):
        raise ValueError("schema_hash must be 64 lower-case hex characters")
    return (f"CLAIM#{_sha1_hex(_require_canonical(relative_file_key))}#{_require_version_id(version_id)}"
            f"#{schema_hash}")


def failed_record_key(relative_file_key: str, version_id: str) -> str:
    """The marker the commit writes for a file version whose extraction failed (``FAILED#{sha1(path)}#{version}``).
    It is a record of its own, never a ``FILE#`` row, so a current row of the same version is not replaced and no
    ``FILE#`` lister reads a failure as a catalogued file."""
    return f"FAILED#{_sha1_hex(_require_canonical(relative_file_key))}#{_require_version_id(version_id)}"


# A content identity is ``ALGORITHM:value``: the algorithm in upper case, then the checksum as S3 returns it. That
# canonical form is what ``FILE#.contentIdentity`` stores and what every comparison uses.
_CANONICAL_IDENTITY = re.compile(r"^[A-Z0-9]{1,16}:[^\s]{1,256}\Z")


def display_content_identity(canonical: str) -> str:
    """The ``file_index.content_identity`` form (spec 4.4) of a canonical identity: the algorithm lower-cased, the
    value unchanged (``CRC64NVME:AbC=`` gives ``crc64nvme:AbC=``). The display form is never compared; raises
    ``ValueError`` for text that is not a canonical identity."""
    if not isinstance(canonical, str) or not _CANONICAL_IDENTITY.fullmatch(canonical):
        raise ValueError("not a canonical content identity")
    algorithm, value = canonical.split(":", 1)
    return f"{algorithm.lower()}:{value}"


def single_file_run_id(database_id: str, asset_id: str, relative_file_key: str, version_id: str) -> str:
    _require_canonical(relative_file_key)
    _require_version_id(version_id)
    return _sha1_hex("|".join((database_id, asset_id, relative_file_key, version_id)))[:32]


def _hash_normalised(node):
    """Whole-number floats become ints (``1.0`` and ``1`` are one value in JSON), so the canonical text of
    a document does not depend on how its writer spelled a number."""
    if isinstance(node, bool):
        return node
    if isinstance(node, float) and node.is_integer():
        return int(node)
    if isinstance(node, dict):
        return {key: _hash_normalised(value) for key, value in node.items()}
    if isinstance(node, list):
        return [_hash_normalised(value) for value in node]
    return node


def schema_hash(parsed_schema: dict) -> str:
    """The ``schemaHash`` of spec 5.3: sha256 of the canonical form of a parsed ``schema.json`` with
    ``writtenBy``, every ``description`` and every column ``role`` removed, defaults filled (``nullable``
    true, ``csv.header`` true for a CSV table), tables sorted by ``name`` and each ``match`` and ``topics``
    sorted. Column order is kept (it is meaningful for CSV). Canonical JSON has sorted keys, no whitespace and
    UTF-8 text that is not ``\\u``-escaped."""
    document = _hash_normalised(copy.deepcopy(parsed_schema))
    document.pop("writtenBy", None)
    document.pop("description", None)
    tables = []
    for table in document.get("tables", []):
        table.pop("description", None)
        for list_key in ("match", "topics"):
            if isinstance(table.get(list_key), list):
                table[list_key] = sorted(table[list_key])
        if table.get("format") == "csv":
            table["csv"] = {"header": True, **(table.get("csv") or {})}
        columns = []
        for column in table.get("columns", []):
            column.pop("description", None)
            column.pop("role", None)
            column.setdefault("nullable", True)
            columns.append(column)
        if "columns" in table:
            table["columns"] = columns
        tables.append(table)
    document["tables"] = sorted(tables, key=lambda table: table["name"])
    canonical = json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    try:
        return _sha256_hex(canonical)
    except UnicodeEncodeError:
        raise ValueError("the schema holds text that is not valid Unicode") from None
