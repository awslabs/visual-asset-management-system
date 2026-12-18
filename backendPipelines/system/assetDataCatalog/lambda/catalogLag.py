#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Catalog lag (throughput item 6): the time from the first change a whole-asset run covers to its commit.

The run's ``pendingSince`` on the ``ASSET`` record is the time the first change requested it (the file subscriber, the
coverage diff, asset sync or the sweep wrote it; a promoted next run keeps the time of its first change). The commit
step emits one CloudWatch embedded metric format line per committed whole-asset run: metric ``CatalogLagSeconds`` in
the namespace ``VAMS/AssetDataCatalog``, with the commit function's name as the one dimension (so two deployments in
an account never share a series). The asset is a property, not a dimension, so a per-asset lag is read with Logs
Insights (``filter assetKey = ...``) at no per-asset metric cost. The asset is named by its hashed ``assetKey``,
never by its ids.
"""

import json
import os
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional

NAMESPACE = "VAMS/AssetDataCatalog"
METRIC = "CatalogLagSeconds"
DIMENSION = "FunctionName"


def lag_seconds(since: Any, now_epoch: float) -> Optional[int]:
    """Whole seconds from ``since`` (UTC ISO 8601, ``Z``) to ``now_epoch``; None for an unreadable time. A time in
    the future (clock skew) is 0."""
    if not isinstance(since, str) or not since:
        return None
    try:
        parsed = datetime.fromisoformat(since.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return max(0, int(now_epoch - parsed.timestamp()))


def lag_record(lag: int, asset_key: str, reason: str, outcome: str, now_epoch: float,
               function_name: str) -> Dict[str, Any]:
    """The embedded metric format object for one committed run."""
    return {
        "_aws": {"Timestamp": int(now_epoch * 1000), "CloudWatchMetrics": [{
            "Namespace": NAMESPACE, "Dimensions": [[DIMENSION]],
            "Metrics": [{"Name": METRIC, "Unit": "Seconds"}]}]},
        DIMENSION: function_name,
        METRIC: lag,
        "assetKey": asset_key,
        "reason": reason,
        "outcome": outcome,
    }


def emit_lag(since: Any, asset_key: str, reason: str, outcome: str, now_epoch: Optional[float] = None) -> bool:
    """Print the lag line of a committed run to the function's log (Lambda sends stdout to CloudWatch Logs, which
    extracts the metric). Returns whether a line was written; an unreadable ``since`` writes none."""
    now = time.time() if now_epoch is None else now_epoch
    lag = lag_seconds(since, now)
    if lag is None:
        return False
    function_name = os.environ.get("AWS_LAMBDA_FUNCTION_NAME", "")
    print(json.dumps(lag_record(lag, asset_key, reason, outcome, now, function_name), separators=(",", ":")))
    return True
