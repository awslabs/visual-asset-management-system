# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Which schema a run uses (resolution order 1 to 4). No AWS call is made here except the one
``get_object`` of ``read_schema_file``, which takes the S3 client as an argument.

1. A valid ``.vams-catalog/schema.json`` without catalog-workflow provenance is used as is (``schemaSource`` user).
2. An invalid one is a folder conflict (``DataCatalogFolderConflict``).
3. An absent one after a user schema keeps the last registration (``schemaMissing``); an explicit Reprocess infers.
4. Otherwise the schema is inferred. A valid file that carries the provenance is re-inferred on every run and is
   written again only when the inferred ``schemaHash`` differs from the file's (LG4 fixed point).
"""

import json
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from catalogInference import serialise_schema, validated_schema_bytes  # noqa: F401 - re-exported for the schema writer
from catalogSchema import MAX_SCHEMA_BYTES, CatalogSchemaInvalid, parse_catalog_schema
from dataCatalogKeys import schema_hash
from s3MetadataEncoding import decode_metadata

SCHEMA_RELATIVE_KEY = ".vams-catalog/schema.json"
CATALOG_WORKFLOW_ID = "system-asset-data-catalog"
CHANGE_SOURCE_KEY = "vams-changesource"
CHANGE_WORKFLOW_ID_KEY = "vams-changeworkflowid"
WORKFLOW_EXECUTION_SOURCE = "workflowExecution"

STATUS_USE = "use"
STATUS_INFERRED = "inferred"
STATUS_SCHEMA_MISSING = "schemaMissing"
STATUS_FOLDER_CONFLICT = "folderConflict"

SOURCE_USER = "user"
SOURCE_INFERRED = "inferred"

REASON_REPROCESS = "reprocess"


@dataclass(frozen=True)
class SchemaFile:
    """The current version of ``.vams-catalog/schema.json``: its bytes, S3 version id, user metadata and ETag (the
    schema step writes over this version only with ``If-Match`` on it)."""

    raw: bytes
    version_id: str
    metadata: Dict[str, str]
    etag: str = ""


@dataclass(frozen=True)
class Resolution:
    status: str
    document: Optional[Dict[str, Any]]
    schema_hash: Optional[str]
    schema_source: Optional[str]
    schema_version_id: Optional[str]
    write_inferred: bool
    # What inference left out of an inferred schema (bounded by ``infer_schema``: at most 1,000 entries, then one
    # ``{"moreSkipped", "reason"}`` entry per reason) and the total, for the report.
    skipped: List[Dict[str, Any]] = field(default_factory=list)
    skipped_total: int = 0


def read_schema_file(s3, bucket: str, asset_root: str) -> Optional[SchemaFile]:
    """The current ``.vams-catalog/schema.json`` of the asset, or ``None`` when it is absent. Reads at most one byte
    more than the schema size limit; an oversized file comes back with its prefix and fails validation."""
    try:
        response = s3.get_object(Bucket=bucket, Key=asset_root + SCHEMA_RELATIVE_KEY,
                                 Range=f"bytes=0-{MAX_SCHEMA_BYTES}")
    except Exception as exc:  # noqa: BLE001 - a missing key is the only error treated as absence
        code = getattr(exc, "response", {}).get("Error", {}).get("Code")
        if code in ("NoSuchKey", "404", "NotFound"):
            return None
        if code == "InvalidRange":  # a zero-byte object: present, and not a valid schema
            return SchemaFile(raw=b"", version_id="", metadata={})
        raise
    body = response["Body"].read()
    return SchemaFile(raw=body, version_id=response.get("VersionId") or "",
                      metadata=decode_metadata({str(k).lower(): str(v) for k, v in (response.get("Metadata") or {}).items()}),
                      etag=str(response.get("ETag") or ""))


def is_catalog_provenanced(metadata: Optional[Dict[str, str]]) -> bool:
    """True when the version was written by the catalog workflow: ``vams-changesource`` is
    ``workflowExecution`` and ``vams-changeworkflowid`` is ``system-asset-data-catalog``. The keys are the
    lower-case user-metadata names ``get_object`` returns.

    S3 user metadata is not a credential: anyone who can put the object can set these two values, and a file so
    marked is then re-inferred and may be replaced. That is the privilege of overwriting the file, so nothing
    else may trust this answer (it decides only whether the next run infers over the file), and it grants
    nothing."""
    metadata = {str(k).lower(): v for k, v in (metadata or {}).items()}
    return (metadata.get(CHANGE_SOURCE_KEY) == WORKFLOW_EXECUTION_SOURCE
            and metadata.get(CHANGE_WORKFLOW_ID_KEY) == CATALOG_WORKFLOW_ID)


def schema_file_bytes(document: Dict[str, Any]) -> bytes:
    """The bytes the catalog writes to ``.vams-catalog/schema.json``: ``catalogInference.serialise_schema``, the same
    serialisation the inference size budget measures. For an inferred document use ``validated_schema_bytes``."""
    return serialise_schema(document)


def with_written_by(document: Dict[str, Any], execution_id: str, generated_at: str) -> Dict[str, Any]:
    """A copy of an inferred document stamped with ``writtenBy`` (excluded from ``schemaHash``)."""
    stamped = dict(document)
    stamped["writtenBy"] = {"kind": "inferred", "workflowId": CATALOG_WORKFLOW_ID, "executionId": execution_id,
                            "generatedAt": generated_at}
    return stamped


def _inferred(infer: Callable[[], Any], file_hash: Optional[str], version_id: Optional[str],
              absent_means_write: bool) -> Resolution:
    result = infer()
    document = result.document
    new_hash = schema_hash(document)
    write = absent_means_write or new_hash != file_hash
    return Resolution(STATUS_INFERRED, document, new_hash, SOURCE_INFERRED, version_id, write,
                      list(getattr(result, "skipped", None) or []), int(getattr(result, "skipped_total", 0) or 0))


def resolve_schema(schema_file: Optional[SchemaFile], asset_record: Dict[str, Any], reason: str,
                   infer: Callable[[], Any]) -> Resolution:
    """Apply the resolution order. ``infer`` is called only on the paths that infer. A user-authored file is never
    overwritten: ``write_inferred`` is False for every ``use`` result, for any ``reason``."""
    if schema_file is None:
        if (asset_record or {}).get("schemaSource") == SOURCE_USER and reason != REASON_REPROCESS:
            return Resolution(STATUS_SCHEMA_MISSING, None, None, None, None, False)
        return _inferred(infer, None, None, absent_means_write=True)
    try:
        parsed = parse_catalog_schema(schema_file.raw)
    except CatalogSchemaInvalid:
        return Resolution(STATUS_FOLDER_CONFLICT, None, None, None, schema_file.version_id, False)
    file_hash = schema_hash(parsed)
    if not is_catalog_provenanced(schema_file.metadata):
        return Resolution(STATUS_USE, parsed, file_hash, SOURCE_USER, schema_file.version_id, False)
    return _inferred(infer, file_hash, schema_file.version_id, absent_means_write=False)
