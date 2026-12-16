#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Who an asset notification may reach: the check made before every publish to an asset's topic.

Every message published to an asset's Amazon SNS topic goes to every confirmed address on it, so the
publisher first removes the addresses of subscribers who may no longer view the asset. The two
publishers, the change email (`handlers/sendEmail/sendEmail.py`) and the compliance notifications
(`handlers/compliance/complianceNotifications.py`), call `clear_recipients` before they publish and
publish nothing when it raises or reports no subscriber left.

For each value on the asset's subscription row (`Asset Version Change`, `Asset:<databaseId>:<assetId>`):

- A value with a user record or a role assignment is a VAMS user. It may view the asset when both
  tiers the asset routes decide pass for it: the API route check (Tier 1, `GET` on
  `/database/<databaseId>/assets/<assetId>`) and the asset object check (Tier 2, `GET` on the asset's
  stored record). The checks count every role assigned to the user, including roles that require MFA:
  an email reaches no session.
- A user who fails either check has their topic subscriptions removed: the endpoints whose address is
  the stored value or the profile email, matched without regard to case, across every page of
  `ListSubscriptionsByTopic`. The subscription row is not changed. An address another subscriber
  shares is removed too.
- A mailbox-shaped value with neither a user record nor a role assignment is an address-only
  recipient (a shared mailbox) and is not checked. A value of any other shape is always checked.
- A confirmed endpoint that no listed value resolves to (for example one confirmed after its
  subscriber unsubscribed) is removed.

Any failure raises: a read, an SNS call, or a subscriber whose policy could not be read or built (a
denial that is not the policy's answer). Nothing is removed for that subscriber, and the caller does not
send the notification. A subscription the topic no longer has when it is removed (another send removed it
first) counts as removed.

A refusal is written to the authorization audit log as the record of a refused check, attributed to
the subscriber, with `recipientCheck` naming this check, so it can be told from a request the
subscriber made. The checks themselves write no other record.
"""

import re
from typing import Any, Dict, Iterable, List, Optional, Set

import boto3
from boto3.dynamodb.types import TypeSerializer
from botocore.config import Config
from botocore.exceptions import ClientError

from common.apiRoutes import API_DATABASE_ASSET, GET
from common.commentSubscriptionKeys import subscription_key
from common.dynamodb import asset_authorization_object
from common.resourceNames import ResourceKeys, get_table_name
from customLogging.auditLogging import log_authorization
from customLogging.logger import safeLogger
from handlers.auth import request_to_claims
from handlers.authz import CasbinEnforcer

logger = safeLogger()
retry_config = Config(retries={'max_attempts': 5, 'mode': 'adaptive'})
dynamodb_client = boto3.client('dynamodb', config=retry_config)
sns_client = boto3.client('sns', config=retry_config)
serializer = TypeSerializer()

# The subscription row asset notifications go to (subscriptionService ALLOWED_EVENT_NAMES and
# ALLOWED_ENTITY_NAMES).
SUBSCRIPTION_EVENT_NAME = 'Asset Version Change'
SUBSCRIPTION_ENTITY_NAME = 'Asset'

# A subscriber is checked with every role assigned to them, as for a session signed in with MFA:
# an email reaches no session, and a subscriber who may view the asset when signed in keeps the
# notification.
SUBSCRIBER_CHECK_MFA_ENABLED = True

# The value of the `recipientCheck` key on the audit record of a refused subscriber.
RECIPIENT_CHECK_AUDIT_VALUE = 'assetNotification'

# The most pages of ListSubscriptionsByTopic (100 subscriptions each) one send reads. A topic holds one
# endpoint per subscriber of one asset, so the cap is never reached in normal use; when it is, the
# endpoints past it are not checked (see clear_recipients).
MAX_TOPIC_PAGES = 50

# The protocol the subscribe path creates, and the email protocols the unlisted-endpoint sweep covers.
SUBSCRIBE_PROTOCOL = 'email'
EMAIL_PROTOCOLS = frozenset({'email', 'email-json'})

# The SNS error code of an Unsubscribe for a subscription that no longer exists.
SNS_NOT_FOUND = 'NotFound'

# A required table name that cannot be resolved fails the module load, so a publisher that imports
# this module publishes nothing rather than publishing unchecked.
try:
    subscription_table_name = get_table_name(ResourceKeys.SUBSCRIPTIONS_STORAGE_TABLE)
    user_table_name = get_table_name(ResourceKeys.USER_STORAGE_TABLE)
    user_roles_table_name = get_table_name(ResourceKeys.USER_ROLES_STORAGE_TABLE)
except Exception as e:
    logger.exception("Failed loading resource names")
    raise e


# The shape of a mailbox. A value of any other shape (an API key's user ID, a service name) is not
# a mailbox and always goes through the checks.
_ADDRESS_SHAPE = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')


def _is_address_only(user_id: str, profile, has_role) -> bool:
    """A value that is a mailbox with no user record and no role assignment (a shared mailbox)."""
    return profile is None and bool(_ADDRESS_SHAPE.match(user_id)) and not has_role()


class RecipientCheckError(Exception):
    """The check could not decide a subscriber; the notification is not sent."""


def _subscribers(database_id: str, asset_id: str) -> List[str]:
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


def _user_profile(user_id: str):
    """The subscriber's user record, or None."""
    return dynamodb_client.get_item(
        TableName=user_table_name,
        Key={'userId': {'S': user_id}}).get('Item')


def _has_role_assignment(user_id: str) -> bool:
    """Whether any role is assigned to the subscriber (userId is the table's partition key)."""
    response = dynamodb_client.query(
        TableName=user_roles_table_name,
        KeyConditionExpression='userId = :userId',
        ExpressionAttributeValues={':userId': {'S': user_id}},
        ProjectionExpression='userId',
        Limit=1,
    )
    return bool(response.get('Items'))


def _topic_addresses(user_id: str, profile) -> Set[str]:
    """The addresses the asset topic can hold for a subscriber, lower-cased: the stored value and
    the profile email the subscribe path resolves it to (get_userProfile_Email)."""
    addresses = {user_id.lower()}
    email = ((profile or {}).get('email') or {}).get('S', '')
    if email:
        addresses.add(email.lower())
    return addresses


def asset_route_object(database_id: str, asset_id: str) -> Dict[str, str]:
    """The Tier 1 object `enforceAPI` evaluates for GET /database/{databaseId}/assets/{assetId}, for a
    check made on behalf of that route."""
    return {
        "object__type": "api",
        "route__path": API_DATABASE_ASSET.path.replace("{databaseId}", database_id)
                                              .replace("{assetId}", asset_id),
    }


def _address_known(user_id: str, profile, address_only: bool) -> bool:
    """Whether the endpoint the subscribe path put on the topic for this subscriber is known here.

    The subscribe path (subscriptionService.get_userProfile_Email) uses the profile email, else the
    email of the subscriber's Amazon Cognito user, else the stored value. This module reads the
    first and the last: a subscriber with a profile email, or an address-only value, is known; any
    other subscriber may sit on the topic under an address read only from Amazon Cognito, so it is
    not known and the unlisted-endpoint sweep does not run."""
    return address_only or bool(((profile or {}).get('email') or {}).get('S', ''))


def _may_view_asset(user_id: str, checks: Iterable) -> bool:
    """Both tiers of the asset GET, decided as the subscriber. A refusal writes one audit record,
    marked as this check.

    Raises RecipientCheckError when the subscriber's policy could not be read or built: that denial
    is not the policy's answer, and a subscriber is removed from the topic only on the policy's
    answer."""
    claims_and_roles = request_to_claims(
        {"lambdaCrossCall": {"userName": user_id, "mfaEnabled": SUBSCRIBER_CHECK_MFA_ENABLED}})
    enforcer = CasbinEnforcer(claims_and_roles)
    for obj, action in checks:
        # The engine itself, so the record below is the only one a refusal writes.
        if enforcer.service_object.enforce(obj, action):
            continue
        if enforcer.policy_unavailable():
            raise RecipientCheckError("The subscriber's permissions could not be evaluated")
        try:
            log_authorization(claims_and_roles, False, {
                "action": action, "obj": obj, "recipientCheck": RECIPIENT_CHECK_AUDIT_VALUE})
        except Exception as e:  # a failed audit record never stops a notification
            logger.exception(f"Failed to log the refused recipient check: {e}")
        return False
    return True


def _confirmed_subscription_arns(topic_arn: str, addresses: Set[str],
                                 keep_only: Optional[Set[str]] = None):
    """The confirmed email subscriptions of the topic to remove, ignoring case: those whose endpoint
    is one of `addresses` (protocol `email`, as the subscribe path creates), and, when `keep_only` is
    given, those of the email protocols (`email`, `email-json`) whose endpoint is not in it. A
    subscription of any other protocol is never returned.

    Every page is read before anything is removed. A subscription still pending confirmation has
    no ARN to remove and receives nothing until it is confirmed; the next notification checks it
    again, so one confirmed after its subscriber left the row is removed then.

    Returns (arns, complete); `complete` is False when the topic has more than MAX_TOPIC_PAGES pages
    and the pages past the cap were not read."""
    arns = []
    request = {'TopicArn': topic_arn}
    pages = 0
    while True:
        page = sns_client.list_subscriptions_by_topic(**request)
        for subscription in page.get('Subscriptions', []):
            arn = subscription.get('SubscriptionArn', '')
            if not arn.startswith('arn:'):
                continue
            protocol = str(subscription.get('Protocol', '')).lower()
            endpoint = str(subscription.get('Endpoint', '')).lower()
            # Only the email endpoints of the subscription flow are considered; an endpoint of any
            # other protocol (SQS, Lambda, HTTPS, application) belongs to its operator and stays.
            if protocol == SUBSCRIBE_PROTOCOL and endpoint in addresses:
                arns.append(arn)
            elif keep_only is not None and protocol in EMAIL_PROTOCOLS and endpoint not in keep_only:
                arns.append(arn)
        pages += 1
        next_token = page.get('NextToken')
        if not next_token:
            return arns, True
        if pages >= MAX_TOPIC_PAGES:
            return arns, False
        request['NextToken'] = next_token


def _unsubscribe(arn: str) -> None:
    """Remove one topic subscription. One that is already gone (another send removed it) is done."""
    try:
        sns_client.unsubscribe(SubscriptionArn=arn)
    except ClientError as e:
        if e.response.get('Error', {}).get('Code') != SNS_NOT_FOUND:
            raise


def clear_recipients(topic_arn: str, asset_row: Dict[str, Any], database_id: str, asset_id: str) -> int:
    """Remove from the asset's topic every subscriber who may no longer view the asset, and return
    how many subscribers are still notified (see the module docstring).

    `asset_row` is the asset's stored record (deserialized): the object check reads the fields a
    constraint can name (name, type, tags) from it.

    shortcut: a VAMS user with no user record whose role assignments were all removed reads as an
    address-only recipient, and an endpoint stored under an earlier profile email is not matched;
    both are covered when delivery is decided per recipient instead of per topic.

    A value that is not mailbox-shaped is always checked, with or without a user record. A confirmed
    endpoint on the topic that no listed subscriber resolves to (one confirmed after its subscriber
    left the row) is removed with the denied ones, unless some listed subscriber has no known
    address (see _address_known), in which case only the denied ones are removed. At most
    MAX_TOPIC_PAGES pages of the topic are read; past the cap the send is refused when a subscriber
    was denied and goes on otherwise.

    A failed or throttled topic listing raises (after the client's adaptive retries), so the send is
    refused rather than made unchecked. sendEmail answers 500 and the caller may retry; the compliance
    notice is logged and not sent.

    Any error propagates, so the caller does not send the notification."""
    checks = (
        (asset_route_object(database_id, asset_id), GET),
        (asset_authorization_object(asset_row, database_id, asset_id), GET),
    )
    denied_addresses: Set[str] = set()
    listed_addresses: Set[str] = set()
    sweep_unlisted = True
    notified = 0
    for user_id in dict.fromkeys(_subscribers(database_id, asset_id)):
        profile = _user_profile(user_id)
        listed_addresses |= _topic_addresses(user_id, profile)
        address_only = _is_address_only(user_id, profile, lambda: _has_role_assignment(user_id))
        if not _address_known(user_id, profile, address_only):
            sweep_unlisted = False
        if address_only:
            notified += 1
            continue
        if _may_view_asset(user_id, checks):
            notified += 1
        else:
            # An endpoint another subscriber shares is removed as well.
            denied_addresses |= _topic_addresses(user_id, profile)

    if denied_addresses or sweep_unlisted:
        arns, complete = _confirmed_subscription_arns(
            topic_arn, denied_addresses, keep_only=listed_addresses if sweep_unlisted else None)
        if not complete:
            if denied_addresses:
                raise RecipientCheckError("The topic has more subscriptions than one check reads")
            logger.warning(f"Asset {asset_id} has more topic subscriptions than one check reads; "
                           "the endpoints past the cap were not checked")
    else:
        arns = []
    for arn in arns:
        _unsubscribe(arn)
    if arns:
        logger.info(f"Removed {len(arns)} topic subscriptions of asset {asset_id} whose subscriber "
                    "may no longer receive it")
    return notified
