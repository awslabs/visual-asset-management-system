#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The delayed deleteSuperseded message (spec 6.6)."""

import json
from unittest.mock import MagicMock

import pytest

from sysdata_catalog_harness import load_local

pytestmark = pytest.mark.unit

SWAP = 1_800_000_000


def send(runtime, now):
    sqs = MagicMock()
    load_local("delayedCleanup").send_delete_superseded(sqs, "https://q", "db1", "a1", SWAP, runtime, now=now)
    return sqs.send_message.call_args.kwargs


def test_the_body_and_the_default_delay():
    call = send(600, SWAP)
    assert json.loads(call["MessageBody"]) == {"kind": "deleteSuperseded", "databaseId": "db1", "assetId": "a1",
                                               "notBefore": SWAP + 660}
    assert call["DelaySeconds"] == 660 and call["QueueUrl"] == "https://q"


def test_the_delay_is_capped_at_the_sqs_maximum():
    assert send(1800, SWAP)["DelaySeconds"] == 900


def test_a_passed_not_before_sends_at_once():
    assert send(600, SWAP + 10_000)["DelaySeconds"] == 0


def test_no_queue_url_raises():
    with pytest.raises(ValueError):
        load_local("delayedCleanup").send_delete_superseded(MagicMock(), "", "db1", "a1", SWAP, 600)
