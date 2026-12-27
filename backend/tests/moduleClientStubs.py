# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Default answers for module-level AWS clients that handler tests reach without stubbing them (used by
backend/conftest.py).

Each entry in ``STUBS`` names one module-level client (by the module's source file and the attribute
that holds it), the operations a test reaches through it without a stub, and the error each one gets.
The answer is the one AWS gives when the resource does not exist: a DynamoDB table, an S3 object or
bucket, a Lambda function, an Amazon Cognito user, an event bus, a state machine, a log group. Every
path listed treats that error as non-critical (logs it, skips the step, or reports the resource as
missing), as it treats the same error from AWS.

``install()`` registers one ``before-call`` handler last on each botocore client a module loaded from a
listed source creates, and records that module. A handler registered last answers the way
``botocore.stub.Stubber`` does, so botocore still validates the parameters first, and a test's own
Stubber or handler answers before it. At call time it answers only when a test is running, moto is not
serving the client, the recording module's listed attribute holds the client at that moment (so a
module a test loads by path or reloads is still matched, from any thread), and the entry lists the
operation. A client a test creates and puts in that attribute is not answered. Any other request is not
answered, so it still reaches ``tests/awsRequestGuard.py`` and fails the test that sent it. Add an entry
only for a path that treats the not-found error as non-critical; a test that checks the path's own
behaviour stubs the client itself.
"""

import os
import sys
from contextlib import contextmanager
from unittest import mock

import botocore.client
from boto3.resources.base import ServiceResource
from botocore.awsrequest import AWSResponse

# (error code, message, HTTP status) as AWS answers for a resource that does not exist.
DYNAMODB_NO_TABLE = ("ResourceNotFoundException", "Requested resource not found", 400)
S3_NO_OBJECT = ("404", "Not Found", 404)  # a HEAD request's error has no body, so the code is the status
S3_NO_BUCKET = ("NoSuchBucket", "The specified bucket does not exist", 404)
LAMBDA_NO_FUNCTION = ("ResourceNotFoundException", "Function not found", 404)
COGNITO_NO_USER = ("UserNotFoundException", "User does not exist.", 400)
EVENTBRIDGE_NO_BUS = ("ResourceNotFoundException", "Event bus does not exist.", 400)
SFN_NO_STATE_MACHINE = ("StateMachineDoesNotExist", "State Machine Does Not Exist", 400)
LOGS_NO_LOG_GROUP = ("ResourceNotFoundException", "The specified log group does not exist.", 400)


class ModuleClientStub:
    """``attribute`` of the module loaded from ``source`` (relative to backend/backend) answers each
    operation in ``answers`` with its error."""

    def __init__(self, source, attribute, answers):
        self.source = source
        self.attribute = attribute
        self.answers = answers


STUBS = (
    # Ingestion ledger (common/workflows/executionOutputs.py) and the run's start date: best-effort reads
    # and writes, an unreadable ledger re-ingests and a missing start date is left out.
    ModuleClientStub("handlers/workflows/sfn/processWorkflowExecutionOutput.py", "dynamodb", {
        op: DYNAMODB_NO_TABLE
        for op in ("BatchWriteItem", "DeleteItem", "GetItem", "PutItem", "Query", "UpdateItem")}),
    # The HeadObject of a listed output without a version id, and the removal of a staged copy.
    ModuleClientStub("handlers/workflows/sfn/processWorkflowExecutionOutput.py", "s3c", {
        "HeadObject": S3_NO_OBJECT, "DeleteObject": S3_NO_BUCKET}),
    # A copy job's progress record.
    ModuleClientStub("handlers/assets/largeObjectCopy.py", "dynamodb", {"UpdateItem": DYNAMODB_NO_TABLE}),
    # The workflow definition, produced file versions, copy jobs and batch reads of an execution's details.
    ModuleClientStub("handlers/workflows/executionService.py", "dynamodb", {
        op: DYNAMODB_NO_TABLE for op in ("BatchGetItem", "GetItem", "Query")}),
    # The delayed sweep of an aborted copy job (common/largeObjectCopy.py schedule_delayed_sweep).
    ModuleClientStub("handlers/workflows/executionService.py", "sfn", {"StartExecution": SFN_NO_STATE_MACHINE}),
    # A run's log: the execution details and the error handler read it with FilterLogEvents.
    ModuleClientStub("handlers/workflows/executionService.py", "logs_client", {
        "FilterLogEvents": LOGS_NO_LOG_GROUP}),
    ModuleClientStub("handlers/workflows/sfn/handleExecutionError.py", "logs_client", {
        "FilterLogEvents": LOGS_NO_LOG_GROUP}),
    # The metadata service cross-call that reads an input's metadata.
    ModuleClientStub("handlers/workflows/executeWorkflow.py", "lambda_client", {"Invoke": LAMBDA_NO_FUNCTION}),
    # Version history, file metadata and attribution reads, and a marker's history row.
    ModuleClientStub("handlers/assets/assetFiles.py", "dynamodb", {
        op: DYNAMODB_NO_TABLE for op in ("BatchGetItem", "GetItem", "PutItem", "Query")}),
    # A version's own metadata (HeadObject) and the permanently-deleted check (ListObjectVersions).
    ModuleClientStub("handlers/assets/assetFiles.py", "s3_client", {
        "HeadObject": S3_NO_OBJECT, "ListObjectVersions": S3_NO_BUCKET}),
    # The caller's role assignments from the user roles table.
    ModuleClientStub("handlers/authz/__init__.py", "_dynamodb_client", {"Query": DYNAMODB_NO_TABLE}),
    # A subscriber's email address.
    ModuleClientStub("handlers/subscription/subscriptionService.py", "cognito_client", {
        "AdminGetUser": COGNITO_NO_USER}),
    # The revert-started provenance mark and a version's metadata row.
    ModuleClientStub("handlers/assets/assetVersions.py", "dynamodb", {
        op: DYNAMODB_NO_TABLE for op in ("GetItem", "UpdateItem")}),
    # The existing file metadata row of a delete.
    ModuleClientStub("handlers/metadata/metadataService.py", "dynamodb", {"GetItem": DYNAMODB_NO_TABLE}),
    # Workflows referencing a pipeline and its template count.
    ModuleClientStub("handlers/pipelines/pipelineService.py", "dynamodb", {"Query": DYNAMODB_NO_TABLE}),
    # Triggers and workflows referencing a template, and a template write.
    ModuleClientStub("handlers/pipelines/pipelineTemplateService.py", "dynamodb", {
        op: DYNAMODB_NO_TABLE for op in ("PutItem", "Query", "Scan")}),
    # Asset rows and the compliance asset state.
    ModuleClientStub("handlers/compliance/complianceEvaluationStore.py", "dynamodb", {
        op: DYNAMODB_NO_TABLE for op in ("GetItem", "UpdateItem")}),
    # The triggered workflow's row.
    ModuleClientStub("handlers/workflows/sfn/workflowTriggerDispatch.py", "dynamodb", {
        "GetItem": DYNAMODB_NO_TABLE}),
    # A pipeline execution's start date.
    ModuleClientStub("handlers/workflows/sfn/interimPipelineTracking.py", "dynamodb", {
        "UpdateItem": DYNAMODB_NO_TABLE}),
    # The Deadline Cloud job's sub-process registration event.
    ModuleClientStub("handlers/workflows/sfn/deadlineCloudJobCallback.py", "events_client", {
        "PutEvents": EVENTBRIDGE_NO_BUS}),
    # A large file's asynchronous upload outcome.
    ModuleClientStub("handlers/assets/sqsUploadFileLarge.py", "dynamodb", {"UpdateItem": DYNAMODB_NO_TABLE}),
    # The asset link row a delete reads.
    ModuleClientStub("handlers/assetLinks/assetLinksService.py", "dynamodb", {"GetItem": DYNAMODB_NO_TABLE}),
    # The HeadObject of an S3 event's object.
    ModuleClientStub("handlers/addon/physna/physnaFileSync.py", "_s3", {"HeadObject": S3_NO_OBJECT}),
    # The outbound sync record and the asset history record: both writes are best-effort.
    # Each module caches its table, which keeps the client it was built from when a test rebinds dynamodb.
    ModuleClientStub("common/syncTracking.py", "dynamodb", {"PutItem": DYNAMODB_NO_TABLE}),
    ModuleClientStub("common/syncTracking.py", "sync_tracking_outbound_table", {"PutItem": DYNAMODB_NO_TABLE}),
    ModuleClientStub("common/assetHistory.py", "dynamodb", {"PutItem": DYNAMODB_NO_TABLE}),
    ModuleClientStub("common/assetHistory.py", "asset_history_table", {"PutItem": DYNAMODB_NO_TABLE}),
)

_SOURCE_ROOT = os.path.realpath(os.path.join(os.path.dirname(__file__), os.pardir, "backend"))
_STUBS_BY_FILE = {}
for _stub in STUBS:
    _STUBS_BY_FILE.setdefault(os.path.join(_SOURCE_ROOT, *_stub.source.split("/")), []).append(_stub)
_real_paths = {}


def _real_path(path):
    real = _real_paths.get(path)
    if real is None:
        real = _real_paths[path] = os.path.realpath(path)
    return real


def _clients_of(value):
    """The botocore clients behind a module attribute: a client, a resource's client, or the clients of
    a region-routing S3 client. A mock holds none."""
    if isinstance(value, mock.Mock):
        return []
    if isinstance(value, botocore.client.BaseClient):
        return [value]
    if isinstance(value, ServiceResource):
        return _clients_of(value.meta.client)
    state = getattr(value, "__dict__", {})
    if "_default_client" in state:
        return _clients_of(state["_default_client"]) + [
            client for region_client in state.get("_clients_by_region", {}).values()
            for client in _clients_of(region_client)]
    return []


def _listed_module_on_stack(frame):
    """The globals of the innermost module on the stack that is loaded from a listed source, or None."""
    while frame is not None:
        path = frame.f_globals.get("__file__")
        if isinstance(path, str) and _real_path(path) in _STUBS_BY_FILE:
            return frame.f_globals
        frame = frame.f_back
    return None


def stub_for(request_signer, operation):
    """The entry for a call on the client that signs with ``request_signer`` (one per client): the client
    was created by a module loaded from a listed source, that module's listed attribute holds it, and the
    entry lists ``operation``; else None. The module is the one recorded when the client was created, so it
    is found however a test loaded or reloaded it, and from any thread."""
    state = getattr(request_signer, "_vams_created_in", None)
    for stub in _STUBS_BY_FILE.get(_real_path(state.get("__file__")), ()) if state else ():
        if operation in stub.answers and any(
                client._request_signer is request_signer for client in _clients_of(state.get(stub.attribute))):
            return stub
    return None


def _moto_serves(request_signer):
    """moto answers the requests of the client that signs with ``request_signer``: a mock is running, and
    the client was created after moto was imported (moto registers its handler on clients created from
    then on)."""
    stubber = getattr(sys.modules.get("moto.core.models"), "botocore_stubber", None)
    if not getattr(stubber, "enabled", False):
        return False
    try:
        return stubber in request_signer._event_emitter._emitter._handlers.prefix_search("before-send")
    except AttributeError:
        return True


_active = 0


def _answer(model, request_signer=None, **_kwargs):
    if not _active or _moto_serves(request_signer):
        return None
    stub = stub_for(request_signer, model.name)
    if stub is None:
        return None
    code, message, status = stub.answers[model.name]
    return (AWSResponse(None, status, {}, None),
            {"Error": {"Code": code, "Message": message}, "ResponseMetadata": {"HTTPStatusCode": status}})


_HANDLER_ID = "vams-tests-module-client-stubs"
_unwrapped_create_client = botocore.client.ClientCreator.create_client


def _create_client(self, *args, **kwargs):
    client = _unwrapped_create_client(self, *args, **kwargs)
    state = _listed_module_on_stack(sys._getframe(1))
    if state is not None:
        client._request_signer._vams_created_in = state
        client.meta.events.register_last("before-call", _answer, unique_id=_HANDLER_ID)
    return client


def install():
    """Register the answer on every client a listed module creates from now on, once per process."""
    if botocore.client.ClientCreator.create_client is not _create_client:
        botocore.client.ClientCreator.create_client = _create_client


@contextmanager
def active():
    """The entries answer while this is entered (the conftest enters it around every test)."""
    global _active
    _active += 1
    try:
        yield
    finally:
        _active -= 1
