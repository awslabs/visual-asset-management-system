#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Usage metrics read API (#3103): the counters of one asset and of its files.

  GET /database/{databaseId}/assets/{assetId}/metrics          asset totals, one metric entry per metric id
  GET /database/{databaseId}/assets/{assetId}/metrics/files    per-file rows, paginated

Authorization: Tier 1 is the route (`enforceAPI`, 403 on denial). Tier 2 is GET on the asset, the same
check the asset GET makes; a caller who may not read the asset gets the same 404 as for a missing asset,
so the response never confirms that an asset exists. The actor of the last download or upload
(`lastBy`) is returned only to a caller who may also edit the asset (PUT on the asset), a decision the
API makes here; the web only shows what it is sent.

Rows that were never written read as zero. The listing's paging token is the sealed token of
`common/pagingToken.py` (user, method, path and query bound). A request reads at most one
`maxItems` page of rows.
"""

from typing import Any, Dict, Optional

import boto3
from boto3.dynamodb.conditions import Key
from botocore.config import Config
from aws_lambda_powertools.utilities.parser import ValidationError, parse
from aws_lambda_powertools.utilities.typing import LambdaContext

from common.apiRoutes import API_ASSET_METRICS, API_ASSET_METRICS_FILES
from common.dynamodb import asset_authorization_object
from common.favorites import favorite_sort_key, favorites_table
from common.pagingToken import (
    InvalidPagingTokenError,
    PagingTokenUnavailableError,
    bind_request,
    issue_token,
    read_token,
)
from common.resourceNames import ResourceKeys, get_table_name
from common.usageMetrics import asset_key, is_redirect_row, usage_metrics_enabled
from common.usageMetricsRead import metrics_table, serialize_entity_metrics
from common.usageMetricsRegistry import ENTITY_ASSET, ENTITY_FILE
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
from models.usageMetrics import (
    AssetFileMetricsItemModel,
    AssetFileMetricsResponseModel,
    AssetMetricsResponseModel,
    GetAssetMetricsFilesRequestModel,
)

logger = safeLogger(service_name="UsageMetricsService")
retry_config = Config(retries={"max_attempts": 5, "mode": "adaptive"})
dynamodb = boto3.resource("dynamodb", config=retry_config)

claims_and_roles: Dict[str, Any] = {}

ASSET_NOT_FOUND_MESSAGE = "Asset not found"
FILE_ROW_PREFIX = "F#"
# Most reads one metrics/files page makes to refill itself after leaving out archived files.
MAX_REFILL_READS = 5
HASHED_PATH_PREFIX = "sha256:"

try:
    asset_table = dynamodb.Table(get_table_name(ResourceKeys.ASSET_STORAGE_TABLE))
except Exception as error:
    logger.exception("Failed resolving resource names")
    raise error


def _get_asset(database_id: str, asset_id: str):
    """The live asset row, or None (an archived or deleted asset has no live row)."""
    return asset_table.get_item(
        Key={"databaseId": database_id, "assetId": asset_id}).get("Item")


def _not_found(event):
    return general_error(status_code=404, body={"message": ASSET_NOT_FOUND_MESSAGE}, event=event)


def _authorize_asset(event, enforcer, asset, database_id, asset_id):
    """Tier 2: GET on the asset. None when allowed, the 404 response when not (or when it does not exist)."""
    if not asset or not enforcer.enforce(asset_authorization_object(asset, database_id, asset_id), "GET"):
        return _not_found(event)
    return None


def _may_see_actors(enforcer, asset, database_id, asset_id) -> bool:
    """A caller who may also edit the asset sees who acted last. Decided here, in the API."""
    return bool(enforcer.enforce(asset_authorization_object(asset, database_id, asset_id), "PUT"))


def _is_favorite(database_id: str, asset_id: str) -> Optional[bool]:
    """Whether the CALLER favorited the asset: one GetItem on the caller's own favorites row, so no other
    user's favorite is read or implied. A failed read is None (unknown), never False: the counters are
    still returned and the web disables the star, so a throttled favorites table does not hide them."""
    try:
        row = favorites_table().get_item(
            Key={"userId": claims_and_roles["tokens"][0], "fav": favorite_sort_key(database_id, asset_id)},
            ProjectionExpression="userId, fav").get("Item")
    except Exception as error:
        logger.warning(f"Favorite flag not read ({type(error).__name__}); returned as unknown")
        return None
    return bool(row)


def get_asset_metrics(event, enforcer, database_id, asset_id):
    asset = _get_asset(database_id, asset_id)
    denied = _authorize_asset(event, enforcer, asset, database_id, asset_id)
    if denied:
        return denied
    pk, sk = asset_key(database_id, asset_id)
    item = metrics_table().get_item(Key={"pk": pk, "sk": sk}).get("Item")
    actors = _may_see_actors(enforcer, asset, database_id, asset_id)
    body = AssetMetricsResponseModel(
        databaseId=database_id, assetId=asset_id,
        metrics=serialize_entity_metrics(item, ENTITY_ASSET, include_actors=actors),
        isFavorite=_is_favorite(database_id, asset_id))
    log_action(event, "metricsRead", database_id=database_id, asset_id=asset_id, item_count=1)
    return success(body=body.dict())


def _path_of(sort_key: str):
    """(filePath, pathHash) of a file row's sort key."""
    rest = sort_key[len(FILE_ROW_PREFIX):]
    if rest.startswith(HASHED_PATH_PREFIX):
        return None, rest[len(HASHED_PATH_PREFIX):]
    return rest, None


def get_file_metrics(event, enforcer, database_id, asset_id, query):
    asset = _get_asset(database_id, asset_id)
    denied = _authorize_asset(event, enforcer, asset, database_id, asset_id)
    if denied:
        return denied
    try:
        request = parse(query, model=GetAssetMetricsFilesRequestModel)
    except ValidationError as v:
        logger.error(f"Validation error: {v}")
        return validation_error(body={"message": validation_error_message(v)}, event=event)
    pk, _ = asset_key(database_id, asset_id)
    prefix = request.prefix or ""
    if prefix and not prefix.startswith("/"):
        prefix = "/" + prefix
    query_kwargs = {
        "KeyConditionExpression": Key("pk").eq(pk) & Key("sk").begins_with(FILE_ROW_PREFIX + prefix),
        "Limit": request.pageSize or request.maxItems,
    }
    if request.startingToken:
        start_key = read_token(request.startingToken, purpose="metricsFiles")
        # The cursor was issued for this request; it must still point inside this asset's file rows.
        if not isinstance(start_key, dict) or start_key.get("pk") != pk \
                or not str(start_key.get("sk", "")).startswith(FILE_ROW_PREFIX):
            raise InvalidPagingTokenError()
        query_kwargs["ExclusiveStartKey"] = {"pk": start_key["pk"], "sk": start_key["sk"]}
    # Rows of archived files and the redirect markers of moved files are left out (the flag is set by the file archive and removed by the
    # unarchive). The filter runs after the read, so a page is refilled from the next rows, a few
    # reads at most; a page that is still short carries a token for the rest.
    wanted = query_kwargs["Limit"]
    rows = []
    response = {}
    for _ in range(MAX_REFILL_READS):
        response = metrics_table().query(**query_kwargs)
        left_out = 0
        for row in response.get("Items", []):
            if row.get("archived") or is_redirect_row(row):
                left_out += 1
            else:
                rows.append(row)
        if not left_out or len(rows) >= wanted or "LastEvaluatedKey" not in response:
            break
        query_kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]
        query_kwargs["Limit"] = wanted - len(rows)
    actors = _may_see_actors(enforcer, asset, database_id, asset_id)
    items = []
    for row in rows:
        file_path, path_hash = _path_of(str(row.get("sk", "")))
        items.append(AssetFileMetricsItemModel(
            filePath=file_path, pathHash=path_hash,
            metrics=serialize_entity_metrics(row, ENTITY_FILE, include_actors=actors)))
    result = AssetFileMetricsResponseModel(databaseId=database_id, assetId=asset_id, Items=items)
    if "LastEvaluatedKey" in response:
        last = response["LastEvaluatedKey"]
        result.NextToken = issue_token({"pk": last["pk"], "sk": last["sk"]}, purpose="metricsFiles")
    log_action(event, "metricsRead", database_id=database_id, asset_id=asset_id, item_count=len(items),
               request_parameters={"prefix": request.prefix, "maxItems": request.maxItems})
    return success(body=result.dict())


@audited_handler
def lambda_handler(event, context: LambdaContext) -> APIGatewayProxyResponseV2:
    global claims_and_roles
    claims_and_roles = request_to_claims(event)
    bind_request(event, claims_and_roles)
    try:
        if len(claims_and_roles["tokens"]) == 0:
            return authorization_error()
        if not usage_metrics_enabled():
            # Same answer as the favorites routes: with `app.usageMetrics.enabled` off nothing shows.
            return general_error(status_code=404, body={"message": "Not found"}, event=event)
        enforcer = CasbinEnforcer(claims_and_roles)
        if not enforcer.enforceAPI(event):
            return authorization_error()

        path = event["requestContext"]["http"]["path"]
        method = event["requestContext"]["http"]["method"]
        path_params = event.get("pathParameters") or {}
        query = event.get("queryStringParameters") or {}
        database_id = path_params.get("databaseId")
        asset_id = path_params.get("assetId")
        (valid, message) = validate({
            "databaseId": {"value": database_id, "validator": "ID"},
            "assetId": {"value": asset_id, "validator": "ASSET_ID"},
        })
        if not valid:
            logger.error(message)
            return validation_error(body={"message": message}, event=event)

        if method != "GET":
            return validation_error(body={"message": "Method not allowed"}, event=event)
        if API_ASSET_METRICS_FILES.matches(path):
            return get_file_metrics(event, enforcer, database_id, asset_id, query)
        if API_ASSET_METRICS.matches(path):
            return get_asset_metrics(event, enforcer, database_id, asset_id)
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
    except Exception as e:
        logger.exception(f"Internal error: {e}")
        return internal_error(event=event)
