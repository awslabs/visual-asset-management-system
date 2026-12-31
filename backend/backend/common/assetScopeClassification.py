# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Whether a caller may read every asset, none, or some of the assets of a database.

Each database is classified from the caller's asset policy lines (``CasbinEnforcer.classify``):

- ``FULL``: every asset of the database is allowed, archived ones included (the stored
  ``<id>#deleted`` form too), so one database-level filter is exact.
- ``NONE``: no asset is allowed, so the database is left out.
- ``PARTIAL``: some assets, or the policy could not be decided (uncertainty is always PARTIAL).
  A caller keeps the per-object ``enforce`` check for these; it stays authoritative.

The log line carries class counts only, never a database or asset id. The module is named apart from
``common/compliance/assetAccess.py``, which decides compliance-data access.
"""

from typing import Dict, List

from customLogging.logger import safeLogger

logger = safeLogger(child=True)


def classify_database_asset_access(enforcer, database_ids: List[str], act: str = "GET") -> Dict[str, str]:
    """FULL, NONE or PARTIAL per database id for ``act`` on the ``asset`` object type. Ids are evaluated
    verbatim: pass the ids as stored (read from the database table), never request input."""
    ids = list(database_ids)
    classes = enforcer.classify("asset", act, ids)
    counts = {"FULL": 0, "NONE": 0, "PARTIAL": 0}
    for value in classes.values():
        counts[value] = counts.get(value, 0) + 1
    logger.info(
        "Classified database asset access",
        extra={"act": act, "databaseCount": len(ids), "classCounts": counts},
    )
    return classes
