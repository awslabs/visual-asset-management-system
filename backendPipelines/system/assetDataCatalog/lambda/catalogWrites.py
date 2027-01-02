# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Direct stamped writes into an asset.

Every object the catalog pipeline writes under ``{assetRoot}.vams-catalog/`` is a ``PutObject`` or a ``CopyObject`` that
carries the six workflow provenance keys and the ``bucket-owner-full-control`` ACL, so bucket sync records one
``workflowExecution`` history row, the GenAI and preview workflows (which exclude ``.vams-catalog/``) do not start, and a
cross-account bucket owns the object. The only deletion helper takes a ``VersionId``: a delete without one would
leave a delete marker under ``.vams-catalog/`` and never remove the bytes.

The ``s3`` argument is a boto3 S3 client from ``catalogClients.client("s3")``.
"""

from typing import Any, Dict, Optional, TypedDict

from botocore.exceptions import ClientError

from catalogConstants import CATALOG_WORKFLOW_ID
from s3MetadataEncoding import encode_metadata
from workflowProvenance import build_workflow_provenance_metadata

CATALOG_ACL = "bucket-owner-full-control"
CATALOG_SEGMENT = ".vams-catalog"


class ObjectExists(Exception):
    """A conditional write found an object at the key (S3 answered 412 to ``If-None-Match: *``)."""


class NotACatalogKey(ValueError):
    """A write or delete named a key outside the run's asset ``.vams-catalog/`` folder, or one with an empty, ``.`` or
    ``..`` segment."""


def require_catalog_key(key: str, root: str) -> str:
    """``key`` when it lies under ``<root>.vams-catalog/`` (``root`` is the run's asset root, ending in ``/``) and no
    segment is empty, ``.`` or ``..``. A key under a nested asset's own ``.vams-catalog/`` folder is refused. Every write and
    delete of this module checks its key first; a key built by mistake fails before any call."""
    folder = root + CATALOG_SEGMENT + "/" if isinstance(root, str) and root.endswith("/") else None
    segments = key.split("/") if isinstance(key, str) else []
    if (folder is None or any(s in ("", ".", "..") for s in root.split("/")[:-1]) or not segments
            or not key.startswith(folder) or len(key) == len(folder)
            or any(s in ("", ".", "..") for s in segments)):
        raise NotACatalogKey("not a key under the asset's .vams-catalog/ folder")
    return key


def _precondition_failed(error: ClientError) -> bool:
    return error.response.get("Error", {}).get("Code") in ("PreconditionFailed", "412") or \
        error.response.get("ResponseMetadata", {}).get("HTTPStatusCode") == 412


class WriteRecord(TypedDict):
    """One object the run wrote: ``versionId`` comes from the response, ``bytes`` is the written body's size (or a
    copied source's listed size), ``unchangedCopy`` marks a rebuild carry-over copy."""

    key: str
    versionId: str
    bytes: int
    unchangedCopy: bool


def catalog_stamp(database_id: str, asset_id: str, change_user_id: Optional[str],
                  workflow_execution_id: str) -> Dict[str, str]:
    """The six-key metadata every catalog write carries."""
    return build_workflow_provenance_metadata(database_id, asset_id, change_user_id, CATALOG_WORKFLOW_ID,
                                              workflow_execution_id)


def put_stamped_object(s3: Any, bucket: str, key: str, body: Any, stamp: Dict[str, str],
                       size: Optional[int] = None, if_none_match: bool = False,
                       if_match: Optional[str] = None, *, root: str) -> WriteRecord:
    """Put ``body`` (bytes, or a binary file object whose length is ``size``) stamped and with the ACL.
    ``if_none_match`` writes only when no object is at the key and ``if_match`` only when the current object's ETag
    is the one given; either raises ``ObjectExists`` on S3's 412. ``root`` is the run's asset root: the key must lie
    under ``<root>.vams-catalog/``."""
    require_catalog_key(key, root)
    if isinstance(body, (bytes, bytearray)):
        size = len(body)
    elif size is None:
        raise ValueError("a file body needs its size")
    arguments: Dict[str, Any] = {"Bucket": bucket, "Key": key, "Body": body, "Metadata": encode_metadata(stamp),
                                 "ACL": CATALOG_ACL}
    if if_none_match:
        arguments["IfNoneMatch"] = "*"
    if if_match:
        arguments["IfMatch"] = if_match
    try:
        response = s3.put_object(**arguments)
    except ClientError as error:
        if _precondition_failed(error):
            raise ObjectExists(key) from None
        raise
    return {"key": key, "versionId": response.get("VersionId") or "", "bytes": int(size), "unchangedCopy": False}


def copy_stamped_object(s3: Any, bucket: str, source_key: str, source_version_id: Optional[str], dest_key: str,
                        stamp: Dict[str, str], if_none_match: bool = False, source_size: Optional[int] = None,
                        unchanged_copy: bool = False, *, root: str) -> WriteRecord:
    """A server-side copy that replaces the metadata with ``stamp``. ``if_none_match`` makes the copy fail with a
    412 when ``dest_key`` exists (it never overwrites a current object). ``dest_key`` must lie under
    ``<root>.vams-catalog/``, ``root`` being the run's asset root."""
    require_catalog_key(dest_key, root)
    copy_source: Dict[str, str] = {"Bucket": bucket, "Key": source_key}
    if source_version_id:
        copy_source["VersionId"] = source_version_id
    # TaggingDirective REPLACE with no tags: bucket sync tags each version it attributes, and copying those tags
    # would need s3:GetObjectTagging and s3:PutObjectTagging; bucket sync tags the new version itself.
    arguments: Dict[str, Any] = {"Bucket": bucket, "Key": dest_key, "CopySource": copy_source,
                                 "Metadata": encode_metadata(stamp), "MetadataDirective": "REPLACE",
                                 "TaggingDirective": "REPLACE", "ACL": CATALOG_ACL}
    if if_none_match:
        arguments["IfNoneMatch"] = "*"
    response = s3.copy_object(**arguments)
    return {"key": dest_key, "versionId": response.get("VersionId") or "",
            "bytes": int(source_size) if source_size is not None else 0, "unchangedCopy": bool(unchanged_copy)}


def delete_version(s3: Any, bucket: str, key: str, version_id: Optional[str], *, root: str) -> None:
    """Delete one version under ``<root>.vams-catalog/``. A missing ``version_id`` raises before any call (a plain delete
    adds a delete marker)."""
    if not version_id:
        raise ValueError("a catalog delete must name a VersionId")
    require_catalog_key(key, root)
    s3.delete_object(Bucket=bucket, Key=key, VersionId=version_id)
