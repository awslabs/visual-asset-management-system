# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Who asks the rules reconcile for a rebuild, and where createAsset sends an import (#1735).

- Every status change of a run-time registration through the routes (register, revive, enable, disable,
  delete) requests one asynchronous rebuild; the audit record of the change says whether the request was
  accepted, and a failed request never fails the route. A change that leaves the status as it was, and a
  validation request, ask for none.
- The table populator asks for one at the end of a deploy that adopted a registration, with run-time
  registration on, naming the function from its own environment.
- createAsset sends the import of a run-time registration's existing files to the one run-time queue,
  resolved from the deployment's resource names, and a configuration registration's to the queue on its row.
"""

import json
from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError

from backend.backend.handlers.buckets import bucketService as service
from backend.backend.handlers.buckets import crPopulateS3AssetBucketsTable as populator
from backend.tests.handlers.buckets._world import RuleEnforcer, allow_all, event, world
from backend.tests.handlers.buckets.test_bucketService import (
    RUNTIME_ID, _passed_validation, _register, _runtime)
from backend.tests.handlers.buckets.test_crPopulateS3AssetBucketsTable_adoption import (
    _configured, _runtime_row, deployment)

FUNCTION = "vams-runtime-bucket-rules"


@pytest.fixture
def invokes(monkeypatch):
    client = MagicMock()
    # raising=False: the controls below also run against the routes from before the rebuild request.
    monkeypatch.setattr(service, "lambda_client", client, raising=False)
    monkeypatch.setenv("RUNTIME_BUCKET_RULES_FUNCTION_NAME", FUNCTION)
    return client


def _requests(client):
    return [(c.kwargs["FunctionName"], c.kwargs["InvocationType"], json.loads(c.kwargs["Payload"])["reason"])
            for c in client.invoke.call_args_list]


def _details(audit):
    return audit.call_args.kwargs.get("details")


@pytest.mark.unit
class TestTheRoutesRequestARebuild:
    def test_register_requests_one_and_the_record_says_so(self, invokes):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, audit):
            status, _ = _register(call)
        assert status == 201
        assert _requests(invokes) == [(FUNCTION, "Event", "register")]
        assert _details(audit) == {"rulesReconcileRequested": True}

    def test_a_revive_requests_one(self, invokes):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, _audit):
            _runtime(doubles, status="disabled", activatedAt="2026-01-01T00:00:00+00:00", retired=True,
                     retiredAt="2026-02-01T00:00:00+00:00")
            status, body = _register(call)
        assert (status, body["revived"]) == (200, True)
        assert _requests(invokes) == [(FUNCTION, "Event", "register")]

    def test_enable_and_disable_request_one_each(self, invokes):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, _audit):
            row = _runtime(doubles)
            doubles["s3AssetBucketsStorage"].update_item(
                Key={"bucketId": RUNTIME_ID, "bucketName:baseAssetsPrefix": "team-data:projects/"},
                UpdateExpression="SET validation = :v", ExpressionAttributeValues={":v": _passed_validation(row)})
            enabled = call(event("PUT", f"/buckets/{RUNTIME_ID}", RUNTIME_ID, body={"status": "active"}))
            disabled = call(event("PUT", f"/buckets/{RUNTIME_ID}", RUNTIME_ID, body={"status": "disabled"}))
        assert enabled[0] == disabled[0] == 200
        assert _requests(invokes) == [(FUNCTION, "Event", "update")] * 2

    def test_a_change_that_keeps_the_status_requests_none(self, invokes):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, audit):
            _runtime(doubles, status="active", activatedAt="2026-01-01T00:00:00+00:00")
            status, _ = call(event("PUT", f"/buckets/{RUNTIME_ID}", RUNTIME_ID, body={"description": "new"}))
        assert status == 200 and _requests(invokes) == []
        assert _details(audit) is None

    def test_delete_requests_one_and_validate_none(self, invokes):
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, audit):
            _runtime(doubles)
            validated = call(event("POST", f"/buckets/{RUNTIME_ID}/validate", RUNTIME_ID))
            assert _requests(invokes) == []
            deleted = call(event("DELETE", f"/buckets/{RUNTIME_ID}", RUNTIME_ID))
        assert validated[0] == 202 and deleted[0] == 200
        assert _requests(invokes) == [(FUNCTION, "Event", "delete")]
        assert _details(audit) == {"rulesReconcileRequested": True}

    def test_a_failed_request_never_fails_the_route(self, invokes):
        invokes.invoke.side_effect = ClientError({"Error": {"Code": "ServiceException"}}, "Invoke")
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, audit):
            status, _ = _register(call)
        assert status == 201
        assert _details(audit) == {"rulesReconcileRequested": False}

    def test_a_name_that_cannot_be_resolved_never_fails_the_route(self, monkeypatch):
        client = MagicMock()
        monkeypatch.setattr(service, "lambda_client", client, raising=False)
        monkeypatch.delenv("RUNTIME_BUCKET_RULES_FUNCTION_NAME", raising=False)
        monkeypatch.setattr(service, "get_resource_name", MagicMock(side_effect=KeyError("VAMS_RESOURCE_PARAM_PREFIX")))
        with world(service, RuleEnforcer(allow_all())) as (call, doubles, audit):
            status, _ = _register(call)
        assert status == 201 and client.invoke.call_count == 0
        assert _details(audit) == {"rulesReconcileRequested": False}


@pytest.mark.unit
class TestTheDeployRequestsARebuildAfterAnAdoption:
    def _deploy(self, rows, buckets, enabled="true"):
        requested = MagicMock(return_value=True)
        with deployment(rows) as (runner, _table), \
                patch.object(populator, "request_rules_reconcile", requested, create=True), \
                patch.dict("os.environ", {"RUNTIME_BUCKET_RULES_FUNCTION_NAME": FUNCTION}):
            result = runner.run(buckets, enabled=enabled)
        assert result["ok"] is True, result
        return requested

    def test_an_adopting_deploy_requests_one(self):
        requested = self._deploy([_runtime_row()], [_configured("projects/")])
        requested.assert_called_once()
        assert requested.call_args.args[1:3] == (FUNCTION, "adoption")

    def test_a_deploy_that_adopts_nothing_requests_one_too(self):
        # A deploy that changed a rule's definition left the rule with its template (sentinel) pattern;
        # the request at the end of every deploy puts the bucket names back.
        requested = self._deploy([_runtime_row(prefix="elsewhere/")], [_configured("projects/")])
        requested.assert_called_once()
        assert requested.call_args.args[1:3] == (FUNCTION, "deploy")

    def test_a_first_deploy_with_no_row_requests_one(self):
        requested = self._deploy([], [_configured("projects/")])
        requested.assert_called_once()
        assert requested.call_args.args[1:3] == (FUNCTION, "deploy")

    def test_control_a_delete_requests_none(self):
        requested = MagicMock(return_value=True)
        with deployment([_runtime_row()]) as (runner, _table), \
                patch.object(populator, "request_rules_reconcile", requested, create=True), \
                patch.dict("os.environ", {"RUNTIME_BUCKET_RULES_FUNCTION_NAME": FUNCTION}):
            result = runner.run([_configured("projects/")], request_type="Delete")
        assert result["ok"] is True, result
        requested.assert_not_called()

    def test_with_the_switch_off_it_requests_none(self):
        requested = self._deploy([_runtime_row(status="disabled")], [_configured("projects/")], enabled="false")
        requested.assert_not_called()


@pytest.mark.unit
class TestCreateAssetSendsTheImportToTheServingQueue:
    @pytest.fixture
    def details_of(self, monkeypatch):
        """get_default_bucket_details of a database whose default registration is `row`."""
        from tests.handlers.assets.test_createAsset_conditional_put import _load
        create_asset = _load()

        def read(row):
            database_table, buckets_table = MagicMock(), MagicMock()
            database_table.get_item.return_value = {"Item": {"databaseId": "db1", "defaultBucketId": "b1"}}
            buckets_table.query.return_value = {"Items": [row]}
            monkeypatch.setattr(create_asset, "database_table", database_table)
            monkeypatch.setattr(create_asset, "buckets_table", buckets_table)
            return create_asset.get_default_bucket_details("db1")
        return create_asset, read

    RUNTIME = {"bucketId": "b1", "bucketName": "rt-bucket", "baseAssetsPrefix": "assets/", "source": "runtime",
               "status": "active", "syncCreatedQueueUrl": "https://sqs.example/stale"}

    def test_a_runtime_registration_resolves_its_queue_only_when_an_import_is_requested(self, details_of,
                                                                                        monkeypatch):
        """The details carry no queue for a run-time row (its stale one is not used either), and the shared
        run-time queue is read by the import itself, from the function's environment: no parameter is
        published for it, so no resource-name lookup is made."""
        create_asset, read = details_of
        monkeypatch.setenv("RUNTIME_BUCKET_SYNC_CREATED_QUEUE_URL", "https://sqs.example/runtime-created")
        details = read(dict(self.RUNTIME))
        assert details["syncCreatedQueueUrl"] is None and details["source"] == "runtime"
        from common import resourceNames
        with patch.object(resourceNames, "_refresh_cache", MagicMock(side_effect=AssertionError("no lookup"))):
            assert create_asset.sync_created_queue_url(details) == "https://sqs.example/runtime-created"
        assert not hasattr(create_asset, "get_resource_name")

    def test_no_resource_name_key_is_declared_for_the_queue(self):
        """Every resource-name key the backend declares is published; the queue's URL is an environment
        variable only."""
        from common import runtimeBucketEvents
        assert not hasattr(runtimeBucketEvents, "RUNTIME_CREATED_QUEUE_RESOURCE_KEY")
        assert runtimeBucketEvents.ENV_RUNTIME_CREATED_QUEUE_URL == "RUNTIME_BUCKET_SYNC_CREATED_QUEUE_URL"

    def test_control_a_configuration_registration_uses_the_queue_on_its_row(self, details_of, monkeypatch):
        _, read = details_of
        monkeypatch.setenv("RUNTIME_BUCKET_SYNC_CREATED_QUEUE_URL", "https://sqs.example/runtime-created")
        row = {"bucketId": "b1", "bucketName": "st-bucket", "baseAssetsPrefix": "/",
               "syncCreatedQueueUrl": "https://sqs.example/static-1"}
        assert read(row)["syncCreatedQueueUrl"] == "https://sqs.example/static-1"
        assert read({"bucketId": "b1", "bucketName": "st-bucket", "baseAssetsPrefix": "/"})[
            "syncCreatedQueueUrl"] is None

    def test_an_unresolved_runtime_queue_sends_no_import(self, details_of, monkeypatch):
        create_asset, read = details_of
        monkeypatch.delenv("RUNTIME_BUCKET_SYNC_CREATED_QUEUE_URL", raising=False)
        sqs = MagicMock()
        monkeypatch.setattr(create_asset, "sqs_client", sqs)
        details = read(dict(self.RUNTIME))
        assert create_asset.sync_created_queue_url(details) is None
        assert create_asset.request_existing_files_import(details, "rt-bucket", "assets/a1/", "db1", "a1",
                                                          "b1") is False
        sqs.send_message.assert_not_called()

    def test_the_import_request_goes_to_that_queue(self, details_of, monkeypatch):
        create_asset, read = details_of
        monkeypatch.setenv("RUNTIME_BUCKET_SYNC_CREATED_QUEUE_URL", "https://sqs.example/runtime-created")
        sqs = MagicMock()
        monkeypatch.setattr(create_asset, "sqs_client", sqs)
        details = read(dict(self.RUNTIME))
        assert create_asset.request_existing_files_import(details, "rt-bucket", "assets/a1/", "db1", "a1", "b1")
        assert sqs.send_message.call_args.kwargs["QueueUrl"] == "https://sqs.example/runtime-created"
