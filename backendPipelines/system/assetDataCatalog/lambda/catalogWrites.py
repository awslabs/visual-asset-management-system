# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Direct stamped writes into an asset (spec 7.4).

Every object the catalog pipeline writes under ``{assetRoot}catalog/`` is a ``PutObject`` or a ``CopyObject`` that
carries the six workflow provenance keys and the ``bucket-owner-full-control`` ACL, so bucket sync records one
``workflowExecution`` history row, the GenAI and preview workflows (which exclude ``catalog/``) do not start, and a
cross-account bucket owns the object. The only deletion helper takes a ``VersionId``: a delete without one would
leave a delete marker under ``catalog/`` and never remove the bytes.

The ``s3`` argument is a boto3 S3 client from ``catalogClients.client("s3")``.
"""

from typing import Any, Dict, Optional, TypedDict

from catalogConstants import CATALOG_WORKFLOW_ID
from workflowProvenance import build_workflow_provenance_metadata

CATALOG_ACL = "bucket-owner-full-control"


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
                       size: Optional[int] = None) -> WriteRecord:
    """Put ``body`` (bytes, or a binary file object whose length is ``size``) stamped and with the ACL."""
    if isinstance(body, (bytes, bytearray)):
        size = len(body)
    elif size is None:
        raise ValueError("a file body needs its size")
    response = s3.put_object(Bucket=bucket, Key=key, Body=body, Metadata=dict(stamp), ACL=CATALOG_ACL)
    return {"key": key, "versionId": response.get("VersionId") or "", "bytes": int(size), "unchangedCopy": False}


def copy_stamped_object(s3: Any, bucket: str, source_key: str, source_version_id: Optional[str], dest_key: str,
                        stamp: Dict[str, str], if_none_match: bool = False, source_size: Optional[int] = None,
                        unchanged_copy: bool = False) -> WriteRecord:
    """A server-side copy that replaces the metadata with ``stamp``. ``if_none_match`` makes the copy fail with a
    412 when ``dest_key`` exists (it never overwrites a current object)."""
    copy_source: Dict[str, str] = {"Bucket": bucket, "Key": source_key}
    if source_version_id:
        copy_source["VersionId"] = source_version_id
    # TaggingDirective REPLACE with no tags: bucket sync tags each version it attributes, and copying those tags
    # would need s3:GetObjectTagging and s3:PutObjectTagging; bucket sync tags the new version itself.
    arguments: Dict[str, Any] = {"Bucket": bucket, "Key": dest_key, "CopySource": copy_source,
                                 "Metadata": dict(stamp), "MetadataDirective": "REPLACE",
                                 "TaggingDirective": "REPLACE", "ACL": CATALOG_ACL}
    if if_none_match:
        arguments["IfNoneMatch"] = "*"
    response = s3.copy_object(**arguments)
    return {"key": dest_key, "versionId": response.get("VersionId") or "",
            "bytes": int(source_size) if source_size is not None else 0, "unchangedCopy": bool(unchanged_copy)}


def delete_version(s3: Any, bucket: str, key: str, version_id: Optional[str]) -> None:
    """Delete one version. A missing ``version_id`` raises before any call (a plain delete adds a delete marker)."""
    if not version_id:
        raise ValueError("a catalog delete must name a VersionId")
    s3.delete_object(Bucket=bucket, Key=key, VersionId=version_id)
