#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Shared moto world for the commit tests (Task 38): a versioned asset bucket, the state table and real parts."""

import io
from typing import Any, Dict, List

import pyarrow as pa
import pyarrow.parquet as pq

from sysdata_catalog_aws import create_state_table, create_versioned_bucket
from sysdata_catalog_extract_world import SpyS3
from sysdata_catalog_harness import load_local

BUCKET = "vams-asset-bucket-test"
ROOT = "a1/"
OLD = "aaaaaaaaaaaa"
NEW = "bbbbbbbbbbbb"


def part_bytes(rows: int = 2, value: int = 1) -> bytes:
    sink = io.BytesIO()
    pq.write_table(pa.table({"id": pa.array([value] * rows, pa.int64()),
                             "relative_key": pa.array(["/x"] * rows)}), sink)
    return sink.getvalue()


class CommitWorld:
    def __init__(self):
        self.raw = create_versioned_bucket(BUCKET)
        self.s3 = SpyS3(self.raw)
        self.states = create_state_table()
        self.states.put_item(Item={"databaseId:assetId": "db1:a1", "recordKey": "ASSET", "databaseId": "db1",
                                   "assetId": "a1", "state": "enabled"})
        self.keys = load_local("dataCatalogKeys")
        self.stamp = load_local("catalogWrites").catalog_stamp("db1", "a1", "u1", "exec-1")

    def sk(self, relative_key: str) -> str:
        return self.keys.source_key(relative_key)

    def folder(self, table: str, run_key: str) -> str:
        return f"{ROOT}catalog/tables/{table}/{run_key}/"

    def put_part(self, folder: str, relative_key: str, number: int = 0, body: bytes = None,
                 metadata: Dict[str, str] = None, source_key: str = None) -> Dict[str, Any]:
        key = folder + f"part-{source_key or self.sk(relative_key)}-{number:05d}.parquet"
        data = body if body is not None else part_bytes()
        response = self.raw.put_object(Bucket=BUCKET, Key=key, Body=data, Metadata=metadata or {})
        return {"key": key, "versionId": response["VersionId"], "bytes": len(data), "unchangedCopy": False}

    def current_row(self, relative_key: str, version: str = "v1", state: str = "current", tables=("t",)):
        self.states.put_item(Item={"databaseId:assetId": "db1:a1",
                                   "recordKey": self.keys.file_record_key(relative_key, version),
                                   "relativeFileKey": relative_key, "versionId": version, "state": state,
                                   "tableNames": list(tables)})

    def latest(self, prefix: str) -> List[str]:
        return sorted(o["Key"] for o in self.raw.list_objects_v2(Bucket=BUCKET, Prefix=prefix).get("Contents") or [])

    def versions(self, prefix: str):
        page = self.raw.list_object_versions(Bucket=BUCKET, Prefix=prefix)
        return page.get("Versions") or [], page.get("DeleteMarkers") or []

    def run(self) -> Dict[str, Any]:
        return {"runId": "run-1", "runKey": NEW, "assetRoot": ROOT, "bucketName": BUCKET, "executionId": "exec-1",
                "databaseId": "db1", "assetId": "a1", "changeUserId": "u1"}


__all__ = ["BUCKET", "ROOT", "OLD", "NEW", "CommitWorld", "create_state_table", "part_bytes"]
