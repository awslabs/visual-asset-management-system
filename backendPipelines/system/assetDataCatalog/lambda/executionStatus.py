#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""``execution.status.json`` (spec 7.7, 9.3): written beside the report for a recorded failure, so core's
process-output step marks the execution FAILED with the catalog code. The ``error`` is only ever one of the thirteen
``CATALOG_ERROR_CODES`` (R27); a per-table or skip reason is never a status error."""

from typing import Dict

from catalogConstants import CATALOG_ERROR_CODES

STATUS_FILENAME = "execution.status.json"
CAUSE_MAX_CHARS = 1024
STATUS_FAILED = "FAILED"


def failed_status(error: str, cause: str) -> Dict[str, str]:
    """``{"status": "FAILED", "error", "cause"}`` with the cause cut to ``CAUSE_MAX_CHARS``. Raises ``ValueError``
    when ``error`` is not a catalog code."""
    if error not in CATALOG_ERROR_CODES:
        raise ValueError("the status error is not a catalog error code")
    return {"status": STATUS_FAILED, "error": error, "cause": str(cause or "")[:CAUSE_MAX_CHARS]}
