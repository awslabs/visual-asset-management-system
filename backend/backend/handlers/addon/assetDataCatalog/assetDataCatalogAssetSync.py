# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Asset Data Catalog asset reconciler (SQS consumer). Handler shell.

The shell reports every record as a batch item failure until the handler replaces it, so no message is
deleted unprocessed. It reads no table and writes nothing, and logs only ``event_log_summary(event)``.
"""

from typing import Any, Dict

from aws_lambda_powertools.utilities.typing import LambdaContext
from common.batchItemFailures import all_batch_item_failures
from common.eventLogSummary import event_log_summary
from customLogging.auditLogging import audited_handler
from customLogging.logger import safeLogger

logger = safeLogger(service_name="AssetDataCatalogAssetSync")


@audited_handler
def lambda_handler(event: Dict[str, Any], context: LambdaContext) -> Dict[str, Any]:
    logger.info(event_log_summary(event))
    return {"batchItemFailures": all_batch_item_failures(event)}
