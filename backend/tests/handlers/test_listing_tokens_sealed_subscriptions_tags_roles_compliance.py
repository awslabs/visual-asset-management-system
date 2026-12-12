# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Continuation tokens of the subscription, tag, tag type, role and compliance listings are opaque,
tied to the caller and the request, and expire (common.pagingToken).

Each listing runs through its Lambda handler over a few rows, some of which are not listed for the
caller. For every listing:

- every NextToken is opaque: none of the table's key values can be read from it;
- a token is refused (400 "Invalid pagination token") when another user presents it, on another
  route or with another scope parameter, in the format the listing issued before (the paginator's
  own token, or base64 JSON of the key), or after it expired;
- walking the listing one row per page returns every listed row exactly once, in the order of one
  large page, and every token on the way is opaque;
- the key behind the tokens is read only when a token is issued or read, once per process, and a
  key that cannot be read answers 500 naming nothing, and is read again on the next request.

The subscription, tag, tag type and role listings page with the boto3 paginator: its own NextToken
is sealed, so the paginator runs for real over an in-memory scan. The compliance listings read moto
tables built from the CDK definitions; the walks run with the decision budget
(`listing.query_page`) at zero, so each page decides one row.
"""
import json
import os
import sys
import types
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

_BACKEND_SOURCE = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "backend"))

# The REAL compliance packages, registered as tests/handlers/compliance/conftest.py registers them
# (that conftest is not loaded for a file outside its directory), with the same table names.
for _package_name, _source_parts in (("common.compliance", ("common", "compliance")),
                                     ("handlers.compliance", ("handlers", "compliance"))):
    if _package_name not in sys.modules:
        _package = types.ModuleType(_package_name)
        _package.__path__ = [os.path.join(_BACKEND_SOURCE, *_source_parts)]
        _package.__package__ = _package_name
        sys.modules[_package_name] = _package
    _parent_name, _child_name = _package_name.split(".")
    setattr(sys.modules[_parent_name], _child_name, sys.modules[_package_name])
for _key, _value in {
    "PIPELINE_EXECUTIONS_STORAGE_TABLE_NAME": "t-pexec",
    "PIPELINE_EXECUTION_OUTPUT_RESULTS_STORAGE_TABLE_NAME": "t-or",
    "WORKFLOW_EXECUTION_STORAGE_TABLE_V2_NAME": "t-exec-v2",
    "WORKFLOW_EXECUTION_INPUTS_STORAGE_TABLE_NAME": "t-wf-inputs",
    "WORKFLOW_EXECUTION_CONFIGURATION_STORAGE_TABLE_NAME": "t-wf-cfg",
}.items():
    os.environ.setdefault(_key, _value)

import boto3  # noqa: E402
import pytest  # noqa: E402
from boto3.dynamodb.types import TypeSerializer  # noqa: E402
from botocore.paginate import TokenEncoder  # noqa: E402
from moto import mock_aws  # noqa: E402

from common import pagingToken  # noqa: E402
from backend.tests.pagingTokenAssertions import assert_token_reveals_nothing, legacy_token  # noqa: E402
from backend.backend.handlers.roles import roleService  # noqa: E402
from backend.backend.handlers.subscription import subscriptionService  # noqa: E402
from backend.backend.handlers.tagTypes import tagTypeService  # noqa: E402
from backend.backend.handlers.tags import tagService  # noqa: E402
from backend.tests.handlers.compliance import _cdkTables  # noqa: E402
from backend.tests.handlers.compliance._harness import (  # noqa: E402
    claims_for, mirror_engine, rest_event, schema_row,
)
from common.compliance import listing as compliance_listing  # noqa: E402
from common.compliance.auditRecord import build_audit_item  # noqa: E402
from handlers.compliance import complianceAuditService as audit_svc  # noqa: E402
from handlers.compliance import complianceCascadeService as cascade_svc  # noqa: E402
from handlers.compliance import complianceEvaluateService as evaluate_svc  # noqa: E402
from handlers.compliance import complianceEvaluationStore as store  # noqa: E402
from handlers.compliance import complianceQuarantineService as quarantine_svc  # noqa: E402
from handlers.compliance import complianceSchemaService as schema_svc  # noqa: E402

HIDDEN = "hidden"
LARGE_PAGE = 100
INVALID = "Invalid pagination token"

# --------------------------------------------------------------------------------------------
# The paginator listings (H14-H17): an in-memory scan under the real boto3 paginator
# --------------------------------------------------------------------------------------------

_SERIALIZER = TypeSerializer()
# Only its paginator model is used; its scan is replaced, so it never sends a request.
_SCAN_CLIENT = boto3.client("dynamodb", region_name="us-east-1")


def _typed(row):
    return {name: _SERIALIZER.serialize(value) for name, value in row.items()}


class _Scan:
    """DynamoDB Scan of in-memory tables by TableName, in row order: Limit, ExclusiveStartKey and
    LastEvaluatedKey (the key of the last row read, present while rows remain)."""

    def __init__(self, tables):
        self.tables = tables  # {table name: (rows, key attributes)}

    def __call__(self, TableName, Limit=None, ExclusiveStartKey=None, **_kwargs):
        rows, keys = self.tables[TableName]
        typed = [_typed(row) for row in rows]
        start = 0
        if ExclusiveStartKey is not None:
            positions = [{name: row[name] for name in keys} for row in typed]
            assert ExclusiveStartKey in positions, f"start key not in the table: {ExclusiveStartKey}"
            start = positions.index(ExclusiveStartKey) + 1
        limit = Limit or len(typed)
        page = typed[start:start + limit]
        response = {"Items": page, "Count": len(page), "ScannedCount": len(page)}
        if start + limit < len(typed):
            response["LastEvaluatedKey"] = {name: page[-1][name] for name in keys}
        return response


def _paginator(tables):
    paginator = _SCAN_CLIENT.get_paginator("scan")
    paginator._method = _Scan(tables)
    return paginator


class _ScanEnforcer:
    """Allows the route, and an object only when none of its values is marked hidden."""

    def __init__(self, claims_and_roles=None):
        pass

    def enforceAPI(self, event, *args, **kwargs):
        return True

    def enforce(self, obj, action=None, *args, **kwargs):
        return not any(isinstance(value, str) and HIDDEN in value for value in obj.values())


def _scan_event(user, path, query):
    return {
        "requestContext": {"http": {"method": "GET", "path": path},
                           "authorizer": {"lambda": {"vams:tokens": json.dumps([user])}},
                           "requestId": "req"},
        "pathParameters": {},
        "queryStringParameters": dict(query),
        "headers": {},
    }


def _scan_claims(event):
    return {"tokens": json.loads(event["requestContext"]["authorizer"]["lambda"]["vams:tokens"]),
            "roles": [], "externalAttributes": [], "mfaEnabled": True}


class _Listing:
    """One listing: its handler, its rows, its request and a request its tokens must not resume."""

    item_id = ""

    def rows(self):
        """The rows in the order the listing reads them."""
        raise NotImplementedError

    def visible_ids(self):
        return [row[self.item_id] for row in self.rows()
                if not any(HIDDEN in str(value) for value in row.values())]

    def hidden_values(self):
        """Every value naming a row the caller may not read that a token could carry."""
        raise NotImplementedError

    def earlier_token(self):
        """A start token in the format the listing issued before tokens were sealed."""
        raise NotImplementedError

    def request(self):
        """(path, path parameters, query)"""
        raise NotImplementedError

    def other_request(self):
        raise NotImplementedError

    def call(self, user, token=None, page_size=1, request=None):
        """(status, body) of one request."""
        raise NotImplementedError

    def page(self, body):
        """(items, NextToken) of a 200 answer."""
        raise NotImplementedError


class _ScanListing(_Listing):
    module = None
    key_attributes = ()

    def tables(self):
        raise NotImplementedError

    def patches(self, stack, paginator):
        raise NotImplementedError

    def earlier_token(self):
        # The paginator's own NextToken, as the listing returned it before: the key of a real row.
        rows = self.rows()
        key = {name: _SERIALIZER.serialize(rows[1][name]) for name in self.key_attributes}
        return TokenEncoder().encode({"ExclusiveStartKey": key})

    def hidden_values(self):
        # The hidden rows' key values and every other value naming them (each carries the marker).
        return {value for row in self.rows() for value in row.values()
                if isinstance(value, str) and HIDDEN in value}

    def call(self, user, token=None, page_size=1, request=None):
        path, _path_parameters, query = request or self.request()
        query = dict(query, pageSize=str(page_size), maxItems=str(page_size))
        if token is not None:
            query["startingToken"] = token
        event = _scan_event(user, path, query)
        with ExitStack() as stack:
            self.patches(stack, _paginator(self.tables()))
            stack.enter_context(patch.object(self.module, "request_to_claims", _scan_claims))
            stack.enter_context(patch.object(self.module, "CasbinEnforcer", _ScanEnforcer))
            response = self.module.lambda_handler(event, MagicMock())
        return response["statusCode"], json.loads(response["body"])

    def page(self, body):
        page = body["message"]
        return page["Items"], page.get("NextToken")


SUB_EVENT = "Asset Version Change"
SUB_SORT = "entityName:databaseId:entityId"


def _subscription(database_id, asset_id, subscribers):
    return {"eventName": SUB_EVENT, SUB_SORT: f"Asset:{database_id}:{asset_id}",
            "entityName": "Asset", "databaseId": database_id, "entityId": asset_id,
            "subscribers": list(subscribers)}


class _Subscriptions(_ScanListing):
    """H14 GET /subscriptions: the caller's own subscriptions, on assets it may GET."""

    module = subscriptionService
    item_id = "entityId"
    key_attributes = ("eventName", SUB_SORT)

    def rows(self):
        return [_subscription("db-hidden", "asset-hidden-1", ["alice"]),
                _subscription("db-open", "asset-open-1", ["alice"]),
                _subscription("db-open", "asset-hidden-of-bob", ["bob"]),
                _subscription("db-open", "asset-open-2", ["alice"]),
                _subscription("db-hidden", "asset-hidden-2", ["alice"])]

    def tables(self):
        return {"subscriptions": (self.rows(), self.key_attributes)}

    def patches(self, stack, paginator):
        client = MagicMock()
        client.get_paginator.return_value = paginator
        stack.enter_context(patch.object(subscriptionService, "dynamodb_client", client))
        stack.enter_context(patch.object(subscriptionService, "subscription_table_name",
                                         "subscriptions"))
        stack.enter_context(patch.object(
            subscriptionService, "_read_live_assets",
            lambda keys: {key: {"databaseId": key[0], "assetId": key[1], "assetName": key[1]}
                          for key in keys}))

    def request(self):
        return "/subscriptions", None, {}

    def other_request(self):
        return "/check-subscription", None, {}


class _Tags(_ScanListing):
    """H15 GET /tags (no databaseId, scope unset): a scan of every database's tags."""

    module = tagService
    item_id = "tagName"
    key_attributes = ("databaseId", "tagName")

    def rows(self):
        return [{"databaseId": "db-hidden", "tagName": "tag-hidden-1", "description": "d",
                 "tagTypeName": "kind"},
                {"databaseId": "db-open", "tagName": "tag-open-1", "description": "d",
                 "tagTypeName": "kind"},
                {"databaseId": "db-hidden", "tagName": "tag-hidden-2", "description": "d",
                 "tagTypeName": "kind"},
                {"databaseId": "db-open", "tagName": "tag-open-2", "description": "d",
                 "tagTypeName": "kind"}]

    def tables(self):
        return {tagService.tag_db_table_name: (self.rows(), self.key_attributes),
                tagService.tag_type_db_table_name: (
                    [{"databaseId": "db-open", "tagTypeName": "kind", "description": "d",
                      "required": "False"}], ("databaseId", "tagTypeName"))}

    def patches(self, stack, paginator):
        stack.enter_context(patch.object(tagService, "paginator", paginator))

    def request(self):
        return "/tags", None, {}

    def other_request(self):
        return "/tags", None, {"scope": "all"}


class _TagTypes(_ScanListing):
    """H16 GET /tag-types (no databaseId, scope unset): a scan of every database's tag types."""

    module = tagTypeService
    item_id = "tagTypeName"
    key_attributes = ("databaseId", "tagTypeName")

    def rows(self):
        return [{"databaseId": "db-hidden", "tagTypeName": "type-hidden-1", "description": "d",
                 "required": "False"},
                {"databaseId": "db-open", "tagTypeName": "type-open-1", "description": "d",
                 "required": "False"},
                {"databaseId": "db-hidden", "tagTypeName": "type-hidden-2", "description": "d",
                 "required": "False"},
                {"databaseId": "db-open", "tagTypeName": "type-open-2", "description": "d",
                 "required": "False"}]

    def tables(self):
        return {tagTypeService.tag_type_table_name: (self.rows(), self.key_attributes),
                tagTypeService.tag_table_name: (
                    [{"databaseId": "db-open", "tagName": "t1", "tagTypeName": "type-open-1",
                      "description": "d"}], ("databaseId", "tagName"))}

    def patches(self, stack, paginator):
        client = MagicMock()
        client.get_paginator.return_value = paginator
        stack.enter_context(patch.object(tagTypeService, "dynamodb_client", client))

    def request(self):
        return "/tag-types", None, {}

    def other_request(self):
        return "/tag-types", None, {"scope": "all"}


class _Roles(_ScanListing):
    """H17 GET /roles: every role the caller may GET."""

    module = roleService
    item_id = "roleName"
    key_attributes = ("roleName",)

    def rows(self):
        return [{"roleName": name, "description": "d", "id": name, "createdOn": "2026-01-01"}
                for name in ("role-hidden-1", "role-open-1", "role-hidden-2", "role-open-2")]

    def tables(self):
        return {"roles": (self.rows(), self.key_attributes)}

    def patches(self, stack, paginator):
        client = MagicMock()
        client.get_paginator.return_value = paginator
        stack.enter_context(patch.object(roleService, "dynamodb_client", client))
        stack.enter_context(patch.object(roleService, "roles_table_name", "roles"))

    def request(self):
        return "/roles", None, {}

    def other_request(self):
        return "/roles/role-open-1", None, {}


# --------------------------------------------------------------------------------------------
# The compliance listings (C1-C5): moto tables from the CDK definitions
# --------------------------------------------------------------------------------------------

SERVICES = (store, quarantine_svc, evaluate_svc, audit_svc, cascade_svc, schema_svc)
OPEN_1, OPEN_2 = "bb-open-db-1", "dd-open-db-2"
HIDDEN_1, HIDDEN_2 = "aa-hidden-db-1", "cc-hidden-db-2"
OVERVIEW_DB, OTHER_OVERVIEW_DB = "ee-open-overview-db", "ff-open-overview-db"
BASE_TIME = datetime(2026, 10, 1, tzinfo=timezone.utc)


def _at(day):
    return (BASE_TIME + timedelta(days=day)).isoformat()


def _quarantined(database_id, asset_id):
    return {"databaseId": database_id, "assetId": asset_id, "complianceState": "quarantined",
            "assetName": asset_id, "schemaName": "std"}


QUARANTINED = [_quarantined(HIDDEN_1, "asset-hidden-q1"), _quarantined(OPEN_1, "asset-open-q1"),
               _quarantined(HIDDEN_2, "asset-hidden-q2"), _quarantined(OPEN_2, "asset-open-q2")]
OVERVIEW = [{"databaseId": OVERVIEW_DB, "assetId": asset_id, "complianceState": "compliant",
             "assetName": asset_id, "schemaName": "std"}
            for asset_id in ("a-hidden-archived-1", "b-open-asset-1", "c-hidden-archived-2",
                             "d-open-asset-2")]
ARCHIVED = ("a-hidden-archived-1", "c-hidden-archived-2")


def _audit(entry_id, database_id, day):
    item = build_audit_item(database_id, f"asset-of-{entry_id}", "compliance_check", "reviewer",
                            {"n": day}, timestamp=_at(day), asset_name=entry_id)
    item["entryId"] = entry_id
    return item


# Newest first, as the date index lists them.
AUDIT = [_audit("entry-hidden-1", HIDDEN_1, 4), _audit("entry-open-1", OPEN_1, 3),
         _audit("entry-hidden-2", HIDDEN_2, 2), _audit("entry-open-2", OPEN_2, 1)]


def _cascade(cascade_id, database_id, day):
    return {"cascadeId": cascade_id, "state": "pending_approval", "createdAt": _at(day),
            "triggeredByDatabaseId": database_id, "triggeredByAssetId": f"asset-of-{cascade_id}"}


CASCADES = [_cascade("cascade-hidden-1", HIDDEN_1, 4), _cascade("cascade-open-1", OPEN_1, 3),
            _cascade("cascade-hidden-2", HIDDEN_2, 2), _cascade("cascade-open-2", OPEN_2, 1)]
SCHEMAS = [dict(schema_row(name, database_id=database_id), latestVersion="latest")
           for name, database_id in (("aa-hidden-schema-1", HIDDEN_1), ("bb-open-schema-1", "GLOBAL"),
                                     ("cc-hidden-schema-2", HIDDEN_2), ("dd-open-schema-2", OPEN_1))]


@pytest.fixture(scope="module")
def world():
    mock = mock_aws()
    mock.start()
    resource = boto3.resource("dynamodb", region_name="us-east-1")
    patches, tables = _cdkTables.table_doubles(resource, SERVICES)
    for active in patches:
        active.start()
    for database_id in (OPEN_1, OPEN_2, HIDDEN_1, HIDDEN_2, OVERVIEW_DB, OTHER_OVERVIEW_DB):
        tables["databaseStorage"].put_item(Item={"databaseId": database_id})
    for row in QUARANTINED + OVERVIEW:
        tables["complianceAssetStateStorage"].put_item(Item=row)
    for asset_id in ARCHIVED:
        tables["assetStorage"].put_item(Item={"databaseId": f"{OVERVIEW_DB}#deleted",
                                              "assetId": asset_id, "assetName": asset_id})
    for item in AUDIT:
        tables["complianceAuditStorage"].put_item(Item=item)
    for item in CASCADES:
        tables["complianceCascadeStorage"].put_item(Item=item)
    for item in SCHEMAS:
        tables["complianceSchemaStorage"].put_item(Item=item)
    yield tables
    for active in reversed(patches):
        active.stop()
    mock.stop()


def _compliance_enforcer():
    """Allows the route, and an object only when nothing in it is marked hidden."""
    instance = MagicMock(name="CasbinEnforcer")
    instance.enforceAPI.return_value = True
    instance.enforce.side_effect = lambda obj, action=None, *a, **k: HIDDEN not in json.dumps(
        obj, default=str)
    return mirror_engine(instance)


class _ComplianceListing(_Listing):
    module = None
    items_key = ""
    rows_ = ()
    # The key attributes its tokens carry, and the other values of a hidden row a token could name.
    key_attributes = ()
    extra_hidden = ()

    def rows(self):
        return list(self.rows_)

    def hidden_values(self):
        values = set()
        for row in self.rows():
            if any(HIDDEN in str(value) for value in row.values()):
                values |= {str(row[name]) for name in self.key_attributes + self.extra_hidden
                           if isinstance(row.get(name), str)}
        return values

    def earlier_token(self):
        rows = self.rows()
        return legacy_token({name: rows[1][name] for name in self.key_attributes})

    def call(self, user, token=None, page_size=1, request=None):
        path, path_parameters, query = request or self.request()
        query = dict(query, maxItems=str(page_size))
        if token is not None:
            query["startingToken"] = token
        event = rest_event("GET", path, path_parameters, query_params=query)
        with ExitStack() as stack:
            stack.enter_context(patch.object(self.module, "request_to_claims", claims_for(user)))
            stack.enter_context(patch.object(self.module, "CasbinEnforcer",
                                             return_value=_compliance_enforcer()))
            if page_size < LARGE_PAGE:
                # Each page decides one row, so a page can end on a row the caller may not read.
                stack.enter_context(patch.object(compliance_listing,
                                                 "DEFAULT_DECISION_BUDGET_SECONDS", 0.0))
            response = self.module.lambda_handler(event, MagicMock())
        return response["statusCode"], json.loads(response["body"])

    def page(self, body):
        return body[self.items_key], body.get("NextToken")


class _Quarantine(_ComplianceListing):
    """C1 GET /compliance/quarantine, across databases."""

    module = quarantine_svc
    items_key = "quarantinedAssets"
    item_id = "assetId"
    rows_ = QUARANTINED
    key_attributes = ("complianceState", "databaseId", "assetId")

    def hidden_values(self):
        return super().hidden_values() - {"quarantined"}

    def request(self):
        return "/compliance/quarantine", None, {}

    def other_request(self):
        return "/compliance/quarantine", None, {"databaseId": OPEN_1}


class _Overview(_ComplianceListing):
    """C2 GET /compliance/state/{databaseId}: the archived assets are left out."""

    module = evaluate_svc
    items_key = "assets"
    item_id = "assetId"
    rows_ = OVERVIEW
    key_attributes = ("databaseId", "assetId")

    def hidden_values(self):
        return set(ARCHIVED)

    def request(self):
        return f"/compliance/state/{OVERVIEW_DB}", {"databaseId": OVERVIEW_DB}, {}

    def other_request(self):
        return f"/compliance/state/{OTHER_OVERVIEW_DB}", {"databaseId": OTHER_OVERVIEW_DB}, {}


class _Audit(_ComplianceListing):
    """C3 GET /compliance/audit, the date-ordered trail across databases."""

    module = audit_svc
    items_key = "entries"
    item_id = "entryId"
    rows_ = AUDIT
    key_attributes = ("entryId", "allListPartition", "timestamp")
    extra_hidden = ("databaseId", "assetId")

    def hidden_values(self):
        return super().hidden_values() - {audit_svc.AUDIT_LIST_PARTITION}

    def request(self):
        return "/compliance/audit", None, {}

    def other_request(self):
        # A text filter reads the same date index, so only the request tells the tokens apart.
        return "/compliance/audit", None, {"text": "entry"}


class _Cascades(_ComplianceListing):
    """C4 GET /compliance/cascades, pending approval."""

    module = cascade_svc
    items_key = "cascades"
    item_id = "cascadeId"
    rows_ = CASCADES
    key_attributes = ("cascadeId", "state", "createdAt")
    extra_hidden = ("triggeredByDatabaseId", "triggeredByAssetId")

    def hidden_values(self):
        return super().hidden_values() - {"pending_approval"}

    def request(self):
        return "/compliance/cascades", None, {}

    def other_request(self):
        return "/compliance/cascades", None, {"databaseId": OPEN_1}


class _Schemas(_ComplianceListing):
    """C5 GET /compliance/schemas, the latest version of each schema."""

    module = schema_svc
    items_key = "schemas"
    item_id = "schemaName"
    rows_ = SCHEMAS
    key_attributes = ("latestVersion", "schemaName", "internalVersion")
    extra_hidden = ("databaseId",)

    def hidden_values(self):
        return super().hidden_values() - {"latest"}

    def request(self):
        return "/compliance/schemas", None, {}

    def other_request(self):
        return "/compliance/schemas", None, {"databaseId": OPEN_1}


# --------------------------------------------------------------------------------------------
# The checks, one class per listing
# --------------------------------------------------------------------------------------------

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


class _TokenChecks:
    listing = None

    @pytest.fixture(autouse=True)
    def _tables(self, world):
        yield

    def _first_token(self, user="alice"):
        status, body = self.listing.call(user)
        assert status == 200, body
        _items, token = self.listing.page(body)
        assert token, body
        return token

    def _refused(self, status, body):
        assert status == 400, body
        assert INVALID in body["message"], body

    def test_every_token_is_opaque(self):
        status, body = self.listing.call("alice")
        assert status == 200, body
        items, token = self.listing.page(body)
        assert items == [], "the first row is one the caller cannot read"
        assert token, body
        assert_token_reveals_nothing(token, *self.listing.hidden_values())

    def test_another_user_cannot_resume_the_listing(self):
        self._refused(*self.listing.call("bob", token=self._first_token()))

    def test_the_token_does_not_resume_another_request(self):
        self._refused(*self.listing.call("alice", token=self._first_token(),
                                         request=self.listing.other_request()))

    def test_a_start_token_in_the_earlier_format_is_refused(self):
        self._refused(*self.listing.call("alice", token=self.listing.earlier_token()))

    def test_an_expired_token_is_refused(self):
        token = self._first_token()
        later = pagingToken.time.time() + pagingToken.TOKEN_TTL_SECONDS + 5
        with patch.object(pagingToken.time, "time", return_value=later):
            status, body = self.listing.call("alice", token=token)
        self._refused(status, body)

    def test_walking_the_pages_returns_each_readable_row_once(self):
        seen, token, pages = [], None, 0
        while True:
            status, body = self.listing.call("alice", token=token)
            assert status == 200, body
            items, token = self.listing.page(body)
            seen += [item[self.listing.item_id] for item in items]
            pages += 1
            if not token:
                break
            assert_token_reveals_nothing(token, *self.listing.hidden_values())
            assert pages < 40, "the walk does not end"
        status, body = self.listing.call("alice", page_size=LARGE_PAGE)
        assert status == 200, body
        items, token = self.listing.page(body)
        assert not token, body
        assert seen == [item[self.listing.item_id] for item in items] == self.listing.visible_ids()

    def test_a_listing_on_one_page_reads_no_key(self, secret_client):
        status, body = self.listing.call("alice", page_size=LARGE_PAGE)
        assert status == 200 and not self.listing.page(body)[1], body
        assert secret_client.get_secret_value.call_count == 0

    def test_walking_every_page_reads_the_key_once(self, secret_client):
        token, pages = None, 0
        while True:
            status, body = self.listing.call("alice", token=token)
            assert status == 200, body
            pages += 1
            token = self.listing.page(body)[1]
            if not token:
                break
            assert pages < 40, "the walk does not end"
        assert pages > 2
        assert secret_client.get_secret_value.call_count == 1

    def test_an_unreadable_key_is_a_500_naming_nothing_and_the_next_request_tries_again(
            self, secret_client, monkeypatch):
        secret_client.get_secret_value.side_effect = [
            RuntimeError(f"AccessDeniedException on {SECRET_ARN}"), {"SecretString": "k" * 64}]
        status, body = self.listing.call("alice")
        assert status == 500, body
        text = json.dumps(body)
        assert SECRET_ARN not in text and "AccessDenied" not in text and "secret" not in text.lower()
        assert pagingToken._state["key"] is None
        monkeypatch.setattr(pagingToken, "KEY_FAILURE_RETRY_SECONDS", 0.0)
        status, body = self.listing.call("alice")
        assert status == 200 and self.listing.page(body)[1], body
        assert secret_client.get_secret_value.call_count == 2


SCOPED_QUERIES = pytest.mark.parametrize("query", [{"databaseId": "db-open"}, {"scope": "global"}],
                                         ids=["databaseId", "scope-global"])


class _ScopedBranchChecks:
    """H15/H16 with ?databaseId= or ?scope=global: one partition, whole, and no token issued."""

    def _scoped_call(self, query, token=None):
        partition = [row for row in self.listing.rows() if row["databaseId"] == "db-open"]
        path = self.listing.request()[0]
        with patch.object(self.listing.module, "_query_all_in_partition",
                          lambda _table, _scope: [dict(row) for row in partition]):
            return self.listing.call("alice", token=token, page_size=LARGE_PAGE,
                                     request=(path, None, query))

    @SCOPED_QUERIES
    def test_a_token_sent_with_a_scoped_request_is_refused(self, query):
        self._refused(*self._scoped_call(query, token=self._first_token()))

    @SCOPED_QUERIES
    def test_a_scoped_request_without_a_token_lists_its_partition(self, query):
        status, body = self._scoped_call(query)
        assert status == 200, body
        items, token = self.listing.page(body)
        assert not token, body
        assert [item[self.listing.item_id] for item in items] == [
            row[self.listing.item_id] for row in self.listing.rows() if row["databaseId"] == "db-open"]


@pytest.mark.unit
class TestH14Subscriptions(_TokenChecks):
    listing = _Subscriptions()


@pytest.mark.unit
class TestH15Tags(_ScopedBranchChecks, _TokenChecks):
    listing = _Tags()


@pytest.mark.unit
class TestH16TagTypes(_ScopedBranchChecks, _TokenChecks):
    listing = _TagTypes()


@pytest.mark.unit
class TestH17Roles(_TokenChecks):
    listing = _Roles()


@pytest.mark.unit
class TestC1Quarantine(_TokenChecks):
    listing = _Quarantine()


@pytest.mark.unit
class TestC2DatabaseOverview(_TokenChecks):
    listing = _Overview()


@pytest.mark.unit
class TestC3Audit(_TokenChecks):
    listing = _Audit()


@pytest.mark.unit
class TestC4Cascades(_TokenChecks):
    listing = _Cascades()


@pytest.mark.unit
class TestC5Schemas(_TokenChecks):
    listing = _Schemas()
