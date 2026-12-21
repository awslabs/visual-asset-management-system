#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Every subscription route acts only for the calling user, administrators included.

* ``POST /subscriptions`` and ``DELETE /unsubscribe`` take exactly one subscriber, the caller: two
  subscribers answer 400 and another user answers 403, before the asset is read. Both need GET on the
  asset, so a caller who can only read the asset subscribes and unsubscribes itself.
* ``POST /check-subscription`` answers 403 for any user ID but the caller's.
* ``PUT`` and ``DELETE /subscriptions`` answer 403 for every caller, ahead of the body check.
* ``GET /subscriptions`` returns only the rows that list the caller, each with the caller as its one
  subscriber.

The three handlers run against moto tables of the deployed shape and a moto SNS. The Tier 2 stand-in
records the action of each asset check.
"""

import json

import boto3
import pytest
from moto import mock_aws

from backend.backend.common import dynamodb as real_dynamodb
from backend.backend.handlers.subscription import checkSubscriptionService as check_svc
from backend.backend.handlers.subscription import subscriptionService as svc
from backend.backend.handlers.subscription import unsubscribeService as unsub_svc

REGION = "us-east-1"
SUBSCRIPTIONS = "subscriptionsStorageTableV2"
ASSETS = "assetStorageTable"
USERS = "userStorageTable"
DB = "database-a"
ASSET_ID = "xasset-1"
OTHER_ASSET_ID = "xasset-2"
EVENT = "Asset Version Change"
SORT_KEY = "entityName:databaseId:entityId"
ALICE, BOB, CAROL = "alice@example.com", "bob@example.com", "carol@example.com"
LIST_REFUSED = ("Subscriber lists cannot be edited or deleted. "
                "Each user subscribes and unsubscribes themselves.")


class _Enforcer:
    """Tier 1 allows; Tier 2 allows the actions in `actions` and records each one asked for."""

    actions = {"GET", "POST"}
    asked = []

    def __init__(self, claims_and_roles):
        pass

    def enforceAPI(self, event):
        return True

    def enforce(self, obj, action=None):
        _Enforcer.asked.append(action)
        return action in _Enforcer.actions


class _Caller:
    user_id = ALICE


@pytest.fixture
def aws(monkeypatch):
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name=REGION)
        client = boto3.client("dynamodb", region_name=REGION)
        sns = boto3.client("sns", region_name=REGION)
        resource.create_table(
            TableName=SUBSCRIPTIONS, BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "eventName", "KeyType": "HASH"},
                       {"AttributeName": SORT_KEY, "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "eventName", "AttributeType": "S"},
                                  {"AttributeName": SORT_KEY, "AttributeType": "S"}])
        assets = resource.create_table(
            TableName=ASSETS, BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "databaseId", "KeyType": "HASH"},
                       {"AttributeName": "assetId", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "databaseId", "AttributeType": "S"},
                                  {"AttributeName": "assetId", "AttributeType": "S"}])
        resource.create_table(
            TableName=USERS, BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "userId", "AttributeType": "S"}])
        for asset_id in (ASSET_ID, OTHER_ASSET_ID):
            assets.put_item(Item={"databaseId": DB, "assetId": asset_id, "assetName": f"{asset_id} name"})

        reads = []
        denials = []

        def lookup(database_id, asset_id, include_archived=False):
            reads.append((database_id, asset_id))
            row = real_dynamodb.get_asset_record(assets, database_id, asset_id, include_archived)
            return {**row, "object__type": "asset"} if row else None

        _Enforcer.actions = {"GET", "POST"}
        _Enforcer.asked = []
        _Caller.user_id = ALICE
        for module in (svc, check_svc, unsub_svc):
            monkeypatch.setattr(module, "dynamodb", resource)
            monkeypatch.setattr(module, "subscription_table_name", SUBSCRIPTIONS)
            monkeypatch.setattr(module, "request_to_claims", lambda event: {"tokens": [_Caller.user_id]})
            monkeypatch.setattr(module, "CasbinEnforcer", _Enforcer)
            monkeypatch.setattr(module, "get_asset_object_from_id", lookup)
            monkeypatch.setattr(module, "asset_authorization_object", real_dynamodb.asset_authorization_object,
                                raising=False)
            monkeypatch.setattr(module, "log_action", lambda *args, **kwargs: None)
            # raising=False: installed whether or not the module imported the helper
            monkeypatch.setattr(module, "log_authorization",
                                lambda claims, authorized, data=None: denials.append((authorized, data)),
                                raising=False)
        for module in (svc, unsub_svc):
            monkeypatch.setattr(module, "dynamodb_client", client)
            monkeypatch.setattr(module, "sns_client", sns)
            monkeypatch.setattr(module, "asset_table_name", ASSETS)
        for module in (svc, unsub_svc):
            monkeypatch.setattr(module, "user_table_name", USERS, raising=False)
            monkeypatch.setattr(module, "batch_get_items", real_dynamodb.batch_get_items, raising=False)
        monkeypatch.setattr(svc, "validate_pagination_info", lambda params: None)
        yield {"subscriptions": resource.Table(SUBSCRIPTIONS), "reads": reads, "denials": denials}


def _body(subscribers=(ALICE,), asset_id=ASSET_ID):
    return {"eventName": EVENT, "entityName": "Asset", "entityId": asset_id, "databaseId": DB,
            "subscribers": list(subscribers)}


def _event(method, path, body=None):
    event = {"requestContext": {"http": {"method": method, "path": path}},
             "queryStringParameters": {"maxItems": "100", "pageSize": "100", "startingToken": None}}
    if body is not None:
        event["body"] = json.dumps(body)
    return event


def _answer(response):
    return response["statusCode"], json.loads(response["body"])["message"]


def _subscribe(subscribers=(ALICE,), asset_id=ASSET_ID):
    return svc.lambda_handler(_event("POST", "/subscriptions", _body(subscribers, asset_id)), None)


def _unsubscribe(subscribers=(ALICE,)):
    return unsub_svc.lambda_handler(_event("DELETE", "/unsubscribe", _body(subscribers)), None)


def _check(user_id):
    return check_svc.lambda_handler(_event("POST", "/check-subscription", {
        "userId": user_id, "assetId": ASSET_ID, "databaseId": DB}), None)


def _list():
    response = svc.lambda_handler(_event("GET", "/subscriptions"), None)
    assert response["statusCode"] == 200, response["body"]
    return json.loads(response["body"])["message"]["Items"]


def _subscribers(aws, asset_id=ASSET_ID):
    row = aws["subscriptions"].get_item(Key={"eventName": EVENT, SORT_KEY: f"Asset:{DB}:{asset_id}"}).get("Item")
    return None if row is None else row["subscribers"]


def _seed_row(aws, subscribers, asset_id=ASSET_ID):
    """A stored row naming several users, as an earlier release could write."""
    aws["subscriptions"].put_item(Item={"eventName": EVENT, SORT_KEY: f"Asset:{DB}:{asset_id}",
                                        "entityName": "Asset", "databaseId": DB, "entityId": asset_id,
                                        "subscribers": list(subscribers)})


WRITE_CALLS = [
    pytest.param(_subscribe, id="POST-subscriptions"),
    pytest.param(_unsubscribe, id="DELETE-unsubscribe"),
]


@pytest.mark.unit
@pytest.mark.parametrize("call", WRITE_CALLS)
class TestAWriteNamesOnlyTheCaller:
    def test_another_users_id_is_403_before_the_asset_read(self, aws, call):
        _seed_row(aws, [BOB])
        assert _answer(call((BOB,))) == (403, "You can only subscribe or unsubscribe your own user ID.")
        assert aws["reads"] == [] and _Enforcer.asked == []
        assert _subscribers(aws) == [BOB]

    @pytest.mark.parametrize("subscribers", [(ALICE, BOB), (BOB, CAROL), (ALICE, ALICE)],
                             ids=["caller-and-another", "two-others", "caller-twice"])
    def test_two_subscribers_is_400_before_the_asset_read(self, aws, call, subscribers):
        _seed_row(aws, [BOB, CAROL])
        assert _answer(call(subscribers)) == (400, "Exactly one subscriber is accepted: your own user ID.")
        assert aws["reads"] == [] and _Enforcer.asked == []
        assert _subscribers(aws) == [BOB, CAROL]

    def test_an_administrator_is_held_to_the_same_rule(self, aws, call):
        # No role is told apart: the stand-in allows every action, as an administrator's role does
        _Enforcer.actions = {"GET", "POST", "PUT", "DELETE"}
        assert call((BOB,))["statusCode"] == 403

    def test_the_caller_compares_after_normalization(self, aws, call):
        # A fullwidth spelling folds to the caller's ID, as request_to_claims folds the token
        if call is _unsubscribe:
            _seed_row(aws, [ALICE])
        assert call(("ａlice@example.com",))["statusCode"] == 200
        assert _subscribers(aws) == ([] if call is _unsubscribe else [ALICE])


@pytest.mark.unit
class TestReadAccessIsEnoughForYourself:
    def test_a_caller_with_asset_get_only_subscribes_and_unsubscribes_itself(self, aws):
        _Enforcer.actions = {"GET"}
        assert _subscribe()["statusCode"] == 200
        assert _subscribers(aws) == [ALICE]
        assert _answer(_check(ALICE)) == (200, "success")
        assert _unsubscribe()["statusCode"] == 200
        assert _subscribers(aws) == []
        assert set(_Enforcer.asked) == {"GET"}

    def test_a_caller_without_asset_get_is_refused(self, aws):
        _Enforcer.actions = {"POST"}
        assert _answer(_subscribe()) == (403, "Not Authorized")
        _seed_row(aws, [ALICE])
        assert _answer(_unsubscribe()) == (403, "Not Authorized")
        assert _subscribers(aws) == [ALICE]

    def test_unsubscribing_leaves_the_other_entries(self, aws):
        _seed_row(aws, [BOB, ALICE, CAROL])
        assert _unsubscribe()["statusCode"] == 200
        assert _subscribers(aws) == [BOB, CAROL]


@pytest.mark.unit
class TestTheCheckAnswersForTheCallerOnly:
    def test_another_users_id_is_403_before_the_asset_read(self, aws):
        _seed_row(aws, [BOB])
        assert _answer(_check(BOB)) == (403, "You can only check your own subscription.")
        assert aws["reads"] == [] and _Enforcer.asked == []

    def test_the_callers_own_id_is_answered(self, aws):
        _seed_row(aws, [BOB])
        assert _answer(_check(ALICE)) == (200, "Subscription doesn't exists.")
        _seed_row(aws, [BOB, ALICE])
        assert _answer(_check(ALICE)) == (200, "success")


@pytest.mark.unit
@pytest.mark.parametrize("method", ["PUT", "DELETE"])
class TestTheListIsNeverReplacedOrDeleted:
    def test_no_body_is_403(self, aws, method):
        assert _answer(svc.lambda_handler(_event(method, "/subscriptions"), None)) == (403, LIST_REFUSED)
        assert aws["reads"] == [] and _Enforcer.asked == []

    def test_a_body_naming_only_the_caller_is_403_and_the_row_stays(self, aws, method):
        _Enforcer.actions = {"GET", "POST", "PUT", "DELETE"}
        _seed_row(aws, [ALICE, BOB])
        response = svc.lambda_handler(_event(method, "/subscriptions", _body((ALICE,))), None)
        assert _answer(response) == (403, LIST_REFUSED)
        assert _subscribers(aws) == [ALICE, BOB]
        assert aws["reads"] == []


def _users():
    return boto3.resource("dynamodb", region_name=REGION).Table(USERS)


def _topic_endpoints(asset_id=ASSET_ID):
    """The email endpoints on the asset's topic, sorted."""
    sns = boto3.client("sns", region_name=REGION)
    asset = boto3.resource("dynamodb", region_name=REGION).Table(ASSETS).get_item(
        Key={"databaseId": DB, "assetId": asset_id})["Item"]
    return sorted(s["Endpoint"] for s in sns.list_subscriptions_by_topic(TopicArn=asset["snsTopic"])["Subscriptions"])


def _subscribe_as(user_id, email=None):
    """Subscribe `user_id` itself, with `email` as its profile email when given."""
    if email is not None:
        _users().put_item(Item={"userId": user_id, "email": email})
    _Caller.user_id = user_id
    assert _subscribe((user_id,))["statusCode"] == 200


def _unsubscribe_as(user_id):
    _Caller.user_id = user_id
    return _unsubscribe((user_id,))


SHARED_MAILBOX = "team@example.com"


@pytest.mark.unit
class TestUnsubscribingKeepsAnotherEntrysAddress:
    """The caller's release leaves on the topic every address another entry on the row resolves to:
    another user's profile email, or an entry's own value. Only the caller's entry leaves the row."""

    def test_two_users_sharing_a_profile_email_one_unsubscribes(self, aws):
        _subscribe_as("user-a", SHARED_MAILBOX)
        _subscribe_as("user-b", SHARED_MAILBOX)
        assert _topic_endpoints() == [SHARED_MAILBOX]
        assert _unsubscribe_as("user-a")["statusCode"] == 200
        assert _subscribers(aws) == ["user-b"]
        assert _topic_endpoints() == [SHARED_MAILBOX]
        _Caller.user_id = "user-b"
        assert _answer(_check("user-b")) == (200, "success")

    def test_a_caller_not_on_the_row_with_another_entrys_address_releases_nothing(self, aws):
        _subscribe_as("user-b", SHARED_MAILBOX)
        _users().put_item(Item={"userId": "user-c", "email": SHARED_MAILBOX})
        assert _unsubscribe_as("user-c")["statusCode"] == 200
        assert _subscribers(aws) == ["user-b"]
        assert _topic_endpoints() == [SHARED_MAILBOX]

    def test_an_entry_that_is_no_users_id_keeps_its_address(self, aws):
        # A stored entry naming the address itself, as an earlier release could write
        _subscribe_as("user-a", SHARED_MAILBOX)
        _seed_row(aws, ["user-a", SHARED_MAILBOX])
        assert _unsubscribe_as("user-a")["statusCode"] == 200
        assert _subscribers(aws) == [SHARED_MAILBOX]
        assert _topic_endpoints() == [SHARED_MAILBOX]

    def test_an_entry_in_another_letter_case_keeps_the_address(self, aws):
        # The caller's ID stored under another spelling is another entry, and the topic match ignores case
        _subscribe_as(ALICE)
        _seed_row(aws, [ALICE, ALICE.upper()])
        assert _unsubscribe_as(ALICE)["statusCode"] == 200
        assert _subscribers(aws) == [ALICE.upper()]
        assert _topic_endpoints() == [ALICE]

    def test_the_callers_own_address_is_released_when_no_other_entry_uses_it(self, aws):
        _subscribe_as("user-a", "a@example.com")
        _subscribe_as("user-b", "b@example.com")
        assert _unsubscribe_as("user-a")["statusCode"] == 200
        assert _subscribers(aws) == ["user-b"]
        assert _topic_endpoints() == ["b@example.com"]

    def test_an_email_shaped_entry_whose_user_has_no_profile_email(self, aws):
        # The record exists with a blank email, so the entry stands for its own value
        _users().put_item(Item={"userId": BOB, "email": ""})
        _subscribe_as(BOB)
        _subscribe_as(ALICE)
        assert _topic_endpoints() == [ALICE, BOB]
        assert _unsubscribe_as(ALICE)["statusCode"] == 200
        assert _subscribers(aws) == [BOB]
        assert _topic_endpoints() == [BOB]

    def test_a_caller_not_on_the_row_still_releases_its_own_address(self, aws):
        # The retry after a failure between the topic release and the row rewrite
        _subscribe_as(ALICE)
        _subscribe_as(BOB)
        _seed_row(aws, [BOB])
        assert _unsubscribe_as(ALICE)["statusCode"] == 200
        assert _subscribers(aws) == [BOB]
        assert _topic_endpoints() == [BOB]

    def test_a_user_the_batch_read_left_unprocessed_is_read_again(self, aws, monkeypatch):
        _subscribe_as("user-a", SHARED_MAILBOX)
        _subscribe_as("user-b", SHARED_MAILBOX)
        real = unsub_svc.batch_get_items

        def batch_leaving_b_unprocessed(resource, table, keys, **kwargs):
            rows, unresolved = real(resource, table, keys, **kwargs)
            kept = [row for row in rows if row["userId"] != "user-b"]
            return kept, unresolved + [{"userId": "user-b"}]

        monkeypatch.setattr(unsub_svc, "batch_get_items", batch_leaving_b_unprocessed)
        assert _unsubscribe_as("user-a")["statusCode"] == 200
        assert _topic_endpoints() == [SHARED_MAILBOX]

    def test_the_other_entries_are_read_in_one_batch(self, aws, monkeypatch):
        _subscribe_as("user-a", SHARED_MAILBOX)
        _seed_row(aws, ["user-a"] + [f"user-{n}" for n in range(150)])
        batches = []
        real = unsub_svc.batch_get_items

        def recording(resource, table, keys, **kwargs):
            batches.append(len(keys))
            return real(resource, table, keys, **kwargs)

        monkeypatch.setattr(unsub_svc, "batch_get_items", recording)
        assert _unsubscribe_as("user-a")["statusCode"] == 200
        assert batches == [150]


@pytest.mark.unit
class TestEachRefusalIsAudited:
    """A 403 the handler answers itself writes a denied authorization record, as a refused Casbin
    check does; a 400 (a malformed request) writes none."""

    @pytest.mark.parametrize("call, path", [
        pytest.param(lambda: _subscribe((BOB,)), "/subscriptions", id="POST-subscriptions"),
        pytest.param(lambda: _unsubscribe((BOB,)), "/unsubscribe", id="DELETE-unsubscribe"),
        pytest.param(lambda: _check(BOB), "/check-subscription", id="check"),
    ])
    def test_another_user_is_recorded_as_denied(self, aws, call, path):
        assert call()["statusCode"] == 403
        assert aws["denials"] == [(False, {"action": "DELETE" if path == "/unsubscribe" else "POST", "obj": {
            "object__type": "subscription", "route__path": path, "databaseId": DB, "entityId": ASSET_ID}})]

    @pytest.mark.parametrize("method", ["PUT", "DELETE"])
    def test_a_list_write_is_recorded_as_denied(self, aws, method):
        assert svc.lambda_handler(_event(method, "/subscriptions"), None)["statusCode"] == 403
        assert aws["denials"] == [(False, {"action": method, "obj": {
            "object__type": "subscription", "route__path": "/subscriptions"}})]

    def test_two_subscribers_record_no_denial(self, aws):
        assert _subscribe((ALICE, BOB))["statusCode"] == 400
        assert aws["denials"] == []


@pytest.mark.unit
class TestTheListingHoldsTheCallersEntriesOnly:
    def test_rows_that_list_the_caller_come_back_with_the_caller_alone(self, aws):
        _seed_row(aws, [BOB, ALICE, CAROL], asset_id=ASSET_ID)
        _seed_row(aws, [BOB, CAROL], asset_id=OTHER_ASSET_ID)
        items = _list()
        assert [(item["entityId"], item["subscribers"]) for item in items] == [(ASSET_ID, [ALICE])]
        assert BOB not in json.dumps(items) and CAROL not in json.dumps(items)

    def test_another_caller_sees_its_own_entries(self, aws):
        _seed_row(aws, [BOB, ALICE], asset_id=ASSET_ID)
        _seed_row(aws, [BOB], asset_id=OTHER_ASSET_ID)
        _Caller.user_id = BOB
        assert sorted((item["entityId"], tuple(item["subscribers"])) for item in _list()) == [
            (ASSET_ID, (BOB,)), (OTHER_ASSET_ID, (BOB,))]

    def test_a_row_not_listing_the_caller_reads_no_asset(self, aws, monkeypatch):
        _seed_row(aws, [BOB])
        batches = []
        monkeypatch.setattr(svc, "batch_get_items",
                            lambda resource, table, keys, **kw: batches.append(keys) or ([], []))
        assert _list() == []
        assert batches == []
