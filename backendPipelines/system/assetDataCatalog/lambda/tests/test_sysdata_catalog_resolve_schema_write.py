#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""ResolveSchemaTask's stamped ``catalog/schema.json`` write (spec 5.4 step 4, 7.4)."""

import json

import pytest

from sysdata_catalog_harness import load_local
from test_sysdata_catalog_resolve_schema_task import BUCKET, CSV, world  # noqa: F401 - the shared fixture

pytestmark = pytest.mark.unit

SCHEMA_KEY = "a1/catalog/schema.json"
STAMP = {"vams-changesource": "workflowExecution", "vams-changeworkflowid": "system-asset-data-catalog",
         "vams-changeworkflowexecutionid": "exec-0", "databaseid": "db1", "assetid": "a1",
         "vams-changeuserid": "SYSTEM_USER"}


def schema_puts(world):
    return [c[2] for c in world.events if c[1] == "put_object" and c[2].get("Bucket") == BUCKET]


def test_an_inferred_schema_is_written_stamped_once_with_the_validated_bytes(world):
    world.put("a1/data/x.csv", CSV)
    result = world.run(world.state(changeUserId="user-7"))
    puts = schema_puts(world)
    assert len(puts) == 1 and puts[0]["Key"] == SCHEMA_KEY
    assert puts[0]["ACL"] == "bucket-owner-full-control"
    assert puts[0]["Metadata"] == {"databaseid": "db1", "assetid": "a1", "vams-changesource": "workflowExecution",
                                   "vams-changeuserid": "user-7",
                                   "vams-changeworkflowid": "system-asset-data-catalog",
                                   "vams-changeworkflowexecutionid": "exec-1"}
    body = puts[0]["Body"]
    document = json.loads(body)
    assert document["writtenBy"]["executionId"] == "exec-1"
    planning = world.read_json("pipelines/system-asset-data-catalog/exec-1/catalog-plan/schema.json")
    inference = load_local("catalogInference")
    assert body == inference.validated_schema_bytes(planning, "exec-1", document["writtenBy"]["generatedAt"])
    assert load_local("catalogResolve").schema_file_bytes(dict(planning, writtenBy=document["writtenBy"])) == body
    head = world.raw.head_object(Bucket=BUCKET, Key=SCHEMA_KEY)
    write = result["schema"]["schemaWrite"]
    assert write == {"key": SCHEMA_KEY, "versionId": head["VersionId"], "bytes": len(body)}
    assert result["schema"]["schemaVersionId"] == head["VersionId"]
    assert load_local("dataCatalogKeys").schema_hash(document) == result["schema"]["schemaHash"]


def test_a_zero_table_document_is_written_and_parses(world):
    world.put("a1/readme.txt", b"hello")
    result = world.run()
    puts = schema_puts(world)
    assert len(puts) == 1
    parsed = load_local("catalogSchema").parse_catalog_schema(puts[0]["Body"])
    assert parsed["tables"] == []
    assert result["schema"]["schemaWrite"]["bytes"] == len(puts[0]["Body"])


def test_a_user_file_is_never_written(world):
    user = {"schemaVersion": 1, "tables": [{
        "name": "imu", "source": "extract", "format": "csv", "location": "data/", "match": ["data/*.csv"],
        "columns": [{"name": "a", "type": "string"}, {"name": "b", "type": "string"}]}]}
    world.put(SCHEMA_KEY, json.dumps(user).encode())
    world.events.clear()
    world.put("a1/data/x.csv", CSV)
    result = world.run()
    assert schema_puts(world) == [] or all(p["Key"] != SCHEMA_KEY for p in schema_puts(world))
    assert result["schema"]["schemaWrite"] is None


def test_an_unchanged_hash_is_not_written_again(world):
    world.put("a1/data/x.csv", CSV)
    world.run()
    first = world.raw.head_object(Bucket=BUCKET, Key=SCHEMA_KEY)["VersionId"]
    world.events.clear()
    result = world.run(world.state(workflowExecutionId="exec-2", run={"executionId": "exec-2"}))
    assert [p for p in schema_puts(world) if p["Key"] == SCHEMA_KEY] == []
    assert result["schema"]["writeRequired"] is False and result["schema"]["schemaWrite"] is None
    assert world.raw.head_object(Bucket=BUCKET, Key=SCHEMA_KEY)["VersionId"] == first


def test_a_retried_step_reports_its_own_write_without_writing_again(world):
    world.put("a1/data/x.csv", CSV)
    first = world.run()["schema"]["schemaWrite"]
    world.events.clear()
    again = world.run()
    assert [p for p in schema_puts(world) if p["Key"] == SCHEMA_KEY] == []
    assert again["schema"]["schemaWrite"]["versionId"] == first["versionId"]



def test_the_first_write_is_if_none_match_and_a_rewrite_is_if_match(world):
    world.put("a1/data/x.csv", CSV)
    world.run()
    first = schema_puts(world)[0]
    assert first["IfNoneMatch"] == "*" and "IfMatch" not in first
    world.events.clear()
    world.put("a1/data/y.csv", b"other,cols\n1,2\n")
    etag = world.raw.head_object(Bucket=BUCKET, Key=SCHEMA_KEY)["ETag"]
    world.run(world.state(workflowExecutionId="exec-2", run={"executionId": "exec-2"}))
    second = [p for p in schema_puts(world) if p["Key"] == SCHEMA_KEY]
    assert second and second[0]["IfMatch"] == etag and "IfNoneMatch" not in second[0]


def test_a_file_written_during_the_run_is_not_replaced(world, monkeypatch):
    world.put("a1/data/x.csv", CSV)
    resolve = world.module.catalogResolve
    real = resolve.read_schema_file

    def read_then_someone_writes(*args, **kwargs):
        value = real(*args, **kwargs)
        world.raw.put_object(Bucket=BUCKET, Key=SCHEMA_KEY, Body=b'{"schemaVersion": 1, "tables": []}')
        return value
    monkeypatch.setattr(resolve, "read_schema_file", read_then_someone_writes)
    with pytest.raises(world.module.SchemaFileChanged):
        world.run()
    assert world.raw.get_object(Bucket=BUCKET, Key=SCHEMA_KEY)["Body"].read() == \
        b'{"schemaVersion": 1, "tables": []}'
