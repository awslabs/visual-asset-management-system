# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Drives one route's handler to its first Tier 2 check, for the scoped-listing table tests.

``backend/common/auth/scopedListingChecks.py`` names, per route and method, the object type and
action the handler passes to ``CasbinEnforcer.enforce``. ``first_check`` runs a handler's
``lambda_handler`` with Tier 1 allowed, every Tier 2 check refused and recorded, and the tables
answering one stored record for the requested ids, so the request stops at its first Tier 2 check.
``assert_case`` compares that check with the table's first entry for the route. The cases are listed
here once so ``test_routes_allowed_scope.py`` can check they cover every object type and action the
table decides and every archived form; each handler directory's test module runs its own cases, under
the conftest that lets its handlers import.
"""

import importlib.util
import json
import os
from typing import NamedTuple, Optional
from unittest.mock import MagicMock

_CHECKS_PATH = os.path.join(os.path.dirname(__file__), "..", "..", "..", "backend", "common", "auth",
                            "scopedListingChecks.py")
_spec = importlib.util.spec_from_file_location("_scoped_listing_checks_for_handler_tests", _CHECKS_PATH)
sc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sc)

DATABASE_ID = "scope-db"
ASSET_ID = "scope-asset"
PIPELINE_ID = "scope-pipeline"
WORKFLOW_ID = "scope-workflow"
CLAIMS = {"tokens": ["scope-user"], "roles": ["scope-role"], "externalAttributes": [],
          "mfaEnabled": True}


class _Recorder:
    """Tier 1 allowed; every Tier 2 check recorded and refused."""

    calls = []

    def __init__(self, *args, **kwargs):
        pass

    def enforceAPI(self, *args, **kwargs):
        return True

    def enforce(self, obj, action, *args, **kwargs):
        _Recorder.calls.append((dict(obj), action))
        return False


def stored_record():
    return {"databaseId": DATABASE_ID, "assetId": ASSET_ID, "assetName": ASSET_ID,
            "pipelineId": PIPELINE_ID, "workflowId": WORKFLOW_ID, "pipelineName": PIPELINE_ID,
            "workflowName": WORKFLOW_ID, "assetType": "folder", "tags": [], "description": "d",
            "isDistributable": True, "bucketId": "b", "triggerType": "fileUpload",
            "dateCreated": "2026-01-01T00:00:00Z"}


class _Table:
    """Answers the stored record, with the requested key's values, for any key; refuses any write."""

    def __init__(self, record):
        self.record = record

    def get_item(self, Key=None, **kwargs):
        return {"Item": {**self.record, **(Key or {})}}

    def query(self, **kwargs):
        return {"Items": [dict(self.record)], "Count": 1}

    def scan(self, **kwargs):
        return {"Items": [dict(self.record)], "Count": 1}

    def _write(self, **kwargs):
        raise AssertionError("a refused request wrote")

    put_item = update_item = delete_item = _write

    def __getattr__(self, name):
        return MagicMock(name=f"table.{name}")


class _Resource:
    def __init__(self, record):
        self.record = record

    def Table(self, name):
        return _Table(self.record)

    def __getattr__(self, name):
        return MagicMock(name=f"resource.{name}")


def _isolate(monkeypatch, module, record):
    """Replaces the module's AWS objects and its authorization entry points."""
    for attr, value in list(vars(module).items()):
        type_name = type(value).__name__
        cls_module = type(value).__module__ or ""
        stand_in = isinstance(value, MagicMock)  # a module loaded with boto3 stubbed
        if type_name == "dynamodb.Table" or (stand_in and attr.endswith("_table")):
            monkeypatch.setattr(module, attr, _Table(record))
        elif type_name == "dynamodb.ServiceResource" or (stand_in and attr == "dynamodb"):
            monkeypatch.setattr(module, attr, _Resource(record))
        elif cls_module.startswith("botocore.client"):
            monkeypatch.setattr(module, attr, MagicMock(name=attr))
    monkeypatch.setattr(module, "CasbinEnforcer", _Recorder)
    monkeypatch.setattr(module, "request_to_claims", lambda event: dict(CLAIMS))
    for name in ("log_action", "log_authorization", "log_authorization_api"):
        if hasattr(module, name):
            monkeypatch.setattr(module, name, MagicMock())


def _event(method, template, body=None, query=None):
    path = (template.replace("{databaseId}", DATABASE_ID).replace("{assetId}", ASSET_ID)
            .replace("{pipelineId}", PIPELINE_ID).replace("{workflowId}", WORKFLOW_ID)
            .replace("{triggerType}", "fileUpload").replace("{templateId}", "scope-template"))
    params = {"databaseId": DATABASE_ID}
    for key, value in (("{assetId}", ASSET_ID), ("{pipelineId}", PIPELINE_ID),
                       ("{workflowId}", WORKFLOW_ID), ("{triggerType}", "fileUpload"),
                       ("{templateId}", "scope-template")):
        if key in template:
            params[key.strip("{}")] = value
    event = {
        "requestContext": {"http": {"method": method, "path": path}},
        "routeKey": f"{method} {template}",
        "resource": template,
        "path": path,
        "httpMethod": method,
        "pathParameters": params,
        "queryStringParameters": query or {},
        "headers": {"authorization": "Bearer test"},
    }
    if body is not None:
        event["body"] = json.dumps(body)
    return event


class Case(NamedTuple):
    module: str                 # handler module, "<directory>.<module>"
    template: str
    method: str
    body: Optional[dict] = None
    query: Optional[dict] = None

    @property
    def id(self):
        return f"{self.method} {self.template}"


_A = "/database/{databaseId}/assets/{assetId}"
_P = "/database/{databaseId}/pipelines/{pipelineId}"
_W = "/database/{databaseId}/workflows/{workflowId}"

CASES = [
    # database GET, PUT, DELETE, POST
    Case("databases.databaseService", "/database/{databaseId}", "GET"),
    Case("databases.databaseService", "/database/{databaseId}", "PUT",
         {"databaseId": DATABASE_ID, "description": "after"}),
    Case("databases.databaseService", "/database/{databaseId}", "DELETE"),
    Case("metadata.metadataService", "/database/{databaseId}/metadata", "POST",
         {"metadata": [{"metadataKey": "k", "metadataValue": "v", "metadataValueType": "string"}]}),
    # asset GET, PUT, live DELETE, POST
    Case("assets.assetService", _A, "GET"),
    Case("assets.assetService", _A, "PUT", {"description": "after"}),
    Case("assets.assetService", _A + "/archiveAsset", "DELETE", {"reason": "r"}),
    Case("assets.assetFiles", _A + "/createFolder", "POST", {"relativeKey": "folder/"}),
    # the archived forms: unarchive decides the archived record, delete the live and the archived
    Case("assets.assetService", _A + "/unarchiveAsset", "PUT", {"confirmUnarchive": True}),
    Case("assets.assetService", _A + "/deleteAsset", "DELETE",
         {"confirmPermanentDelete": True, "reason": "r"}),
    # pipeline GET, PUT, DELETE, POST
    Case("pipelines.pipelineService", _P, "GET"),
    Case("pipelines.pipelineService", _P, "PUT", {"description": "after"}),
    Case("pipelines.pipelineService", _P, "DELETE"),
    Case("pipelines.pipelineTemplateService", _P + "/templates", "POST",
         {"templateId": "scope-template", "configFormat": "json", "configBody": "{}"}),
    # workflow GET, POST, PUT, DELETE
    Case("workflows.workflowService", _W, "GET"),
    Case("workflows.workflowService", "/database/{databaseId}/workflows", "POST",
         {"databaseId": DATABASE_ID, "workflowId": WORKFLOW_ID, "workflowName": WORKFLOW_ID,
          "specifiedPipelines": [{"pipelineId": PIPELINE_ID}]}),
    Case("workflows.workflowTriggerService", _W + "/triggers/{triggerType}", "PUT", {"enabled": True}),
    Case("workflows.workflowService", _W, "DELETE"),
    # complianceBinding PUT, DELETE; complianceEvaluation GET, POST, DELETE
    Case("compliance.complianceSchemaBindingService", "/compliance/bind/{databaseId}", "PUT",
         {"schemaName": "scope-schema"}),
    Case("compliance.complianceSchemaBindingService", "/compliance/bind/{databaseId}", "DELETE"),
    Case("compliance.complianceEvaluateService", "/compliance/state/{databaseId}", "GET"),
    Case("compliance.complianceQuarantineService",
         "/compliance/quarantine/{databaseId}/{assetId}/release", "POST", {"reason": "r"}),
    Case("compliance.complianceQuarantineService",
         "/compliance/quarantine/{databaseId}/{assetId}/exception", "DELETE"),
]


def cases_for(directory):
    return [case for case in CASES if case.module.split(".")[0] == directory]


def first_check(monkeypatch, module, case):
    """Runs the case's request through ``module.lambda_handler``; returns the recorded checks."""
    _isolate(monkeypatch, module, stored_record())
    _Recorder.calls = []
    module.lambda_handler(_event(case.method, case.template, case.body, case.query), None)
    return list(_Recorder.calls)


_ARCHIVED = DATABASE_ID + sc.ARCHIVED_DATABASE_ID_SUFFIX
# The database id a check's object carries, per record form: the live-and-archived form passes
# whichever record it finds, and the enforcer decides an archived one on both ids.
_DATABASE_IDS = {sc.RECORD_LIVE: {DATABASE_ID}, sc.RECORD_ARCHIVED: {_ARCHIVED},
                 sc.RECORD_LIVE_AND_ARCHIVED: {DATABASE_ID, _ARCHIVED}}


def assert_case(monkeypatch, module, case):
    expected = sc.SCOPED_TIER_TWO_CHECKS[(case.template, case.method)][0]
    calls = first_check(monkeypatch, module, case)
    assert calls, f"{case.id} reached no Tier 2 check"
    obj, action = calls[0]
    assert (obj.get("object__type"), action) == (expected.object_type, expected.action), calls
    assert obj.get("databaseId") in _DATABASE_IDS[expected.record], calls
    return calls
