# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The moto world of the asset reconciler's tests. Not a test module.

``install`` (called by the ``asset_sync`` fixture of ``conftest.py``, under ``moto.mock_aws``) creates the asset,
catalog-state and workflow-execution-inputs tables and points the handler at them. Glue, SQS and Lambda are
``MagicMock`` clients: ``lambda_client.invoke`` answers an abort with status 200 unless a test sets ``abort_status``.
"""

import importlib
import io
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock

import boto3
from botocore.exceptions import ClientError

PACKAGE = "backend.backend.handlers.addon.assetDataCatalog"
NOW = 1794045600  # 2026-11-07T10:00:00Z
DB, ASSET = "db1", "a1"
CATALOG_WORKFLOW = "system-asset-data-catalog"


def _mod(name):
    return importlib.import_module(f"{PACKAGE}.{name}")


def iso_at(epoch: float) -> str:
    return _mod("dataCatalogState").iso_at(epoch)


@dataclass
class World:
    module: Any
    asset_table: Any
    state_table: Any
    inputs_table: Any
    glue: Any
    sqs: Any
    lambda_client: Any
    aborted: List[str] = field(default_factory=list)
    abort_answer: Dict[str, Any] = field(default_factory=lambda: {"statusCode": 200, "body": "{}"})
    abort_function_error: Optional[str] = None
    sent: List[dict] = field(default_factory=list)
    bucket_table: Any = None
    s3: Any = None

    # ---- seeds -------------------------------------------------------------------------------------------
    def seed_asset(self, db=DB, asset=ASSET, capabilities=("dataCatalogued",), archived=False, **attrs) -> None:
        row = {"databaseId": f"{db}#deleted" if archived else db, "assetId": asset, **attrs}
        if capabilities is not None:
            row["assetCapabilities"] = list(capabilities)
        self.asset_table.put_item(Item=row)

    def seed_registration(self, bucket_id="b1", bucket_name="bkt", prefix="assets/", **attrs) -> None:
        """The bucket registration of the asset's ``bucketId``."""
        self.bucket_table.put_item(Item={"bucketId": bucket_id, "baseAssetsPrefix": prefix, "bucketName": bucket_name,
                                         **attrs})

    def remove_asset_rows(self, db=DB, asset=ASSET) -> None:
        for database in (db, f"{db}#deleted"):
            self.asset_table.delete_item(Key={"databaseId": database, "assetId": asset})

    def seed_record(self, state="enabled", generation=4, db=DB, asset=ASSET, **attrs) -> None:
        st, keys = _mod("dataCatalogState"), _mod("dataCatalogKeys")
        item = {**st.catalog_state_key(db, asset, st.ASSET_RECORD_KEY), "databaseId": db, "assetId": asset,
                "state": state, "generation": generation, "dbKey": keys.db_key(db),
                "assetKey": keys.asset_key(db, asset), "dateModified": iso_at(NOW)}
        if state in ("enabling", "enabled"):
            item.update({"catalogedDatabaseId": db, "allListPartition": st.CATALOG_LIST_PARTITION})
        item.update(attrs)
        self.state_table.put_item(Item=item)

    def seed_table(self, table, db=DB, asset=ASSET, glue_table_input=None) -> None:
        st = _mod("dataCatalogState")
        item = {**st.catalog_state_key(db, asset, st.table_record_key(table)),
                "source": "extract", "location": f".vams-catalog/tables/{table}/0123456789ab/"}
        if glue_table_input is not None:
            item["glueTableInput"] = glue_table_input
        self.state_table.put_item(Item=item)

    def table_input(self, table, db=DB, asset=ASSET, bucket="bkt", root="assets/a1/") -> dict:
        """The ``TableInput`` a commit would have stored for ``table``."""
        return {"Name": f"a_{self.asset_key(db, asset)}_{table}",
                "StorageDescriptor": {"Location": f"s3://{bucket}/{root}.vams-catalog/tables/{table}/0123456789ab/"}}

    def seed_file(self, relative="/raw/x.csv", db=DB, asset=ASSET) -> None:
        keys, st = _mod("dataCatalogKeys"), _mod("dataCatalogState")
        self.state_table.put_item(Item={**st.catalog_state_key(db, asset, keys.file_record_key(relative, "v1")),
                                        "relativeFileKey": relative, "versionId": "v1", "state": "current"})

    def seed_standard(self, db=DB, asset=ASSET, **record) -> None:
        """An enabled asset: the live row, the ``ASSET`` record (generation 4) and the rows
        ``TABLE#file_index``, ``TABLE#telemetry`` and ``FILE#/raw/x.csv``."""
        self.seed_asset(db, asset)
        self.seed_record(db=db, asset=asset, **record)
        self.seed_table("file_index", db, asset)
        self.seed_table("telemetry", db, asset)
        self.seed_file(db=db, asset=asset)

    def seed_execution_input(self, execution_id, started_epoch, workflow=CATALOG_WORKFLOW, workflow_db="GLOBAL",
                             db=DB, asset=ASSET) -> None:
        self.inputs_table.put_item(Item={
            "workflowExecutionId": execution_id, "databaseId:assetId:inputAssetFileKey": f"{db}:{asset}:/x:{execution_id}",
            "databaseId:assetId": f"{db}:{asset}", "workflowId": workflow, "workflowDatabaseId": workflow_db,
            "executionStartDate": iso_at(started_epoch)})

    # ---- reads -------------------------------------------------------------------------------------------
    def record(self, db=DB, asset=ASSET) -> Optional[dict]:
        return _mod("dataCatalogState").get_asset_record(self.state_table, db, asset)

    def partition(self, db=DB, asset=ASSET) -> List[dict]:
        return _mod("dataCatalogState").query_partition_items(self.state_table, db, asset)

    def asset_key(self, db=DB, asset=ASSET) -> str:
        return _mod("dataCatalogKeys").asset_key(db, asset)

    def db_key(self, db=DB) -> str:
        return _mod("dataCatalogKeys").db_key(db)

    def glue_calls(self) -> List[str]:
        return [call[0] for call in self.glue.method_calls]

    def sent_bodies(self) -> List[dict]:
        return [json.loads(call.kwargs["MessageBody"]) for call in self.sqs.send_message.call_args_list]

    def no_side_effects(self) -> bool:
        return (not self.glue.method_calls and not self.sqs.send_message.called
                and not self.lambda_client.invoke.called)


def _create_tables(region: str):
    ddb = boto3.resource("dynamodb", region_name=region)

    def gsi(name, hash_key, range_key=None):
        schema = [{"AttributeName": hash_key, "KeyType": "HASH"}]
        if range_key:
            schema.append({"AttributeName": range_key, "KeyType": "RANGE"})
        return {"IndexName": name, "KeySchema": schema, "Projection": {"ProjectionType": "ALL"}}

    assets = ddb.create_table(
        TableName="t-assets", BillingMode="PAY_PER_REQUEST",
        KeySchema=[{"AttributeName": "databaseId", "KeyType": "HASH"}, {"AttributeName": "assetId", "KeyType": "RANGE"}],
        AttributeDefinitions=[{"AttributeName": n, "AttributeType": "S"} for n in
                              ("databaseId", "assetId", "locationBucket", "locationKey")],
        GlobalSecondaryIndexes=[gsi("AssetLocationGSI", "locationBucket", "locationKey")])
    state = ddb.create_table(
        TableName="t-catalog-state", BillingMode="PAY_PER_REQUEST",
        KeySchema=[{"AttributeName": "databaseId:assetId", "KeyType": "HASH"},
                   {"AttributeName": "recordKey", "KeyType": "RANGE"}],
        AttributeDefinitions=[{"AttributeName": n, "AttributeType": "S"} for n in
                              ("databaseId:assetId", "recordKey", "catalogedDatabaseId", "assetId",
                               "allListPartition", "dateModified", "deregisteredListPartition")],
        GlobalSecondaryIndexes=[gsi("CatalogedAssetsByDatabaseGSI", "catalogedDatabaseId", "assetId"),
                                gsi("CatalogedAssetsGSI", "allListPartition", "dateModified"),
                                gsi("DeregisteredAssetsGSI", "deregisteredListPartition", "dateModified")])
    inputs = ddb.create_table(
        TableName="t-execution-inputs", BillingMode="PAY_PER_REQUEST",
        KeySchema=[{"AttributeName": "workflowExecutionId", "KeyType": "HASH"},
                   {"AttributeName": "databaseId:assetId:inputAssetFileKey", "KeyType": "RANGE"}],
        AttributeDefinitions=[{"AttributeName": n, "AttributeType": "S"} for n in
                              ("workflowExecutionId", "databaseId:assetId:inputAssetFileKey", "databaseId:assetId",
                               "executionStartDate")],
        GlobalSecondaryIndexes=[gsi("WorkflowExecInputsByAssetGSI", "databaseId:assetId", "executionStartDate")])
    buckets = ddb.create_table(
        TableName="t-buckets", BillingMode="PAY_PER_REQUEST",
        KeySchema=[{"AttributeName": "bucketId", "KeyType": "HASH"},
                   {"AttributeName": "baseAssetsPrefix", "KeyType": "RANGE"}],
        AttributeDefinitions=[{"AttributeName": n, "AttributeType": "S"} for n in ("bucketId", "baseAssetsPrefix")])
    return assets, state, inputs, buckets


def client_error(code: str, operation: str = "Op") -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": "x"}}, operation)


def install(monkeypatch, region: str) -> World:
    module = _mod("assetDataCatalogAssetSync")
    assets, state, inputs, buckets = _create_tables(region)
    glue, sqs, lam = MagicMock(name="glue"), MagicMock(name="sqs"), MagicMock(name="lambda")
    s3 = MagicMock(name="s3")
    glue.get_database.return_value = {"Database": {"CreateTime": datetime(2026, 1, 1, tzinfo=timezone.utc)}}
    glue.get_table.return_value = {"Table": {"StorageDescriptor": {
        "Columns": [{"Name": "c", "Type": "string"}], "InputFormat": "in", "OutputFormat": "out",
        "SerdeInfo": {"SerializationLibrary": "serde"}, "Location": "s3://bkt/shared/file_index/"}}}
    glue.batch_create_partition.return_value = {"Errors": []}
    module.fileAttribution._registration_cache.clear()  # registrations are cached for a minute
    glue.batch_delete_partition.return_value = {"Errors": []}
    glue.get_tables.return_value = {"TableList": []}
    world = World(module, assets, state, inputs, glue, sqs, lam, bucket_table=buckets, s3=s3)

    def invoke(**kwargs):
        payload = json.loads(kwargs["Payload"])
        if "pathParameters" in payload:
            world.aborted.append(payload["pathParameters"]["executionId"])
        response = {"StatusCode": 200, "Payload": io.BytesIO(json.dumps(world.abort_answer).encode())}
        if world.abort_function_error:
            response["FunctionError"] = world.abort_function_error
        return response

    lam.invoke.side_effect = invoke
    monkeypatch.setattr(module, "asset_table", assets)
    monkeypatch.setattr(module, "state_table", state)
    monkeypatch.setattr(module, "inputs_table", inputs)
    monkeypatch.setattr(module, "glue_client", glue)
    monkeypatch.setattr(module, "sqs_client", sqs)
    monkeypatch.setattr(module, "lambda_client", lam)
    monkeypatch.setattr(module, "bucket_table", buckets)
    monkeypatch.setattr(module, "s3_client", s3)
    monkeypatch.setattr(module, "_now_epoch", lambda: NOW)
    monkeypatch.setattr(module, "log_action", MagicMock(name="log_action"))
    monkeypatch.setattr(module, "current_audit_context", lambda: type("Ctx", (), {"event": {"Records": []}})())
    return world


# ---- events ---------------------------------------------------------------------------------------------------

def _sqs_record(message_id: str, body: str) -> dict:
    return {"messageId": message_id, "eventSource": "aws:sqs", "body": body, "attributes": {}}


def stream_body(event_name, db=DB, asset=ASSET, table_name=None, new_image=None, module=None) -> str:
    table = table_name or module.asset_table_name
    record = {"eventSource": "aws:dynamodb", "eventName": event_name,
              "eventSourceARN": f"arn:aws:dynamodb:us-east-1:123456789012:table/{table}/stream/2026",
              "dynamodb": {"Keys": {"databaseId": {"S": db}, "assetId": {"S": asset}}}}
    if new_image is not None:
        record["dynamodb"]["NewImage"] = new_image
    return json.dumps({"Type": "Notification", "Message": json.dumps(record)})


def capability_image(with_capability: bool, **extra) -> dict:
    image: Dict[str, Any] = {"databaseId": {"S": DB}, "assetId": {"S": ASSET}}
    image["assetCapabilities"] = {"L": [{"S": "dataCatalogued"}] if with_capability else []}
    image.update(extra)
    return image


def event_of(*bodies: str) -> dict:
    return {"Records": [_sqs_record(f"m{index}", body) for index, body in enumerate(bodies, start=1)]}


def reconcile_body(db=DB, asset=ASSET, deregister_pass=None, reconcile_type="asset") -> str:
    body = {"eventSource": "vams:reconcile", "reconcileType": reconcile_type, "databaseId": db, "assetId": asset}
    if deregister_pass is not None:
        body["deregisterPass"] = deregister_pass
    return json.dumps(body)


OMIT = object()


def delete_superseded_body(db=DB, asset=ASSET, not_before=NOW, **overrides) -> str:
    """The raw queue body; a value of ``OMIT`` leaves the field out, any other override replaces it."""
    body = {"kind": "deleteSuperseded", "databaseId": db, "assetId": asset, "notBefore": not_before}
    body.update(overrides)
    return json.dumps({key: value for key, value in body.items() if value is not OMIT})
