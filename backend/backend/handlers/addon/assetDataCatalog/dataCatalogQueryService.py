# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Asset Data Catalog query routes (A4, A6, A7, A8, A9) and the query reaper schedule. Handler shell.

The shell runs Tier 1 (the route check of the core enforcer) first and answers the generic 403 to a role
without the route, then 404 until the handler replaces it. It reads no table and writes nothing, and logs
only ``event_log_summary(event)``.
"""

import json
from typing import Any, Dict

from aws_lambda_powertools.utilities.typing import LambdaContext
from common.eventLogSummary import event_log_summary
from handlers.auth import request_to_claims
from handlers.authz import CasbinEnforcer
from customLogging.auditLogging import audited_handler
from customLogging.logger import safeLogger
from models.common import APIGatewayProxyResponseV2, authorization_error, commonHeaders, general_error

logger = safeLogger(service_name="DataCatalogQueryService")


@audited_handler
def lambda_handler(event: Dict[str, Any], context: LambdaContext) -> APIGatewayProxyResponseV2:
    logger.info(event_log_summary(event))
    # Tier 1 first, as every API handler does: a caller whose role lacks the route gets the generic 403
    # before any other answer, and the enforcer audits the denial. A direct invocation (the scheduled
    # reaper) carries no HTTP request and is authorized by IAM, so it skips the route check.
    if not (event or {}).get("requestContext", {}).get("http"):
        # The scheduled reaper runs every five minutes: the shell answers it at INFO, not as a warned error.
        logger.info("Scheduled invocation: no reaper handler yet")
        return {"statusCode": 404, "headers": commonHeaders(), "body": json.dumps({"message": "Not Found"})}
    claims_and_roles = request_to_claims(event)
    if len(claims_and_roles.get("tokens", [])) == 0 or not CasbinEnforcer(claims_and_roles).enforceAPI(event):
        return authorization_error()
    return general_error(status_code=404, body={"message": "Not Found"})
