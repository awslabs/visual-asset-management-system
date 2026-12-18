#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""A moto world for the commit handler (Task 39) and the report handler (Task 40): a versioned asset bucket, the
auxiliary bucket, the state table, an SQS queue and a fake Glue that records every call and can be told to fail.
Items are staged the way ExtractFileTask leaves them (stamped parts in the run's folder, an ``ItemResult`` in the
Map's ResultWriter form), so the real ``catalogCommit.prepare_commit`` runs against them."""

import io
import json
from typing import Any, Dict, List, Optional

import boto3
import pyarrow as pa
import pyarrow.parquet as pq
from botocore.exceptions import ClientError

from sysdata_catalog_aws import create_state_table, create_versioned_bucket
from sysdata_catalog_extract_world import SpyS3
from sysdata_catalog_harness import load_handler, load_local

BUCKET = "vams-asset-bucket-test"
AUX = "aux-bucket"
ROOT = "a1/"
RUN_KEY = "bbbbbbbbbbbb"
EXECUTION = "exec-2"
AUX_RUN = f"s3://{AUX}/pipelines/system-asset-data-catalog/{EXECUTION}/"
AUX_KEY = f"pipelines/system-asset-data-catalog/{EXECUTION}/"
PLAN = AUX_RUN + "catalog-plan/"
OUTPUT = f"s3://{AUX}/results/{EXECUTION}/"
SH = "cd" * 32
ENV = {"ASSET_AUXILIARY_BUCKET_NAME": AUX, "ASSET_DATA_CATALOG_STATE_STORAGE_TABLE_NAME": "state-table",
       "ASSET_DATA_CATALOG_GLUE_DATABASE": "vams_data_catalog_test", "ASSET_DATA_CATALOG_ASSET_SYNC_QUEUE_URL": "",
       "DATA_CATALOG_QUERY_MAX_QUERY_RUNTIME_SECONDS": "600", "DATA_CATALOG_CONDITIONAL_COPY_SUPPORTED": "true"}

IMU = {"name": "imu", "source": "extract", "format": "csv", "location": "imu/", "match": ["imu/*.csv"],
       "csv": {"header": True}, "columns": [{"name": "t_ns", "type": "bigint", "nullable": True}]}
LOGS = {"name": "logs", "source": "extract", "format": "csv", "location": "logs/", "match": ["logs/*.csv"],
        "csv": {"header": True}, "columns": [{"name": "msg", "type": "string", "nullable": True}]}
DATA = {"name": "data", "source": "inPlace", "format": "csv", "location": "data/", "match": ["data/*.csv"],
        "csv": {"header": True}, "columns": [{"name": "a", "type": "string", "nullable": True}]}


def client_error(code: str, operation: str = "x") -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": code}}, operation)


class FakeGlue:
    """Glue with the call semantics the commit relies on, recording each call as ``(name, kwargs)``. ``fail`` maps
    a call name to a list of exceptions raised by its next calls (``None`` entries pass)."""

    def __init__(self):
        self.calls: List[Any] = []
        self.tables: Dict[str, Dict[str, Any]] = {}
        self.partitions: Dict[tuple, Dict[str, Any]] = {}
        self.fail: Dict[str, List[Optional[Exception]]] = {}
        self.versions: Dict[str, int] = {}
        # The shared file_index table's own Location, as the add-on stack creates it. Glue refuses to add a partition
        # to a table without a Location (live smoke D1), and so does this fake.
        self.file_index_location: Optional[str] = "s3://results-bucket/file_index/"
        self.file_index_exists = True

    def named(self, name):
        return [kwargs for called, kwargs in self.calls if called == name]

    def _hit(self, name, kwargs):
        self.calls.append((name, kwargs))
        queue = self.fail.get(name)
        if queue:
            error = queue.pop(0)
            if error is not None:
                raise error

    def create_table(self, **kwargs):
        self._hit("create_table", kwargs)
        name = kwargs["TableInput"]["Name"]
        if name in self.tables:
            raise client_error("AlreadyExistsException")
        self.versions[name] = 1
        self.tables[name] = kwargs["TableInput"]
        return {}

    def get_table(self, **kwargs):
        self._hit("get_table", kwargs)
        name = kwargs["Name"]
        if name not in self.tables:
            raise client_error("EntityNotFoundException")
        return {"Table": dict(self.tables[name], VersionId=str(self.versions[name]))}

    def update_table(self, **kwargs):
        self._hit("update_table", kwargs)
        name = kwargs["TableInput"]["Name"]
        if name not in self.tables:
            raise client_error("EntityNotFoundException")
        if kwargs.get("VersionId") and kwargs["VersionId"] != str(self.versions[name]):
            raise client_error("ConcurrentModificationException")
        self.versions[name] += 1
        self.tables[name] = kwargs["TableInput"]
        return {}

    def delete_table(self, **kwargs):
        self._hit("delete_table", kwargs)
        if kwargs["Name"] not in self.tables:
            raise client_error("EntityNotFoundException")
        del self.tables[kwargs["Name"]]
        return {}

    # The shared file_index table has two partition keys (database key, asset key) and, in a deployment, a Location.
    # Glue refuses a partition call on a table without a Location, and a value list of another length (review L4).
    def _check_partition_call(self, operation, value_lists):
        if not self.file_index_location or not self.file_index_exists:
            raise client_error("InvalidInputException" if self.file_index_exists else "EntityNotFoundException",
                               operation)
        for values in value_lists:
            if len(values) != 2:
                raise client_error("InvalidInputException", operation)

    def update_partition(self, **kwargs):
        self._hit("update_partition", kwargs)
        self._check_partition_call("UpdatePartition", [kwargs.get("PartitionValueList", [])])
        return {}

    def create_partition(self, **kwargs):
        self._hit("create_partition", kwargs)
        self._check_partition_call("CreatePartition", [kwargs["PartitionInput"]["Values"]])
        return {}

    def batch_create_partition(self, **kwargs):
        self._hit("batch_create_partition", kwargs)
        self._check_partition_call("BatchCreatePartition", [p["Values"] for p in kwargs["PartitionInputList"]])
        errors = []
        for partition in kwargs["PartitionInputList"]:
            values = tuple(partition["Values"])
            if values in self.partitions:
                errors.append({"PartitionValues": list(values), "ErrorDetail": {"ErrorCode": "AlreadyExistsException"}})
            else:
                self.partitions[values] = partition
        return {"Errors": errors}

    def batch_update_partition(self, **kwargs):
        self._hit("batch_update_partition", kwargs)
        self._check_partition_call("BatchUpdatePartition", [e["PartitionValueList"] for e in kwargs["Entries"]])
        errors = []
        for entry in kwargs["Entries"]:
            values = tuple(entry["PartitionValueList"])
            if values not in self.partitions:
                errors.append({"PartitionValueList": list(values), "ErrorDetail": {"ErrorCode": "EntityNotFoundException"}})
            else:
                self.partitions[values] = entry["PartitionInput"]
        return {"Errors": errors}

    def batch_delete_partition(self, **kwargs):
        self._hit("batch_delete_partition", kwargs)
        errors = []
        for entry in kwargs["PartitionsToDelete"]:
            values = tuple(entry["Values"])
            if values not in self.partitions:
                errors.append({"PartitionValues": list(values), "ErrorDetail": {"ErrorCode": "EntityNotFoundException"}})
            else:
                del self.partitions[values]
        return {"Errors": errors}

    def locations(self) -> Dict[str, str]:
        found = {name: table["StorageDescriptor"]["Location"] for name, table in self.tables.items()}
        for values, partition in self.partitions.items():
            found["partition:" + "/".join(values)] = partition["StorageDescriptor"]["Location"]
        return found


def part_bytes(rows: int = 2, value: int = 1) -> bytes:
    sink = io.BytesIO()
    pq.write_table(pa.table({"t_ns": pa.array([value] * rows, pa.int64()),
                             "relative_key": pa.array(["/x"] * rows)}), sink)
    return sink.getvalue()


class RunWorld:
    def __init__(self, tables=(IMU,), generation=7, execution=EXECUTION, env=None):
        self.execution = execution
        self.raw = create_versioned_bucket(BUCKET)
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=AUX)
        self.states = create_state_table("state-table")
        self.sqs_client = boto3.client("sqs", region_name="us-east-1")
        self.queue = self.sqs_client.create_queue(QueueName="asset-sync")["QueueUrl"]
        self.glue = FakeGlue()
        self.keys = load_local("dataCatalogKeys")
        self.writes = load_local("catalogWrites")
        self.stamp = self.writes.catalog_stamp("db1", "a1", "u1", execution)
        self.module = load_handler("commitCatalog", dict(ENV, ASSET_DATA_CATALOG_ASSET_SYNC_QUEUE_URL=self.queue,
                                                         **(env or {})))
        self.s3 = SpyS3(self.raw)
        self.sqs = SpyS3(self.sqs_client)
        self.module.s3, self.module.glue, self.module.sqs = self.s3, self.glue, self.sqs
        self.module.state_table = self.states
        self.asset_key = self.keys.asset_key("db1", "a1")
        self.db_key = self.keys.db_key("db1")
        self.tables = list(tables)
        self.items: List[Dict[str, Any]] = []
        self.plan: List[Dict[str, Any]] = []
        self.generation = generation
        self.asset_record(generation=generation)

    # -- records ---------------------------------------------------------------------------------------------
    def asset_record(self, **attributes):
        item = {"databaseId:assetId": "db1:a1", "recordKey": "ASSET", "databaseId": "db1", "assetId": "a1",
                "state": "enabled", "generation": self.generation,
                "openRuns": [{"runId": "direct", "runKey": "aaaaaaaaaaaa", "executionId": "exec-1", "startedAt": 1},
                             {"runId": "direct", "runKey": RUN_KEY, "executionId": self.execution, "startedAt": 2}]}
        item.update(attributes)
        self.states.put_item(Item=item)

    def record(self):
        return self.states.get_item(Key={"databaseId:assetId": "db1:a1", "recordKey": "ASSET"},
                                    ConsistentRead=True)["Item"]

    def row(self, record_key):
        return self.states.get_item(Key={"databaseId:assetId": "db1:a1", "recordKey": record_key},
                                    ConsistentRead=True).get("Item")

    def rows(self, prefix):
        from boto3.dynamodb.conditions import Key
        return self.states.query(KeyConditionExpression=Key("databaseId:assetId").eq("db1:a1")
                                 & Key("recordKey").begins_with(prefix), ConsistentRead=True)["Items"]

    # -- S3 ----------------------------------------------------------------------------------------------------
    def folder(self, table: str, run_key: str = RUN_KEY) -> str:
        return f"{ROOT}catalog/tables/{table}/{run_key}/"

    def put_source(self, relative_key: str, body: bytes = b"t_ns\n1\n") -> str:
        return self.raw.put_object(Bucket=BUCKET, Key=self.keys.object_key(ROOT, relative_key), Body=body)["VersionId"]

    def put_part(self, folder: str, relative_key: str, number: int = 0, body: Optional[bytes] = None,
                 execution: Optional[str] = None) -> Dict[str, Any]:
        stamp = self.writes.catalog_stamp("db1", "a1", "u1", execution or self.execution)
        key = folder + f"part-{self.keys.source_key(relative_key)}-{number:05d}.parquet"
        data = body if body is not None else part_bytes()
        response = self.raw.put_object(Bucket=BUCKET, Key=key, Body=data, Metadata=stamp)
        return {"key": key, "versionId": response["VersionId"], "bytes": len(data), "unchangedCopy": False}

    def latest(self, prefix: str) -> List[str]:
        return sorted(o["Key"] for o in self.raw.list_objects_v2(Bucket=BUCKET, Prefix=prefix).get("Contents") or [])

    def versions(self, prefix: str):
        page = self.raw.list_object_versions(Bucket=BUCKET, Prefix=prefix)
        return page.get("Versions") or [], page.get("DeleteMarkers") or []

    def aux_json(self, key: str):
        return json.loads(self.raw.get_object(Bucket=AUX, Key=key)["Body"].read())

    # -- the run -----------------------------------------------------------------------------------------------
    def committed_table(self, name="imu", run_key="aaaaaaaaaaaa", keys=("/old.csv",), source="extract",
                        decl=None):
        """An already committed table: parts in an old folder, a ``TABLE#`` row, a registered Glue table and a
        current ``FILE#`` row per key."""
        decl = decl or next(t for t in self.tables if t["name"] == name)
        folder = self.folder(name, run_key)
        for key in keys:
            self.put_part(folder, key, execution="exec-1")
            self.current_row(key, tables=(name,))
        relative = folder[len(ROOT):]
        glue = load_local("glueRegistration")
        glue_name = glue.glue_table_name(self.asset_key, name)
        table_input = glue.build_table_input(glue_name, decl,
                                             load_local("catalogLayout").location_uri(BUCKET, ROOT, relative))
        self.glue.tables[glue_name] = table_input
        self.glue.versions[glue_name] = 1
        self.states.put_item(Item={"databaseId:assetId": "db1:a1", "recordKey": f"TABLE#{name}",
                                   "glueTableName": glue_name, "source": source, "location": relative,
                                   "columnsHash": load_local("catalogPlan").columns_hash(decl),
                                   "partCount": len(keys), "glueTableInput": table_input})
        return relative

    def committed_file_index(self, run_key="aaaaaaaaaaaa"):
        folder = self.folder("file_index", run_key)
        sink = io.BytesIO()
        pq.write_table(load_local("fileIndex").SCHEMA.empty_table(), sink)
        self.raw.put_object(Bucket=BUCKET, Key=folder + "part-all-00000.parquet", Body=sink.getvalue(),
                            Metadata=self.writes.catalog_stamp("db1", "a1", "u1", "exec-1"))
        relative = folder[len(ROOT):]
        layout = load_local("catalogLayout")
        self.glue.partitions[(self.db_key, self.asset_key)] = {
            "Values": [self.db_key, self.asset_key],
            "StorageDescriptor": {"Location": layout.location_uri(BUCKET, ROOT, relative)}}
        self.states.put_item(Item={"databaseId:assetId": "db1:a1", "recordKey": "TABLE#file_index",
                                   "glueTableName": "file_index", "source": "extract", "location": relative,
                                   "columnsHash": "x", "partCount": 1})
        return relative

    def current_row(self, relative_key, version="v1", state="current", tables=("imu",), schema_hash=SH):
        self.states.put_item(Item={"databaseId:assetId": "db1:a1",
                                   "recordKey": self.keys.file_record_key(relative_key, version),
                                   "relativeFileKey": relative_key, "versionId": version, "state": state,
                                   "schemaHash": schema_hash, "tableNames": list(tables)})

    def item(self, relative_key: str, table: Optional[str] = "imu", rows: int = 2, mode: str = "extract",
             status: str = "ok", reason: Optional[str] = None, version: Optional[str] = None, parts: int = 1,
             source_body: Optional[bytes] = None) -> Dict[str, Any]:
        """Stage one extracted file: its source object, its stamped parts in the run folder and its ItemResult."""
        version = version or self.put_source(relative_key, source_body or b"t_ns\n1\n")
        written = []
        if table and status == "ok" and mode in ("extract", "reuse"):
            written = [self.put_part(self.folder(table), relative_key, number) for number in range(parts)]
        index_row = {"database_id": "db1", "asset_id": "a1", "relative_key": relative_key, "version_id": version,
                     "file_name": relative_key.rsplit("/", 1)[-1], "extension": ".csv", "format": "csv",
                     "size_bytes": 8, "table_names": [table] if table else [], "schema_hash": SH,
                     "record_count": rows}
        file_row = {"recordKey": self.keys.file_record_key(relative_key, version), "relativeFileKey": relative_key,
                    "versionId": version, "sourceKey": self.keys.source_key(relative_key), "schemaHash": SH,
                    "contentIdentity": None, "tableNames": [table] if table else [],
                    "rowCounts": {table: rows} if table else {}, "sourceSize": 8, "sourceLastModified": None,
                    "sourceETag": "e"}
        result = {"status": status, "relativeFileKey": relative_key, "versionId": version, "mode": mode,
                  "fileRow": file_row, "fileIndexRow": index_row,
                  "tables": [{"table": table, "rows": rows, "parts": written}] if written else []}
        self.plan.append({"relativeFileKey": relative_key, "versionId": version, "mode": mode,
                          "tableNames": [table] if table else []})
        if reason:
            result["reason"] = reason
        self.items.append(result)
        return result

    def write_results(self):
        run = AUX_KEY + "catalog-plan/map-results/run-uuid/"
        entries = [{"Input": json.dumps({"item": {"relativeFileKey": i["relativeFileKey"],
                                                   "versionId": i["versionId"], "mode": i["mode"]}}),
                    "Output": json.dumps(i), "Status": "SUCCEEDED"} for i in self.items]
        self.raw.put_object(Bucket=AUX, Key=run + "SUCCEEDED_0.json", Body=json.dumps(entries))
        manifest = {"DestinationBucket": AUX, "ResultFiles": {"SUCCEEDED": [{"Key": run + "SUCCEEDED_0.json",
                                                                              "Size": 1}], "FAILED": [], "PENDING": []}}
        self.raw.put_object(Bucket=AUX, Key=run + "manifest.json", Body=json.dumps(manifest))

    def state(self, relative_key="/", counts=None, schema=None, **overrides) -> Dict[str, Any]:
        document = {"schemaVersion": 1, "tables": self.tables}
        self.raw.put_object(Bucket=AUX, Key=AUX_KEY + "catalog-plan/schema.json", Body=json.dumps(document))
        self.raw.put_object(Bucket=AUX, Key=AUX_KEY + "catalog-plan/hint-refresh.json", Body=b"{}")
        self.raw.put_object(Bucket=AUX, Key=AUX_KEY + "catalog-plan/items.json", Body=json.dumps(self.plan))
        self.write_results()
        value = {"databaseId": "db1", "assetId": "a1", "bucketId": "b1", "relativeFileKey": relative_key,
                 "inputVersionId": "", "assetRootS3Key": ROOT, "excludeLocations": [], "auxRunPrefix": AUX_RUN,
                 "workflowExecutionId": self.execution, "changeUserId": "u1", "externalSfnTaskToken": "tok",
                 "outputS3AssetResultsPath": OUTPUT,
                 "run": {"runId": "direct", "runKey": RUN_KEY, "reason": "upload", "generationAtStart": self.generation,
                         "assetRoot": ROOT, "bucketName": BUCKET, "startedAt": 2, "executionId": self.execution},
                 "itemCount": len(self.items), "planS3Key": PLAN + "items.json",
                 "mapResultPrefix": PLAN + "map-results/",
                 "mapResultKeyPrefix": AUX_KEY + "catalog-plan/map-results/", "planBucket": AUX,
                 "hintRefreshS3Key": PLAN + "hint-refresh.json", "listingSkipsS3Key": PLAN + "listing-skips.json",
                 "counts": dict({"considered": len(self.items), "skippedAlreadyCatalogued": 0, "emptySegment": 0},
                                **(counts or {})),
                 "schema": dict({"schemaHash": SH, "schemaSource": "inferred", "schemaVersionId": "sv1",
                                 "writeRequired": False, "documentS3Key": PLAN + "schema.json",
                                 "tablesToDeregister": [], "columnChanges": {}, "status": "resolved"},
                                **(schema or {}))}
        value.update(overrides)
        return value

    def commit(self, state=None, retry=0):
        return self.module.lambda_handler({"state": state if state is not None else self.state(),
                                           "retryCount": retry}, None)

    def sqs_messages(self):
        return self.sqs_client.receive_message(QueueUrl=self.queue, MaxNumberOfMessages=10,
                                               WaitTimeSeconds=0).get("Messages") or []
