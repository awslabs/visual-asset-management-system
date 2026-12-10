# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Runs the REAL systemPipelineRetirement report of the v2.6 to v2.7 migration against a fake constraints
# table, workflow table and executions table, and prints one JSON object. migrationRetirementConstraints
# .test.ts reads it. boto3 and botocore are replaced by small fakes so the harness needs only the Python
# standard library; the migration tools carry no committed Python tests (infra Development Rule 6).
#
# Usage: retirementConstraintReportHarness.py <v2.6_to_v2.7/upgrade directory>
import importlib.util
import json
import logging
import os
import sys
import types

CONSTRAINTS = "vams-test-constraintsStorageTable"
RETIRED = "genai-metadata-3d-labeling-obj-glb-fbx-ply-stl-usd"
RETIRED_CAD = "metadata-extraction-cad-mesh"


class ClientError(Exception):
    def __init__(self, error_response, operation_name):
        self.response = error_response
        super().__init__(operation_name)


class ReadTimeoutError(Exception):
    pass


class ParamValidationError(Exception):
    pass


class Config:
    def __init__(self, **kwargs):
        self.kwargs = kwargs


def _item(constraint_id, object_type, criteria_and, criteria_or=(), role="", user="", raw_and=None):
    item = {
        "constraintId": {"S": constraint_id},
        "name": {"S": constraint_id},
        "objectType": {"S": object_type},
        "criteriaAnd": {"S": raw_and if raw_and is not None else json.dumps(list(criteria_and))},
        "criteriaOr": {"S": json.dumps(list(criteria_or))},
    }
    if role:
        item["groupId"] = {"S": role}
    if user:
        item["userId"] = {"S": user}
    return item


ITEMS = [
    _item("names-retired#group#labelers", "pipeline",
          [{"field": "pipelineId", "operator": "equals", "value": RETIRED}], role="labelers"),
    _item("names-cad-in-list#group#cad", "workflow", [],
          [{"field": "workflowId", "operator": "is_one_of", "value": ["other", RETIRED_CAD]}], role="cad"),
    _item("names-retired#user#alice", "pipeline",
          [{"field": "pipelineId", "operator": "contains", "value": "labeling"}], user="alice"),
    _item("other-pipeline#group#other", "pipeline",
          [{"field": "pipelineId", "operator": "equals", "value": "system-genai-metadata"}], role="other"),
    _item("asset-rule#group#other", "asset", [{"field": "databaseId", "operator": "equals", "value": "db"}],
          role="other"),
    _item("broken#group#broken", "pipeline", [], role="broken", raw_and="not json"),
]


class FakeDynamo:
    """Scan pages of two rows, so the report must follow LastEvaluatedKey."""

    def __init__(self):
        self.writes = 0

    def scan(self, **kwargs):
        if kwargs["TableName"] == CONSTRAINTS:
            start = 0
            if kwargs.get("ExclusiveStartKey"):
                ids = [i["constraintId"]["S"] for i in ITEMS]
                start = ids.index(kwargs["ExclusiveStartKey"]["constraintId"]["S"]) + 1
            page = ITEMS[start:start + 2]
            response = {"Items": page}
            if start + 2 < len(ITEMS):
                response["LastEvaluatedKey"] = {"constraintId": page[-1]["constraintId"]}
            return response
        return {"Items": []}

    def query(self, **kwargs):
        return {"Items": []}

    def get_item(self, **kwargs):
        return {}

    def put_item(self, **kwargs):
        self.writes += 1

    update_item = delete_item = put_item


class FailingConstraintsDynamo(FakeDynamo):
    """The constraints table refuses its Scan (AccessDenied); every other read answers as above. Records
    the table of every read, so the test can tell which ran last."""

    def __init__(self):
        super().__init__()
        self.tables = []

    def scan(self, **kwargs):
        self.tables.append(kwargs["TableName"])
        if kwargs["TableName"] == CONSTRAINTS:
            raise ClientError({"Error": {"Code": "AccessDeniedException"}}, "Scan")
        return super().scan(**kwargs)

    def query(self, **kwargs):
        self.tables.append(kwargs.get("TableName", ""))
        return super().query(**kwargs)

    def get_item(self, **kwargs):
        self.tables.append(kwargs.get("TableName", ""))
        return super().get_item(**kwargs)


def _install_fakes():
    botocore = types.ModuleType("botocore")
    config = types.ModuleType("botocore.config")
    config.Config = Config
    exceptions = types.ModuleType("botocore.exceptions")
    exceptions.ClientError = ClientError
    exceptions.ReadTimeoutError = ReadTimeoutError
    exceptions.ParamValidationError = ParamValidationError
    botocore.config, botocore.exceptions = config, exceptions
    boto3 = types.ModuleType("boto3")
    boto3.Session = type("Session", (), {})
    dynamodb = types.ModuleType("boto3.dynamodb")
    dynamodb.__path__ = []
    dynamodb_types = types.ModuleType("boto3.dynamodb.types")
    dynamodb_types.TypeDeserializer = type("TypeDeserializer", (), {})
    dynamodb_types.TypeSerializer = type("TypeSerializer", (), {})
    boto3.dynamodb, dynamodb.types = dynamodb, dynamodb_types
    sys.modules.update({"botocore": botocore, "botocore.config": config, "botocore.exceptions": exceptions,
                        "boto3": boto3, "boto3.dynamodb": dynamodb, "boto3.dynamodb.types": dynamodb_types})


class _Collect(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


def main():
    upgrade_dir = sys.argv[1]
    sys.dont_write_bytecode = True
    _install_fakes()
    sys.path.insert(0, upgrade_dir)
    spec = importlib.util.spec_from_file_location(
        "v2_6_to_v2_7_migration", os.path.join(upgrade_dir, "v2.6_to_v2.7_migration.py"))
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    dynamo = FakeDynamo()
    cfg = {"workflow_executions_storage_table_name_v2": "executions",
           "workflow_storage_table_name_v2": "workflows",
           "pipeline_storage_table_name_v2": "pipelines",
           "constraints_storage_table_name": CONSTRAINTS}
    report = migration.build_system_pipeline_retirement_report(dynamo, cfg)
    collect = _Collect()
    root = logging.getLogger()
    root.handlers, root.level = [collect], logging.DEBUG
    migration.print_system_pipeline_retirement_report(report)
    root.handlers = []
    limited = migration.find_constraints_naming_retired_pipelines(dynamo, CONSTRAINTS, 2)

    # The whole step, with a constraints table that refuses its Scan.
    failing = FailingConstraintsDynamo()
    migration.make_resolver = lambda *a, **k: (lambda key, _param: cfg[key])
    migration._session = lambda *a, **k: types.SimpleNamespace(client=lambda *a, **k: failing)
    failed_log = _Collect()
    root.handlers, root.level = [failed_log], logging.DEBUG
    failed_rc = migration.run_system_pipeline_retirement_step(
        {}, types.SimpleNamespace(limit=None), "", None, None, True)
    root.handlers = []
    print(json.dumps({"naming": report["namingConstraints"], "limited": limited, "writes": dynamo.writes,
                      "log": collect.lines,
                      "failedScan": {"rc": failed_rc, "log": failed_log.lines, "tables": failing.tables,
                                     "writes": failing.writes}}))


if __name__ == "__main__":
    main()
