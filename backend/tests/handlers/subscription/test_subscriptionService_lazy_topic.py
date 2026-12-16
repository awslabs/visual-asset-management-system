# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The asset's SNS topic is created on its first subscription and nowhere else (#1557), and the
subscription path keeps its records and the topic consistent:

- the first subscription creates the topic and records it on the asset row; the second reuses it;
- an asset that vanished between the read and the write loses the topic just created, and nothing is
  subscribed (#2203);
- the subscription row is written after the email subscriptions exist, so a failed subscribe leaves no row
  that blocks a retry (#2205).
"""

from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

from tests.handlers.subscription.test_subscriptionService_sns_topic_name import _load_subscription_service

TOPIC = "arn:aws:sns:us-east-1:111111111111:AssetTopicdb1-a1-0123456789abcdef"


def _wire(m, asset_item, update_error=None):
    asset_table = MagicMock()
    asset_table.get_item.return_value = {"Item": asset_item} if asset_item is not None else {}
    if update_error:
        asset_table.update_item.side_effect = update_error
    subscription_table = MagicMock()
    dynamo = MagicMock()
    dynamo.Table.side_effect = lambda name: asset_table if name == m.asset_table_name else subscription_table
    m.dynamodb = dynamo
    sns = MagicMock()
    sns.create_topic.return_value = {"TopicArn": TOPIC}
    m.sns_client = sns
    return asset_table, subscription_table, sns


def _conditional_failure():
    return ClientError({"Error": {"Code": "ConditionalCheckFailedException", "Message": "x"}}, "UpdateItem")


@pytest.mark.unit
class TestFirstSubscriptionCreatesTheTopic:
    def test_the_first_subscription_creates_and_records_the_topic(self):
        m = _load_subscription_service()
        asset_table, _, sns = _wire(m, {"databaseId": "db1", "assetId": "a1"})

        m.create_sns_subscriptions("db1", "a1", ["u@example.com"])

        sns.create_topic.assert_called_once()
        assert asset_table.update_item.call_args.kwargs["ExpressionAttributeValues"] == {":sns_topic": TOPIC}
        sns.subscribe.assert_called_once_with(TopicArn=TOPIC, Protocol="email", Endpoint="u@example.com")

    def test_a_later_subscription_reuses_the_recorded_topic(self):
        m = _load_subscription_service()
        asset_table, _, sns = _wire(m, {"databaseId": "db1", "assetId": "a1", "snsTopic": TOPIC})

        m.create_sns_subscriptions("db1", "a1", ["v@example.com"])

        sns.create_topic.assert_not_called()
        asset_table.update_item.assert_not_called()
        sns.subscribe.assert_called_once_with(TopicArn=TOPIC, Protocol="email", Endpoint="v@example.com")

    def test_two_first_subscriptions_that_race_store_the_same_topic(self):
        """CreateTopic answers the same ARN for one name, so both writes carry the same value."""
        m = _load_subscription_service()
        asset_table, _, sns = _wire(m, {"databaseId": "db1", "assetId": "a1"})

        m.create_sns_subscriptions("db1", "a1", ["a@example.com"])
        m.create_sns_subscriptions("db1", "a1", ["b@example.com"])

        values = [c.kwargs["ExpressionAttributeValues"] for c in asset_table.update_item.call_args_list]
        assert values == [{":sns_topic": TOPIC}, {":sns_topic": TOPIC}]


@pytest.mark.unit
class TestAssetGoneBetweenReadAndWrite:
    def test_the_new_topic_is_removed_and_nothing_is_subscribed(self):
        m = _load_subscription_service()
        _, _, sns = _wire(m, {"databaseId": "db1", "assetId": "a1"}, update_error=_conditional_failure())

        with pytest.raises(Exception) as raised:
            m.create_sns_subscriptions("db1", "a1", ["u@example.com"])

        assert "could not be resolved" in str(raised.value)
        sns.delete_topic.assert_called_once_with(TopicArn=TOPIC)
        sns.subscribe.assert_not_called()

    def test_add_topic_reports_whether_it_recorded(self):
        m = _load_subscription_service()
        _wire(m, {"databaseId": "db1", "assetId": "a1"})
        assert m.add_sns_topic_in_asset("a1", "db1", TOPIC) is True
        _wire(m, {"databaseId": "db1", "assetId": "a1"}, update_error=_conditional_failure())
        assert m.add_sns_topic_in_asset("a1", "db1", TOPIC) is False

    def test_a_failed_topic_delete_does_not_hide_the_refusal(self):
        m = _load_subscription_service()
        _, _, sns = _wire(m, {"databaseId": "db1", "assetId": "a1"}, update_error=_conditional_failure())
        sns.delete_topic.side_effect = RuntimeError("denied")
        with pytest.raises(Exception) as raised:
            m.create_sns_subscriptions("db1", "a1", ["u@example.com"])
        assert "could not be resolved" in str(raised.value)


@pytest.mark.unit
class TestRowAfterSubscriptions:
    BODY = {"eventName": "Asset Version Change", "entityName": "Asset", "databaseId": "db1",
            "entityId": "a1", "subscribers": ["u1"]}

    def _service(self, subscribe_error=None):
        m = _load_subscription_service()
        _, subscription_table, sns = _wire(m, {"databaseId": "db1", "assetId": "a1", "snsTopic": TOPIC})
        m.get_subscription_obj = MagicMock(return_value=None)
        m.get_userProfile_Email = MagicMock(return_value="u@example.com")
        if subscribe_error:
            sns.subscribe.side_effect = subscribe_error
        return m, subscription_table, sns

    def test_a_failed_subscribe_leaves_no_row(self):
        m, table, _ = self._service(subscribe_error=RuntimeError("InvalidParameter"))
        with pytest.raises(RuntimeError):
            m.create_subscription(dict(self.BODY))
        table.put_item.assert_not_called()

    def test_the_row_is_written_after_the_subscribe(self):
        m, table, sns = self._service()
        order = []
        sns.subscribe.side_effect = lambda **kw: order.append("subscribe")
        table.put_item.side_effect = lambda **kw: order.append("row")
        response = m.create_subscription(dict(self.BODY))
        assert response["statusCode"] == 200
        assert order == ["subscribe", "row"]
