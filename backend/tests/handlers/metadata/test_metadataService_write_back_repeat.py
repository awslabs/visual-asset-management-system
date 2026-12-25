# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A workflow's metadata write-back is safe to send twice (#2949).

The workflow output step sends the metadata write-back to this service again when the first invoke
failed on its connection (processWorkflowExecutionOutput._invoke_request_response). A closed connection
may still have delivered the first call, so the service can receive the same write twice. These tests
apply the same write-back once and twice against an in-memory table and compare the rows: an `update`
puts the same rows again, and a `replace_all` puts the same rows and finds nothing left to delete.
"""

import copy
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from botocore.exceptions import ClientError

from backend.backend.handlers.metadata import metadataService

EXECUTION_ID = "e2949000000000000000000000000001"
PK = "databaseId:assetId:filePath"


class _FakeDynamoDB:
    """The calls the write paths make: a full query by the composite file key, batch_write_item, and
    the conditional mark a write-back puts on a row before deleting it. Rows are keyed by table, sort
    key value and composite key."""

    def __init__(self):
        self.tables = {}

    @staticmethod
    def _sort_key(item):
        return "attributeKey" if "attributeKey" in item else "metadataKey"

    def _row_key(self, item):
        return item[self._sort_key(item)]["S"], item[PK]["S"]

    def get_paginator(self, _operation):
        fake = self

        class _Paginator:
            def paginate(self, TableName, ExpressionAttributeValues, **_kwargs):
                composite = ExpressionAttributeValues[":pkValue"]["S"]
                rows = [copy.deepcopy(row) for (_, pk), row in fake.tables.get(TableName, {}).items()
                        if pk == composite]
                return SimpleNamespace(build_full_result=lambda: {"Items": rows})

        return _Paginator()

    def batch_write_item(self, RequestItems):
        for table, requests in RequestItems.items():
            rows = self.tables.setdefault(table, {})
            for request in requests:
                if "PutRequest" in request:
                    item = copy.deepcopy(request["PutRequest"]["Item"])
                    rows[self._row_key(item)] = item
                else:
                    rows.pop(self._row_key(request["DeleteRequest"]["Key"]), None)
        return {"UnprocessedItems": {}}

    def update_item(self, TableName, Key, ExpressionAttributeNames, ExpressionAttributeValues, **_kwargs):
        row = self.tables.get(TableName, {}).get(self._row_key(Key))
        if row is None:
            raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem")
        row[ExpressionAttributeNames["#deletedBy"]] = ExpressionAttributeValues[":executionId"]


def _items(**pairs):
    return [SimpleNamespace(metadataKey=k, metadataValue=v, metadataValueType=SimpleNamespace(value="string"))
            for k, v in pairs.items()]


def _seed(fake, table, composite, key_attribute, **pairs):
    rows = fake.tables.setdefault(table, {})
    for k, v in pairs.items():
        rows[(k, composite)] = {key_attribute: {"S": k}, PK: {"S": composite}, "metadataValue": {"S": v}}


def _apply(write, times):
    """Rows of a fresh table seeded with a stale key, after `write` ran `times` times as a write-back."""
    fake = _FakeDynamoDB()
    _seed(fake, metadataService.asset_file_metadata_table_name, "db1:asset1:/pump.png", "metadataKey",
          genai_stale="old")
    _seed(fake, metadataService.asset_file_metadata_table_name, "db1:asset1:/", "metadataKey",
          genai_stale="old")
    _seed(fake, metadataService.file_attribute_table_name, "db1:asset1:/pump.png", "attributeKey",
          sys_stale="old")
    with patch.object(metadataService, "dynamodb_client", fake), \
            patch.object(metadataService, "writing_workflow_execution_id", EXECUTION_ID), \
            patch.object(metadataService, "require_route_delete_to_remove_keys"):
        answers = [write() for _ in range(times)]
    return fake.tables, answers


WRITES = {
    "file-metadata-update": lambda: metadataService._upsert_file_metadata(
        "db1", "asset1", "/pump.png", "metadata", _items(genai_title="A pump", genai_category="pump"), {}),
    "file-metadata-replace-all": lambda: metadataService._replace_all_file_metadata(
        "db1", "asset1", "/pump.png", "metadata", _items(genai_title="A pump", genai_category="pump"), {}, {}),
    "file-attribute-replace-all": lambda: metadataService._replace_all_file_metadata(
        "db1", "asset1", "/pump.png", "attribute", _items(sys_geometry="mesh"), {}, {}),
    "asset-metadata-update": lambda: metadataService._upsert_asset_metadata(
        "db1", "asset1", _items(genai_asset_title="Pumps"), {}),
    "asset-metadata-replace-all": lambda: metadataService._replace_all_asset_metadata(
        "db1", "asset1", _items(genai_asset_title="Pumps"), {}, {}),
}


@pytest.mark.unit
@pytest.mark.parametrize("name", sorted(WRITES))
def test_a_repeated_write_back_leaves_the_rows_of_a_single_one(name):
    once, (first,) = _apply(WRITES[name], 1)
    twice, (_, second) = _apply(WRITES[name], 2)
    assert twice == once
    assert first.success and second.success
    assert second.successCount == first.successCount


SYSTEM_CLAIMS = {"tokens": ["SYSTEM_USER"], "roles": []}
CROSS_CALL_EVENT = {"lambdaCrossCall": {"userName": "SYSTEM_USER", "workflowExecutionId": EXECUTION_ID}}


def _rows():
    return [{"metadataKey": "genai_title", "metadataValue": "A pump", "metadataValueType": "string"},
            {"metadataKey": "genai_category", "metadataValue": "pump", "metadataValueType": "string"}]


HANDLER_WRITES = {
    "file-update": lambda: metadataService.update_file_metadata(
        "db1", "asset1", metadataService.UpdateFileMetadataRequestModel(
            filePath="/pump.png", type="metadata", metadata=_rows(), updateType="update"),
        SYSTEM_CLAIMS, CROSS_CALL_EVENT),
    "file-replace-all": lambda: metadataService.update_file_metadata(
        "db1", "asset1", metadataService.UpdateFileMetadataRequestModel(
            filePath="/pump.png", type="metadata", metadata=_rows(), updateType="replace_all"),
        SYSTEM_CLAIMS, CROSS_CALL_EVENT),
    "asset-update": lambda: metadataService.update_asset_metadata(
        "db1", "asset1", metadataService.UpdateAssetMetadataRequestModel(
            metadata=_rows(), updateType="update"),
        SYSTEM_CLAIMS, CROSS_CALL_EVENT),
    "asset-replace-all": lambda: metadataService.update_asset_metadata(
        "db1", "asset1", metadataService.UpdateAssetMetadataRequestModel(
            metadata=_rows(), updateType="replace_all"),
        SYSTEM_CLAIMS, CROSS_CALL_EVENT),
}


@pytest.mark.unit
@pytest.mark.parametrize("name", sorted(HANDLER_WRITES))
def test_a_repeated_write_back_through_the_update_handler_leaves_the_rows_of_one(name):
    """The handler path the cross-call takes: for the write-back's SYSTEM_USER the record limit and schema
    checks are skipped, so a repeat reaches the same write helpers with the same rows."""
    with patch.object(metadataService, "authorize_asset", return_value={"assetId": "asset1"}), \
            patch.object(metadataService, "file_record_path", side_effect=lambda asset, asset_id, path: path), \
            patch.object(metadataService, "validate_file_exists", return_value=True):
        once, (first,) = _apply(HANDLER_WRITES[name], 1)
        twice, (_, second) = _apply(HANDLER_WRITES[name], 2)
    assert twice == once
    assert first.success and second.success


@pytest.mark.unit
def test_the_repeated_replace_all_finds_nothing_left_to_delete():
    tables, (first, second) = _apply(WRITES["file-metadata-replace-all"], 2)
    rows = tables[metadataService.asset_file_metadata_table_name]
    assert ("genai_stale", "db1:asset1:/pump.png") not in rows
    assert {k for (k, pk) in rows if pk == "db1:asset1:/pump.png"} == {"genai_title", "genai_category"}
    assert "deleted 1 keys" in first.message
    assert "deleted 0 keys" in second.message
    # Every row the write-back put names the execution, after either call.
    assert {row[metadataService.METADATA_ROW_WORKFLOW_EXECUTION_ATTRIBUTE]["S"]
            for (k, pk), row in rows.items() if pk == "db1:asset1:/pump.png"} == {EXECUTION_ID}
