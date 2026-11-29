#  Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

import copy
import boto3
from boto3.dynamodb.types import TypeDeserializer, TypeSerializer
from botocore.config import Config
import json
import unicodedata
from common.constants import STANDARD_JSON_RESPONSE
from common.commentSubscriptionKeys import subscription_key
from common.dynamodb import asset_authorization_object
from common.resourceNames import get_table_name, ResourceKeys
from handlers.auth import request_to_claims
from handlers.authz import CasbinEnforcer
from customLogging.logger import safeLogger
from customLogging.auditLogging import audited_handler

logger = safeLogger(service="SendEmail")
retry_config = Config(retries={'max_attempts': 5, 'mode': 'adaptive'})
dynamodb_client = boto3.client('dynamodb', config=retry_config)
sns_client = boto3.client('sns', config=retry_config)
deserializer = TypeDeserializer()
serializer = TypeSerializer()

# SNS rejects a Subject carrying a line break or control character, or one that is
# 100 characters or longer, so the line is folded and trimmed before publish.
SNS_SUBJECT_MAX_LENGTH = 99

# The subscription row this handler notifies for (subscriptionService ALLOWED_EVENT_NAMES and
# ALLOWED_ENTITY_NAMES).
SUBSCRIPTION_EVENT_NAME = 'Asset Version Change'
SUBSCRIPTION_ENTITY_NAME = 'Asset'

# A subscriber is checked with every role assigned to them, as for a session signed in with MFA:
# an email reaches no session, and a subscriber who may view the asset when signed in keeps the
# notification.
SUBSCRIBER_CHECK_MFA_ENABLED = True

main_rest_response = copy.deepcopy(STANDARD_JSON_RESPONSE)

# A name that cannot be resolved leaves it undefined, so the check below fails and the
# notification is held rather than sent unchecked.
try:
    asset_table_name = get_table_name(ResourceKeys.ASSET_STORAGE_TABLE)
    subscription_table_name = get_table_name(ResourceKeys.SUBSCRIPTIONS_STORAGE_TABLE)
    user_table_name = get_table_name(ResourceKeys.USER_STORAGE_TABLE)
    user_roles_table_name = get_table_name(ResourceKeys.USER_ROLES_STORAGE_TABLE)
except Exception as e:
    logger.exception("Failed resolving resource names")
    main_rest_response['body'] = json.dumps(
        {"message": "Failed Loading Environment Variables"})


def sanitize_sns_subject(subject):
    """Fold line breaks and control characters to spaces and trim to the SNS Subject bound."""
    folded = ''.join(
        ' ' if unicodedata.category(character) in ('Cc', 'Cf', 'Zl', 'Zp') else character
        for character in subject)
    return folded[:SNS_SUBJECT_MAX_LENGTH].rstrip()


def _subscribers(database_id, asset_id):
    """The subscriber values stored on the asset's subscription row; [] when it has no row."""
    key = subscription_key(SUBSCRIPTION_EVENT_NAME, SUBSCRIPTION_ENTITY_NAME, database_id, asset_id)
    item = dynamodb_client.get_item(
        TableName=subscription_table_name,
        Key={name: serializer.serialize(value) for name, value in key.items()},
        ConsistentRead=True,
    ).get('Item')
    if not item:
        return []
    return [entry['S'] for entry in item.get('subscribers', {}).get('L', []) if entry.get('S')]


def _user_profile(user_id):
    """The subscriber's user record, or None."""
    return dynamodb_client.get_item(
        TableName=user_table_name, Key={'userId': {'S': user_id}}).get('Item')


def _has_role_assignment(user_id):
    """Whether any role is assigned to the subscriber (userId is the table's partition key)."""
    response = dynamodb_client.query(
        TableName=user_roles_table_name,
        KeyConditionExpression='userId = :userId',
        ExpressionAttributeValues={':userId': {'S': user_id}},
        ProjectionExpression='userId',
        Limit=1,
    )
    return bool(response.get('Items'))


def _topic_addresses(user_id, profile):
    """The addresses the asset topic can hold for a subscriber, lower-cased: the stored value and
    the profile email the subscribe path resolves it to (get_userProfile_Email)."""
    addresses = {user_id.lower()}
    email = ((profile or {}).get('email') or {}).get('S', '')
    if email:
        addresses.add(email.lower())
    return addresses


def _may_view_asset(user_id, authorization_object):
    """The asset GET object check, decided as the subscriber.

    Raises when the subscriber's policy could not be read or built: that denial is not the
    policy's answer, and a subscriber is removed from the topic only on the policy's answer."""
    claims_and_roles = request_to_claims(
        {"lambdaCrossCall": {"userName": user_id, "mfaEnabled": SUBSCRIBER_CHECK_MFA_ENABLED}})
    enforcer = CasbinEnforcer(claims_and_roles)
    allowed = enforcer.enforce(authorization_object, "GET")
    if not allowed and enforcer.policy_unavailable():
        raise RuntimeError("The subscriber's permissions could not be evaluated")
    return allowed


def _confirmed_subscription_arns(topic_arn, addresses):
    """The confirmed subscriptions of the topic whose endpoint is one of `addresses`, ignoring case.

    Every page is read before anything is removed. A subscription still pending confirmation has
    no ARN to remove and receives nothing until it is confirmed; the next notification checks it."""
    arns = []
    request = {'TopicArn': topic_arn}
    while True:
        page = sns_client.list_subscriptions_by_topic(**request)
        for subscription in page.get('Subscriptions', []):
            arn = subscription.get('SubscriptionArn', '')
            if arn.startswith('arn:') and str(subscription.get('Endpoint', '')).lower() in addresses:
                arns.append(arn)
        next_token = page.get('NextToken')
        if not next_token:
            return arns
        request['NextToken'] = next_token


def _clear_recipients(topic_arn, asset_row, database_id, asset_id):
    """Remove from the asset's topic every subscriber who may no longer view the asset, and return
    how many subscribers are still notified.

    Each subscriber who is a VAMS user (a user record or a role assignment) is checked with the
    asset GET object check on the asset's record. One who fails it has their topic endpoints
    removed; the subscription row is left as it is. A value with neither is an address-only
    recipient (a shared mailbox) and is not checked.

    shortcut: a VAMS user with no user record whose role assignments were all removed reads as an
    address-only recipient, and an endpoint stored under an earlier profile email is not matched;
    both are covered when delivery is decided per recipient instead of per topic.

    Any error propagates, so the caller holds the notification."""
    authorization_object = asset_authorization_object(asset_row, database_id, asset_id)
    denied_addresses = set()
    notified = 0
    for user_id in dict.fromkeys(_subscribers(database_id, asset_id)):
        profile = _user_profile(user_id)
        if profile is None and not _has_role_assignment(user_id):
            notified += 1
            continue
        if _may_view_asset(user_id, authorization_object):
            notified += 1
        else:
            # An endpoint another subscriber shares is removed as well.
            denied_addresses |= _topic_addresses(user_id, profile)

    if denied_addresses:
        arns = _confirmed_subscription_arns(topic_arn, denied_addresses)
        for arn in arns:
            sns_client.unsubscribe(SubscriptionArn=arn)
        logger.info(f"Removed {len(arns)} topic subscriptions of asset {asset_id} whose subscriber "
                    "may no longer view it")
    return notified


@audited_handler
def lambda_handler(event, context):

    response = copy.deepcopy(STANDARD_JSON_RESPONSE)
    try:
        assetId = event["assetId"]
        databaseId = event["databaseId"]

        # The whole row: the access check reads the fields the asset GET check reads.
        resp = dynamodb_client.query(
            TableName=asset_table_name,
            KeyConditionExpression='assetId = :asset_id AND databaseId = :database_id',
            ExpressionAttributeValues={
                ':asset_id': {'S': assetId},
                ':database_id': {'S': databaseId}
            },
        )

        items = resp.get('Items', [])
        if items:
            asset_obj = items[0]
            topic_name = asset_obj.get("snsTopic", {}).get("S")
            asset_name = asset_obj.get("assetName", {}).get("S", "")
            currentVersionId = asset_obj.get("currentVersionId", {}).get("S", "")

            # The topic attribute is removed when the asset's subscription is deleted, so
            # there is no topic left to publish to.
            if not topic_name:
                response['statusCode'] = 200
                response['body'] = json.dumps({"message": 'No subscribers to notify'})
                return response

            # Fail closed: when the check cannot be completed, nothing is published for this change.
            try:
                asset_row = {name: deserializer.deserialize(value) for name, value in asset_obj.items()}
                notified = _clear_recipients(topic_name, asset_row, databaseId, assetId)
            except Exception as e:
                logger.exception(f"Subscriber check failed; the notification for asset {assetId} is held")
                response['statusCode'] = 500
                response['body'] = json.dumps({"message": 'Internal Server Error'})
                return response

            if notified == 0:
                response['statusCode'] = 200
                response['body'] = json.dumps({"message": 'No subscribers to notify'})
                return response

            try:
                message = f'''
    Dear Subscriber,

    We are excited to inform you that a change in a file or asset version of {asset_name} has occurred. 

    Current Version Number: {currentVersionId}

    Thank you for staying updated!

    Best Regards,
    VAMS Automated System
    '''
                sns_client.publish(
                    TopicArn=topic_name,
                    Message=message,
                    Subject=sanitize_sns_subject(
                        f'[{asset_name}] - File or Asset Changed ({currentVersionId})')
                )
                response['statusCode'] = 200
                response['body'] = json.dumps({"message": 'Email sent successfully'})
            except Exception as e:
                logger.exception(e)
                response['statusCode'] = 500
                response['body'] = json.dumps({"message": 'Internal Server Error'})
        else:
            response['statusCode'] = 400
            response['body'] = json.dumps({"message": "Asset doesn't exist."})
        return response
    except Exception as e:
        logger.exception(e)
        response['statusCode'] = 500
        response['body'] = json.dumps({"message": 'Internal Server Error'})
        return response
