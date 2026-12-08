# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Drives one route's handler through its Tier 2 checks, for the scoped-listing table tests.

``backend/common/auth/scopedListingChecks.py`` names, per route and method, the object type and
action of each check the handler passes to ``CasbinEnforcer.enforce``. ``run`` calls a handler's
``lambda_handler`` with Tier 1 allowed, the first ``allow`` Tier 2 checks allowed and the rest refused
and recorded, and the tables answering one live stored record for the requested ids (no AWS call is
let through). ``assert_case`` refuses every check and compares the first with the entry's first, then
allows the checks one at a time to reach each later one; a route whose entry is empty (a list the
handler filters per item) must answer no refusal. There is one case per table entry, listed here once
so ``test_routes_allowed_scope.py`` can check that; each handler directory's test module runs its own
cases, under the conftest that lets its handlers import.
"""

import importlib.util
import json
import os
import types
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
REQUEST_ID = "scopereqs-" + "0" * 32
CLAIMS = {"tokens": ["scope-user"], "roles": ["scope-role"], "externalAttributes": [],
          "mfaEnabled": True}


class _Recorder:
    """Tier 1 allowed; every Tier 2 check recorded, the first ``allow`` of them allowed and the rest
    refused."""

    calls = []
    allow = 0

    def __init__(self, *args, **kwargs):
        # The compliance routes make their asset GET on the engine itself (AssetAccess._asset_readable).
        self.service_object = self
        self.claims_and_roles = dict(CLAIMS)

    def enforceAPI(self, *args, **kwargs):
        return True

    def enforce(self, obj, action, *args, **kwargs):
        _Recorder.calls.append((dict(obj), action))
        return len(_Recorder.calls) <= _Recorder.allow

    # The caller's policy has asset lines that read every asset field, so the compliance routes
    # decide the asset on its own row.
    def policy_has_object_type(self, object_type):
        return True

    def policy_object_fields(self, fields):
        return set(fields)


def stored_record():
    return {"databaseId": DATABASE_ID, "assetId": ASSET_ID, "assetName": ASSET_ID,
            "pipelineId": PIPELINE_ID, "workflowId": WORKFLOW_ID, "pipelineName": PIPELINE_ID,
            "workflowName": WORKFLOW_ID, "assetType": "folder", "tags": [], "description": "d",
            "isDistributable": True, "bucketId": "b", "triggerType": "fileUpload",
            "dateCreated": "2026-01-01T00:00:00Z", "metadataSchemaEntityType": "assetMetadata",
            "schemaName": "scope-schema"}


def _names_archived(condition):
    """Whether a key condition names an archived partition."""
    if condition is None or not hasattr(condition, "get_expression"):
        return False
    for value in condition.get_expression().get("values", ()):
        if _names_archived(value) or (
                isinstance(value, str) and value.endswith(sc.ARCHIVED_DATABASE_ID_SUFFIX)):
            return True
    return False


class _Table:
    """Answers the stored record, with the requested key's values, for any live key (an archived
    partition holds nothing); refuses any write."""

    def __init__(self, record):
        self.record = record

    def get_item(self, Key=None, **kwargs):
        if str((Key or {}).get("databaseId", "")).endswith(sc.ARCHIVED_DATABASE_ID_SUFFIX):
            return {}
        return {"Item": {**self.record, **(Key or {})}}

    def query(self, **kwargs):
        if _names_archived(kwargs.get("KeyConditionExpression")):
            return {"Items": [], "Count": 0}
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


def _refuse_aws_call(self, operation_name, api_params):
    raise AssertionError(f"a real AWS call: {operation_name}")


def _isolate(monkeypatch, module, record):
    """Replaces the module's AWS objects, those of the handler modules it reads through (the compliance
    handlers' store), and its authorization entry points. Any AWS call left is refused."""
    monkeypatch.setattr("botocore.client.BaseClient._make_api_call", _refuse_aws_call)
    for value in list(vars(module).values()):
        if isinstance(value, types.ModuleType) and "handlers." in value.__name__:
            _replace_aws_objects(monkeypatch, value, record)
    _replace_aws_objects(monkeypatch, module, record)
    monkeypatch.setattr(module, "CasbinEnforcer", _Recorder)
    monkeypatch.setattr(module, "request_to_claims", lambda event: dict(CLAIMS))
    for name in ("log_action", "log_authorization", "log_authorization_api"):
        if hasattr(module, name):
            monkeypatch.setattr(module, name, MagicMock())


def _replace_aws_objects(monkeypatch, module, record):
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


_PATH_VALUES = {
    "{databaseId}": DATABASE_ID, "{assetId}": ASSET_ID, "{pipelineId}": PIPELINE_ID,
    "{workflowId}": WORKFLOW_ID, "{triggerType}": "fileUpload", "{templateId}": "scope-template",
    "{assetVersionId}": "1", "{versionId}": "scope-version", "{commentId}": "scope-comment",
    "{requestId}": REQUEST_ID, "{metadataSchemaId}": "scope-schema", "{proxy+}": "f1.txt",
}


def _event(method, template, body=None, query=None, proxy=None):
    path = template
    params = {}
    for key, value in {**_PATH_VALUES, **({"{proxy+}": proxy} if proxy else {})}.items():
        if key in template:
            path = path.replace(key, value)
            params[key.strip("{}").rstrip("+")] = value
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
    proxy: Optional[str] = None  # the {proxy+} file key, when the route needs a particular form

    @property
    def id(self):
        return f"{self.method} {self.template}"


_A = "/database/{databaseId}/assets/{assetId}"
_C = "/comments" + _A
_P = "/database/{databaseId}/pipelines/{pipelineId}"
_W = "/database/{databaseId}/workflows/{workflowId}"
_FILE = {"filePath": "/f1.txt"}
_MOVE = {"sourcePath": "/f1.txt", "destinationPath": "/f2.txt"}
_METADATA = {"metadata": [{"metadataKey": "k", "metadataValue": "v", "metadataValueType": "string"}]}
_FILE_METADATA = {**_METADATA, "filePath": "/f1.txt", "type": "metadata"}
_FILE_QUERY = {"filePath": "/f1.txt", "type": "metadata"}
_KEYS = {"metadataKeys": ["k"]}
_SCHEMA = {"schemaName": "scope-schema"}
_REASON = {"reason": "r"}

# One case per SCOPED_TIER_TWO_CHECKS entry, in the table's order.
CASES = [
    # databases/databaseService.py
    Case("databases.databaseService", "/database/{databaseId}", "GET"),
    Case("databases.databaseService", "/database/{databaseId}", "PUT",
         {"databaseId": DATABASE_ID, "description": "after"}),
    Case("databases.databaseService", "/database/{databaseId}", "DELETE"),
    # assets/assetService.py
    Case("assets.assetService", "/database/{databaseId}/assets", "GET"),
    Case("assets.assetService", _A, "GET"),
    Case("assets.assetService", _A, "PUT", {"description": "after"}),
    Case("assets.assetService", _A + "/archiveAsset", "DELETE", _REASON),
    # the archived forms: unarchive decides the archived record, delete the live and the archived
    Case("assets.assetService", _A + "/unarchiveAsset", "PUT", {"confirmUnarchive": True}),
    Case("assets.assetService", _A + "/deleteAsset", "DELETE",
         {"confirmPermanentDelete": True, "reason": "r"}),
    # assets/downloadAsset.py, streamAsset.py, streamAuxiliaryPreviewAsset.py, assetExportService.py,
    # assetHistory.py, zipDownloadService.py
    Case("assets.downloadAsset", _A + "/download", "POST", {"downloadType": "assetFile", "key": "/f1.txt"}),
    Case("assets.streamAsset", _A + "/download/stream/{proxy+}", "GET"),
    Case("assets.streamAsset", _A + "/download/stream/{proxy+}", "HEAD"),
    Case("assets.streamAuxiliaryPreviewAsset", _A + "/auxiliaryPreviewAssets/stream/{proxy+}", "GET",
         proxy="f1.txt/preview/p.png"),
    Case("assets.streamAuxiliaryPreviewAsset", _A + "/auxiliaryPreviewAssets/stream/{proxy+}", "HEAD",
         proxy="f1.txt/preview/p.png"),
    Case("assets.assetExportService", _A + "/export", "POST", {}),
    Case("assets.assetHistory", _A + "/assetHistory", "GET"),
    Case("zipDownloads.zipDownloadService", _A + "/download/zip", "GET"),
    Case("zipDownloads.zipDownloadService", _A + "/download/zip", "POST",
         {"selection": [{"type": "asset", "relativePath": "/"}]}),
    Case("zipDownloads.zipDownloadService", _A + "/download/zip/{requestId}", "GET"),
    Case("zipDownloads.zipDownloadService", _A + "/download/zip/{requestId}", "DELETE"),
    Case("zipDownloads.zipDownloadService", _A + "/download/zip/{requestId}/url", "POST", {}),
    Case("zipDownloads.zipDownloadService", _A + "/download/zip-all-users", "GET"),
    # assets/assetFiles.py
    Case("assets.assetFiles", _A + "/listFiles", "GET"),
    Case("assets.assetFiles", _A + "/fileInfo", "GET", query=_FILE),
    Case("assets.assetFiles", _A + "/moveFile", "POST", _MOVE),
    Case("assets.assetFiles", _A + "/copyFile", "POST", _MOVE),
    Case("assets.assetFiles", _A + "/archiveFile", "DELETE", _FILE),
    Case("assets.assetFiles", _A + "/unarchiveFile", "POST", _FILE),
    Case("assets.assetFiles", _A + "/deleteFile", "DELETE", {**_FILE, "confirmPermanentDelete": True}),
    Case("assets.assetFiles", _A + "/deleteAssetPreview", "DELETE", {}),
    Case("assets.assetFiles", _A + "/deleteAuxiliaryPreviewAssetFiles", "DELETE", _FILE),
    Case("assets.assetFiles", _A + "/revertFileVersion/{versionId}", "POST", _FILE),
    Case("assets.assetFiles", _A + "/setPrimaryFile", "PUT", {**_FILE, "primaryType": "primary"}),
    Case("assets.assetFiles", _A + "/createFolder", "POST", {"relativeKey": "folder/"}),
    # assets/assetVersions.py
    Case("assets.assetVersions", _A + "/createVersion", "POST", {"comment": "c", "useLatestFiles": True}),
    Case("assets.assetVersions", _A + "/revertAssetVersion/{assetVersionId}", "POST", {"comment": "c"}),
    Case("assets.assetVersions", _A + "/getVersions", "GET"),
    Case("assets.assetVersions", _A + "/getVersion/{assetVersionId}", "GET"),
    Case("assets.assetVersions", _A + "/assetversions/{assetVersionId}", "PUT", {"comment": "c"}),
    Case("assets.assetVersions", _A + "/assetversions/{assetVersionId}/archive", "POST", {}),
    Case("assets.assetVersions", _A + "/assetversions/{assetVersionId}/unarchive", "POST", {}),
    # comments/
    Case("comments.commentService", _C, "GET"),
    Case("comments.addComment", _C, "POST", {"commentBody": "c", "assetVersionId": "1"}),
    Case("comments.commentService", _C + "/{commentId}", "GET"),
    Case("comments.editComment", _C + "/{commentId}", "PUT", {"commentBody": "c"}),
    Case("comments.commentService", _C + "/{commentId}", "DELETE"),
    # metadata/metadataService.py
    Case("metadata.metadataService", _A + "/metadata", "GET"),
    Case("metadata.metadataService", _A + "/metadata", "POST", _METADATA),
    Case("metadata.metadataService", _A + "/metadata", "PUT", _METADATA),
    Case("metadata.metadataService", _A + "/metadata", "DELETE", _KEYS),
    Case("metadata.metadataService", _A + "/metadata/file", "GET", query=_FILE_QUERY),
    Case("metadata.metadataService", _A + "/metadata/file", "POST", _FILE_METADATA),
    Case("metadata.metadataService", _A + "/metadata/file", "PUT", _FILE_METADATA),
    Case("metadata.metadataService", _A + "/metadata/file", "DELETE", {**_KEYS, **_FILE_QUERY}),
    Case("metadata.metadataService", "/database/{databaseId}/metadata", "GET"),
    Case("metadata.metadataService", "/database/{databaseId}/metadata", "POST", _METADATA),
    Case("metadata.metadataService", "/database/{databaseId}/metadata", "PUT", _METADATA),
    Case("metadata.metadataService", "/database/{databaseId}/metadata", "DELETE", _KEYS),
    # metadataschema/metadataSchemaService.py
    Case("metadataschema.metadataSchemaService",
         "/database/{databaseId}/metadataSchema/{metadataSchemaId}", "GET"),
    Case("metadataschema.metadataSchemaService",
         "/database/{databaseId}/metadataSchema/{metadataSchemaId}", "DELETE", {"confirmDelete": True}),
    # assetLinks/assetLinksService.py
    Case("assetLinks.assetLinksService", _A + "/asset-links", "GET"),
    # pipelines/pipelineService.py, pipelineTemplateService.py
    Case("pipelines.pipelineService", "/database/{databaseId}/pipelines", "GET"),
    Case("pipelines.pipelineService", "/database/{databaseId}/pipelines", "POST",
         {"databaseId": DATABASE_ID, "pipelineId": PIPELINE_ID, "pipelineName": PIPELINE_ID,
          "pipelineType": "standardFile",
          "executionType": "Lambda", "description": "d"}),
    Case("pipelines.pipelineService", _P, "GET"),
    Case("pipelines.pipelineService", _P, "PUT", {"description": "after"}),
    Case("pipelines.pipelineService", _P, "DELETE"),
    Case("pipelines.pipelineTemplateService", _P + "/templates", "GET"),
    Case("pipelines.pipelineTemplateService", _P + "/templates", "POST",
         {"templateId": "scope-template", "configFormat": "json", "configBody": "{}"}),
    Case("pipelines.pipelineTemplateService", _P + "/templates/{templateId}", "GET"),
    Case("pipelines.pipelineTemplateService", _P + "/templates/{templateId}", "PUT", {"description": "after"}),
    Case("pipelines.pipelineTemplateService", _P + "/templates/{templateId}", "DELETE"),
    Case("pipelines.pipelineTemplateService", _P + "/templates/{templateId}/tagSchema", "GET"),
    Case("pipelines.pipelineTemplateService", _P + "/templates/{templateId}/tagSchema", "PUT",
         {"tagSchema": []}),
    # workflows/workflowService.py, workflowTriggerService.py, executionService.py
    Case("workflows.workflowService", "/database/{databaseId}/workflows", "GET"),
    Case("workflows.workflowService", "/database/{databaseId}/workflows", "POST",
         {"databaseId": DATABASE_ID, "workflowId": WORKFLOW_ID, "workflowName": WORKFLOW_ID,
          "specifiedPipelines": [{"pipelineId": PIPELINE_ID}]}),
    Case("workflows.workflowService", _W, "GET"),
    Case("workflows.workflowService", _W, "PUT", {"description": "after"}),
    Case("workflows.workflowService", _W, "DELETE"),
    Case("workflows.workflowTriggerService", _W + "/triggers", "GET"),
    Case("workflows.workflowTriggerService", _W + "/triggers/{triggerType}", "GET"),
    Case("workflows.workflowTriggerService", _W + "/triggers/{triggerType}", "PUT", {"enabled": True}),
    Case("workflows.workflowTriggerService", _W + "/triggers/{triggerType}", "DELETE"),
    Case("workflows.executionService", _A + "/workflows/executions", "GET"),
    Case("workflows.executionService", _A + "/workflows/executions/{workflowId}", "GET"),
    # compliance/complianceSchemaBindingService.py
    Case("compliance.complianceSchemaBindingService", "/compliance/bind/{databaseId}", "GET"),
    Case("compliance.complianceSchemaBindingService", "/compliance/bind/{databaseId}", "PUT", _SCHEMA),
    Case("compliance.complianceSchemaBindingService", "/compliance/bind/{databaseId}", "DELETE"),
    Case("compliance.complianceSchemaBindingService", "/compliance/bind/{databaseId}/{assetId}", "PUT",
         _SCHEMA),
    Case("compliance.complianceSchemaBindingService", "/compliance/bind/{databaseId}/{assetId}", "DELETE"),
    # compliance/complianceEvaluateService.py, complianceQuarantineService.py, complianceAuditService.py
    Case("compliance.complianceEvaluateService", "/compliance/evaluate/{databaseId}/{assetId}", "POST", {}),
    Case("compliance.complianceEvaluateService", "/compliance/evaluate/{databaseId}", "POST", {}),
    Case("compliance.complianceEvaluateService", "/compliance/evaluations/{databaseId}/{assetId}", "GET"),
    Case("compliance.complianceEvaluateService", "/compliance/state/{databaseId}/{assetId}", "GET"),
    Case("compliance.complianceEvaluateService", "/compliance/state/{databaseId}", "GET"),
    Case("compliance.complianceQuarantineService",
         "/compliance/quarantine/{databaseId}/{assetId}/release", "POST", _REASON),
    Case("compliance.complianceQuarantineService",
         "/compliance/quarantine/{databaseId}/{assetId}/exception", "POST", _REASON),
    Case("compliance.complianceQuarantineService",
         "/compliance/quarantine/{databaseId}/{assetId}/exception", "DELETE"),
    Case("compliance.complianceAuditService", "/compliance/audit/{databaseId}/{assetId}", "GET"),
]


def cases_for(directory):
    return [case for case in CASES if case.module.split(".")[0] == directory]


def run(monkeypatch, module, case, allow=0):
    """Runs the case's request through ``module.lambda_handler`` with its first ``allow`` Tier 2 checks
    allowed; returns the recorded checks and the response."""
    _isolate(monkeypatch, module, stored_record())
    _Recorder.calls = []
    _Recorder.allow = allow
    response = module.lambda_handler(
        _event(case.method, case.template, case.body, case.query, case.proxy), None)
    return list(_Recorder.calls), response


def first_check(monkeypatch, module, case):
    """Runs the case's request with every Tier 2 check refused; returns the recorded checks."""
    return run(monkeypatch, module, case)[0]


_ARCHIVED = DATABASE_ID + sc.ARCHIVED_DATABASE_ID_SUFFIX
# The database id a check's object carries, per record form: the live-and-archived form passes
# whichever record it finds, and the enforcer decides an archived one on both ids. An object a stored
# record decides carries that record's database, here the scope's.
_DATABASE_IDS = {sc.RECORD_LIVE: {DATABASE_ID}, sc.RECORD_ARCHIVED: {_ARCHIVED},
                 sc.RECORD_LIVE_AND_ARCHIVED: {DATABASE_ID, _ARCHIVED}, sc.RECORD_UNKNOWN: {DATABASE_ID}}


def _status(response):
    return response.get("statusCode") if isinstance(response, dict) else None


def assert_case(monkeypatch, module, case):
    """The handler's Tier 2 checks are the table's entry for the route, in order.

    Each check the scope reaches (a GLOBAL-only check does not apply to the scope's database) is
    matched by running the request with the checks before it allowed and it refused. A route with
    checks answers a refusal when its first check is refused; a route without (a list the handler
    filters per item) answers no refusal with every check refused.
    """
    entry = sc.SCOPED_TIER_TWO_CHECKS[(case.template, case.method)]
    calls, response = run(monkeypatch, module, case)
    if not entry:
        assert _status(response) not in (401, 403), (response, calls)
        return calls
    assert calls, f"{case.id} reached no Tier 2 check: {response}"
    assert _status(response) in (403, 404), (response, calls)
    reached = [check for check in entry if check.when != sc.WHEN_GLOBAL_DATABASE]
    _assert_check(case, calls[0], reached[0], calls)
    # A later check is the next one the handler makes once the earlier ones pass, skipping the checks
    # on an object the request body names, which the table leaves out.
    index = 0
    for expected in reached[1:]:
        while True:
            index += 1
            assert index < 8, f"{case.id} reached no {expected} in its first 8 checks: {calls}"
            calls, response = run(monkeypatch, module, case, allow=index)
            assert len(calls) > index, f"{case.id} reached no {expected}: {response} {calls}"
            if _matches(calls[index], expected):
                break
    return calls


def _matches(call, expected):
    obj, action = call
    return ((obj.get("object__type"), action) == (expected.object_type, expected.action)
            and obj.get("databaseId") in _DATABASE_IDS[expected.record])


def _assert_check(case, call, expected, calls):
    obj, action = call
    assert (obj.get("object__type"), action) == (expected.object_type, expected.action), (case.id, calls)
    assert obj.get("databaseId") in _DATABASE_IDS[expected.record], (case.id, calls)
