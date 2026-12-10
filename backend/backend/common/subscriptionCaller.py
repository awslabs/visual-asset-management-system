#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The caller rule the subscription routes share: every route acts only for the calling user.

POST /subscriptions and DELETE /unsubscribe name exactly one subscriber, the caller; POST
/check-subscription answers for the caller only; GET /subscriptions lists only the caller's own
entries; PUT and DELETE /subscriptions are refused for every caller. The caller is the first token of
the request's claims, which request_to_claims has already normalized; a submitted ID is normalized the
same way before it is compared.
"""

from common.validators import normalize_userid

ONE_SUBSCRIBER_MESSAGE = "Exactly one subscriber is accepted: your own user ID."
SELF_ONLY_MESSAGE = "You can only subscribe or unsubscribe your own user ID."
CHECK_SELF_ONLY_MESSAGE = "You can only check your own subscription."
LIST_WRITE_REFUSED_MESSAGE = ("Subscriber lists cannot be edited or deleted. "
                              "Each user subscribes and unsubscribes themselves.")


def caller_user_id(claims_and_roles):
    """The caller's user ID, or None when the request carries no identity."""
    tokens = (claims_and_roles or {}).get("tokens") or []
    return normalize_userid(tokens[0]) if tokens else None


def is_caller(user_id, claims_and_roles):
    """True when `user_id` is the caller's own user ID."""
    caller = caller_user_id(claims_and_roles)
    return caller is not None and isinstance(user_id, str) and normalize_userid(user_id) == caller


def refusal_audit_data(method, route_path, database_id=None, entity_id=None):
    """The `log_authorization` custom data for a refusal under this rule, in the `{action, obj}`
    shape a refused Casbin check records. A 403 the handler answers itself has no Casbin record, and
    the audited handler does not record a 403 as a failed action, so the handler records this one."""
    obj = {"object__type": "subscription", "route__path": route_path}
    if database_id:
        obj["databaseId"] = database_id
    if entity_id:
        obj["entityId"] = entity_id
    return {"action": method, "obj": obj}


def self_only_refusal(subscribers, claims_and_roles):
    """(statusCode, message) when `subscribers` is anything but the caller alone, else None.

    More than one subscriber (or none) is a malformed request, 400; a single subscriber who is not the
    caller is refused, 403."""
    if not isinstance(subscribers, list) or len(subscribers) != 1:
        return 400, ONE_SUBSCRIBER_MESSAGE
    if not is_caller(subscribers[0], claims_and_roles):
        return 403, SELF_ONLY_MESSAGE
    return None
