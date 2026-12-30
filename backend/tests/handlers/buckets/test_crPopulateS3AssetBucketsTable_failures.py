# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Failure branches of the table populator that no other test reached (crPopulateS3AssetBucketsTable.py,
#1735): the rules-reconcile request at the end of a deploy never fails the deployment (no Lambda client, a
refused invoke, no function name), and is not made with the switch off; a retire whose row was removed in the
meantime loses its condition and is skipped, while any other write failure fails the deployment."""

from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError

from backend.backend.handlers.buckets import crPopulateS3AssetBucketsTable as populator

SWITCH = {populator.RUNTIME_REGISTRATION_ENV: "true"}
ROW = {"bucketId": "22222222-2222-4222-8222-222222222222", populator.SORT_KEY: "team-data:/",
       "bucketName": "team-data", "baseAssetsPrefix": "/"}


def _error(code):
    return ClientError({"Error": {"Code": code}}, "Call")


@pytest.mark.unit
class TestTheRulesReconcileRequestNeverFailsTheDeploy:
    def test_no_lambda_client(self):
        with patch.dict("os.environ", SWITCH), \
                patch.object(populator.boto3, "client", side_effect=RuntimeError("no endpoint")):
            assert populator.request_rules_reconcile_after_deploy(adopted=True) is False

    def test_a_refused_invoke(self):
        client = MagicMock()
        client.invoke.side_effect = _error("TooManyRequestsException")
        with patch.dict("os.environ", {**SWITCH, populator.ENV_RULES_FUNCTION_NAME: "vams-rules"}), \
                patch.object(populator.boto3, "client", return_value=client):
            assert populator.request_rules_reconcile_after_deploy(adopted=False) is False
        client.invoke.assert_called_once()

    def test_no_function_name(self):
        client = MagicMock()
        with patch.dict("os.environ", {**SWITCH, populator.ENV_RULES_FUNCTION_NAME: ""}), \
                patch.object(populator.boto3, "client", return_value=client):
            assert populator.request_rules_reconcile_after_deploy(adopted=True) is False
        client.invoke.assert_not_called()

    def test_with_the_switch_off_nothing_is_requested(self):
        client = MagicMock()
        with patch.dict("os.environ", {populator.RUNTIME_REGISTRATION_ENV: ""}), \
                patch.object(populator.boto3, "client", return_value=client) as factory:
            assert populator.request_rules_reconcile_after_deploy(adopted=True) is False
        factory.assert_not_called()

    def test_control_an_accepted_request_names_the_adoption(self):
        client = MagicMock()
        with patch.dict("os.environ", {**SWITCH, populator.ENV_RULES_FUNCTION_NAME: "vams-rules"}), \
                patch.object(populator.boto3, "client", return_value=client):
            assert populator.request_rules_reconcile_after_deploy(adopted=True) is True
        assert b'"adoption"' in client.invoke.call_args.kwargs["Payload"]


@pytest.mark.unit
class TestARetireThatLostItsCondition:
    def test_a_row_removed_in_the_meantime_is_skipped(self):
        table = MagicMock()
        table.update_item.side_effect = _error("ConditionalCheckFailedException")
        assert populator.retire_row(table, ROW, "2026-12-28T00:00:00Z") is None
        table.update_item.assert_called_once()

    def test_any_other_write_failure_fails_the_deployment(self):
        table = MagicMock()
        table.update_item.side_effect = _error("ProvisionedThroughputExceededException")
        with pytest.raises(ClientError):
            populator.retire_row(table, ROW, "2026-12-28T00:00:00Z")
