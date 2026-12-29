#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The delayed ``deleteSuperseded`` message (OI-02): each commit and each prune sends one to the asset
sync queue, so the run folders a swap superseded are deleted ``maxQueryRuntimeSeconds`` + 60 s after the swap,
when no query that started before it can still read them. The reconciler re-sends the message while ``notBefore``
is in the future (a grace above SQS's 900 s maximum delay) and then invokes prune, which deletes only the entries
past the grace.
"""

import json
import time
from typing import Any, Dict, Optional

GRACE_MARGIN_SECONDS = 60
SQS_MAX_DELAY_SECONDS = 900
KIND = "deleteSuperseded"


def send_delete_superseded(sqs: Any, queue_url: str, database_id: str, asset_id: str, swap_time: int,
                           max_query_runtime_seconds: int, now: Optional[int] = None) -> Dict[str, Any]:
    """Send the message; the body is ``{kind, databaseId, assetId, notBefore}`` with ``notBefore`` the swap time
    plus the grace, and the ``DelaySeconds`` is ``min(900, notBefore - now)``, never negative."""
    if not queue_url:
        raise ValueError("the asset sync queue URL is not set")
    now = int(time.time()) if now is None else int(now)
    not_before = int(swap_time) + int(max_query_runtime_seconds) + GRACE_MARGIN_SECONDS
    body = {"kind": KIND, "databaseId": database_id, "assetId": asset_id, "notBefore": not_before}
    delay = max(0, min(SQS_MAX_DELAY_SECONDS, not_before - now))
    return sqs.send_message(QueueUrl=queue_url, MessageBody=json.dumps(body, separators=(",", ":")),
                            DelaySeconds=delay)


CONTINUE_KIND = "continueRun"


def send_continue_run(sqs: Any, queue_url: str, database_id: str, asset_id: str, left_for_later: int) -> Dict[str, Any]:
    """Ask the asset sync function to request the asset's next whole-asset run: this run planned only its item cap
    and left ``left_for_later`` files. Sent only after a run that made progress, so the chain ends."""
    if not queue_url:
        raise ValueError("the asset sync queue URL is not set")
    body = {"kind": CONTINUE_KIND, "databaseId": database_id, "assetId": asset_id, "leftForLaterRun": int(left_for_later)}
    return sqs.send_message(QueueUrl=queue_url, MessageBody=json.dumps(body, separators=(",", ":")))
