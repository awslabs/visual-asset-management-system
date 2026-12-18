#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The outcome a run records in its state when it ends without more work (spec 7.2, 7.3).

A recorded failure carries one of the catalog pipeline codes and a short cause; a recorded skip is a run that ends
with nothing to do and no failure. The state machine routes any present ``$.outcome`` to the report step, so both
take the same path. Pure: standard library only.
"""

from typing import Any, Dict

CAUSE_MAX_CHARS = 1024
STATUS_FAILED = "failed"
STATUS_SKIPPED = "skipped"


def recorded_failure(error: str, cause: str) -> Dict[str, Any]:
    """``{"status": "failed", "error", "cause"}`` with the cause cut to ``CAUSE_MAX_CHARS`` characters."""
    return {"status": STATUS_FAILED, "error": error, "cause": str(cause)[:CAUSE_MAX_CHARS]}


def is_recorded_failure(state: Any) -> bool:
    outcome = state.get("outcome") if isinstance(state, dict) else None
    return isinstance(outcome, dict) and outcome.get("status") == STATUS_FAILED


def recorded_skip(reason: str) -> Dict[str, Any]:
    """A run that ends with nothing to do and no failure: ``{"status": "skipped", "reason": reason}``."""
    return {"status": STATUS_SKIPPED, "reason": reason}


def is_recorded_skip(state: Any) -> bool:
    outcome = state.get("outcome") if isinstance(state, dict) else None
    return isinstance(outcome, dict) and outcome.get("status") == STATUS_SKIPPED
