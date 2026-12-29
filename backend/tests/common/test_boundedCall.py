# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""common.boundedCall: a wall-clock deadline over a blocking call."""
import threading
import time

import pytest

from common.boundedCall import DeadlineExceeded, call_with_deadline


def test_returns_the_result_and_passes_arguments():
    assert call_with_deadline(lambda a, b=0: a + b, 1.0, 1, b=2) == 3


def test_reraises_the_callees_exception_unchanged():
    error = KeyError("x")

    def fail():
        raise error

    with pytest.raises(KeyError) as raised:
        call_with_deadline(fail, 1.0)
    assert raised.value is error


def test_raises_once_the_deadline_passes_without_waiting_for_the_call():
    release = threading.Event()
    started = time.monotonic()
    try:
        with pytest.raises(DeadlineExceeded):
            call_with_deadline(lambda: release.wait(10), 0.1)
    finally:
        release.set()
    assert time.monotonic() - started < 2
