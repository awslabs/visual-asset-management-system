# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The job state machine. Every kind maps its native states onto these six.

``QUEUED -> RUNNING -> {SUCCEEDED, FAILED, CANCELLED, EXPIRED}``. A terminal state never changes.
A kind with a capped or partial outcome (for example a run that stopped at a limit) reports
SUCCEEDED and carries the detail in ``stateReason``.
"""

from typing import Dict, FrozenSet

QUEUED = "QUEUED"
RUNNING = "RUNNING"
SUCCEEDED = "SUCCEEDED"
FAILED = "FAILED"
CANCELLED = "CANCELLED"
EXPIRED = "EXPIRED"

ALL_STATES: FrozenSet[str] = frozenset({QUEUED, RUNNING, SUCCEEDED, FAILED, CANCELLED, EXPIRED})
OPEN_STATES: FrozenSet[str] = frozenset({QUEUED, RUNNING})
TERMINAL_STATES: FrozenSet[str] = ALL_STATES - OPEN_STATES

_ALLOWED: Dict[str, FrozenSet[str]] = {
    QUEUED: frozenset({RUNNING, SUCCEEDED, FAILED, CANCELLED, EXPIRED}),
    RUNNING: frozenset({SUCCEEDED, FAILED, CANCELLED, EXPIRED}),
}


def is_open(state: str) -> bool:
    return state in OPEN_STATES


def is_terminal(state: str) -> bool:
    return state in TERMINAL_STATES


def can_transition(current: str, new: str) -> bool:
    """Whether ``current -> new`` is a legal move. Same-state writes (a progress update) are legal
    while the job is open. Nothing leaves a terminal state."""
    if current in TERMINAL_STATES:
        return False
    return new == current or new in _ALLOWED.get(current, frozenset())
