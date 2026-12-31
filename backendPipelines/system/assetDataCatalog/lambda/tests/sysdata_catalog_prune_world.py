#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""A moto world for the prune function tests: a versioned asset bucket, the three tables, a queue, a Glue
mock that answers ``GetTable`` and ``GetPartition`` from two maps, and a spy over the S3 client.

``TABLE#`` rows hold asset-relative Locations (``.vams-catalog/tables/{t}/{runKey}/``), as the commit writes them; Glue
holds the full ``s3://`` Location.
"""

import json
import uuid
from typing import Any, Dict, List
from unittest.mock import MagicMock

import boto3
from botocore.exceptions import ClientError

from sysdata_catalog_aws import (create_asset_table, create_buckets_table, create_state_table,
                                 create_versioned_bucket)
from sysdata_catalog_harness import load_local

BUCKET = "vams-assets"
ROOT = "a1/"
NOW = 1794045600
STATE_TABLE, ASSET_TABLE, BUCKET_TABLE = "state-table", "asset-table", "buckets-table"
GLUE_DB = "vams_data_catalog"
QUEUE = "asset-sync-queue"


class S3Spy:
    """Delegates to the moto client and records the arguments of every write and delete."""

    def __init__(self, raw: Any):
        self._raw = raw
        self.copies: List[dict] = []
        self.puts: List[dict] = []
        self.deletes: List[dict] = []
        self.delete_batches: List[dict] = []
        self.fail_on: Dict[str, Any] = {}
        self.order: List[str] = []

    def __getattr__(self, name: str):
        return getattr(self._raw, name)

    def _check(self, name: str, kwargs: dict):
        hook = self.fail_on.get(name)
        if hook is not None and hook(kwargs):
            raise ClientError({"Error": {"Code": "InternalError", "Message": "injected"}}, name)

    def copy_object(self, **kwargs):
        self._check("copy_object", kwargs)
        self.copies.append(kwargs)
        return self._raw.copy_object(**kwargs)

    def put_object(self, **kwargs):
        self._check("put_object", kwargs)
        self.puts.append(kwargs)
        return self._raw.put_object(**kwargs)

    def delete_object(self, **kwargs):
        self._check("delete_object", kwargs)
        self.deletes.append(kwargs)
        self.order.append("s3.delete")
        return self._raw.delete_object(**kwargs)

    def delete_objects(self, **kwargs):
        self.delete_batches.append(kwargs)
        return self._raw.delete_objects(**kwargs)

    def all_deletes(self) -> List[dict]:
        flat = list(self.deletes)
        for batch in self.delete_batches:
            flat.extend({"Key": o["Key"], "VersionId": o.get("VersionId")} for o in batch["Delete"]["Objects"])
        return flat


class SqsSpy:
    def __init__(self, raw: Any):
        self._raw = raw
        self.sent: List[tuple] = []
        self.fail = False

    def __getattr__(self, name: str):
        return getattr(self._raw, name)

    def send_message(self, **kwargs):
        if self.fail:
            raise ClientError({"Error": {"Code": "ServiceUnavailable", "Message": "injected"}}, "SendMessage")
        self.sent.append((json.loads(kwargs["MessageBody"]), kwargs.get("DelaySeconds", 0), kwargs["QueueUrl"]))
        return self._raw.send_message(**kwargs)


def _not_found(operation: str) -> ClientError:
    return ClientError({"Error": {"Code": "EntityNotFoundException", "Message": "x"}}, operation)


class World:
    def __init__(self, prune: Any):
        self.prune = prune
        self.keys = load_local("dataCatalogKeys")
        self.glue_registration = load_local("glueRegistration")
        self.file_index = load_local("fileIndex")
        self.catalog_writes = load_local("catalogWrites")
        self.raw = create_versioned_bucket(BUCKET)
        self.s3 = S3Spy(self.raw)
        self.state = create_state_table(STATE_TABLE)
        self.assets = create_asset_table(ASSET_TABLE)
        self.buckets = create_buckets_table(BUCKET_TABLE)
        raw_sqs = boto3.client("sqs", region_name="us-east-1")
        self.queue_url = raw_sqs.create_queue(QueueName=QUEUE)["QueueUrl"]
        self.sqs = SqsSpy(raw_sqs)
        self.asset_key = self.keys.asset_key("db1", "a1")
        self.db_key = self.keys.db_key("db1")
        self.glue_tables: Dict[str, str] = {}
        self.glue_partitions: Dict[str, str] = {}
        self.call_order: List[str] = []
        self.glue = self._glue()
        self.s3.order = self.call_order
        self.assets.put_item(Item={"databaseId": "db1", "assetId": "a1", "bucketId": "b1",
                                   "assetLocation": {"Key": ROOT}})
        self.set_bucket_row()
        self.state.put_item(Item={"databaseId:assetId": "db1:a1", "recordKey": "ASSET", "databaseId": "db1",
                                  "assetId": "a1", "state": "enabled", "generation": 4, "dbKey": self.db_key,
                                  "assetKey": self.asset_key})
        self.stamp = self.catalog_writes.catalog_stamp("db1", "a1", "SYSTEM_USER", "seed-execution")

    # -- Glue ----------------------------------------------------------------------------------------------------
    def _glue(self) -> MagicMock:
        glue = MagicMock(name="glue")
        names = {self.glue_registration.glue_table_name(self.asset_key, t): t for t in ("t", "u", "v")}

        def get_table(DatabaseName, Name):
            self.call_order.append("glue.get_table")
            table = names.get(Name)
            if table is None or table not in self.glue_tables:
                raise _not_found("GetTable")
            return {"Table": {"Name": Name, "VersionId": "7",
                              "StorageDescriptor": {"Location": self.glue_tables[table]}}}

        def get_partition(DatabaseName, TableName, PartitionValues):
            self.call_order.append("glue.get_partition")
            if "file_index" not in self.glue_partitions:
                raise _not_found("GetPartition")
            return {"Partition": {"StorageDescriptor": {"Location": self.glue_partitions["file_index"]}}}

        def update_table(**kwargs):
            self.call_order.append("glue.update_table")
            name = kwargs["TableInput"]["Name"]
            self.glue_tables[names[name]] = kwargs["TableInput"]["StorageDescriptor"]["Location"]
            return {}

        def batch_update_partition(**kwargs):
            self.call_order.append("glue.batch_update_partition")
            self.glue_partitions["file_index"] = kwargs["Entries"][0]["PartitionInput"]["StorageDescriptor"][
                "Location"]
            return {"Errors": []}

        def delete_table(**kwargs):
            self.call_order.append("glue.delete_table")
            self.glue_tables.pop(names[kwargs["Name"]], None)
            return {}

        def batch_delete_partition(**kwargs):
            self.call_order.append("glue.batch_delete_partition")
            self.glue_partitions.pop("file_index", None)
            return {"Errors": []}

        glue.get_table.side_effect = get_table
        glue.get_partition.side_effect = get_partition
        glue.update_table.side_effect = update_table
        glue.batch_update_partition.side_effect = batch_update_partition
        glue.batch_create_partition.return_value = {"Errors": []}
        glue.delete_table.side_effect = delete_table
        glue.batch_delete_partition.side_effect = batch_delete_partition
        return glue

    # -- rows ----------------------------------------------------------------------------------------------------
    def set_bucket_row(self, **attributes) -> None:
        item = {"bucketId": "b1", "bucketName:baseAssetsPrefix": "vams-assets:/", "bucketName": BUCKET,
                "baseAssetsPrefix": "/"}
        item.update(attributes)
        self.buckets.put_item(Item=item)

    def set_asset_location(self, key: str) -> None:
        self.assets.update_item(Key={"databaseId": "db1", "assetId": "a1"},
                                UpdateExpression="SET assetLocation = :l", ExpressionAttributeValues={":l": {"Key": key}})

    def set_record(self, **attributes) -> None:
        names = {f"#a{i}": k for i, k in enumerate(attributes)}
        values = {f":a{i}": v for i, v in enumerate(attributes.values())}
        self.state.update_item(Key={"databaseId:assetId": "db1:a1", "recordKey": "ASSET"},
                               UpdateExpression="SET " + ", ".join(f"#a{i} = :a{i}" for i in range(len(names))),
                               ExpressionAttributeNames=names, ExpressionAttributeValues=values)

    def record(self) -> Dict[str, Any]:
        return self.state.get_item(Key={"databaseId:assetId": "db1:a1", "recordKey": "ASSET"},
                                   ConsistentRead=True)["Item"]

    def table_row(self, table: str) -> Dict[str, Any]:
        return self.state.get_item(Key={"databaseId:assetId": "db1:a1", "recordKey": f"TABLE#{table}"},
                                   ConsistentRead=True).get("Item")

    def file_row(self, relative_key: str, version: str = "v1") -> Dict[str, Any]:
        return self.state.get_item(Key={"databaseId:assetId": "db1:a1",
                                        "recordKey": self.keys.file_record_key(relative_key, version)},
                                   ConsistentRead=True).get("Item")

    def put_file_row(self, relative_key: str, state: str = "current", tables=("t",), version: str = "v1") -> None:
        self.state.put_item(Item={"databaseId:assetId": "db1:a1",
                                  "recordKey": self.keys.file_record_key(relative_key, version),
                                  "relativeFileKey": relative_key, "versionId": version, "state": state,
                                  "tableNames": list(tables)})

    def mark_archived(self, relative_key: str) -> None:
        self.put_file_row(relative_key, state="archived")

    def drop_file_row(self, relative_key: str, version: str = "v1") -> None:
        self.state.delete_item(Key={"databaseId:assetId": "db1:a1",
                                    "recordKey": self.keys.file_record_key(relative_key, version)})

    def append_entry(self, table: str, entry: Dict[str, Any]) -> None:
        self.state.update_item(
            Key={"databaseId:assetId": "db1:a1", "recordKey": f"TABLE#{table}"},
            UpdateExpression="SET supersededLocations = list_append(if_not_exists(supersededLocations, :e), :x)",
            ExpressionAttributeValues={":e": [], ":x": [entry]})

    # -- objects -------------------------------------------------------------------------------------------------
    def folder(self, table: str, run_key: str) -> str:
        return f".vams-catalog/tables/{table}/{run_key}/"

    def uri(self, relative_folder: str) -> str:
        return f"s3://{BUCKET}/{ROOT}{relative_folder}"

    def put_object(self, key: str, body: bytes = b"x", stamp: bool = True, metadata: Dict[str, str] = None) -> str:
        meta = dict(self.stamp) if stamp else {}
        meta.update(metadata or {})
        return self.raw.put_object(Bucket=BUCKET, Key=key, Body=body, Metadata=meta).get("VersionId", "null")

    def seed_run_folder(self, table: str, run_key: str, parts=("/a.csv",)) -> str:
        folder = self.folder(table, run_key)
        for key in parts:
            self.put_object(f"{ROOT}{folder}part-{self.keys.source_key(key)}-00000.parquet")
        return folder

    def seed_table(self, table: str, parts: List[str], run_key: str = "aaaaaaaaaaaa", source: str = "extract",
                   file_rows: bool = True) -> str:
        folder = self.seed_run_folder(table, run_key, parts)
        self.state.put_item(Item={"databaseId:assetId": "db1:a1", "recordKey": f"TABLE#{table}",
                                  "glueTableName": self.glue_registration.glue_table_name(self.asset_key, table),
                                  "source": source, "location": folder, "partCount": len(parts)})
        self.glue_tables[table] = self.uri(folder)
        if file_rows:
            for key in parts:
                self.put_file_row(key, tables=(table,))
        return folder

    def seed_file_index(self, keys: List[str], run_key: str = "bbbbbbbbbbbb") -> str:
        folder = self.folder("file_index", run_key)
        rows = [{"database_id": "db1", "asset_id": "a1", "relative_key": key, "version_id": "v1",
                 "table_names": ["t"]} for key in keys]
        self.file_index.write_file_index_part(self.raw, BUCKET, ROOT + folder, rows, self.stamp, root=ROOT)
        self.state.put_item(Item={"databaseId:assetId": "db1:a1", "recordKey": "TABLE#file_index",
                                  "glueTableName": "file_index", "source": "extract", "location": folder,
                                  "partCount": 1})
        self.glue_partitions["file_index"] = self.uri(folder)
        return folder

    def index_keys(self, table_row_name: str = "file_index") -> List[str]:
        import io

        import pyarrow.parquet as pq
        location = self.table_row(table_row_name)["location"]
        body = self.raw.get_object(Bucket=BUCKET, Key=ROOT + location + "part-all-00000.parquet")["Body"].read()
        return sorted(pq.read_table(io.BytesIO(body)).column("relative_key").to_pylist())

    def versions(self, relative_folder: str):
        page = self.raw.list_object_versions(Bucket=BUCKET, Prefix=ROOT + relative_folder)
        return (page.get("Versions") or []) + (page.get("DeleteMarkers") or [])

    def markers(self, prefix: str):
        return self.raw.list_object_versions(Bucket=BUCKET, Prefix=prefix).get("DeleteMarkers") or []

    def source_keys_in(self, relative_folder: str) -> set:
        return {v["Key"].rsplit("/", 1)[-1].split("-")[1] for v in self.versions(relative_folder)
                if v["Key"].endswith(".parquet") and v.get("IsLatest")}

    def seed_superseded(self, table: str, times: List[int], parts=("/a.csv",)) -> List[str]:
        folders = []
        for index, at in enumerate(times):
            folder = self.seed_run_folder(table, f"ccccccccccc{index}", parts)
            self.put_object(f"{ROOT}{folder}part-{self.keys.source_key(parts[0])}-00000.parquet")  # second version
            key = f"{ROOT}{folder}part-{self.keys.source_key(parts[0])}-00001.parquet"
            self.put_object(key)
            self.raw.delete_object(Bucket=BUCKET, Key=key)  # a delete marker
            folders.append(folder)
            self.append_entry(table, {"location": folder, "supersededAt": at})
        return folders

    def sync_messages(self):
        return [(body, delay) for body, delay, _ in self.sqs.sent]


def counter_uuids():
    count = {"n": 0}

    def make():
        count["n"] += 1
        return uuid.UUID(int=count["n"], version=4)
    return make
