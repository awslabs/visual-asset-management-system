#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""glueRegistration against a botocore Stubber (one thread; an unstubbed call raises): names, SerDes, Locations,
the partition calls and the error mapping."""

import json

import boto3
import pytest
from botocore.stub import ANY, Stubber

from sysdata_catalog_harness import load_local

pytestmark = pytest.mark.unit

DB = "vams_data_catalog_test"
AK = "0123456789abcdef0123456789abcdef"
DK = "fedcba9876543210fedcba9876543210"
LOC = "s3://bucket/a1/.vams-catalog/tables/imu/bbbbbbbbbbbb/"
IMU = {"name": "imu", "source": "extract", "format": "mcap", "location": "bag/", "match": ["bag/*.mcap"],
       "description": "IMU samples",
       "columns": [{"name": "t_ns", "type": "bigint", "nullable": True, "description": "sample time"}]}


@pytest.fixture()
def glue():
    client = boto3.client("glue", region_name="us-east-1", aws_access_key_id="x", aws_secret_access_key="x")
    with Stubber(client) as stubber:
        yield client, stubber
        stubber.assert_no_pending_responses()


def module():
    return load_local("glueRegistration")


def test_names_are_validated():
    m = module()
    assert m.glue_table_name(AK, "imu") == f"a_{AK}_imu"
    for asset_key, table in ((AK, "Imu"), (AK, "imu; drop"), ("x" * 32, "imu"), (AK, "a" * 64), (AK, "")):
        with pytest.raises(m.GlueTableInputInvalid):
            m.glue_table_name(asset_key, table)


def test_a_new_table_is_created_without_free_text(glue):
    client, stubber = glue
    m = module()
    table_input = m.build_table_input(m.glue_table_name(AK, "imu"), IMU, LOC)
    stubber.add_response("create_table", {}, {"DatabaseName": DB, "TableInput": table_input})
    m.register_table(client, DB, table_input)
    dumped = json.dumps(table_input)
    assert table_input["Name"] == "a_" + AK + "_imu" and table_input["TableType"] == "EXTERNAL_TABLE"
    assert "Description" not in table_input and all("Comment" not in c for c in table_input["StorageDescriptor"]["Columns"])
    assert "IMU samples" not in dumped and "sample time" not in dumped
    assert '"t_ns"' in dumped and IMU["description"] and IMU["columns"][0]["description"]  # control
    assert table_input["StorageDescriptor"]["Location"] == LOC
    names = [c["Name"] for c in table_input["StorageDescriptor"]["Columns"]]
    assert names == ["t_ns", "relative_key", "version_id", "log_time_ns", "publish_time_ns", "sequence"]


def test_an_existing_table_is_updated_with_its_version(glue):
    client, stubber = glue
    m = module()
    table_input = m.build_table_input(m.glue_table_name(AK, "imu"), IMU, LOC)
    stubber.add_response("get_table", {"Table": {"Name": table_input["Name"], "VersionId": "7"}},
                         {"DatabaseName": DB, "Name": table_input["Name"]})
    stubber.add_response("update_table", {}, {"DatabaseName": DB, "TableInput": table_input, "SkipArchive": True,
                                              "VersionId": "7"})
    m.register_table(client, DB, table_input, exists=True)


def test_a_create_that_finds_the_table_updates_it(glue):
    client, stubber = glue
    m = module()
    table_input = m.build_table_input(m.glue_table_name(AK, "imu"), IMU, LOC)
    stubber.add_client_error("create_table", "AlreadyExistsException")
    stubber.add_response("get_table", {"Table": {"Name": table_input["Name"], "VersionId": "2"}},
                         {"DatabaseName": DB, "Name": table_input["Name"]})
    stubber.add_response("update_table", {}, {"DatabaseName": DB, "TableInput": table_input, "SkipArchive": True,
                                              "VersionId": "2"})
    m.register_table(client, DB, table_input)


def test_serdes_per_format():
    m = module()
    csv_table = {"name": "c", "source": "inPlace", "format": "csv", "location": "c/", "match": ["/c/*"],
                 "csv": {"separatorChar": ";", "quoteChar": "'", "escapeChar": "\\", "header": True},
                 "columns": [{"name": "a", "type": "string"}]}
    built = m.build_table_input("a_x_c", csv_table, "s3://b/r/c/")
    serde = built["StorageDescriptor"]["SerdeInfo"]
    assert serde["SerializationLibrary"] == m.SERDE_OPEN_CSV
    assert serde["Parameters"] == {"separatorChar": ";", "quoteChar": "'", "escapeChar": "\\"}
    assert built["Parameters"]["skip.header.line.count"] == "1"
    assert built["StorageDescriptor"]["InputFormat"] == m.TEXT_INPUT_FORMAT
    headless = m.build_table_input("a_x_c", dict(csv_table, csv={"header": False}), "s3://b/r/c/")
    assert "skip.header.line.count" not in headless["Parameters"]
    jsonl = m.build_table_input("a_x_j", dict(csv_table, format="jsonl", csv=None), "s3://b/r/c/")
    assert jsonl["StorageDescriptor"]["SerdeInfo"]["SerializationLibrary"] == m.SERDE_HIVE_JSON
    parquet = m.build_table_input("a_x_p", dict(csv_table, format="parquet"), "s3://b/r/c/")
    assert parquet["StorageDescriptor"]["SerdeInfo"]["SerializationLibrary"] == m.SERDE_PARQUET
    assert parquet["StorageDescriptor"]["InputFormat"] == m.PARQUET_INPUT_FORMAT
    assert parquet["StorageDescriptor"]["OutputFormat"] == m.PARQUET_OUTPUT_FORMAT
    # An extract table is Parquet whatever its source format (the extractor writes Parquet parts).
    extract = m.build_table_input("a_x_e", dict(csv_table, source="extract"), "s3://b/r/c/")
    assert extract["StorageDescriptor"]["SerdeInfo"]["SerializationLibrary"] == m.SERDE_PARQUET


def test_untrusted_column_names_and_types_are_refused():
    m = module()
    for column in ({"name": "a`b", "type": "string"}, {"name": "a", "type": "string) ; x"}):
        table = {"name": "c", "source": "inPlace", "format": "parquet", "location": "c/", "columns": [column]}
        with pytest.raises(m.GlueTableInputInvalid):
            m.build_table_input("a_x_c", table, "s3://b/r/c/")


def test_location_per_source():
    layout = load_local("catalogLayout")
    assert layout.location_uri("b", "a1/", layout.run_folder("imu", "k" * 12)) == f"s3://b/a1/.vams-catalog/tables/imu/{'k' * 12}/"
    assert layout.location_uri("b", "a1/", "data/") == "s3://b/a1/data/"
    assert layout.location_uri("b", "a1/", layout.byo_location("t")) == "s3://b/a1/.vams-catalog/tables/t/"


def partition(m, location):
    return m._partition_input([DK, AK], location)  # noqa: SLF001 - the exact request the stub expects


def test_file_index_partition_create_then_update(glue):
    client, stubber = glue
    m = module()
    stubber.add_response("batch_create_partition", {"Errors": []},
                         {"DatabaseName": DB, "TableName": "file_index", "PartitionInputList": [partition(m, LOC)]})
    m.swap_file_index_partition(client, DB, DK, AK, LOC)
    stubber.add_response("batch_update_partition", {"Errors": []},
                         {"DatabaseName": DB, "TableName": "file_index",
                          "Entries": [{"PartitionValueList": [DK, AK], "PartitionInput": partition(m, LOC)}]})
    m.swap_file_index_partition(client, DB, DK, AK, LOC, exists=True)
    assert partition(m, LOC)["Values"] == [DK, AK] and partition(m, LOC)["StorageDescriptor"]["Location"] == LOC


def test_a_partition_that_exists_switches_to_the_update(glue):
    client, stubber = glue
    m = module()
    stubber.add_response("batch_create_partition", {"Errors": [{"PartitionValues": [DK, AK], "ErrorDetail": {
        "ErrorCode": "AlreadyExistsException"}}]}, {"DatabaseName": DB, "TableName": "file_index",
                                                     "PartitionInputList": ANY})
    stubber.add_response("batch_update_partition", {"Errors": []},
                         {"DatabaseName": DB, "TableName": "file_index", "Entries": ANY})
    m.swap_file_index_partition(client, DB, DK, AK, LOC)


def test_partition_errors_raise(glue):
    client, stubber = glue
    m = module()
    stubber.add_response("batch_update_partition", {"Errors": [{"PartitionValueList": [DK, AK], "ErrorDetail": {
        "ErrorCode": "InternalServiceException"}}]}, {"DatabaseName": DB, "TableName": "file_index",
                                                       "Entries": ANY})
    with pytest.raises(m.GluePartitionError) as raised:
        m.swap_file_index_partition(client, DB, DK, AK, LOC, exists=True)
    assert raised.value.codes == ["InternalServiceException"]
    with pytest.raises(m.GlueTableInputInvalid):
        m.swap_file_index_partition(client, DB, "not-hex", AK, LOC)


def test_delete_table_ignores_a_missing_table(glue):
    client, stubber = glue
    m = module()
    stubber.add_response("delete_table", {}, {"DatabaseName": DB, "Name": "a_x_t"})
    assert m.delete_table(client, DB, "a_x_t") is None
    stubber.add_client_error("delete_table", "EntityNotFoundException")
    assert m.delete_table(client, DB, "a_x_t") is None


@pytest.mark.parametrize("code, error", [("ResourceNumberLimitExceededException", "GlueTableQuotaExceeded"),
                                         ("AccessDeniedException", "GlueCatalogAccessDenied"),
                                         ("ConcurrentModificationException", "GuardFailed")])
def test_error_mapping(glue, code, error):
    client, stubber = glue
    m = module()
    table_input = m.build_table_input(m.glue_table_name(AK, "imu"), IMU, LOC)
    stubber.add_client_error("create_table", code)
    with pytest.raises(getattr(m, error)):
        m.register_table(client, DB, table_input)


def test_stale_version_on_update_is_a_failed_guard(glue):
    client, stubber = glue
    m = module()
    table_input = m.build_table_input(m.glue_table_name(AK, "imu"), IMU, LOC)
    stubber.add_response("get_table", {"Table": {"Name": table_input["Name"], "VersionId": "3"}}, None)
    stubber.add_client_error("update_table", "ConcurrentModificationException")
    with pytest.raises(m.GuardFailed):
        m.register_table(client, DB, table_input, exists=True)


def test_delete_asset_registration(glue):
    client, stubber = glue
    m = module()
    stubber.add_response("delete_table", {}, {"DatabaseName": DB, "Name": f"a_{AK}_imu"})
    stubber.add_response("batch_delete_partition", {"Errors": [{"PartitionValues": [DK, AK], "ErrorDetail": {
        "ErrorCode": "EntityNotFoundException"}}]}, {"DatabaseName": DB, "TableName": "file_index",
                                                      "PartitionsToDelete": [{"Values": [DK, AK]}]})
    m.delete_asset_registration(client, DB, DK, AK, ["imu"])


def test_swap_table_location_keeps_the_definition(glue):
    client, stubber = glue
    m = module()
    current = {"Name": "a_x_imu", "VersionId": "4", "DatabaseName": DB, "TableType": "EXTERNAL_TABLE",
               "StorageDescriptor": {"Columns": [{"Name": "a", "Type": "string"}], "Location": "s3://b/old/"}}
    stubber.add_response("get_table", {"Table": current}, {"DatabaseName": DB, "Name": "a_x_imu"})
    expected = {"Name": "a_x_imu", "TableType": "EXTERNAL_TABLE",
                "StorageDescriptor": {"Columns": [{"Name": "a", "Type": "string"}], "Location": "s3://b/new/"}}
    stubber.add_response("update_table", {}, {"DatabaseName": DB, "TableInput": expected, "SkipArchive": True,
                                              "VersionId": "4"})
    assert m.swap_table_location(client, DB, "a_x_imu", "s3://b/new/") == expected
