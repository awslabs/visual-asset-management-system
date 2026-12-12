# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The comment and workflow trigger listings read startingToken as a sealed continuation token.

  GET /comments/database/{databaseId}/assets/{assetId}          (returns no NextToken)
  GET /database/{databaseId}/workflows/{workflowId}/triggers    (returns NextToken)

Both are driven through the module's lambda_handler against a moto table that holds rows of two
assets (comments) or two workflows (triggers). The startingToken is read by common.pagingToken, so
only a token this deployment issued for the same caller and request is accepted:

  1. a token in the earlier plain format (base64 JSON) that names a key of the other asset or
     workflow is refused with 400 "Invalid pagination token", and the response lists no row;
  2. a token issued on another listing, or to another caller, is refused the same way;
  3. comments: the listing with no token is unchanged, and reads no key;
  4. triggers: every NextToken is opaque, and a walk at page size 1 returns every row once, in the
     order of one large page.
"""

import json
from unittest.mock import MagicMock, patch

import pytest

from common import pagingToken
from backend.tests.conftest import TestComment
from backend.tests.pagingTokenAssertions import assert_token_reveals_nothing, legacy_token, token_for
import backend.backend.handlers.comments.commentService as commentService
from backend.backend.handlers.workflows import workflowTriggerService as wts

CALLER = "alice@example.com"
OTHER_CALLER = "bob@example.com"

# Long, distinctive values, so a match inside a token's random bytes or base64 text cannot happen by
# chance.
DB = "dbshared-listing"
ASSET_OWN = "xasset-listed-one"
ASSET_OTHER = "xasset-other-two"
OWN_COMMENTS = ("c-own-0001", "c-own-0002")
OTHER_COMMENTS = ("c-other-0001", "c-other-0002")

WF_OWN = "wf-listed-one"
WF_OTHER = "wf-other-two"
OWN_TRIGGERS = ("fileUpload", "fileUpload#own0001", "fileUpload#own0002")
OTHER_TRIGGERS = ("fileUpload", "fileUpload#other0001")
TRIGGERS_TABLE = "triggerStorageTable"


def _message(resp):
    return json.loads(resp["body"])["message"]


def _assert_refused(resp, *withheld):
    assert resp["statusCode"] == 400, resp
    assert pagingToken.INVALID_TOKEN_MESSAGE in _message(resp), resp
    for value in withheld:
        assert value not in resp["body"], f"{value!r} listed with a refused token"


class _Allow:
    def __init__(self, claims_and_roles):
        pass

    def enforceAPI(self, event):
        return True

    def enforce(self, obj, action=None):
        return True


# --------------------------------------------------------------------------------------------------
# GET /comments/database/{databaseId}/assets/{assetId}
# --------------------------------------------------------------------------------------------------

def _comment_path(asset_id):
    return f"/comments/database/{DB}/assets/{asset_id}"


def _comment_event(asset_id, starting_token=None):
    return {
        "requestContext": {"http": {"method": "GET", "path": _comment_path(asset_id)}},
        "pathParameters": {"databaseId": DB, "assetId": asset_id},
        "queryStringParameters": {"maxItems": "100", "pageSize": "100",
                                  **({"startingToken": starting_token} if starting_token else {})},
        "headers": {"authorization": "Bearer test-token"},
    }


@pytest.fixture
def comments(monkeypatch, ddb_resource, comments_table):
    """Two assets of one database, each with its own comments; the caller may read both."""
    user = {"name": CALLER}
    monkeypatch.setattr(commentService, "dynamodb", ddb_resource)
    monkeypatch.setattr(commentService, "comment_database", comments_table.name)
    monkeypatch.setattr(commentService, "request_to_claims", lambda event: {"tokens": [user["name"]]})
    monkeypatch.setattr(commentService, "CasbinEnforcer", _Allow)
    monkeypatch.setattr(commentService, "get_asset_object_from_id",
                        lambda database_id, asset_id, include_archived=False:
                        {"databaseId": database_id, "assetId": asset_id, "object__type": "asset"})
    monkeypatch.setattr(commentService, "log_action", lambda *args, **kwargs: None)
    for asset_id, comment_ids in ((ASSET_OWN, OWN_COMMENTS), (ASSET_OTHER, OTHER_COMMENTS)):
        for comment_id in comment_ids:
            comments_table.put_item(Item=TestComment(
                database_id=DB, asset_id=asset_id, comment_id=comment_id,
                comment_owner_id=CALLER).get_comment())
    return user


@pytest.mark.unit
class TestCommentListingToken:
    def test_the_listing_without_a_token_is_unchanged(self, comments):
        resp = commentService.lambda_handler(_comment_event(ASSET_OWN), None)
        assert resp["statusCode"] == 200, resp
        assert sorted(c["commentId"] for c in _message(resp)) == sorted(OWN_COMMENTS)

    def test_a_plain_token_naming_another_assets_key_is_refused(self, comments):
        token = legacy_token({"ExclusiveStartKey": {
            "databaseId:assetId": f"{DB}:{ASSET_OTHER}", "commentId": OTHER_COMMENTS[0]}})
        resp = commentService.lambda_handler(_comment_event(ASSET_OWN, token), None)
        _assert_refused(resp, *OWN_COMMENTS, *OTHER_COMMENTS)

    @pytest.mark.parametrize("token", ["garbage", "v1." + "A" * 120], ids=["garbage", "hand-made v1"])
    def test_any_other_token_is_refused(self, comments, token):
        resp = commentService.lambda_handler(_comment_event(ASSET_OWN, token), None)
        _assert_refused(resp, *OWN_COMMENTS, *OTHER_COMMENTS)

    def test_a_token_issued_on_another_listing_is_refused(self, comments):
        token = token_for({"ExclusiveStartKey": {"databaseId": DB, "workflowId": WF_OWN}},
                          user=CALLER, path=f"/database/{DB}/workflows")
        resp = commentService.lambda_handler(_comment_event(ASSET_OWN, token), None)
        _assert_refused(resp, *OWN_COMMENTS, *OTHER_COMMENTS)

    def test_a_token_issued_to_another_caller_is_refused(self, comments):
        token = token_for({"ExclusiveStartKey": {
            "databaseId:assetId": f"{DB}:{ASSET_OWN}", "commentId": OWN_COMMENTS[0]}},
            user=OTHER_CALLER, path=_comment_path(ASSET_OWN))
        resp = commentService.lambda_handler(_comment_event(ASSET_OWN, token), None)
        _assert_refused(resp, *OWN_COMMENTS, *OTHER_COMMENTS)

    def test_the_listing_without_a_token_reads_no_key(self, comments, monkeypatch):
        """The listing issues no token, so a request without one needs no Secrets Manager read."""
        pagingToken._state.update(key=None, aead=None, aead_key=None, client=None, failure=None)
        client = MagicMock()
        with patch("boto3.client", return_value=client):
            resp = commentService.lambda_handler(_comment_event(ASSET_OWN), None)
        assert resp["statusCode"] == 200, resp
        client.get_secret_value.assert_not_called()


# --------------------------------------------------------------------------------------------------
# GET /database/{databaseId}/workflows/{workflowId}/triggers
# --------------------------------------------------------------------------------------------------

def _trigger_path(workflow_id):
    return f"/database/{DB}/workflows/{workflow_id}/triggers"


def _trigger_event(workflow_id, query=None):
    return {
        "requestContext": {"http": {"method": "GET", "path": _trigger_path(workflow_id)}},
        "pathParameters": {"databaseId": DB, "workflowId": workflow_id},
        "queryStringParameters": dict(query) if query else None,
        "headers": {"authorization": "Bearer test-token"},
        "body": None,
    }


def _trigger_row(workflow_id, trigger_key):
    return {
        "workflowDatabaseId:workflowId": f"{DB}:{workflow_id}",
        "workflowDatabaseId": DB,
        "workflowId": workflow_id,
        "triggerType": trigger_key,
        "triggerConfig": {"inputFileFilters": {"allow": ["*.glb"], "exclude": []},
                          "defaultTemplateIds": {}},
        "enabled": True,
        "dateCreated": "2026-01-01T00:00:00Z",
        "dateModified": "2026-01-01T00:00:00Z",
    }


@pytest.fixture
def triggers(monkeypatch, ddb_resource):
    """Two workflows of one database, each with its own triggers; the caller may read both."""
    table = ddb_resource.create_table(
        TableName=TRIGGERS_TABLE, BillingMode="PAY_PER_REQUEST",
        KeySchema=[{"AttributeName": "workflowDatabaseId:workflowId", "KeyType": "HASH"},
                   {"AttributeName": "triggerType", "KeyType": "RANGE"}],
        AttributeDefinitions=[{"AttributeName": "workflowDatabaseId:workflowId", "AttributeType": "S"},
                              {"AttributeName": "triggerType", "AttributeType": "S"}])
    for workflow_id, keys in ((WF_OWN, OWN_TRIGGERS), (WF_OTHER, OTHER_TRIGGERS)):
        for key in keys:
            table.put_item(Item=_trigger_row(workflow_id, key))
    user = {"name": CALLER}
    monkeypatch.setattr(wts, "dynamodb", ddb_resource)
    monkeypatch.setattr(wts, "triggers_table_name", TRIGGERS_TABLE)
    monkeypatch.setattr(wts, "request_to_claims", lambda event: {"tokens": [user["name"]]})
    monkeypatch.setattr(wts, "CasbinEnforcer", _Allow)
    monkeypatch.setattr(wts, "_enforce_parent_workflow",
                        lambda database_id, workflow_id, action, claims:
                        (True, {"databaseId": database_id, "workflowId": workflow_id}))
    monkeypatch.setattr(wts, "log_action", lambda *args, **kwargs: None)
    return user


def _trigger_keys(resp):
    assert resp["statusCode"] == 200, resp
    return [item["triggerType"] for item in _message(resp)["Items"]]


def _other_trigger_ids():
    return [key.partition("#")[2] for key in OTHER_TRIGGERS if "#" in key]


@pytest.mark.unit
class TestTriggerListingToken:
    def test_every_token_is_opaque_and_a_walk_returns_every_row_once(self, triggers):
        full = _trigger_keys(wts.lambda_handler(_trigger_event(WF_OWN, {"pageSize": "100"}), None))
        assert sorted(full) == sorted(OWN_TRIGGERS)

        listed, token = [], None
        for _ in range(len(OWN_TRIGGERS) + 2):
            query = {"pageSize": "1", "maxItems": "1", **({"startingToken": token} if token else {})}
            resp = wts.lambda_handler(_trigger_event(WF_OWN, query), None)
            listed.extend(_trigger_keys(resp))
            token = _message(resp).get("NextToken")
            if not token:
                break
            assert_token_reveals_nothing(token, DB, WF_OWN, *OWN_TRIGGERS)
        assert token is None, "the walk did not end"
        assert listed == full

    def test_a_plain_token_naming_another_workflows_key_is_refused(self, triggers):
        token = legacy_token({"ExclusiveStartKey": {
            "workflowDatabaseId:workflowId": f"{DB}:{WF_OTHER}", "triggerType": OTHER_TRIGGERS[0]}})
        resp = wts.lambda_handler(_trigger_event(WF_OWN, {"startingToken": token}), None)
        _assert_refused(resp, WF_OTHER, *_other_trigger_ids())

    def test_a_token_from_another_workflows_listing_is_refused(self, triggers):
        first = wts.lambda_handler(_trigger_event(WF_OTHER, {"pageSize": "1", "maxItems": "1"}), None)
        token = _message(first)["NextToken"]
        resp = wts.lambda_handler(_trigger_event(WF_OWN, {"startingToken": token}), None)
        _assert_refused(resp, WF_OTHER, *_other_trigger_ids())

    def test_a_token_presented_by_another_caller_is_refused(self, triggers):
        first = wts.lambda_handler(_trigger_event(WF_OWN, {"pageSize": "1", "maxItems": "1"}), None)
        token = _message(first)["NextToken"]
        triggers["name"] = OTHER_CALLER
        resp = wts.lambda_handler(
            _trigger_event(WF_OWN, {"pageSize": "1", "maxItems": "1", "startingToken": token}), None)
        _assert_refused(resp)
