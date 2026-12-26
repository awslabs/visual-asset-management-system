# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Drives one route's handler through its Tier 2 checks, for the scoped-listing table tests.

``backend/common/auth/scopedListingChecks.py`` names, per route and method, the object type and
action of each check the handler passes to ``CasbinEnforcer.enforce``. ``run`` calls a handler's
``lambda_handler`` with Tier 1 allowed, the first ``allow`` Tier 2 checks allowed and the rest refused
and recorded, and the tables answering one stored record for the requested ids (no AWS call is let
through). ``assert_case`` refuses every check and compares the first with the entry's first; then it
allows every check and requires the handler's whole sequence of checks to be the entry's, in order,
with nothing missing at the end, apart from the checks the case names as checks on a body-named
object or per item of the answer. A case can add an archived-record pass and a GLOBAL pass. A route
whose entry is empty (a list the handler filters per item) must answer no refusal. There is one case
per table entry, listed here once so ``test_routes_allowed_scope.py`` can check that; each handler
directory's test module runs its own cases, under the conftest that lets its handlers import.
"""

import importlib.util
import json
import os
import sys
import types
from typing import NamedTuple, Optional, Tuple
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
    # The operation names of the real AWS calls the run made, each refused (``_refuse_aws_call``), and
    # the exception types the handler answered 500 for.
    aws_calls = []
    errors = []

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


# The pass a case runs in: the scope's database (GLOBAL for an entry with a GLOBAL-only check),
# whether the stored record is live or archived (for an entry that acts on either), and whether the
# tables accept writes (only when every check is allowed, so the handler can go on past its first write).
_PASS = {"database": DATABASE_ID, "archived": False, "writes": False}


def _scope_database():
    return _PASS["database"]


def _stored_database():
    database = _PASS["database"]
    return database + sc.ARCHIVED_DATABASE_ID_SUFFIX if _PASS["archived"] else database


def _is_archived_id(database_id):
    return str(database_id or "").endswith(sc.ARCHIVED_DATABASE_ID_SUFFIX)


def stored_reader(databaseId, assetId, showArchived=False, *args, **kwargs):
    """A record reader for a handler's own asset lookup: the live record in a live pass; in an
    archived pass nothing unless the archive is asked for, then the archived record."""
    if not _PASS["archived"]:
        return {**stored_record(), "databaseId": databaseId, "assetId": assetId}
    if not (showArchived or _is_archived_id(databaseId)):
        return None
    archived = databaseId if _is_archived_id(databaseId) else databaseId + sc.ARCHIVED_DATABASE_ID_SUFFIX
    return {**stored_record(), "databaseId": archived, "assetId": assetId}


def stored_record():
    return {"databaseId": _stored_database(), "assetId": ASSET_ID, "assetName": ASSET_ID,
            "pipelineId": PIPELINE_ID, "workflowId": WORKFLOW_ID, "pipelineName": PIPELINE_ID,
            "workflowName": WORKFLOW_ID, "assetType": "folder", "tags": [], "description": "d",
            "isDistributable": True, "bucketId": "b", "triggerType": "fileUpload",
            "dateCreated": "2026-01-01T00:00:00Z", "metadataSchemaEntityType": "assetMetadata",
            "schemaName": "scope-schema", "bucketName": "scope-bucket", "baseAssetsPrefix": "/",
            "assetLocation": {"Key": ASSET_ID + "/"},
            "schemaBody": json.dumps({"schemaFormat": "vams-rules-v1", "rules": []})}


def _condition_values(condition):
    if condition is None or not hasattr(condition, "get_expression"):
        return
    for value in condition.get_expression().get("values", ()):
        yield value
        yield from _condition_values(value)


def _names_archived(condition):
    """Whether a key condition names an archived partition."""
    return any(isinstance(value, str) and value.endswith(sc.ARCHIVED_DATABASE_ID_SUFFIX)
               for value in _condition_values(condition))


def _names_scope_database(condition):
    """Whether a key condition names the scope's database (live or archived), as a key or a key prefix;
    a query on another key (a bucket id) answers the stored record in either pass."""
    database = _scope_database()
    return any(isinstance(value, str) and (value == database or value.startswith(database + ":")
                                           or value.startswith(database + sc.ARCHIVED_DATABASE_ID_SUFFIX))
               for value in _condition_values(condition))


class _Table:
    """Answers the stored record, with the requested key's values, for a key of the pass's record
    form (live, or archived in an archived pass; the other partition holds nothing); refuses any
    write."""

    def __init__(self, record):
        self.record = record

    def get_item(self, Key=None, **kwargs):
        if "databaseId" in (Key or {}) and _is_archived_id(Key["databaseId"]) != _PASS["archived"]:
            return {}
        return {"Item": {**self.record, **(Key or {})}}

    def query(self, **kwargs):
        condition = kwargs.get("KeyConditionExpression")
        if _names_scope_database(condition) and _names_archived(condition) != _PASS["archived"]:
            return {"Items": [], "Count": 0}
        return {"Items": [dict(self.record)], "Count": 1}

    def scan(self, **kwargs):
        return {"Items": [dict(self.record)], "Count": 1}

    def _write(self, **kwargs):
        if not _PASS["writes"]:
            raise AssertionError("a refused request wrote")
        return {"Attributes": dict(self.record)}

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


def _from_the_audit_logger(client):
    """Whether a call on ``client`` is a CloudWatch Logs call made by the audit logger's own code
    (customLogging/auditLogging.py, in whichever copy of it the handler loaded)."""
    service = getattr(getattr(getattr(client, "meta", None), "service_model", None), "service_name", None)
    if service != "logs":
        return False
    frame = sys._getframe(2)
    while frame is not None:
        if frame.f_globals.get("__name__", "").endswith("customLogging.auditLogging"):
            return True
        frame = frame.f_back
    return False


def _refuse_aws_call(self, operation_name, api_params):
    # The audit logger writes to CloudWatch Logs only when the AUDIT_LOG_* names resolve, which the
    # tests/common audit tests set at import and never restore: in a full run every worker has them, in
    # a run of the tie modules alone none does. Its writes are refused like every call but not recorded
    # as a cause; any other call, a CloudWatch Logs call from other code included, is recorded.
    if not _from_the_audit_logger(self):
        _Recorder.aws_calls.append(operation_name)
    raise AssertionError(f"a real AWS call: {operation_name}")


def _recording_internal_error(internal_error):
    """The handler's 500 answer, recording the type of the exception it answers for."""
    def recording(*args, **kwargs):
        error = sys.exc_info()[1]
        if error is not None:
            _Recorder.errors.append(type(error).__name__)
        return internal_error(*args, **kwargs)
    return recording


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
    if callable(getattr(module, "internal_error", None)):
        monkeypatch.setattr(module, "internal_error", _recording_internal_error(module.internal_error))
    # The asset history helper writes through its own table, which another test may have left unset
    # or mocked on its module; stand it in, so the history write is the same in every test order.
    for value in list(vars(module).values()):
        if getattr(value, "__module__", None) == "common.assetHistory" and hasattr(value, "__globals__"):
            monkeypatch.setitem(value.__globals__, "asset_history_table", _Table(record))
    for name in ("log_action", "log_authorization", "log_authorization_api"):
        if hasattr(module, name):
            monkeypatch.setattr(module, name, MagicMock())


_DYNAMODB_PATH = os.path.join(os.path.dirname(__file__), "..", "..", "..", "backend", "common", "dynamodb.py")
_dynamodb_spec = importlib.util.spec_from_file_location("_common_dynamodb_for_handler_tests", _DYNAMODB_PATH)
_dynamodb = importlib.util.module_from_spec(_dynamodb_spec)
_dynamodb_spec.loader.exec_module(_dynamodb)


def _replace_aws_objects(monkeypatch, module, record):
    for attr, value in list(vars(module).items()):
        type_name = type(value).__name__
        cls_module = type(value).__module__ or ""
        stand_in = isinstance(value, MagicMock)  # a module loaded with boto3 stubbed
        # A table another test left on a shared handler copy (a fake with get_item) is replaced too.
        if type_name == "dynamodb.Table" or (
                attr.endswith("_table") and (stand_in or hasattr(value, "get_item"))):
            monkeypatch.setattr(module, attr, _Table(record))
        elif type_name == "dynamodb.ServiceResource" or (stand_in and attr == "dynamodb"):
            monkeypatch.setattr(module, attr, _Resource(record))
        elif (cls_module.startswith("botocore.client") or type_name == "RegionRoutingS3Client"
              or (stand_in and (attr.endswith("_client") or attr == "s3"))):
            # A fresh mock, so a client another test configured on a shared handler copy answers
            # the same here whatever ran before.
            monkeypatch.setattr(module, attr, MagicMock(name=attr))
        elif stand_in and callable(getattr(_dynamodb, attr, None)):
            # tests/conftest.py stands a mock in for common.dynamodb, so a handler copy loaded while
            # it is registered binds mocks for its helpers; bind the real ones, so the allow-all
            # answer does not depend on which copy a test loaded.
            monkeypatch.setattr(module, attr, getattr(_dynamodb, attr))


_PATH_VALUES = {
    "{databaseId}": DATABASE_ID, "{assetId}": ASSET_ID, "{pipelineId}": PIPELINE_ID,
    "{workflowId}": WORKFLOW_ID, "{triggerType}": "fileUpload", "{templateId}": "scope-template",
    "{assetVersionId}": "1", "{versionId}": "scope-version", "{commentId}": "scope-comment",
    "{requestId}": REQUEST_ID, "{metadataSchemaId}": "scope-schema", "{proxy+}": "f1.txt",
}


def _event(method, template, body=None, query=None, proxy=None):
    path = template
    params = {}
    values = {**_PATH_VALUES, "{databaseId}": _scope_database(), **({"{proxy+}": proxy} if proxy else {})}
    if body is not None:
        # A body that names the scope's database names the pass's.
        body = {key: (_scope_database() if value == DATABASE_ID else value) for key, value in body.items()}
    for key, value in values.items():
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
    # (object type, action) of the handler's checks on an object the request body names, which the
    # table leaves out; every other check the handler makes must be the entry's, in order.
    skip: Tuple[Tuple[str, str], ...] = ()
    # (object type, action) of the checks the handler makes per item of what it returns: refusing one
    # leaves the item out and does not refuse the request.
    per_item: Tuple[Tuple[str, str], ...] = ()
    # The passes beyond the live scope's database: "archived" (an archived stored record) and "global".
    passes: Tuple[str, ...] = ()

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
         {"confirmPermanentDelete": True, "reason": "r"}, passes=("archived",)),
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
    # usageMetrics/usageMetricsService.py: GET on the asset, then the edit check that only decides whether
    # the last actor is shown (refusing it still answers the metrics).
    Case("usageMetrics.usageMetricsService", _A + "/metrics", "GET", per_item=(("asset", "PUT"),)),
    Case("usageMetrics.usageMetricsService", _A + "/metrics/files", "GET", per_item=(("asset", "PUT"),)),
    # usageMetrics/favoritesService.py: GET on the asset, for the add and the remove
    Case("usageMetrics.favoritesService", _A + "/favorite", "PUT"),
    Case("usageMetrics.favoritesService", _A + "/favorite", "DELETE"),
    # The zip listing decides each listed request's asset on its own (a refused row is left out).
    Case("zipDownloads.zipDownloadService", _A + "/download/zip", "GET", per_item=(("asset", "GET"),)),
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
    Case("pipelines.pipelineService", "/database/{databaseId}/pipelines", "GET", passes=("global",)),
    Case("pipelines.pipelineService", "/database/{databaseId}/pipelines", "POST",
         {"databaseId": DATABASE_ID, "pipelineId": PIPELINE_ID, "pipelineName": PIPELINE_ID,
          "pipelineType": "standardFile",
          "executionType": "Lambda", "description": "d"}, passes=("global",)),
    Case("pipelines.pipelineService", _P, "GET"),
    # The second PUT is on the pipeline as the body leaves it.
    Case("pipelines.pipelineService", _P, "PUT", {"description": "after"}, skip=(("pipeline", "PUT"),)),
    Case("pipelines.pipelineService", _P, "DELETE"),
    Case("pipelines.pipelineTemplateService", _P + "/templates", "GET"),
    Case("pipelines.pipelineTemplateService", _P + "/templates", "POST",
         {"templateId": "scope-template", "templateName": "scope-template", "configFormat": "json",
          "configBody": "{}"}, passes=("global",)),
    Case("pipelines.pipelineTemplateService", _P + "/templates/{templateId}", "GET"),
    Case("pipelines.pipelineTemplateService", _P + "/templates/{templateId}", "PUT", {"description": "after"}),
    Case("pipelines.pipelineTemplateService", _P + "/templates/{templateId}", "DELETE", passes=("global",)),
    Case("pipelines.pipelineTemplateService", _P + "/templates/{templateId}/tagSchema", "GET"),
    Case("pipelines.pipelineTemplateService", _P + "/templates/{templateId}/tagSchema", "PUT",
         {"tagSchema": []}),
    # workflows/workflowService.py, workflowTriggerService.py, executionService.py
    Case("workflows.workflowService", "/database/{databaseId}/workflows", "GET", passes=("global",)),
    Case("workflows.workflowService", "/database/{databaseId}/workflows", "POST",
         {"databaseId": DATABASE_ID, "workflowId": WORKFLOW_ID, "workflowName": WORKFLOW_ID,
          "specifiedPipelines": [{"pipelineId": PIPELINE_ID}]}),
    Case("workflows.workflowService", _W, "GET"),
    # The second PUT is on the workflow as the body leaves it.
    Case("workflows.workflowService", _W, "PUT", {"description": "after"}, skip=(("workflow", "PUT"),)),
    Case("workflows.workflowService", _W, "DELETE"),
    Case("workflows.workflowTriggerService", _W + "/triggers", "GET"),
    Case("workflows.workflowTriggerService", _W + "/triggers/{triggerType}", "GET"),
    Case("workflows.workflowTriggerService", _W + "/triggers/{triggerType}", "PUT", {"enabled": True}),
    Case("workflows.workflowTriggerService", _W + "/triggers/{triggerType}", "DELETE"),
    Case("workflows.executionService", _A + "/workflows/executions", "GET"),
    Case("workflows.executionService", _A + "/workflows/executions/{workflowId}", "GET"),
    # compliance/complianceSchemaBindingService.py
    # The database's binding answer lists its assets' bindings, each decided on its asset.
    Case("compliance.complianceSchemaBindingService", "/compliance/bind/{databaseId}", "GET",
         per_item=(("asset", "GET"),)),
    # A binding PUT also reads the schema its body names.
    Case("compliance.complianceSchemaBindingService", "/compliance/bind/{databaseId}", "PUT", _SCHEMA,
         skip=(("complianceSchema", "GET"),)),
    Case("compliance.complianceSchemaBindingService", "/compliance/bind/{databaseId}", "DELETE"),
    Case("compliance.complianceSchemaBindingService", "/compliance/bind/{databaseId}/{assetId}", "PUT",
         _SCHEMA, skip=(("complianceSchema", "GET"),)),
    Case("compliance.complianceSchemaBindingService", "/compliance/bind/{databaseId}/{assetId}", "DELETE"),
    # compliance/complianceEvaluateService.py, complianceQuarantineService.py, complianceAuditService.py
    Case("compliance.complianceEvaluateService", "/compliance/evaluate/{databaseId}/{assetId}", "POST", {}),
    # A database-wide evaluation and state listing decide each asset on its own.
    Case("compliance.complianceEvaluateService", "/compliance/evaluate/{databaseId}", "POST", {},
         per_item=(("asset", "GET"),)),
    Case("compliance.complianceEvaluateService", "/compliance/evaluations/{databaseId}/{assetId}", "GET"),
    Case("compliance.complianceEvaluateService", "/compliance/state/{databaseId}/{assetId}", "GET"),
    Case("compliance.complianceEvaluateService", "/compliance/state/{databaseId}", "GET",
         per_item=(("asset", "GET"),)),
    Case("compliance.complianceQuarantineService",
         "/compliance/quarantine/{databaseId}/{assetId}/release", "POST", _REASON),
    Case("compliance.complianceQuarantineService",
         "/compliance/quarantine/{databaseId}/{assetId}/exception", "POST", _REASON),
    Case("compliance.complianceQuarantineService",
         "/compliance/quarantine/{databaseId}/{assetId}/exception", "DELETE"),
    Case("compliance.complianceAuditService", "/compliance/audit/{databaseId}/{assetId}", "GET"),
    # Then one per SCOPED_BODY_DATABASE_CHECKS entry: the body names the scope's database.
    # assets/createAsset.py
    Case("assets.createAsset", "/assets", "POST",
         {"databaseId": DATABASE_ID, "assetName": "a new asset", "description": "a new asset",
          "isDistributable": True}),
]


def entry_for(case):
    """The table entry a case drives: its route's SCOPED_TIER_TWO_CHECKS entry, or the checks of its
    SCOPED_BODY_DATABASE_CHECKS entry."""
    key = (case.template, case.method)
    if key in sc.SCOPED_TIER_TWO_CHECKS:
        return sc.SCOPED_TIER_TWO_CHECKS[key]
    return sc.SCOPED_BODY_DATABASE_CHECKS[key].checks


def cases_for(directory):
    return [case for case in CASES if case.module.split(".")[0] == directory]


# What a case's allow-all pass answers when it is not a plain success, per case id: a (status, cause)
# pair for every pass, or a dict of them per pass ("live", "archived", "global"); see ``outcome`` for the
# cause. With every check allowed the handler runs on the stand-in tables (one stored record answering
# every read, writes accepted) and mocked S3 clients, and any other real AWS call is refused. Where that
# stops the handler before its last step, the stop and its cause are declared here, so a run that stops
# anywhere else, or at the same status for another cause, fails; a check the handler makes only after a
# declared stop is not compared with the entry.
ALLOW_ALL_STOPS = {
    # A success that is not 200: a database binding is accepted and applied to its assets afterwards.
    "PUT /compliance/bind/{databaseId}": (202, ""),
    # A real read the harness refuses (a client it does not stand in): the database-wide evaluation's
    # asset row check (complianceTrigger.asset_row_exists) and a comment's own read
    # (commentService.get_single_comment).
    "POST /compliance/evaluate/{databaseId}": (500, "GetItem"),
    "PUT /comments/database/{databaseId}/assets/{assetId}/{commentId}": (500, "GetItem"),
    # The one stored record answers every read: a create finds its id taken, a database finds
    # workflows, a state-specific route finds the asset in another state, a history listing finds no
    # history fields, a zip finds no files and its archive no finished state.
    "PUT /database/{databaseId}/assets/{assetId}/unarchiveAsset": (
        400, "VAMS General Error: Asset is not archived. Only archived assets can be unarchived."),
    "DELETE /database/{databaseId}/assets/{assetId}/deleteAssetPreview": (
        400, "VAMS General Error: Asset scope-asset does not have a preview file"),
    "GET /database/{databaseId}/assets/{assetId}/assetHistory": (
        400, "historyRecordId: field required; recordDate: field required; changeSource: field required; "
             "changeUserId: field required"),
    "DELETE /database/{databaseId}": (400, "Database contains active workflows"),
    "POST /database/{databaseId}/pipelines": (400, "A pipeline with this ID already exists."),
    "POST /database/{databaseId}/pipelines/{pipelineId}/templates": (400, "A template with this ID already exists."),
    "POST /database/{databaseId}/workflows": (400, "A workflow with this ID already exists."),
    "POST /compliance/quarantine/{databaseId}/{assetId}/release": (400, "Asset is not quarantined"),
    "POST /compliance/quarantine/{databaseId}/{assetId}/exception": (
        400, "Cannot grant exception: asset is not quarantined"),
    "DELETE /compliance/quarantine/{databaseId}/{assetId}/exception": (400, "No active exception"),
    "POST /database/{databaseId}/assets/{assetId}/download/zip": (400, "A selected folder is empty or does not exist"),
    "POST /database/{databaseId}/assets/{assetId}/download/zip/{requestId}/url": (
        409, "The archive is not ready for download"),
    # A mocked S3 client answers a mock where the handler reads an object list, a head, a version list,
    # a presigned URL or a body.
    "POST /database/{databaseId}/assets/{assetId}/download": (400, "downloadUrl: str type expected"),
    "GET /database/{databaseId}/assets/{assetId}/download/stream/{proxy+}": (500, "TypeError"),
    "GET /database/{databaseId}/assets/{assetId}/auxiliaryPreviewAssets/stream/{proxy+}": (500, "TypeError"),
    "GET /database/{databaseId}/assets/{assetId}/fileInfo": (
        400, "contentType: str type expected; lastModified: str type expected; etag: str type expected; "
             "storageClass: str type expected; isArchived: value could not be parsed to a boolean; "
             "primaryType: str type expected"),
    "POST /database/{databaseId}/assets/{assetId}/moveFile": (
        400, "VAMS General Error: Cannot move or rename archived file. Unarchive it first."),
    "POST /database/{databaseId}/assets/{assetId}/copyFile": (
        400, "VAMS General Error: Destination file already exists."),
    "POST /database/{databaseId}/assets/{assetId}/unarchiveFile": (400, "VAMS General Error: File not found."),
    "DELETE /database/{databaseId}/assets/{assetId}/deleteFile": (400, "VAMS General Error: File not found."),
    "DELETE /database/{databaseId}/assets/{assetId}/deleteAuxiliaryPreviewAssetFiles": (
        400, "VAMS General Error: No auxiliary files found under prefix"),
    "POST /database/{databaseId}/assets/{assetId}/revertFileVersion/{versionId}": (
        400, "VAMS General Error: No version history found for file."),
    "PUT /database/{databaseId}/assets/{assetId}/setPrimaryFile": (
        400, "VAMS General Error: Cannot set primary type on archived file."),
    # Other stand-in answers a handler cannot use: a missing field (KeyError), the asset links
    # lookup, and a comment delete whose service answers its own 500 with no exception recorded.
    "POST /database/{databaseId}/assets/{assetId}/export": (
        400, "VAMS General Error: Error retrieving asset relationships"),
    "DELETE /database/{databaseId}/pipelines/{pipelineId}/templates/{templateId}": (500, "KeyError"),
    "PUT /database/{databaseId}/pipelines/{pipelineId}/templates/{templateId}/tagSchema": (500, "KeyError"),
    "GET /database/{databaseId}/assets/{assetId}/asset-links": (500, "KeyError"),
    # The required tag types read gets the stored record, which has no tagName.
    "POST /assets": (500, "KeyError"),
    "DELETE /comments/database/{databaseId}/assets/{assetId}/{commentId}": (500, "Internal Server Error"),
}

# The status a route answers when its first Tier 2 check is refused, where it is not 403: these routes
# answer a refused caller as if the object did not exist.
REFUSAL_STATUS = {
    "GET /database/{databaseId}": 404,
    "GET /database/{databaseId}/assets/{assetId}/download/zip": 404,
    "POST /database/{databaseId}/assets/{assetId}/download/zip": 404,
    "GET /database/{databaseId}/assets/{assetId}/download/zip/{requestId}": 404,
    "DELETE /database/{databaseId}/assets/{assetId}/download/zip/{requestId}": 404,
    "POST /database/{databaseId}/assets/{assetId}/download/zip/{requestId}/url": 404,
    "GET /database/{databaseId}/assets/{assetId}/download/zip-all-users": 404,
    # A caller who may not read the asset gets the answer for a missing asset.
    "GET /database/{databaseId}/assets/{assetId}/metrics": 404,
    "GET /database/{databaseId}/assets/{assetId}/metrics/files": 404,
    "PUT /database/{databaseId}/assets/{assetId}/favorite": 404,
    "DELETE /database/{databaseId}/assets/{assetId}/favorite": 404,
}


_SUCCESS = (200, "")


def _allow_all_outcome(case, database, archived):
    stop = ALLOW_ALL_STOPS.get(case.id, _SUCCESS)
    if isinstance(stop, tuple):
        return stop
    return stop.get("global" if database == "GLOBAL" else "archived" if archived else "live", _SUCCESS)


def _message(response):
    try:
        return str(json.loads(response.get("body") or "{}").get("message", ""))
    except (AttributeError, TypeError, ValueError):
        return ""


def outcome(response):
    """The last run's answer: its status and what caused it, which is the real AWS calls it made (each
    refused), else the type of the exception a 500 answers for, else the message of a non-2xx answer;
    empty for a 2xx that made no real call."""
    status = _status(response)
    if _Recorder.aws_calls:
        return status, ",".join(_Recorder.aws_calls)
    if status is not None and status >= 500 and _Recorder.errors:
        return status, _Recorder.errors[-1]
    if status is None or status >= 300:
        return status, _message(response)
    return status, ""


def _succeeded(response):
    """Whether the request answered a 2xx: what a refused per-item check, a refused Tier 1 check on
    another route and an empty entry's refused run must answer, so a refusal turned into a 404, 400 or
    500 fails too."""
    status = _status(response)
    return status is not None and 200 <= status < 300


ALLOW_ALL = 1000


def run(monkeypatch, module, case, allow=0, database=DATABASE_ID, archived=False):
    """Runs the case's request through ``module.lambda_handler`` with its first ``allow`` Tier 2 checks
    allowed, for the scope ``database`` and a live or archived stored record; returns the recorded
    checks and the response."""
    monkeypatch.setitem(_PASS, "database", database)
    monkeypatch.setitem(_PASS, "archived", archived)
    monkeypatch.setitem(_PASS, "writes", allow >= ALLOW_ALL)
    _isolate(monkeypatch, module, stored_record())
    _Recorder.calls = []
    _Recorder.allow = allow
    _Recorder.aws_calls = []
    _Recorder.errors = []
    try:
        response = module.lambda_handler(
            _event(case.method, case.template, case.body, case.query, case.proxy), None)
    finally:
        _PASS.update(database=DATABASE_ID, archived=False, writes=False)
    return list(_Recorder.calls), response


def first_check(monkeypatch, module, case):
    """Runs the case's request with every Tier 2 check refused; returns the recorded checks."""
    return run(monkeypatch, module, case)[0]


def _database_ids(record, database, archived):
    """The database id a check's object carries, per record form, in a pass for ``database`` with a
    live or an archived stored record. The live-and-archived form passes the record it finds; an
    object a stored record decides carries that record's database, here the scope's."""
    stored = database + sc.ARCHIVED_DATABASE_ID_SUFFIX
    return {sc.RECORD_LIVE: {database}, sc.RECORD_ARCHIVED: {stored},
            sc.RECORD_LIVE_AND_ARCHIVED: {stored if archived else database},
            sc.RECORD_UNKNOWN: {database}}[record]


def _status(response):
    return response.get("statusCode") if isinstance(response, dict) else None


def _passes(case, entry):
    """The passes a case is driven in: the scope's database with a live record, and those the case
    names: an archived stored record ("archived") and the GLOBAL database ("global"). The case, not
    the entry, names them, so an entry that loses its archived form, its GLOBAL-only check or its
    check skipped on GLOBAL still gets the pass that shows it; an entry with any of them must have its
    case name the pass."""
    if any(check.record == sc.RECORD_LIVE_AND_ARCHIVED for check in entry):
        assert "archived" in case.passes, f"{case.id}: the entry acts on either record, so name 'archived'"
    if any(check.when == sc.WHEN_GLOBAL_DATABASE for check in entry):
        assert "global" in case.passes, f"{case.id}: the entry has a GLOBAL-only check, so name 'global'"
    if any(check.when == sc.WHEN_NOT_GLOBAL_DATABASE for check in entry):
        assert "global" in case.passes, f"{case.id}: the entry has a check skipped on GLOBAL, so name 'global'"
    passes = [(DATABASE_ID, False)]
    if "archived" in case.passes:
        passes.append((DATABASE_ID, True))
    if "global" in case.passes:
        passes.append(("GLOBAL", False))
    return passes


def assert_case(monkeypatch, module, case):
    """The handler's Tier 2 checks are the table's entry for the route, in order, and no more.

    With every check refused, the first check is the entry's first and the request answers the route's
    refusal status (``REFUSAL_STATUS``, else 403); a route whose entry is empty, a list the handler
    filters per item, answers a 2xx instead. With every check allowed, the handler's whole sequence of
    checks, less those the case names as checks on a body-named object, is the entry's checks that apply
    to the pass, one for one, each with its object type, action, database id form and fixed field, and
    the request answers 200 with no real AWS call, or the stop ``ALLOW_ALL_STOPS`` declares for it with
    its cause. A dropped, added, reordered or changed check, trailing ones included, therefore fails, and
    so does a run that stops early or for another cause. Refusing a per-item check or a Tier 1 check on
    another route must still answer a 2xx. Each entry is driven in every pass ``_passes`` names.
    """
    entry = entry_for(case)
    calls, response = run(monkeypatch, module, case)
    if not entry:
        # A list filtered per item answers its (possibly empty) list, whatever is refused.
        assert _succeeded(response), (response, calls)
        return calls
    assert calls, f"{case.id} reached no Tier 2 check: {response}"
    assert _status(response) == REFUSAL_STATUS.get(case.id, 403), (response, calls)
    reached = [check for check in entry if check.when != sc.WHEN_GLOBAL_DATABASE]
    _assert_check(case, calls[0], reached[0], DATABASE_ID, False, calls)
    for database, archived in _passes(case, entry):
        expected = [check for check in entry
                    if (check.when != sc.WHEN_GLOBAL_DATABASE or database == "GLOBAL")
                    and (check.when != sc.WHEN_NOT_GLOBAL_DATABASE or database != "GLOBAL")]
        calls, response = run(monkeypatch, module, case, allow=ALLOW_ALL, database=database,
                              archived=archived)
        answered = outcome(response)
        where = f"{case.id} ({database}, {'archived' if archived else 'live'} record)"
        remaining = list(expected)
        for position, call in enumerate(calls):
            if remaining and _matches(call, remaining[0], database, archived):
                remaining.pop(0)
                continue
            kind = (call[0].get("object__type"), call[1])
            # An "api" object is a Tier 1 decision on another route (the zip list's per-row flags),
            # outside the Tier 2 table; like a per-item check, refusing it must not refuse the request.
            if kind in case.per_item or kind[0] == "api":
                # Refusing a per-item check leaves the item out; it does not refuse the request.
                _, refused = run(monkeypatch, module, case, allow=position, database=database,
                                 archived=archived)
                assert _succeeded(refused), (where, kind, refused)
                continue
            assert kind in case.skip, (
                f"{where}: check {position + 1} {call} is not the entry's next check "
                f"{remaining[:1]} and the case does not name it as a body-named or per-item check: {calls}")
        assert not remaining, f"{where}: the handler never made {remaining}: {calls} (response {response})"
        # A run that stops before the handler's last step hides any check after the stop, so the stop
        # and its cause are declared, and a stop at the same status for another cause fails too.
        assert answered == _allow_all_outcome(case, database, archived), (
            f"{where}: answered {answered} with every check allowed, not "
            f"{_allow_all_outcome(case, database, archived)} (ALLOW_ALL_STOPS): {response}")
    return calls


def _matches(call, expected, database, archived):
    obj, action = call
    fixed = expected.fixed_field
    return ((obj.get("object__type"), action) == (expected.object_type, expected.action)
            and obj.get("databaseId") in _database_ids(expected.record, database, archived)
            and (fixed is None or obj.get(fixed[0]) == fixed[1]))


def _assert_check(case, call, expected, database, archived, calls):
    obj, action = call
    assert (obj.get("object__type"), action) == (expected.object_type, expected.action), (case.id, calls)
    assert obj.get("databaseId") in _database_ids(expected.record, database, archived), (case.id, calls)
    if expected.fixed_field is not None:
        name, value = expected.fixed_field
        assert obj.get(name) == value, (case.id, name, calls)
