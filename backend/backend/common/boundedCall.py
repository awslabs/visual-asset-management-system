# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""A wall-clock deadline for a blocking call.

botocore applies ``connect_timeout`` and the retry count per resolved address, so a service name that
resolves to several addresses with no route to any of them takes ``addresses x attempts x timeout``
to fail. ``call_with_deadline`` bounds the whole call instead: the caller gets ``DeadlineExceeded``
once the budget is spent, and the abandoned call finishes (or times out on its own) in a daemon
thread without blocking the caller.
"""
import threading
from typing import Any, Callable


class DeadlineExceeded(Exception):
    """The call did not finish within its deadline."""


def call_with_deadline(func: Callable[..., Any], deadline_seconds: float, *args: Any, **kwargs: Any) -> Any:
    """Return ``func(*args, **kwargs)``, or raise ``DeadlineExceeded`` after ``deadline_seconds``.

    An exception raised by ``func`` within the deadline is re-raised unchanged.
    """
    outcome: dict = {}

    def run() -> None:
        try:
            outcome["value"] = func(*args, **kwargs)
        except BaseException as e:  # noqa: BLE001 - handed to the caller thread
            outcome["error"] = e

    worker = threading.Thread(target=run, name="bounded-call", daemon=True)
    worker.start()
    worker.join(deadline_seconds)
    if worker.is_alive():
        raise DeadlineExceeded(f"no result within {deadline_seconds:g} seconds")
    if "error" in outcome:
        raise outcome["error"]
    return outcome.get("value")
