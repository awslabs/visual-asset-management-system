# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Stream cleanup of resumable upload session files (#1528, expiry layer 5).

DynamoDB removes a session file item by time to live once the session's logical expiry plus the grace
period has passed. The table's stream carries the old image of every such removal here, so the file's
S3 state is cleaned even for a session nobody touches again (an external bucket has no VAMS lifecycle
rule): the multipart upload is aborted, the staged object deleted, and ``ListParts`` re-checked.

Event-driven: idle when nothing expires, no schedule, no index. The mapping filters for removals by the
DynamoDB service, and this handler checks again. Everything it needs is on the old image (the staged
bucket and key, the S3 upload id, the staged version id), so it reads no other table and needs no asset
lookup. Idempotent: a file item that carries no S3 fields, an upload that no longer exists
(``NoSuchUpload``) and an object that is already gone all count as clean. A file that cannot be cleaned
is reported as a batch item failure, retried by the mapping, and after its retries the record lands in
the cleanup dead-letter queue (an alarm signals it).
"""

from typing import Any, Dict, List

from aws_lambda_powertools.utilities.typing import LambdaContext
from boto3.dynamodb.types import TypeDeserializer
from botocore.config import Config

from common import uploadSessions as us
from common.batchItemFailures import batch_item_identifier
from common.s3 import region_routing_s3_client
from customLogging.auditLogging import audited_handler, log_action
from customLogging.logger import safeLogger

logger = safeLogger(service_name="UploadSessionCleanup")
s3 = region_routing_s3_client(Config(max_pool_connections=10))
_deserializer = TypeDeserializer()

# The principal DynamoDB writes on a removal it made by time to live.
TTL_PRINCIPAL = "dynamodb.amazonaws.com"


def _old_item(record: Dict[str, Any]) -> Dict[str, Any]:
    image = (record.get("dynamodb") or {}).get("OldImage") or {}
    return {key: _deserializer.deserialize(value) for key, value in image.items()}


def _removed_by_ttl(record: Dict[str, Any]) -> bool:
    identity = record.get("userIdentity") or {}
    return record.get("eventName") == "REMOVE" and identity.get("principalId") == TTL_PRINCIPAL


@audited_handler
def lambda_handler(event: Dict[str, Any], context: LambdaContext) -> Dict[str, List[Dict[str, str]]]:
    failures: List[Dict[str, str]] = []
    cleaned = 0
    for record in event.get("Records", []):
        identifier = batch_item_identifier(record)
        try:
            if not _removed_by_ttl(record):
                # Removals this feature makes itself (an asset delete) were cleaned before the item was
                # deleted; the mapping's filter keeps them out, and anything else is left alone.
                continue
            item = _old_item(record)
            if not us.FILE_ID_REGEX.match(str(item.get("fileId", ""))):
                continue
            if item.get("state") == us.FILE_MOVING:
                # The finaliser was moving this file: its staged object may be the only copy. It is kept and the
                # record goes to the dead-letter queue, where its alarm asks an operator to look.
                logger.error("An upload session file was still being moved when its record expired")
                failures.append({"itemIdentifier": identifier})
                continue
            if us.cleanup_file_item(s3, item):
                cleaned += 1
                log_action(event, "uploadSessionCleanup", asset_id=item.get("parentAssetId"),
                           entity_id=item.get("uploadId"), file_path=item.get("relativeKey"),
                           details={"fileId": item.get("fileId"), "state": item.get("state")})
            else:
                failures.append({"itemIdentifier": identifier})
        except Exception as error:
            # The item is not logged: it names a staged key. The error type is enough to find the cause.
            logger.error(f"Upload session cleanup failed for one record: {type(error).__name__}")
            failures.append({"itemIdentifier": identifier})
    logger.info(f"Upload session cleanup: {cleaned} cleaned, {len(failures)} to retry")
    return {"batchItemFailures": failures}
