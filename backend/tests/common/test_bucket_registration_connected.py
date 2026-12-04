# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""`require_connected` and `bucket_status`: the one rule that says whether an asset's registration is usable
for S3 work (#1769, #1907). A registration that left the configuration is stored `retired` and reported
`disconnected`; a run-time registration that is not `active` is not connected either; a row from 2.6.x
(no fields) and a missing row keep the old behaviour."""

import pytest

import sys

# The module the handlers import (`common.bucketRegistrations`), not a second copy under `backend.backend`
import common.bucketRegistrations  # noqa: F401
from models.common import BucketNotConnectedError, VAMSGeneralErrorResponse

brg = sys.modules["common.bucketRegistrations"]

ROW = {"bucketId": "b1", "bucketName": "bkt", "baseAssetsPrefix": "/"}


@pytest.mark.unit
class TestRequireConnected:
    @pytest.mark.parametrize("row", [
        ROW,
        {**ROW, "source": "static"},
        {**ROW, "source": "runtime", "status": "active"},
        {**ROW, "retired": False},
    ], ids=["2.6.x row", "static", "runtime active", "retired false"])
    def test_a_connected_row_is_returned_unchanged(self, row):
        assert brg.require_connected(row) is row

    @pytest.mark.parametrize("row", [
        {**ROW, "retired": True},
        {**ROW, "retired": True, "source": "runtime", "status": "active"},
        {**ROW, "source": "runtime", "status": "pending"},
        {**ROW, "source": "runtime", "status": "disabled"},
        {**ROW, "source": "runtime"},
    ], ids=["disconnected", "disconnected runtime", "runtime pending", "runtime disabled", "runtime no status"])
    def test_a_row_that_is_not_connected_raises_the_409(self, row):
        with pytest.raises(BucketNotConnectedError) as raised:
            brg.require_connected(row)
        assert raised.value.status_code == 409
        assert raised.value.user_message == brg.BUCKET_NOT_CONNECTED_MESSAGE

    @pytest.mark.parametrize("row", [None, {}])
    def test_a_missing_row_is_left_to_the_callers_own_not_found_answer(self, row):
        assert brg.require_connected(row) == row

    def test_the_error_is_a_general_error_so_an_unaware_handler_still_answers(self):
        assert issubclass(BucketNotConnectedError, VAMSGeneralErrorResponse)

    def test_the_message_names_the_way_back_and_nothing_else(self):
        message = brg.BUCKET_NOT_CONNECTED_MESSAGE
        assert "not connected" in message and "reconnect" in message
        assert "bkt" not in message and "b1" not in message


@pytest.mark.unit
class TestBucketStatus:
    def test_state_names(self):
        assert brg.STATE_DISCONNECTED == "disconnected"
        assert brg.STATE_RETIRED == "disconnected", "the old name stays an alias for existing imports"
        assert brg.registration_state({**ROW, "retired": True}) == "disconnected"

    @pytest.mark.parametrize("row,expected", [
        (ROW, "active"),
        ({**ROW, "retired": True}, "disconnected"),
        ({**ROW, "source": "runtime", "status": "pending"}, "disconnected"),
        (None, "active"),
        ({}, "active"),
    ])
    def test_status(self, row, expected):
        assert brg.bucket_status(row) == expected
