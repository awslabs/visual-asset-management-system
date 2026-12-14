# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The pipeline, workflow and execution listings return opaque continuation tokens.

Each listing's NextToken is issued by common.pagingToken: the cursor inside it is unreadable, the
token is tied to the caller and the request that received it, and it expires. One class per listing:

  H8   GET /pipelines                                         (by-date index, every database)
  H9   GET /database/{databaseId}/pipelines                   (one database)
  H10  GET /workflows                                         (by-date index, every database)
  H11  GET /database/{databaseId}/workflows                   (one database)
  H12  GET /workflows/executions                              (by-date index, every asset)
  H13  GET /database/{databaseId}/assets/{assetId}/workflows/executions
  H14  GET /database/{databaseId}/workflows/{workflowId}/triggers

Every class runs the same six checks through the module's lambda_handler against a moto table, with a
caller who may read some rows and not others (the trigger listing is authorized on its workflow, so
there every row of the partition is listed):

  1. every token the listing returns is opaque: none of the table's key values can be read from it;
  2. the token presented by another caller is refused (400 "Invalid pagination token");
  3. the token presented on another route, with another path parameter or another filter is refused;
  4. a start token in the format listings issued before (base64 JSON of a real key) is refused;
  5. an expired token is refused;
  6. paging with a small page returns every listed row once, in the order of one large page, and every
     token in the walk is opaque.

and four key-read checks, with the key read from a Secrets Manager stand-in as a cold Lambda reads it:
a listing that fits one page reads no key; walking every page reads it once; a key that cannot be read
answers 500 naming nothing (when a token is issued and when one is presented), and the next request
reads it again.
"""

import contextlib
import json
import os
import time

import boto3
import pytest
from moto import mock_aws
from unittest.mock import MagicMock, patch

# executionService resolves its table names at import (same values as the other execution tests).
os.environ.setdefault("ASSET_STORAGE_TABLE_NAME", "t-assets")
os.environ.setdefault("WORKFLOW_EXECUTION_STORAGE_TABLE_V2_NAME", "t-exec-v2")
os.environ.setdefault("WORKFLOW_EXECUTION_INPUTS_STORAGE_TABLE_NAME", "t-wf-inputs")
os.environ.setdefault("PIPELINE_EXECUTIONS_STORAGE_TABLE_NAME", "t-pexec")
os.environ.setdefault("WORKFLOW_EXECUTION_CONFIGURATION_STORAGE_TABLE_NAME", "t-wf-cfg")
os.environ.setdefault("PIPELINE_EXECUTION_INPUT_FILES_STORAGE_TABLE_NAME", "t-pin-files")
os.environ.setdefault("PIPELINE_EXECUTION_INPUT_METADATA_STORAGE_TABLE_NAME", "t-pin-md")
os.environ.setdefault("PIPELINE_EXECUTION_INPUT_CONFIGURATION_STORAGE_TABLE_NAME", "t-pin-cfg")
os.environ.setdefault("PIPELINE_EXECUTION_OUTPUT_FILES_STORAGE_TABLE_NAME", "t-of")
os.environ.setdefault("PIPELINE_EXECUTION_OUTPUT_METADATA_STORAGE_TABLE_NAME", "t-om")
os.environ.setdefault("PIPELINE_EXECUTION_OUTPUT_RESULTS_STORAGE_TABLE_NAME", "t-or")
os.environ.setdefault("PIPELINE_EXECUTION_LOGS_STORAGE_TABLE_NAME", "t-logs")
os.environ.setdefault("WORKFLOW_STORAGE_TABLE_NAME", "t-workflows")
os.environ.setdefault("PIPELINE_STORAGE_TABLE_NAME", "t-pipelines")
os.environ.setdefault("EXECUTE_WORKFLOW_V2_LAMBDA_FUNCTION_NAME", "t-execv2")

from common import pagingToken  # noqa: E402
from backend.backend.handlers.pipelines import pipelineService as ps  # noqa: E402
from backend.backend.handlers.workflows import workflowService as ws  # noqa: E402
from backend.backend.handlers.workflows import executionService as es  # noqa: E402
from backend.backend.handlers.workflows import workflowTriggerService as wts  # noqa: E402
from backend.tests.pagingTokenAssertions import assert_token_reveals_nothing, legacy_token  # noqa: E402

PS = "backend.backend.handlers.pipelines.pipelineService"
WS = "backend.backend.handlers.workflows.workflowService"
ES = "backend.backend.handlers.workflows.executionService"
WTS = "backend.backend.handlers.workflows.workflowTriggerService"

# Long, distinctive values, so a match inside a token's random bytes or base64 text cannot happen by
# chance.
DB_OPEN = "dbopen-shared"
DB_HIDDEN = "dbhidden-restricted"
ASSET = "asset-one"
PINNED_START_DATE = "2026-01-01T00:00:00Z"


def _date(n):
    """A timestamp that sorts row n into place n of a newest-first index."""
    return f"2026-11-04T05:{59 - n:02d}:07Z"


def _claims(user):
    return {"tokens": [user], "roles": ["role-under-test"]}


def _event(path, query=None, path_params=None):
    return {
        "requestContext": {"http": {"method": "GET", "path": path}},
        "pathParameters": dict(path_params or {}),
        "queryStringParameters": dict(query) if query else None,
        "headers": {"authorization": "Bearer test-token"},
        "body": None,
    }


def _message(resp):
    return json.loads(resp["body"])["message"]


def _assert_refused(resp):
    assert resp["statusCode"] == 400, resp
    assert pagingToken.INVALID_TOKEN_MESSAGE in _message(resp), resp


def _allow_all():
    enforcer = MagicMock()
    enforcer.enforceAPI.return_value = True
    enforcer.enforce.return_value = True
    return enforcer


SECRET_ARN = "arn:aws:secretsmanager:us-east-1:000000000000:secret:paging-test"  # placeholder, tests only  # pragma: allowlist secret - test fixture, a placeholder secret ARN in the all-zero account, not a credential


@pytest.fixture
def secret_client(monkeypatch):
    """The process reads its key from this Secrets Manager stand-in, as a cold Lambda would."""
    pagingToken._state.update(key=None, aead=None, aead_key=None, client=None, failure=None)
    monkeypatch.setattr(pagingToken, "KEY_FAILURE_RETRY_SECONDS", 0.0)
    monkeypatch.setenv(pagingToken.SECRET_ARN_ENV, SECRET_ARN)
    client = MagicMock()
    client.get_secret_value.return_value = {"SecretString": "k" * 64}
    with patch("boto3.client", return_value=client):
        yield client


@contextlib.contextmanager
def _later():
    """The clock the token module reads, moved past a token's lifetime."""
    future = time.time() + pagingToken.TOKEN_TTL_SECONDS + 5
    with patch("common.pagingToken.time.time", return_value=future):
        yield


def _walk(request, query, ids, max_pages=30):
    """Every page of a listing from the first, each NextToken passed back as startingToken.
    Returns (the ids listed, in order, and every token issued)."""
    listed, tokens, token = [], [], None
    for _ in range(max_pages):
        page_query = dict(query)
        if token:
            page_query["startingToken"] = token
        resp = request(page_query)
        assert resp["statusCode"] == 200, resp
        message = _message(resp)
        listed.extend(ids(message))
        token = message.get("NextToken")
        if not token:
            return listed, tokens
        tokens.append(token)
    raise AssertionError("paging did not end")


def _create_table(resource, name, hash_key, range_key, index_name, index_hash, index_range):
    return resource.create_table(
        TableName=name, BillingMode="PAY_PER_REQUEST",
        KeySchema=[{"AttributeName": hash_key, "KeyType": "HASH"},
                   {"AttributeName": range_key, "KeyType": "RANGE"}],
        AttributeDefinitions=[{"AttributeName": a, "AttributeType": "S"}
                              for a in (hash_key, range_key, index_hash, index_range)],
        GlobalSecondaryIndexes=[{
            "IndexName": index_name,
            "KeySchema": [{"AttributeName": index_hash, "KeyType": "HASH"},
                          {"AttributeName": index_range, "KeyType": "RANGE"}],
            "Projection": {"ProjectionType": "ALL"}}])


class _SealedTokenContract:
    """The six checks. A subclass names its listing through `request`, `ids` and the attributes."""

    # A page that ends on the row WITHHELD names.
    FIRST_PAGE = {}
    # The page used to walk the whole listing, and the one large page it is compared against.
    WALK_PAGE = {}
    FULL_PAGE = {}
    # The ids the caller may read, in listing order.
    ALLOWED_IN_ORDER = []
    # The key attribute values of the row FIRST_PAGE ends on, which the caller may not read.
    WITHHELD = ()
    # The key attribute values of every row the caller may not read.
    ALL_WITHHELD = ()
    # A real key, as a start token in the format listings issued before would carry it.
    LEGACY_CURSOR = {}
    # The other routes, path parameters or filters `request` can present a token on.
    OTHER_SCOPES = ()

    def request(self, store, query, user="alice", scope=None, full=False):
        raise NotImplementedError

    def ids(self, message):
        raise NotImplementedError

    def _first_page(self, store):
        resp = self.request(store, self.FIRST_PAGE)
        assert resp["statusCode"] == 200, resp
        message = _message(resp)
        assert message.get("NextToken"), message
        return message

    def _replay(self, store, token, **kwargs):
        return self.request(store, dict(self.FIRST_PAGE, startingToken=token), **kwargs)

    def test_every_token_is_opaque(self, store):
        message = self._first_page(store)
        assert set(self.ids(message)) <= set(self.ALLOWED_IN_ORDER), message
        assert_token_reveals_nothing(message["NextToken"], *self.WITHHELD)

    def test_the_token_is_refused_for_another_caller(self, store):
        token = self._first_page(store)["NextToken"]
        assert self._replay(store, token)["statusCode"] == 200
        _assert_refused(self._replay(store, token, user="bob"))

    def test_the_token_is_refused_on_another_route_or_scope(self, store):
        token = self._first_page(store)["NextToken"]
        assert self._replay(store, token)["statusCode"] == 200
        assert self.OTHER_SCOPES
        for scope in self.OTHER_SCOPES:
            _assert_refused(self._replay(store, token, scope=scope))

    def test_a_token_in_the_earlier_format_is_refused(self, store):
        _assert_refused(self._replay(store, legacy_token(self.LEGACY_CURSOR)))

    def test_an_expired_token_is_refused(self, store):
        token = self._first_page(store)["NextToken"]
        assert self._replay(store, token)["statusCode"] == 200
        with _later():
            _assert_refused(self._replay(store, token))

    def test_every_page_returns_each_allowed_row_once_in_order(self, store):
        full_resp = self.request(store, self.FULL_PAGE, full=True)
        assert full_resp["statusCode"] == 200, full_resp
        full = self.ids(_message(full_resp))
        assert full == self.ALLOWED_IN_ORDER
        assert not _message(full_resp).get("NextToken")

        walked, tokens = _walk(lambda q: self.request(store, q), self.WALK_PAGE, self.ids)

        assert walked == full
        assert tokens, "the walk never paged, so it checks nothing"
        for token in tokens:
            assert_token_reveals_nothing(token, *self.ALL_WITHHELD)

    # Key reads: the process reads its key from Secrets Manager (secret_client) as a cold Lambda would.

    def test_a_listing_on_one_page_reads_no_key(self, store, secret_client):
        resp = self.request(store, self.FULL_PAGE, full=True)
        assert resp["statusCode"] == 200, resp
        assert not _message(resp).get("NextToken")
        assert secret_client.get_secret_value.call_count == 0

    def test_walking_every_page_reads_the_key_once(self, store, secret_client):
        pages, token = 0, None
        while True:
            query = dict(self.WALK_PAGE)
            if token:
                query["startingToken"] = token
            resp = self.request(store, query)
            assert resp["statusCode"] == 200, resp
            pages += 1
            token = _message(resp).get("NextToken")
            if not token:
                break
            assert pages < 30, "paging did not end"
        assert pages > 2
        assert secret_client.get_secret_value.call_count == 1

    def test_an_unreadable_key_is_a_500_naming_nothing_and_the_next_request_tries_again(
            self, store, secret_client):
        secret_client.get_secret_value.side_effect = [
            RuntimeError(f"AccessDeniedException on {SECRET_ARN}"), {"SecretString": "k" * 64}]
        resp = self.request(store, self.FIRST_PAGE)
        assert resp["statusCode"] == 500, resp
        text = resp["body"]
        assert SECRET_ARN not in text and "AccessDenied" not in text and "secret" not in text.lower()
        # No token, and no cursor in the clear in its place.
        assert "NextToken" not in text
        for value in self.WITHHELD:
            assert str(value) not in text
        assert pagingToken._state["key"] is None
        resp = self.request(store, self.FIRST_PAGE)
        assert resp["statusCode"] == 200 and _message(resp).get("NextToken"), resp
        assert secret_client.get_secret_value.call_count == 2

    def test_an_unreadable_key_is_a_500_when_a_token_is_presented(self, store, secret_client):
        token = self._first_page(store)["NextToken"]
        pagingToken._state.update(key=None, aead=None, aead_key=None)
        secret_client.get_secret_value.side_effect = RuntimeError(f"AccessDeniedException on {SECRET_ARN}")
        resp = self._replay(store, token)
        # A server fault, not a refused token and not a page read from an unchecked cursor.
        assert resp["statusCode"] == 500, resp
        assert SECRET_ARN not in resp["body"] and "secret" not in resp["body"].lower()


# --------------------------------------------------------------------------- #
# Pipelines (H8, H9)
# --------------------------------------------------------------------------- #

# Listing order on the by-date index; rows whose id starts with pipe-hidden are refused to the caller.
PIPELINE_ROWS = [
    (DB_OPEN, "pipe-open-0000"), (DB_HIDDEN, "pipe-hidden-0001"), (DB_OPEN, "pipe-open-0002"),
    (DB_OPEN, "pipe-hidden-0003"), (DB_OPEN, "pipe-open-0004"), (DB_HIDDEN, "pipe-hidden-0005"),
    (DB_OPEN, "pipe-open-0006"), (DB_OPEN, "pipe-open-0007"),
]
PIPELINES_ALLOWED = ["pipe-open-0000", "pipe-open-0002", "pipe-open-0004", "pipe-open-0006",
                     "pipe-open-0007"]


def _pipeline_item(n, database_id, pipeline_id):
    return {
        "databaseId": database_id, "pipelineId": pipeline_id, "pipelineName": pipeline_id,
        "category": "conversion", "enabled": True, "archived": False,
        "allListPartition": ps.pr.ALL_PIPELINES_LIST_PARTITION, "dateModified": _date(n),
        "schemaVersion": 1,
        "executionConfig": {"executionType": "Lambda", "waitForCallback": "Disabled"},
        "systemConfig": {},
    }


class _PipelineListing(_SealedTokenContract):
    @pytest.fixture
    def store(self):
        with mock_aws():
            resource = boto3.resource("dynamodb", region_name="us-east-1")
            table = _create_table(resource, ps.pipeline_table_name, "databaseId", "pipelineId",
                                  "PipelinesByDateGSI", "allListPartition", "dateModified")
            for n, (database_id, pipeline_id) in enumerate(PIPELINE_ROWS):
                table.put_item(Item=_pipeline_item(n, database_id, pipeline_id))
            yield resource

    def route(self, scope):
        """(path, path parameters, extra query) of the request for `scope`."""
        raise NotImplementedError

    def request(self, store, query, user="alice", scope=None, full=False):
        path, path_params, extra = self.route(scope)
        enforcer = MagicMock()
        enforcer.enforceAPI.return_value = True
        # The database read check before a per-database listing passes; rows are decided by id.
        enforcer.enforce.side_effect = (
            lambda obj, action: obj.get("object__type") == "database"
            or str(obj.get("pipelineId", "")).startswith("pipe-open"))
        templates = MagicMock()
        templates.query.return_value = {"Count": 0}
        with patch(f"{PS}.dynamodb", store), \
                patch(f"{PS}.request_to_claims", return_value=_claims(user)), \
                patch(f"{PS}.CasbinEnforcer", return_value=enforcer), \
                patch(f"{PS}._templates_table", return_value=templates):
            return ps.lambda_handler(_event(path, dict(query, **extra), path_params), MagicMock())

    def ids(self, message):
        return [item["pipelineId"] for item in message["Items"]]


@pytest.mark.unit
class TestH8PipelinesAcrossDatabases(_PipelineListing):
    FIRST_PAGE = {"maxItems": "2", "pageSize": "2"}
    WALK_PAGE = {"maxItems": "2", "pageSize": "2"}
    ALLOWED_IN_ORDER = PIPELINES_ALLOWED
    WITHHELD = (DB_HIDDEN, "pipe-hidden-0001", _date(1))
    ALL_WITHHELD = (DB_HIDDEN, "pipe-hidden-0001", "pipe-hidden-0003", "pipe-hidden-0005",
                    _date(1), _date(3), _date(5))
    LEGACY_CURSOR = {"ExclusiveStartKey": {
        "databaseId": DB_HIDDEN, "pipelineId": "pipe-hidden-0001",
        "allListPartition": ps.pr.ALL_PIPELINES_LIST_PARTITION, "dateModified": _date(1)}}
    OTHER_SCOPES = ("database route", "archived")

    def route(self, scope):
        if scope == "database route":
            return f"/database/{DB_OPEN}/pipelines", {"databaseId": DB_OPEN}, {}
        if scope == "archived":
            return "/pipelines", {}, {"includeArchived": "true"}
        return "/pipelines", {}, {}


@pytest.mark.unit
class TestH9PipelinesOfOneDatabase(_PipelineListing):
    # The database's rows in key order: pipe-hidden-0003 first, so a one-row page ends on it.
    FIRST_PAGE = {"maxItems": "1", "pageSize": "1"}
    WALK_PAGE = {"maxItems": "1", "pageSize": "1"}
    ALLOWED_IN_ORDER = PIPELINES_ALLOWED
    WITHHELD = (DB_OPEN, "pipe-hidden-0003")
    ALL_WITHHELD = ("pipe-hidden-0003",)
    LEGACY_CURSOR = {"ExclusiveStartKey": {"databaseId": DB_OPEN, "pipelineId": "pipe-hidden-0003"}}
    OTHER_SCOPES = ("other database", "all databases route")

    def route(self, scope):
        if scope == "other database":
            return f"/database/{DB_HIDDEN}/pipelines", {"databaseId": DB_HIDDEN}, {}
        if scope == "all databases route":
            return "/pipelines", {}, {}
        return f"/database/{DB_OPEN}/pipelines", {"databaseId": DB_OPEN}, {}


# --------------------------------------------------------------------------- #
# Workflows (H10, H11)
# --------------------------------------------------------------------------- #

WORKFLOW_ROWS = [
    (DB_OPEN, "wf-open-0000"), (DB_HIDDEN, "wf-hidden-0001"), (DB_OPEN, "wf-open-0002"),
    (DB_OPEN, "wf-hidden-0003"), (DB_OPEN, "wf-open-0004"), (DB_HIDDEN, "wf-hidden-0005"),
    (DB_OPEN, "wf-open-0006"), (DB_OPEN, "wf-open-0007"),
]
WORKFLOWS_ALLOWED = ["wf-open-0000", "wf-open-0002", "wf-open-0004", "wf-open-0006", "wf-open-0007"]


def _workflow_item(n, database_id, workflow_id):
    return {
        "databaseId": database_id, "workflowId": workflow_id, "workflowName": workflow_id,
        "enabled": True, "archived": False, "specifiedPipelines": [], "systemConfig": {},
        "allListPartition": ws.wr.ALL_WORKFLOWS_LIST_PARTITION, "dateModified": _date(n),
    }


class _WorkflowListing(_SealedTokenContract):
    @pytest.fixture
    def store(self):
        with mock_aws():
            resource = boto3.resource("dynamodb", region_name="us-east-1")
            table = _create_table(resource, ws.workflow_table_name, "databaseId", "workflowId",
                                  "WorkflowsByDateGSI", "allListPartition", "dateModified")
            for n, (database_id, workflow_id) in enumerate(WORKFLOW_ROWS):
                table.put_item(Item=_workflow_item(n, database_id, workflow_id))
            yield resource

    def route(self, scope):
        raise NotImplementedError

    def request(self, store, query, user="alice", scope=None, full=False):
        path, path_params, extra = self.route(scope)
        enforcer = MagicMock()
        enforcer.enforceAPI.return_value = True
        # The database read check before a per-database listing passes; rows are decided by id.
        enforcer.enforce.side_effect = (
            lambda obj, action: obj.get("object__type") == "database"
            or str(obj.get("workflowId", "")).startswith("wf-open"))
        with patch(f"{WS}.dynamodb", store), \
                patch(f"{WS}.request_to_claims", return_value=_claims(user)), \
                patch(f"{WS}.CasbinEnforcer", return_value=enforcer), \
                patch(f"{WS}._execution_count", return_value=0), \
                patch(f"{WS}._trigger_summary",
                      return_value={"triggerCount": 0, "triggersEnabledCount": 0}), \
                patch(f"{WS}._batch_pipeline_system_configs", return_value={}):
            return ws.lambda_handler(_event(path, dict(query, **extra), path_params), MagicMock())

    def ids(self, message):
        return [item["workflowId"] for item in message["Items"]]


@pytest.mark.unit
class TestH10WorkflowsAcrossDatabases(_WorkflowListing):
    FIRST_PAGE = {"maxItems": "2", "pageSize": "2"}
    WALK_PAGE = {"maxItems": "2", "pageSize": "2"}
    ALLOWED_IN_ORDER = WORKFLOWS_ALLOWED
    WITHHELD = (DB_HIDDEN, "wf-hidden-0001", _date(1))
    ALL_WITHHELD = (DB_HIDDEN, "wf-hidden-0001", "wf-hidden-0003", "wf-hidden-0005",
                    _date(1), _date(3), _date(5))
    LEGACY_CURSOR = {"ExclusiveStartKey": {
        "databaseId": DB_HIDDEN, "workflowId": "wf-hidden-0001",
        "allListPartition": ws.wr.ALL_WORKFLOWS_LIST_PARTITION, "dateModified": _date(1)}}
    OTHER_SCOPES = ("database route", "trigger filter")

    def route(self, scope):
        if scope == "database route":
            return f"/database/{DB_OPEN}/workflows", {"databaseId": DB_OPEN}, {}
        if scope == "trigger filter":
            return "/workflows", {}, {"hasTriggers": "false"}
        return "/workflows", {}, {}


@pytest.mark.unit
class TestH11WorkflowsOfOneDatabase(_WorkflowListing):
    FIRST_PAGE = {"maxItems": "1", "pageSize": "1"}
    WALK_PAGE = {"maxItems": "1", "pageSize": "1"}
    ALLOWED_IN_ORDER = WORKFLOWS_ALLOWED
    WITHHELD = (DB_OPEN, "wf-hidden-0003")
    ALL_WITHHELD = ("wf-hidden-0003",)
    LEGACY_CURSOR = {"ExclusiveStartKey": {"databaseId": DB_OPEN, "workflowId": "wf-hidden-0003"}}
    OTHER_SCOPES = ("other database", "archived")

    def route(self, scope):
        if scope == "other database":
            return f"/database/{DB_HIDDEN}/workflows", {"databaseId": DB_HIDDEN}, {}
        if scope == "archived":
            return f"/database/{DB_OPEN}/workflows", {"databaseId": DB_OPEN}, {"includeArchived": "true"}
        return f"/database/{DB_OPEN}/workflows", {"databaseId": DB_OPEN}, {}


# --------------------------------------------------------------------------- #
# Workflow triggers (H14)
# --------------------------------------------------------------------------- #

TRIGGER_WORKFLOW = "wf-trigger-listed"
TRIGGER_OTHER_WORKFLOW = "wf-trigger-other"
# The listed workflow's trigger keys in sort-key order.
TRIGGER_KEYS = ["fileUpload", "fileUpload#trigkey0001", "fileUpload#trigkey0002", "fileUpload#trigkey0003"]


def _trigger_item(database_id, workflow_id, trigger_key):
    return {
        "workflowDatabaseId:workflowId": f"{database_id}:{workflow_id}",
        "workflowDatabaseId": database_id, "workflowId": workflow_id, "triggerType": trigger_key,
        "triggerConfig": {"inputFileFilters": {"allow": ["*.glb"], "exclude": []}, "defaultTemplateIds": {}},
        "enabled": True, "dateCreated": _date(0), "dateModified": _date(0),
    }


@pytest.mark.unit
class TestH14TriggersOfOneWorkflow(_SealedTokenContract):
    FIRST_PAGE = {"maxItems": "1", "pageSize": "1"}
    WALK_PAGE = {"maxItems": "1", "pageSize": "1"}
    FULL_PAGE = {"maxItems": "100", "pageSize": "100"}
    ALLOWED_IN_ORDER = TRIGGER_KEYS
    # The key of the row the first page ends on.
    WITHHELD = (DB_OPEN, TRIGGER_WORKFLOW)
    ALL_WITHHELD = (DB_OPEN, TRIGGER_WORKFLOW, "trigkey0001", "trigkey0002", "trigkey0003")
    LEGACY_CURSOR = {"ExclusiveStartKey": {
        "workflowDatabaseId:workflowId": f"{DB_OPEN}:{TRIGGER_WORKFLOW}", "triggerType": "fileUpload"}}
    OTHER_SCOPES = ("other workflow", "other database")

    @pytest.fixture
    def store(self):
        with mock_aws():
            resource = boto3.resource("dynamodb", region_name="us-east-1")
            table = resource.create_table(
                TableName=wts.triggers_table_name, BillingMode="PAY_PER_REQUEST",
                KeySchema=[{"AttributeName": "workflowDatabaseId:workflowId", "KeyType": "HASH"},
                           {"AttributeName": "triggerType", "KeyType": "RANGE"}],
                AttributeDefinitions=[
                    {"AttributeName": "workflowDatabaseId:workflowId", "AttributeType": "S"},
                    {"AttributeName": "triggerType", "AttributeType": "S"}])
            for key in TRIGGER_KEYS:
                table.put_item(Item=_trigger_item(DB_OPEN, TRIGGER_WORKFLOW, key))
            for database_id, workflow_id in ((DB_OPEN, TRIGGER_OTHER_WORKFLOW), (DB_HIDDEN, TRIGGER_WORKFLOW)):
                for key in TRIGGER_KEYS[:2]:
                    table.put_item(Item=_trigger_item(database_id, workflow_id, key))
            yield resource

    def request(self, store, query, user="alice", scope=None, full=False):
        database_id, workflow_id = DB_OPEN, TRIGGER_WORKFLOW
        if scope == "other workflow":
            workflow_id = TRIGGER_OTHER_WORKFLOW
        if scope == "other database":
            database_id = DB_HIDDEN
        path = f"/database/{database_id}/workflows/{workflow_id}/triggers"
        path_params = {"databaseId": database_id, "workflowId": workflow_id}
        with patch(f"{WTS}.dynamodb", store), \
                patch(f"{WTS}.request_to_claims", return_value=_claims(user)), \
                patch(f"{WTS}.CasbinEnforcer", return_value=_allow_all()), \
                patch(f"{WTS}._enforce_parent_workflow",
                      side_effect=lambda d, w, action, claims: (True, {"databaseId": d, "workflowId": w})), \
                patch(f"{WTS}.log_action"):
            return wts.lambda_handler(_event(path, query, path_params), MagicMock())

    def ids(self, message):
        return [item["triggerType"] for item in message["Items"]]


# --------------------------------------------------------------------------- #
# Executions (H12, H13)
# --------------------------------------------------------------------------- #

# Listing order (newest first); executions whose id starts with exec-hidden are refused to the caller.
EXECUTION_IDS = ["exec-open-0000", "exec-hidden-0001", "exec-open-0002", "exec-hidden-0003",
                 "exec-open-0004", "exec-open-0005", "exec-hidden-0006", "exec-open-0007"]
EXECUTIONS_ALLOWED = [eid for eid in EXECUTION_IDS if eid.startswith("exec-open")]
HIDDEN_WORKFLOW_KEY = f"{DB_HIDDEN}:wf-hidden-flow"


def _execution_workflow_key(execution_id):
    return HIDDEN_WORKFLOW_KEY if "hidden" in execution_id else f"{DB_OPEN}:wf-open-flow"


def _execution_ids(message):
    return [item["workflowExecutionId"] for item in message["Items"]]


@pytest.mark.unit
class TestH12ExecutionsAcrossAssets(_SealedTokenContract):
    # Two rows per query and one query per request, so a page stops on the query's own continuation:
    # the first page reads exec-open-0000 and exec-hidden-0001 and resumes after the latter.
    FIRST_PAGE = {"pageSize": "5"}
    WALK_PAGE = {"pageSize": "2"}
    FULL_PAGE = {}
    ALLOWED_IN_ORDER = EXECUTIONS_ALLOWED
    WITHHELD = ("exec-hidden-0001", HIDDEN_WORKFLOW_KEY, _date(1))
    ALL_WITHHELD = ("exec-hidden-0001", "exec-hidden-0003", "exec-hidden-0006", HIDDEN_WORKFLOW_KEY,
                    _date(1), _date(3), _date(6))
    LEGACY_CURSOR = {"allListPartition": "execution", "executionStartDate": _date(1),
                     "workflowExecutionId": "exec-hidden-0001",
                     "workflowDatabaseId:workflowId": HIDDEN_WORKFLOW_KEY}
    OTHER_SCOPES = ("workflow filter", "system runs")

    @pytest.fixture
    def store(self):
        with mock_aws():
            resource = boto3.resource("dynamodb", region_name="us-east-1")
            table = _create_table(resource, es.workflow_execution_database_v2, "workflowExecutionId",
                                  "workflowDatabaseId:workflowId", "WorkflowExecutionsByDateGSI",
                                  "allListPartition", "executionStartDate")
            for n, execution_id in enumerate(EXECUTION_IDS):
                workflow_key = _execution_workflow_key(execution_id)
                table.put_item(Item={
                    "workflowExecutionId": execution_id,
                    "workflowDatabaseId:workflowId": workflow_key,
                    "workflowDatabaseId": workflow_key.split(":")[0],
                    "workflowId": workflow_key.split(":")[1],
                    "allListPartition": es.er.ALL_EXECUTIONS_LIST_PARTITION,
                    "executionStartDate": _date(n), "executionStatus": "SUCCEEDED"})
            yield resource

    def request(self, store, query, user="alice", scope=None, full=False):
        extra = {"workflow filter": {"workflowId": "wf-open-flow"},
                 "system runs": {"includeSystem": "true"}}.get(scope, {})
        reads = contextlib.ExitStack()
        if not full:
            reads.enter_context(patch.object(es, "GLOBAL_LIST_QUERY_LIMIT", 2))
            reads.enter_context(patch.object(es, "MAX_GLOBAL_LIST_QUERIES_PER_REQUEST", 1))
        with reads, \
                patch(f"{ES}.dynamodb", store), \
                patch(f"{ES}.request_to_claims", return_value=_claims(user)), \
                patch(f"{ES}.CasbinEnforcer", return_value=_allow_all()), \
                patch(f"{ES}._execution_visible_to_caller",
                      side_effect=lambda eid, *a, **k: eid.startswith("exec-open")), \
                patch(f"{ES}.get_workflow_execution_configuration_row", return_value={}):
            event = _event("/workflows/executions",
                           dict(query, filterStartDate=PINNED_START_DATE, **extra))
            return es.lambda_handler(event, MagicMock())

    def ids(self, message):
        return _execution_ids(message)

    def test_the_next_token_query_alias_resumes_like_starting_token(self, store):
        """This listing also takes the token as ?NextToken=; it is a paging control like
        startingToken, so the same token resumes at the same place under either name."""
        token = self._first_page(store)["NextToken"]
        by_alias = self.request(store, dict(self.FIRST_PAGE, NextToken=token))
        by_name = self.request(store, dict(self.FIRST_PAGE, startingToken=token))
        assert by_alias["statusCode"] == 200 and by_name["statusCode"] == 200, (by_alias, by_name)
        assert self.ids(_message(by_alias)) == self.ids(_message(by_name))
        assert self.ids(_message(by_alias)), "the resumed page is empty, so this compares nothing"


def _input_file_key(execution_id):
    return f"{DB_OPEN}:{ASSET}:/models/{execution_id}.glb"


@pytest.mark.unit
class TestH13ExecutionsOfOneAsset(_SealedTokenContract):
    # The walk collects two candidates and then authorizes them, so the first page ends on
    # exec-hidden-0001.
    FIRST_PAGE = {"pageSize": "2"}
    WALK_PAGE = {"pageSize": "2"}
    FULL_PAGE = {}
    ALLOWED_IN_ORDER = [eid for eid in EXECUTION_IDS[:6] if eid.startswith("exec-open")]
    WITHHELD = ("exec-hidden-0001", _date(1), _input_file_key("exec-hidden-0001"),
                f"{DB_OPEN}:{ASSET}")
    ALL_WITHHELD = ("exec-hidden-0001", "exec-hidden-0003", _date(1), _date(3),
                    _input_file_key("exec-hidden-0001"), _input_file_key("exec-hidden-0003"))
    LEGACY_CURSOR = {
        "inputsKey": {"databaseId:assetId": f"{DB_OPEN}:{ASSET}", "executionStartDate": _date(1),
                      "workflowExecutionId": "exec-hidden-0001",
                      "databaseId:assetId:inputAssetFileKey": _input_file_key("exec-hidden-0001")},
        "servedThrough": _date(1), "servedThroughId": "exec-hidden-0001"}
    OTHER_SCOPES = ("other asset", "every asset route")

    @pytest.fixture
    def store(self):
        with mock_aws():
            resource = boto3.resource("dynamodb", region_name="us-east-1")
            inputs = _create_table(resource, es.workflow_execution_inputs_table, "workflowExecutionId",
                                   "databaseId:assetId:inputAssetFileKey",
                                   "WorkflowExecInputsByAssetGSI", "databaseId:assetId",
                                   "executionStartDate")
            _create_table(resource, es.workflow_execution_configuration_table, "workflowExecutionId",
                          "recordType", "WorkflowExecConfigByOutputAssetGSI",  # pragma: allowlist secret - test fixture, a table key and index name, not a secret
                          "outputDatabaseId:outputAssetId", "executionStartDate")
            for n, execution_id in enumerate(EXECUTION_IDS[:6]):
                inputs.put_item(Item={
                    "workflowExecutionId": execution_id,
                    "databaseId:assetId": f"{DB_OPEN}:{ASSET}",
                    "databaseId:assetId:inputAssetFileKey": _input_file_key(execution_id),
                    "databaseId": DB_OPEN, "assetId": ASSET,
                    "inputAssetFileKey": f"/models/{execution_id}.glb",
                    "workflowId": "wf-open-flow", "workflowDatabaseId": DB_OPEN,
                    "executionStartDate": _date(n)})
            yield resource

    def request(self, store, query, user="alice", scope=None, full=False):
        asset = "asset-two" if scope == "other asset" else ASSET
        path = f"/database/{DB_OPEN}/assets/{asset}/workflows/executions"
        path_params = {"databaseId": DB_OPEN, "assetId": asset}
        if scope == "every asset route":
            path, path_params = "/workflows/executions", {}

        def _echo(**kwargs):
            return [{"workflowExecutionId": item["workflowExecutionId"]}
                    for item in kwargs["input_items"]]

        with patch(f"{ES}.dynamodb", store), \
                patch(f"{ES}.request_to_claims", return_value=_claims(user)), \
                patch(f"{ES}.CasbinEnforcer", return_value=_allow_all()), \
                patch(f"{ES}.get_asset_details",
                      side_effect=lambda d, a: {"databaseId": d, "assetId": a}), \
                patch(f"{ES}._execution_access_check",
                      side_effect=lambda eid, *a, **k: (eid.startswith("exec-open"), "")), \
                patch(f"{ES}.build_execution_items", side_effect=_echo), \
                patch(f"{ES}.sfn"), \
                patch.object(es.logger, "warning", MagicMock()):
            event = _event(path, dict(query, filterStartDate=PINNED_START_DATE), path_params)
            return es.lambda_handler(event, MagicMock())

    def ids(self, message):
        return _execution_ids(message)
