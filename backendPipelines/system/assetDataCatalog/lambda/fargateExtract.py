# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The AWS Batch (Fargate) entry of the catalog extractor (spec 7.3 ``FargateExtractJob``).

The job reads its item object from ``CATALOG_ITEM_S3_URI`` (written by ClaimAndRouteTask), extracts it with the
Fargate limits, writes the ``ItemResult`` to ``CATALOG_RESULT_S3_URI`` and exits 0, for a skipped or failed item
too: the result object carries the outcome, and CollectFargateResultTask reads it. An uncaught error (a transient
read error included) writes nothing and exits 1, so the Batch state fails and its Catch records
``fargateJobFailed``. Both URIs must be under the auxiliary bucket's ``pipelines/`` prefix.
"""

import json
import os
import sys

import catalogClients
import catalogExtract
import extractFile
import manifestHelper
from customLogging.logger import safeLogger

logger = safeLogger(service="FargateExtract")


def _aux_location(uri: str):
    bucket, key = manifestHelper.parse_s3_uri(uri)
    if bucket != extractFile.AUXILIARY_BUCKET_NAME or not key.startswith("pipelines/"):
        raise extractFile.AuxiliaryKeyInvalid("the job's object is not under the auxiliary bucket")
    return bucket, key


def main() -> int:
    try:
        client = catalogClients.client("s3")
        item_bucket, item_key = _aux_location(os.environ["CATALOG_ITEM_S3_URI"])
        result_bucket, result_key = _aux_location(os.environ["CATALOG_RESULT_S3_URI"])
        event = json.loads(client.get_object(Bucket=item_bucket, Key=item_key)["Body"].read())
        result = extractFile.run_item(client, event, catalogExtract.FARGATE_LIMITS)
        result["freshInvocation"] = True  # every job is its own process
        client.put_object(Bucket=result_bucket, Key=result_key,
                          Body=json.dumps(result, default=str, separators=(",", ":")).encode("utf-8"),
                          ContentType="application/json")
        logger.info("Extracted one file", status=result["status"], reason=result.get("reason", ""))
        return 0
    except Exception:  # noqa: BLE001 - every failure ends the job with status 1; the type is logged
        logger.exception("The Fargate extraction failed")
        return 1


if __name__ == "__main__":
    sys.exit(main())
