#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Favorites API (#3103).

  PUT    /database/{databaseId}/assets/{assetId}/favorite    add the asset to the caller's favorites
  DELETE /database/{databaseId}/assets/{assetId}/favorite    remove it
  GET    /favorites                                          the caller's favorites

The user is always the authenticated caller (`claims_and_roles["tokens"][0]`); no request field names a
user, so a caller can read and change only their own favorites. Authorization: Tier 1 is the route
(`enforceAPI`, 403). An add also needs Tier 2, GET on the asset, the check the asset GET makes; a caller who
may not read the asset gets the same 404 as for a missing asset, so the answer never confirms that an asset
exists. A remove needs only Tier 1: it deletes the caller's own row and its counts and reads nothing of the
asset, so it answers the same 200 for a readable, an unreadable, an archived, a deleted and a made-up asset
id. A favorite the caller can no longer see (the asset was archived or deleted, or the caller lost read
access) still counts against the cap, so it must stay removable. Both writes are idempotent.

With `app.usageMetrics.enabled` off (`USAGE_METRICS_ENABLED` is not `true`) the three routes answer 404, as
other switched features do; the tables stay deployed and keep their rows.

Contention: a conflicting transaction is retried with jittered backoff (eight attempts, about 3 s in all);
when that is exhausted nothing was changed and the answer is 429 with `Retry-After`.

The list omits, without naming them, favorites whose asset is archived, deleted (permanently, or by the
soft delete of its database) or not readable by the caller. A page is therefore at most `maxItems` rows and
can be shorter, even empty with a `NextToken`; a client follows `NextToken` until it is absent. A failed
read answers an error, never an empty list. Order is the favorites key order: database id, then asset id,
ascending. Cost follows the number of favorites (one Query page and one batch read per page), not the size
of the deployment.
"""

import time
from typing import Any, Dict

import boto3
from boto3.dynamodb.conditions import Key
from botocore.config import Config
from aws_lambda_powertools.utilities.parser import ValidationError, parse
from aws_lambda_powertools.utilities.typing import LambdaContext

from common.apiRoutes import API_ASSET_FAVORITE, API_FAVORITES
from common.dynamodb import asset_authorization_object
from common.favorites import (
    ASSET_PREFIX,
    FavoriteBusy,
    FavoriteCapReached,
    FavoriteWriteError,
    add_favorite,
    favorites_table,
    max_favorites_per_user,
    parse_asset_sort_key,
    remove_favorite,
)
from common.pagingToken import (
    InvalidPagingTokenError,
    PagingTokenUnavailableError,
    bind_request,
    issue_token,
    read_token,
)
from common.resourceNames import ResourceKeys, get_table_name
from common.usageMetrics import usage_metrics_enabled
from common.usageMetricsRead import UsageMetricsReadError, asset_metrics_for
from common.validators import validate
from customLogging.auditLogging import audited_handler, log_action
from customLogging.logger import safeLogger
from handlers.auth import request_to_claims
from handlers.authz import CasbinEnforcer
from models.common import (
    APIGatewayProxyResponseV2,
    VAMSGeneralErrorResponse,
    authorization_error,
    general_error,
    internal_error,
    success,
    validation_error,
    validation_error_message,
)
from models.favorites import (
    ENTITY_TYPE_ASSET,
    FavoriteItemModel,
    FavoriteStateResponseModel,
    ListFavoritesRequestModel,
    ListFavoritesResponseModel,
)

logger = safeLogger(service_name="FavoritesService")
retry_config = Config(retries={"max_attempts": 5, "mode": "adaptive"})
dynamodb = boto3.resource("dynamodb", config=retry_config)

claims_and_roles: Dict[str, Any] = {}

ASSET_NOT_FOUND_MESSAGE = "Asset not found"
BUSY_MESSAGE = "Favorites are busy. Try again in a moment."
BUSY_RETRY_AFTER_SECONDS = "2"
BATCH_GET_RETRIES = 3
BATCH_RETRY_SLEEP_SECONDS = 0.05
TOKEN_PURPOSE = "favorites"

try:
    asset_table_name = get_table_name(ResourceKeys.ASSET_STORAGE_TABLE)
    asset_table = dynamodb.Table(asset_table_name)
except Exception as error:
    logger.exception("Failed resolving resource names")
    raise error


def _get_asset(database_id: str, asset_id: str):
    """The live asset row, or None (an archived or deleted asset has no live row)."""
    return asset_table.get_item(
        Key={"databaseId": database_id, "assetId": asset_id}).get("Item")


def _not_found(event):
    return general_error(status_code=404, body={"message": ASSET_NOT_FOUND_MESSAGE}, event=event)


def _allowed(enforcer, asset, database_id, asset_id) -> bool:
    """Tier 2: GET on the asset (the stand-in object when there is no live row)."""
    return bool(enforcer.enforce(asset_authorization_object(asset, database_id, asset_id), "GET"))


def _user_id() -> str:
    return claims_and_roles["tokens"][0]


def put_favorite(event, enforcer, database_id, asset_id):
    asset = _get_asset(database_id, asset_id)
    if not _allowed(enforcer, asset, database_id, asset_id) or not asset:
        return _not_found(event)
    cap = max_favorites_per_user()
    try:
        changed = add_favorite(_user_id(), database_id, asset_id, cap)
    except FavoriteCapReached:
        return general_error(
            status_code=409, event=event,
            body={"message": f"You have reached the limit of {cap} favorites. "
                             "Remove a favorite to add another."})
    log_action(event, "favoriteAdd", database_id=database_id, asset_id=asset_id,
               details={"changed": changed})
    body = FavoriteStateResponseModel(
        databaseId=database_id, assetId=asset_id, isFavorite=True, changed=changed,
        message="Favorite added" if changed else "Already a favorite")
    return success(body=body.dict())


def delete_favorite(event, database_id, asset_id):
    """Remove the caller's own favorite. No asset read and no asset check: see the module docstring."""
    changed = remove_favorite(_user_id(), database_id, asset_id)
    log_action(event, "favoriteRemove", database_id=database_id, asset_id=asset_id,
               details={"changed": changed})
    body = FavoriteStateResponseModel(
        databaseId=database_id, assetId=asset_id, isFavorite=False, changed=changed,
        message="Favorite removed" if changed else "Not a favorite")
    return success(body=body.dict())


def _batch_get_assets(pairs):
    """Live asset rows of (databaseId, assetId) pairs, 100 keys per call. A missing row is absent from the
    result. A failed or incomplete read raises: it is never read as 'the assets are gone'."""
    found = {}
    unique = list(dict.fromkeys(pairs))
    for start in range(0, len(unique), 100):
        pending = [{"databaseId": db, "assetId": asset} for db, asset in unique[start:start + 100]]
        for attempt in range(BATCH_GET_RETRIES):
            if not pending:
                break
            if attempt:
                time.sleep(BATCH_RETRY_SLEEP_SECONDS * attempt)
            response = dynamodb.batch_get_item(RequestItems={asset_table_name: {"Keys": pending}})
            for row in response.get("Responses", {}).get(asset_table_name, []):
                found[(row["databaseId"], row["assetId"])] = row
            pending = response.get("UnprocessedKeys", {}).get(asset_table_name, {}).get("Keys", [])
        if pending:
            raise RuntimeError("asset read incomplete")
    return found


def list_favorites(event, enforcer, query):
    try:
        request = parse(query, model=ListFavoritesRequestModel)
    except ValidationError as v:
        logger.error(f"Validation error: {v}")
        return validation_error(body={"message": validation_error_message(v)}, event=event)
    user_id = _user_id()
    prefix = f"{ASSET_PREFIX}{request.databaseId}#" if request.databaseId else ASSET_PREFIX
    query_kwargs = {
        "KeyConditionExpression": Key("userId").eq(user_id) & Key("fav").begins_with(prefix),
        "Limit": request.maxItems,
        "ProjectionExpression": "userId, fav, addedAt",
    }
    if request.startingToken:
        cursor = read_token(request.startingToken, purpose=TOKEN_PURPOSE)
        # The cursor was issued for this caller and request; it must still point inside their rows.
        if not isinstance(cursor, dict) or cursor.get("userId") != user_id \
                or not str(cursor.get("fav", "")).startswith(prefix):
            raise InvalidPagingTokenError()
        query_kwargs["ExclusiveStartKey"] = {"userId": cursor["userId"], "fav": cursor["fav"]}
    response = favorites_table().query(**query_kwargs)

    rows = []
    for row in response.get("Items", []):
        parsed = parse_asset_sort_key(row.get("fav"))
        if parsed:
            rows.append((parsed, row.get("addedAt")))
    assets = _batch_get_assets([pair for pair, _ in rows])

    shown = []
    for (database_id, asset_id), added_at in rows:
        asset = assets.get((database_id, asset_id))
        # No live row: archived, deleted, or in a deleted database. Not readable: omitted the same way.
        if not asset or not _allowed(enforcer, asset, database_id, asset_id):
            continue
        shown.append((database_id, asset_id, asset.get("assetName"), added_at))

    metrics = {}
    if request.includeMetrics and shown:
        metrics = asset_metrics_for([(db, asset) for db, asset, _, _ in shown])
    items = [
        FavoriteItemModel(
            entityType=ENTITY_TYPE_ASSET, databaseId=db, assetId=asset, assetName=name, addedAt=added_at,
            metrics=metrics.get((db, asset)) if request.includeMetrics else None)
        for db, asset, name, added_at in shown
    ]
    result = ListFavoritesResponseModel(Items=items)
    if "LastEvaluatedKey" in response:
        last = response["LastEvaluatedKey"]
        result.NextToken = issue_token({"userId": last["userId"], "fav": last["fav"]}, purpose=TOKEN_PURPOSE)
    log_action(event, "favoriteList", item_count=len(items),
               request_parameters={"databaseId": request.databaseId, "entityType": request.entityType,
                                   "maxItems": request.maxItems, "includeMetrics": request.includeMetrics})
    return success(body=result.dict(exclude_none=True))


@audited_handler
def lambda_handler(event, context: LambdaContext) -> APIGatewayProxyResponseV2:
    global claims_and_roles
    claims_and_roles = request_to_claims(event)
    bind_request(event, claims_and_roles)
    try:
        if len(claims_and_roles["tokens"]) == 0:
            return authorization_error()
        if not usage_metrics_enabled():
            return general_error(status_code=404, body={"message": "Not found"}, event=event)
        enforcer = CasbinEnforcer(claims_and_roles)
        if not enforcer.enforceAPI(event):
            return authorization_error()

        path = event["requestContext"]["http"]["path"]
        method = event["requestContext"]["http"]["method"]
        path_params = event.get("pathParameters") or {}
        query = event.get("queryStringParameters") or {}

        if API_FAVORITES.matches(path):
            if method != "GET":
                return validation_error(body={"message": "Method not allowed"}, event=event)
            return list_favorites(event, enforcer, query)

        if API_ASSET_FAVORITE.matches(path):
            database_id = path_params.get("databaseId")
            asset_id = path_params.get("assetId")
            (valid, message) = validate({
                "databaseId": {"value": database_id, "validator": "ID"},
                "assetId": {"value": asset_id, "validator": "ASSET_ID"},
            })
            if not valid:
                logger.error(message)
                return validation_error(body={"message": message}, event=event)
            if method == "PUT":
                return put_favorite(event, enforcer, database_id, asset_id)
            if method == "DELETE":
                return delete_favorite(event, database_id, asset_id)
            return validation_error(body={"message": "Method not allowed"}, event=event)
        return validation_error(body={"message": "Route not found"}, event=event)
    except ValidationError as v:
        logger.exception(f"Validation error: {v}")
        return validation_error(body={"message": validation_error_message(v)}, event=event)
    except PagingTokenUnavailableError:
        logger.exception("Paging token key unavailable")
        return internal_error(event=event)
    except VAMSGeneralErrorResponse as v:
        # InvalidPagingTokenError is one: 400 "Invalid pagination token", nothing about the reason.
        logger.exception(f"VAMS error: {v}")
        return general_error(status_code=getattr(v, "status_code", 400), body={"message": str(v)},
                             event=event)
    except FavoriteBusy:
        logger.warning("Favorites transaction busy; the caller is asked to retry")
        response = general_error(status_code=429, body={"message": BUSY_MESSAGE}, event=event)
        response["headers"] = {**response.get("headers", {}), "Retry-After": BUSY_RETRY_AFTER_SECONDS}
        return response
    except (FavoriteWriteError, UsageMetricsReadError) as e:
        logger.exception(f"Favorites request failed: {type(e).__name__}")
        return internal_error(event=event)
    except Exception as e:
        logger.exception(f"Internal error: {e}")
        return internal_error(event=event)
