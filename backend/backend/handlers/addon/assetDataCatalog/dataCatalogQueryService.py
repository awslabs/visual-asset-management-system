# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Asset Data Catalog query routes (A4, A6, A7, A8, A9) and the query reaper schedule. Handler shell.

The shell answers every request 404 until the handler replaces it. It reads no table and writes nothing,
and logs only ``event_log_summary(event)``.
"""

from typing import Any, Dict

from aws_lambda_powertools.utilities.typing import LambdaContext
from common.addonApiRoutes import (
    API_ADDON_DATA_CATALOG_ASSET_QUERIES,
    API_ADDON_DATA_CATALOG_DATABASE_QUERIES,
    API_ADDON_DATA_CATALOG_QUERY,
    API_ADDON_DATA_CATALOG_QUERY_RESOLVE,
    API_ADDON_DATA_CATALOG_QUERY_RESULTS,
)
from common.eventLogSummary import event_log_summary
from customLogging.auditLogging import audited_handler
from customLogging.logger import safeLogger
from models.common import APIGatewayProxyResponseV2, general_error

logger = safeLogger(service_name="DataCatalogQueryService")

OWNED_ROUTES = (
    API_ADDON_DATA_CATALOG_ASSET_QUERIES,
    API_ADDON_DATA_CATALOG_DATABASE_QUERIES,
    API_ADDON_DATA_CATALOG_QUERY,
    API_ADDON_DATA_CATALOG_QUERY_RESULTS,
    API_ADDON_DATA_CATALOG_QUERY_RESOLVE,
)


@audited_handler
def lambda_handler(event: Dict[str, Any], context: LambdaContext) -> APIGatewayProxyResponseV2:
    logger.info(event_log_summary(event))
    path = (event or {}).get("requestContext", {}).get("http", {}).get("path", "")
    # Dispatch is by route so the route set is exercised; every route answers the same until implemented.
    # The scheduled reaper event carries no path and answers the same shell response.
    for route in OWNED_ROUTES:
        if route.matches(path):
            break
    return general_error(status_code=404, body={"message": "Not Found"})
