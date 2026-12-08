#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Each subscriber is checked against the asset when a change notification is sent.

Before it publishes to the asset's topic, sendEmail has the shared recipient check
(`common/notificationRecipients.py`) read the asset's subscription row and decide, as each subscriber
who is a VAMS user (a user record or a role assignment), both tiers of the asset GET: the API route
and the asset object. A subscriber either check refuses has their topic subscriptions removed (every
page of ListSubscriptionsByTopic, the address matched without regard to case); the subscription row
is not written. An address-only recipient is not checked. When the check cannot be completed, nothing
is published for the change. Every behaviour case is paired with a positive control.

The harness patches the same fakes into sendEmail and the shared module, so each test reads the
same whichever module makes a read.
"""

import json
import sys

import pytest
from botocore.exceptions import ClientError

from backend.backend.handlers.sendEmail import sendEmail

# The shared check, as sendEmail imports it (registered by tests/conftest.py). None on a build
# without it: the tests then run against sendEmail alone and fail on behaviour.
recipients = sys.modules.get("common.notificationRecipients")

ASSET_ID = "turbine-blade"
DATABASE_ID = "db1"
TOPIC_ARN = "arn:aws:sns:us-east-1:123456789012:AssetTopicdb1-turbine-blade-0123456789abcdef"  # pragma: allowlist secret - test fixture, an SNS topic ARN with an example account
SUBSCRIPTION_SORT = f"Asset:{DATABASE_ID}:{ASSET_ID}"

ASSET_TABLE = "assetStorageTable"
SUBSCRIPTION_TABLE = "subscriptionsStorageTable"
USER_TABLE = "userStorageTable"
USER_ROLES_TABLE = "userRolesStorageTable"


def _sub_arn(n):
    return f"{TOPIC_ARN}:0000000{n}-aaaa-bbbb-cccc-dddddddddddd"


class FakeDynamo:
    """The four reads sendEmail makes, keyed on the table name; any write is recorded."""

    def __init__(self, subscribers, profiles=None, role_holders=(), subscription_error=None,
                 asset_row=None):
        self.subscribers = subscribers
        self.profiles = profiles or {}
        self.role_holders = set(role_holders)
        self.subscription_error = subscription_error
        self.asset_row = asset_row or {
            "assetId": {"S": ASSET_ID},
            "databaseId": {"S": DATABASE_ID},
            "assetName": {"S": "Turbine Blade"},
            "assetType": {"S": ".glb"},
            "tags": {"L": [{"S": "restricted"}]},
            "currentVersionId": {"S": "3"},
            "snsTopic": {"S": TOPIC_ARN},
        }
        self.reads = []
        self.writes = []

    def query(self, **kwargs):
        self.reads.append(("query", kwargs["TableName"]))
        if kwargs["TableName"] == ASSET_TABLE:
            return {"Items": [self.asset_row]}
        if kwargs["TableName"] == USER_ROLES_TABLE:
            user_id = kwargs["ExpressionAttributeValues"][":userId"]["S"]
            return {"Items": [{"userId": {"S": user_id}}] if user_id in self.role_holders else []}
        raise AssertionError(f"unexpected query on {kwargs['TableName']}")

    def get_item(self, **kwargs):
        table = kwargs["TableName"]
        self.reads.append(("get_item", table))
        if table == SUBSCRIPTION_TABLE:
            if self.subscription_error is not None:
                raise self.subscription_error
            assert kwargs["Key"] == {"eventName": {"S": "Asset Version Change"},
                                     "entityName:databaseId:entityId": {"S": SUBSCRIPTION_SORT}}
            if self.subscribers is None:
                return {}
            return {"Item": {"subscribers": {"L": [{"S": s} for s in self.subscribers]}}}
        if table == USER_TABLE:
            user_id = kwargs["Key"]["userId"]["S"]
            profile = self.profiles.get(user_id)
            if profile is None:
                return {}
            item = {"userId": {"S": user_id}}
            if profile:
                item["email"] = {"S": profile}
            return {"Item": item}
        raise AssertionError(f"unexpected get_item on {table}")

    def put_item(self, **kwargs):
        self.writes.append(("put_item", kwargs))

    def update_item(self, **kwargs):
        self.writes.append(("update_item", kwargs))

    def delete_item(self, **kwargs):
        self.writes.append(("delete_item", kwargs))


class FakeSns:
    """A topic's subscriptions served in pages of `page_size`, with unsubscribe and publish recorded."""

    def __init__(self, subscriptions, page_size=100, list_error=None, gone=()):
        self.subscriptions = subscriptions
        self.page_size = page_size
        self.list_error = list_error
        # Subscriptions another send has already removed: Unsubscribe answers NotFound.
        self.gone = set(gone)
        self.list_calls = []
        self.unsubscribed = []
        self.published = []

    def list_subscriptions_by_topic(self, **kwargs):
        self.list_calls.append(kwargs)
        if self.list_error is not None:
            raise self.list_error
        assert kwargs["TopicArn"] == TOPIC_ARN
        start = int(kwargs.get("NextToken", "0"))
        page = {"Subscriptions": self.subscriptions[start:start + self.page_size]}
        if start + self.page_size < len(self.subscriptions):
            page["NextToken"] = str(start + self.page_size)
        return page

    def unsubscribe(self, **kwargs):
        if kwargs["SubscriptionArn"] in self.gone:
            raise ClientError({"Error": {"Code": "NotFound", "Message": "Subscription does not exist"}},
                              "Unsubscribe")
        self.unsubscribed.append(kwargs["SubscriptionArn"])

    def publish(self, **kwargs):
        self.published.append(kwargs)
        return {"MessageId": "m-1"}


def _subscription(n, endpoint):
    return {"SubscriptionArn": _sub_arn(n), "Endpoint": endpoint, "Protocol": "email",
            "TopicArn": TOPIC_ARN}


class Checks(list):
    """The checks the fake engine was asked, with the audit records written beside them."""
    audit = None


def _install(monkeypatch, dynamo, sns, allowed, unavailable=(), route_denied=()):
    """Patch the clients and the engine. `allowed` holds the users whose checks pass;
    `route_denied` the users of those refused the API route check only; `unavailable` the users
    whose policy could not be built. Returns the recorded checks and the audit records written."""
    checks = Checks()
    audit = []

    class FakeEnforcer:
        def __init__(self, claims_and_roles):
            self.user_id = claims_and_roles["tokens"][0]
            self.mfa_enabled = claims_and_roles["mfaEnabled"]
            # The shared check calls the engine directly; a build without it calls enforce().
            self.service_object = self

        def enforce(self, obj, act):
            checks.append((self.user_id, obj, act, self.mfa_enabled))
            if obj.get("object__type") == "api" and self.user_id in route_denied:
                return False
            return self.user_id in allowed

        def policy_unavailable(self):
            return self.user_id in unavailable

    def fake_request_to_claims(event):
        cross_call = event["lambdaCrossCall"]
        return {"tokens": [cross_call["userName"]], "roles": [], "mfaEnabled": cross_call["mfaEnabled"]}

    def record_audit(claims_and_roles, authorized, custom_data=None):
        audit.append((claims_and_roles["tokens"][0], authorized, custom_data))

    monkeypatch.setattr(sendEmail, "dynamodb_client", dynamo)
    monkeypatch.setattr(sendEmail, "sns_client", sns)
    # raising=False: the same test runs against a build whose check lives elsewhere and fails on
    # behaviour, not on a missing name.
    modules = [sendEmail] + ([recipients] if recipients is not None else [])
    for module in modules:
        monkeypatch.setattr(module, "dynamodb_client", dynamo, raising=False)
        monkeypatch.setattr(module, "sns_client", sns, raising=False)
        monkeypatch.setattr(module, "CasbinEnforcer", FakeEnforcer, raising=False)
        monkeypatch.setattr(module, "request_to_claims", fake_request_to_claims, raising=False)
        monkeypatch.setattr(module, "log_authorization", record_audit, raising=False)
    for name, value in (("asset_table_name", ASSET_TABLE), ("subscription_table_name", SUBSCRIPTION_TABLE),
                        ("user_table_name", USER_TABLE), ("user_roles_table_name", USER_ROLES_TABLE)):
        for module in modules:
            monkeypatch.setattr(module, name, value, raising=False)
    checks.audit = audit
    return checks


def _send():
    return sendEmail.lambda_handler({"assetId": ASSET_ID, "databaseId": DATABASE_ID}, None)


@pytest.mark.unit
class TestAllowedSubscribersAreNotified:
    def test_allowed_user_is_notified_and_nothing_is_removed(self, monkeypatch):
        """Positive control: a subscriber who may view the asset keeps the notification."""
        dynamo = FakeDynamo(["alice"], profiles={"alice": "alice@example.com"})
        sns = FakeSns([_subscription(1, "alice@example.com")])
        _install(monkeypatch, dynamo, sns, allowed={"alice"})

        response = _send()

        assert response["statusCode"] == 200
        assert json.loads(response["body"])["message"] == "Email sent successfully"
        assert len(sns.published) == 1
        assert sns.published[0]["TopicArn"] == TOPIC_ARN
        assert sns.unsubscribed == []
        assert len(sns.list_calls) == 1, "the topic is read once, to find endpoints no subscriber resolves to"

    def test_check_is_the_asset_get_on_the_stored_row_as_the_subscriber(self, monkeypatch):
        dynamo = FakeDynamo(["alice"], profiles={"alice": "alice@example.com"})
        sns = FakeSns([_subscription(1, "alice@example.com")])
        checks = _install(monkeypatch, dynamo, sns, allowed={"alice"})

        _send()

        object_checks = [check for check in checks if check[1]["object__type"] == "asset"]
        assert len(object_checks) == 1
        user_id, obj, act, mfa_enabled = object_checks[0]
        assert (user_id, act) == ("alice", "GET")
        assert obj["object__type"] == "asset"
        # The fields a constraint reads come from the stored row, not from the event.
        assert obj["databaseId"] == DATABASE_ID
        assert obj["assetName"] == "Turbine Blade"
        assert obj["assetType"] == ".glb"
        assert obj["tags"] == ["restricted"]
        assert mfa_enabled is True


@pytest.mark.unit
class TestDeniedSubscribersAreRemovedFromTheTopic:
    def test_denied_user_is_removed_and_others_still_notified(self, monkeypatch):
        dynamo = FakeDynamo(["alice", "bob"],
                            profiles={"alice": "alice@example.com", "bob": "Bob@Example.com"})
        sns = FakeSns([_subscription(1, "alice@example.com"), _subscription(2, "bob@example.com")])
        _install(monkeypatch, dynamo, sns, allowed={"alice"})

        response = _send()

        assert sns.unsubscribed == [_sub_arn(2)], "only the refused subscriber's endpoint goes"
        assert response["statusCode"] == 200
        assert len(sns.published) == 1, "the allowed subscriber is still notified"

    def test_removal_happens_before_the_publish(self, monkeypatch):
        dynamo = FakeDynamo(["alice", "bob"], profiles={"alice": "a@example.com", "bob": "b@example.com"})
        sns = FakeSns([_subscription(1, "a@example.com"), _subscription(2, "b@example.com")])
        order = []
        sns.unsubscribe = lambda **kw: order.append("unsubscribe")
        sns.publish = lambda **kw: order.append("publish")
        _install(monkeypatch, dynamo, sns, allowed={"alice"})

        _send()

        assert order == ["unsubscribe", "publish"]

    def test_subscription_row_is_not_written(self, monkeypatch):
        dynamo = FakeDynamo(["alice", "bob"], profiles={"alice": "a@example.com", "bob": "b@example.com"})
        sns = FakeSns([_subscription(1, "a@example.com"), _subscription(2, "b@example.com")])
        _install(monkeypatch, dynamo, sns, allowed={"alice"})

        _send()

        assert sns.unsubscribed == [_sub_arn(2)]
        assert dynamo.writes == [], "the refused subscriber stays on the subscription record"

    def test_every_page_of_the_topic_is_read(self, monkeypatch):
        endpoints = [_subscription(n, f"other{n}@example.com") for n in range(1, 6)]
        endpoints.append(_subscription(9, "BOB@example.com"))
        dynamo = FakeDynamo(["bob", "carol"] + [f"other{n}@example.com" for n in range(1, 6)],
                            profiles={"bob": "bob@example.com", "carol": "c@example.com"})
        sns = FakeSns(endpoints, page_size=2)
        _install(monkeypatch, dynamo, sns, allowed={"carol"})

        _send()

        assert [call.get("NextToken") for call in sns.list_calls] == [None, "2", "4"]
        assert sns.unsubscribed == [_sub_arn(9)]

    def test_endpoint_stored_under_the_user_id_is_removed(self, monkeypatch):
        # A user without a profile email was subscribed under their email-shaped user ID.
        dynamo = FakeDynamo(["dave@example.com"], role_holders={"dave@example.com"})
        sns = FakeSns([_subscription(1, "Dave@Example.com")])
        _install(monkeypatch, dynamo, sns, allowed=set())

        _send()

        assert sns.unsubscribed == [_sub_arn(1)]

    def test_pending_confirmation_is_left_alone(self, monkeypatch):
        dynamo = FakeDynamo(["alice", "bob"], profiles={"alice": "a@example.com", "bob": "b@example.com"})
        sns = FakeSns([_subscription(1, "a@example.com"),
                       {"SubscriptionArn": "PendingConfirmation", "Endpoint": "b@example.com",
                        "Protocol": "email", "TopicArn": TOPIC_ARN}])
        _install(monkeypatch, dynamo, sns, allowed={"alice"})

        response = _send()

        assert sns.unsubscribed == []
        assert response["statusCode"] == 200

    def test_nothing_is_published_when_no_subscriber_remains(self, monkeypatch):
        dynamo = FakeDynamo(["bob"], profiles={"bob": "b@example.com"})
        sns = FakeSns([_subscription(1, "b@example.com")])
        _install(monkeypatch, dynamo, sns, allowed=set())

        response = _send()

        assert sns.unsubscribed == [_sub_arn(1)]
        assert sns.published == []
        assert response["statusCode"] == 200
        assert json.loads(response["body"])["message"] == "No subscribers to notify"

    def test_nothing_is_published_for_an_asset_without_a_subscription_row(self, monkeypatch):
        dynamo = FakeDynamo(None)
        sns = FakeSns([_subscription(1, "left-over@example.com")])
        _install(monkeypatch, dynamo, sns, allowed=set())

        response = _send()

        assert sns.published == []
        assert response["statusCode"] == 200


@pytest.mark.unit
class TestAddressOnlyRecipients:
    def test_address_only_entry_is_not_checked_or_removed(self, monkeypatch):
        dynamo = FakeDynamo(["shared-mailbox@example.com"])
        sns = FakeSns([_subscription(1, "shared-mailbox@example.com")])
        checks = _install(monkeypatch, dynamo, sns, allowed=set())

        response = _send()

        assert checks == [], "no VAMS identity to check"
        assert sns.unsubscribed == []
        assert len(sns.published) == 1
        assert response["statusCode"] == 200

    def test_user_with_a_role_but_no_profile_is_checked(self, monkeypatch):
        """Control: a role assignment alone makes the value a VAMS user."""
        dynamo = FakeDynamo(["erin@example.com"], role_holders={"erin@example.com"})
        sns = FakeSns([_subscription(1, "erin@example.com")])
        checks = _install(monkeypatch, dynamo, sns, allowed=set())

        _send()

        assert [check[0] for check in checks] == ["erin@example.com"]
        assert sns.unsubscribed == [_sub_arn(1)]


@pytest.mark.unit
class TestCheckErrorHoldsTheNotification:
    def test_subscription_read_error_holds_the_publish(self, monkeypatch):
        dynamo = FakeDynamo(["alice"], profiles={"alice": "a@example.com"},
                            subscription_error=Exception("ProvisionedThroughputExceededException"))
        sns = FakeSns([_subscription(1, "a@example.com")])
        _install(monkeypatch, dynamo, sns, allowed={"alice"})

        response = _send()

        assert response["statusCode"] == 500
        assert json.loads(response["body"])["message"] == "Internal Server Error"
        assert sns.published == []

    def test_unavailable_policy_holds_the_publish_and_removes_nobody(self, monkeypatch):
        dynamo = FakeDynamo(["alice", "bob"], profiles={"alice": "a@example.com", "bob": "b@example.com"})
        sns = FakeSns([_subscription(1, "a@example.com"), _subscription(2, "b@example.com")])
        _install(monkeypatch, dynamo, sns, allowed={"alice"}, unavailable={"bob"})

        response = _send()

        assert response["statusCode"] == 500
        assert sns.published == []
        assert sns.unsubscribed == [], "a denial that is not the policy's answer removes nobody"

    def test_topic_listing_error_holds_the_publish(self, monkeypatch):
        dynamo = FakeDynamo(["alice", "bob"], profiles={"alice": "a@example.com", "bob": "b@example.com"})
        sns = FakeSns([], list_error=Exception("ThrottledException"))
        _install(monkeypatch, dynamo, sns, allowed={"alice"})

        response = _send()

        assert response["statusCode"] == 500
        assert sns.published == []

    def test_unsubscribe_error_holds_the_publish(self, monkeypatch):
        dynamo = FakeDynamo(["alice", "bob"], profiles={"alice": "a@example.com", "bob": "b@example.com"})
        sns = FakeSns([_subscription(1, "a@example.com"), _subscription(2, "b@example.com")])

        def failing_unsubscribe(**kwargs):
            raise Exception("AuthorizationErrorException")

        sns.unsubscribe = failing_unsubscribe
        _install(monkeypatch, dynamo, sns, allowed={"alice"})

        response = _send()

        assert response["statusCode"] == 500
        assert sns.published == []


@pytest.mark.unit
class TestBothTiersOfTheAssetGet:
    """"Can view the asset" is both checks every asset route makes: the API route and the object."""

    def test_route_check_is_the_asset_route_as_the_subscriber(self, monkeypatch):
        dynamo = FakeDynamo(["alice"], profiles={"alice": "alice@example.com"})
        sns = FakeSns([_subscription(1, "alice@example.com")])
        checks = _install(monkeypatch, dynamo, sns, allowed={"alice"})

        _send()

        route_checks = [check for check in checks if check[1]["object__type"] == "api"]
        assert [(c[0], c[1], c[2]) for c in route_checks] == [
            ("alice", {"object__type": "api", "route__path": f"/database/{DATABASE_ID}/assets/{ASSET_ID}"},
             "GET")]

    def test_subscriber_refused_the_route_is_removed(self, monkeypatch):
        # The object check alone passes (a role granting the asset object but not the asset route).
        dynamo = FakeDynamo(["alice", "carol"], profiles={"alice": "a@example.com", "carol": "c@example.com"})
        sns = FakeSns([_subscription(1, "a@example.com"), _subscription(2, "c@example.com")])
        _install(monkeypatch, dynamo, sns, allowed={"alice", "carol"}, route_denied={"carol"})

        response = _send()

        assert sns.unsubscribed == [_sub_arn(2)]
        assert response["statusCode"] == 200
        assert len(sns.published) == 1, "the subscriber who passes both checks is still notified"

    def test_subscriber_passing_both_checks_is_kept(self, monkeypatch):
        """Positive control for the route check: it does not refuse everyone."""
        dynamo = FakeDynamo(["alice", "carol"], profiles={"alice": "a@example.com", "carol": "c@example.com"})
        sns = FakeSns([_subscription(1, "a@example.com"), _subscription(2, "c@example.com")])
        _install(monkeypatch, dynamo, sns, allowed={"alice", "carol"})

        _send()

        assert sns.unsubscribed == []
        assert len(sns.published) == 1


@pytest.mark.unit
class TestConcurrentRemoval:
    def test_subscription_already_removed_counts_as_removed(self, monkeypatch):
        # Another send listed the same subscription and removed it first.
        dynamo = FakeDynamo(["alice", "bob"], profiles={"alice": "a@example.com", "bob": "b@example.com"})
        sns = FakeSns([_subscription(1, "a@example.com"), _subscription(2, "b@example.com")],
                      gone={_sub_arn(2)})
        _install(monkeypatch, dynamo, sns, allowed={"alice"})

        response = _send()

        assert response["statusCode"] == 200
        assert len(sns.published) == 1, "the allowed subscriber is still notified"

    def test_other_unsubscribe_errors_still_hold_the_publish(self, monkeypatch):
        """Control: only NotFound is taken as done."""
        dynamo = FakeDynamo(["alice", "bob"], profiles={"alice": "a@example.com", "bob": "b@example.com"})
        sns = FakeSns([_subscription(1, "a@example.com"), _subscription(2, "b@example.com")])

        def throttled(**kwargs):
            raise ClientError({"Error": {"Code": "Throttled", "Message": "Rate exceeded"}}, "Unsubscribe")

        sns.unsubscribe = throttled
        _install(monkeypatch, dynamo, sns, allowed={"alice"})

        response = _send()

        assert response["statusCode"] == 500
        assert sns.published == []


@pytest.mark.unit
class TestRefusalAuditRecord:
    def test_refusal_is_recorded_once_and_marked_as_the_recipient_check(self, monkeypatch):
        dynamo = FakeDynamo(["alice", "bob"], profiles={"alice": "a@example.com", "bob": "b@example.com"})
        sns = FakeSns([_subscription(1, "a@example.com"), _subscription(2, "b@example.com")])
        checks = _install(monkeypatch, dynamo, sns, allowed={"alice"})

        _send()

        assert [(user, authorized) for user, authorized, _data in checks.audit] == [("bob", False)]
        record = checks.audit[0][2]
        assert record["recipientCheck"] == "assetNotification"
        assert record["action"] == "GET"
        assert record["obj"]["object__type"] in ("api", "asset")

    def test_allowed_subscribers_write_no_record(self, monkeypatch):
        """Control: the marker is on refusals only, as data-level checks record refusals only."""
        dynamo = FakeDynamo(["alice"], profiles={"alice": "a@example.com"})
        sns = FakeSns([_subscription(1, "a@example.com")])
        checks = _install(monkeypatch, dynamo, sns, allowed={"alice"})

        _send()

        assert checks.audit == []


@pytest.mark.unit
class TestSharedAddress:
    """The topic holds addresses, not users: an address a refused subscriber shares is removed."""

    def test_address_shared_with_a_refused_subscriber_is_removed_for_both(self, monkeypatch):
        # Two subscribers whose profile email is one shared mailbox; bob is refused.
        dynamo = FakeDynamo(["alice", "bob", "carol"], profiles={
            "alice": "team@example.com", "bob": "Team@Example.com", "carol": "carol@example.com"})
        sns = FakeSns([_subscription(1, "team@example.com"), _subscription(2, "carol@example.com")])
        _install(monkeypatch, dynamo, sns, allowed={"alice", "carol"})

        response = _send()

        assert sns.unsubscribed == [_sub_arn(1)], "the shared address goes for alice as well"
        assert response["statusCode"] == 200
        assert len(sns.published) == 1, "carol, on her own address, is still notified"
        assert dynamo.writes == [], "both stay on the subscription record"

    def test_address_shared_only_by_allowed_subscribers_is_kept(self, monkeypatch):
        """Control: sharing an address removes nothing by itself."""
        dynamo = FakeDynamo(["alice", "bob"], profiles={
            "alice": "team@example.com", "bob": "team@example.com"})
        sns = FakeSns([_subscription(1, "team@example.com")])
        _install(monkeypatch, dynamo, sns, allowed={"alice", "bob"})

        _send()

        assert sns.unsubscribed == []
        assert len(sns.published) == 1


@pytest.mark.unit
class TestUnlistedAndNonMailboxRecipients:
    def test_endpoint_confirmed_after_the_subscriber_left_the_row_is_removed(self, monkeypatch):
        dynamo = FakeDynamo(["alice"], profiles={"alice": "a@example.com"})
        sns = FakeSns([_subscription(1, "a@example.com"), _subscription(2, "gone@example.com")])
        _install(monkeypatch, dynamo, sns, allowed={"alice"})

        _send()

        assert sns.unsubscribed == [_sub_arn(2)]
        assert len(sns.published) == 1

    def test_value_that_is_not_a_mailbox_is_checked_without_a_user_record(self, monkeypatch):
        dynamo = FakeDynamo(["service-key-user"])
        sns = FakeSns([_subscription(1, "service-key-user")])
        checks = _install(monkeypatch, dynamo, sns, allowed=set())

        _send()

        assert [check[0] for check in checks] == ["service-key-user"]
        assert sns.unsubscribed == [_sub_arn(1)]
        assert sns.published == []


@pytest.mark.unit
class TestSweepNeedsEveryAddressKnown:
    def test_allowed_user_without_a_record_keeps_a_confirmed_cognito_email(self, monkeypatch):
        dynamo = FakeDynamo(["alice"])
        sns = FakeSns([_subscription(1, "alice@corp.example")])
        _install(monkeypatch, dynamo, sns, allowed={"alice"})

        _send()

        assert sns.unsubscribed == []
        assert len(sns.published) == 1

    def test_denied_user_is_still_removed_when_another_address_is_unknown(self, monkeypatch):
        dynamo = FakeDynamo(["alice", "bob"], profiles={"bob": "b@example.com"})
        sns = FakeSns([_subscription(1, "alice@corp.example"), _subscription(2, "b@example.com")])
        _install(monkeypatch, dynamo, sns, allowed={"alice"})

        _send()

        assert sns.unsubscribed == [_sub_arn(2)]
        assert len(sns.published) == 1

    def test_unlisted_endpoint_stays_while_a_subscriber_has_no_known_address(self, monkeypatch):
        dynamo = FakeDynamo(["alice", "bob"], profiles={"bob": "b@example.com"})
        sns = FakeSns([_subscription(1, "alice@corp.example"), _subscription(2, "b@example.com"),
                       _subscription(3, "gone@example.com")])
        _install(monkeypatch, dynamo, sns, allowed={"alice", "bob"})

        _send()

        assert sns.unsubscribed == []

    def test_topic_past_the_page_cap_refuses_the_send_when_a_subscriber_is_denied(self, monkeypatch):
        monkeypatch.setattr(recipients, "MAX_TOPIC_PAGES", 2)
        endpoints = [_subscription(n, f"other{n}@example.com") for n in range(1, 7)]
        dynamo = FakeDynamo(["bob"], profiles={"bob": "bob@example.com"})
        sns = FakeSns(endpoints, page_size=2)
        _install(monkeypatch, dynamo, sns, allowed=set())

        response = _send()

        assert response["statusCode"] == 500
        assert len(sns.list_calls) == 2
        assert sns.published == []

    def test_topic_past_the_page_cap_still_sends_when_nobody_is_denied(self, monkeypatch):
        monkeypatch.setattr(recipients, "MAX_TOPIC_PAGES", 2)
        endpoints = [_subscription(n, f"other{n}@example.com") for n in range(1, 7)]
        dynamo = FakeDynamo(["alice"], profiles={"alice": "a@example.com"})
        sns = FakeSns(endpoints, page_size=2)
        _install(monkeypatch, dynamo, sns, allowed={"alice"})

        response = _send()

        assert response["statusCode"] == 200
        assert len(sns.list_calls) == 2
        assert len(sns.published) == 1

    def test_throttled_listing_refuses_the_send(self, monkeypatch):
        dynamo = FakeDynamo(["alice"], profiles={"alice": "a@example.com"})
        throttle = ClientError({"Error": {"Code": "Throttled", "Message": "Rate exceeded"}},
                               "ListSubscriptionsByTopic")
        sns = FakeSns([], list_error=throttle)
        _install(monkeypatch, dynamo, sns, allowed={"alice"})

        response = _send()

        assert response["statusCode"] == 500
        assert sns.published == []


def _other(n, protocol, endpoint):
    return {"SubscriptionArn": _sub_arn(n), "Endpoint": endpoint, "Protocol": protocol,
            "TopicArn": TOPIC_ARN}


OTHER_PROTOCOLS = [
    ("sqs", "arn:aws:sqs:us-east-1:123456789012:asset-events"),  # pragma: allowlist secret - test fixture
    ("lambda", "arn:aws:lambda:us-east-1:123456789012:function:asset-events"),  # pragma: allowlist secret - test fixture
    ("https", "https://hooks.example.com/asset"),
    ("application", "arn:aws:sns:us-east-1:123456789012:app/GCM/asset-events"),  # pragma: allowlist secret - test fixture
]


@pytest.mark.unit
class TestOnlyEmailEndpointsAreConsidered:
    def test_endpoints_of_other_protocols_stay_in_the_sweep(self, monkeypatch):
        dynamo = FakeDynamo(["alice"], profiles={"alice": "a@example.com"})
        subscriptions = [_subscription(1, "a@example.com")]
        subscriptions += [_other(n, protocol, endpoint) for n, (protocol, endpoint) in enumerate(OTHER_PROTOCOLS, 2)]
        sns = FakeSns(subscriptions)
        _install(monkeypatch, dynamo, sns, allowed={"alice"})

        _send()

        assert sns.unsubscribed == []
        assert len(sns.published) == 1

    def test_endpoints_of_other_protocols_stay_when_a_subscriber_is_denied(self, monkeypatch):
        dynamo = FakeDynamo(["alice", "bob"], profiles={"alice": "a@example.com", "bob": "b@example.com"})
        subscriptions = [_subscription(1, "a@example.com"), _subscription(2, "b@example.com")]
        subscriptions += [_other(n, protocol, endpoint) for n, (protocol, endpoint) in enumerate(OTHER_PROTOCOLS, 3)]
        subscriptions.append(_other(9, "https", "b@example.com"))
        sns = FakeSns(subscriptions)
        _install(monkeypatch, dynamo, sns, allowed={"alice"})

        _send()

        assert sns.unsubscribed == [_sub_arn(2)]

    def test_unlisted_email_json_endpoint_is_removed(self, monkeypatch):
        dynamo = FakeDynamo(["alice"], profiles={"alice": "a@example.com"})
        sns = FakeSns([_subscription(1, "a@example.com"), _other(2, "email-json", "gone@example.com")])
        _install(monkeypatch, dynamo, sns, allowed={"alice"})

        _send()

        assert sns.unsubscribed == [_sub_arn(2)]
