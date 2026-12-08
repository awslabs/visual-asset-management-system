#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Compliance notifications reach only subscribers who can still view the asset.

The quarantine, cascade-pending and cascade-completed notices publish to the asset's topic, as the
change email does, so they make the same recipient check first (`common/notificationRecipients.py`):
a subscriber refused the asset route or the asset object is removed from the topic, the others are
notified, and nothing is published when the check cannot be completed or no subscriber is left.

This directory's conftest stubs the check for every other test; these tests put the real one back.
The fakes are the change-email suite's, patched into the notifications module and the shared check.
"""

import json
import sys

import pytest

from backend.tests.handlers.sendEmail.test_sendEmail_send_time_check import (
    ASSET_ID, DATABASE_ID, FakeDynamo, FakeSns, _install, _sub_arn, _subscription,
)
from handlers.compliance import complianceNotifications as notifications

recipients = sys.modules.get("common.notificationRecipients")

NOTICES = {
    "quarantine": lambda: notifications.notify_quarantine(DATABASE_ID, ASSET_ID, "schema-1", ["rule-a"]),
    "cascade pending": lambda: notifications.notify_cascade_pending(DATABASE_ID, ASSET_ID, "c-1", 2),
    "cascade completed": lambda: notifications.notify_cascade_completed(
        DATABASE_ID, ASSET_ID, "c-1", {"compliant": 2}),
}


def _install_for_notices(monkeypatch, dynamo, sns, **engine):
    """The change-email harness, plus the notifications module's clients and the real check."""
    checks = _install(monkeypatch, dynamo, sns, **engine)
    monkeypatch.setattr(notifications, "dynamodb_client", dynamo)
    monkeypatch.setattr(notifications, "sns_client", sns)
    if recipients is not None:
        # raising=False: a build whose notifications make no check fails on behaviour.
        monkeypatch.setattr(notifications, "clear_recipients", recipients.clear_recipients, raising=False)
    return checks


@pytest.mark.unit
@pytest.mark.parametrize("notice", sorted(NOTICES))
class TestComplianceNoticesCheckEachSubscriber:
    def test_allowed_subscriber_is_notified(self, notice, monkeypatch):
        """Positive control: a subscriber who may view the asset gets the notice."""
        dynamo = FakeDynamo(["alice"], profiles={"alice": "a@example.com"})
        sns = FakeSns([_subscription(1, "a@example.com")])
        _install_for_notices(monkeypatch, dynamo, sns, allowed={"alice"})

        NOTICES[notice]()

        assert len(sns.published) == 1
        assert sns.unsubscribed == []

    def test_refused_subscriber_is_removed_before_the_publish(self, notice, monkeypatch):
        dynamo = FakeDynamo(["alice", "bob"], profiles={"alice": "a@example.com", "bob": "b@example.com"})
        sns = FakeSns([_subscription(1, "a@example.com"), _subscription(2, "b@example.com")])
        order = []
        unsubscribe, publish = sns.unsubscribe, sns.publish
        sns.unsubscribe = lambda **kw: (order.append("unsubscribe"), unsubscribe(**kw))
        sns.publish = lambda **kw: (order.append("publish"), publish(**kw))
        _install_for_notices(monkeypatch, dynamo, sns, allowed={"alice"})

        NOTICES[notice]()

        assert sns.unsubscribed == [_sub_arn(2)]
        assert order == ["unsubscribe", "publish"]
        assert dynamo.writes == [], "the refused subscriber stays on the subscription record"

    def test_subscriber_refused_the_route_is_removed(self, notice, monkeypatch):
        dynamo = FakeDynamo(["alice", "carol"], profiles={"alice": "a@example.com", "carol": "c@example.com"})
        sns = FakeSns([_subscription(1, "a@example.com"), _subscription(2, "c@example.com")])
        _install_for_notices(monkeypatch, dynamo, sns, allowed={"alice", "carol"}, route_denied={"carol"})

        NOTICES[notice]()

        assert sns.unsubscribed == [_sub_arn(2)]
        assert len(sns.published) == 1

    def test_check_error_holds_the_notice(self, notice, monkeypatch):
        dynamo = FakeDynamo(["alice"], profiles={"alice": "a@example.com"},
                            subscription_error=Exception("ProvisionedThroughputExceededException"))
        sns = FakeSns([_subscription(1, "a@example.com")])
        _install_for_notices(monkeypatch, dynamo, sns, allowed={"alice"})

        NOTICES[notice]()  # never raises into the compliance flow

        assert sns.published == []

    def test_unavailable_policy_holds_the_notice_and_removes_nobody(self, notice, monkeypatch):
        dynamo = FakeDynamo(["alice", "bob"], profiles={"alice": "a@example.com", "bob": "b@example.com"})
        sns = FakeSns([_subscription(1, "a@example.com"), _subscription(2, "b@example.com")])
        _install_for_notices(monkeypatch, dynamo, sns, allowed={"alice"}, unavailable={"bob"})

        NOTICES[notice]()

        assert sns.published == []
        assert sns.unsubscribed == []

    def test_asset_without_a_subscription_row_gets_no_notice(self, notice, monkeypatch):
        # A topic left with endpoints but no subscription row (before the 2.6 to 2.7 key migration
        # step has copied the row, or after a cleanup that missed the topic).
        dynamo = FakeDynamo(None)
        sns = FakeSns([_subscription(1, "left-over@example.com")])
        _install_for_notices(monkeypatch, dynamo, sns, allowed=set())

        NOTICES[notice]()

        assert sns.published == []
        assert sns.unsubscribed == [_sub_arn(1)], "an endpoint no subscriber resolves to is removed"

    def test_asset_without_a_topic_reads_nothing_else(self, notice, monkeypatch):
        """Control: with no topic there is nothing to check or publish."""
        dynamo = FakeDynamo(["alice"], profiles={"alice": "a@example.com"})
        del dynamo.asset_row["snsTopic"]
        sns = FakeSns([])
        _install_for_notices(monkeypatch, dynamo, sns, allowed={"alice"})

        NOTICES[notice]()

        assert sns.published == []
        # Only the asset read: no subscription, user or role read.
        assert dynamo.reads == [("query", notifications.asset_table_name)]

    def test_archived_or_missing_asset_gets_no_notice(self, notice, monkeypatch):
        """Control: the live-partition read finds no row for an archived (moved) or deleted asset."""
        dynamo = FakeDynamo(["alice"], profiles={"alice": "a@example.com"})
        dynamo.query = lambda **kwargs: {"Items": []}
        sns = FakeSns([_subscription(1, "a@example.com")])
        _install_for_notices(monkeypatch, dynamo, sns, allowed={"alice"})

        NOTICES[notice]()

        assert sns.published == []


@pytest.mark.unit
def test_the_notice_text_is_unchanged_for_an_allowed_subscriber(monkeypatch):
    """The check changes who receives a notice, not what it says."""
    dynamo = FakeDynamo(["alice"], profiles={"alice": "a@example.com"})
    sns = FakeSns([_subscription(1, "a@example.com")])
    _install_for_notices(monkeypatch, dynamo, sns, allowed={"alice"})

    notifications.notify_quarantine(DATABASE_ID, ASSET_ID, "schema-1", ["rule-a"])

    published = sns.published[0]
    assert published["Subject"] == "[QUARANTINED] Turbine Blade — compliance failure"
    assert "Schema: schema-1" in published["Message"]
    assert "- rule-a" in published["Message"]
    assert json.dumps(published)  # plain strings only
