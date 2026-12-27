# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Where createAsset looks up the run-time bucket sync queue (#1735).

An asset of a bucket registered at run time asks the shared run-time created-events queue to import the files
already at its `bucketExistingKey`. Only the createAsset API function requests that import, and only it carries
the queue (`RUNTIME_BUCKET_SYNC_CREATED_QUEUE_URL`; no resource-name parameter publishes it). Bucket sync imports
`create_asset` for the assets it creates from files written straight into the bucket, and must not look the queue
up: the lookup fails there and logged two WARNINGs for every asset it created.

The tests run the real `get_default_bucket_details` and `create_asset` on a run-time row with a resolver that
answers as the deployment's does (the environment override first, else the resolver's WARNING and a KeyError),
and show it is never asked: the queue is read from the environment only. They read what both logged.
"""

import os
from unittest.mock import MagicMock

import pytest

from tests.handlers.assets.test_createAsset_conditional_put import _load as _load_create_asset
from tests.handlers.assets.test_createAsset_existing_files_import import _create, _requests, _wire

QUEUE_ENV = "RUNTIME_BUCKET_SYNC_CREATED_QUEUE_URL"
RUNTIME_QUEUE = "https://sqs.us-east-1.amazonaws.com/111122223333/vams-t1-runtimeBucketSyncCreated"
STATIC_QUEUE = "https://sqs.us-east-1.amazonaws.com/111122223333/vams-t1-bucketSyncCreated--0"
RUNTIME_ROW = {"bucketId": "b1", "bucketName": "rt-bucket", "baseAssetsPrefix": "assets/", "source": "runtime",
               "status": "active", "assetLayout": "{assetId}"}
STATIC_ROW = {"bucketId": "b1", "bucketName": "st-bucket", "baseAssetsPrefix": "/", "assetLayout": "{assetId}",
              "syncCreatedQueueUrl": STATIC_QUEUE}
RUNTIME_QUEUE_KEY = "sqsQueues/runtimeBucketSyncCreated"


class _Resolver:
    """Answers like common.resourceNames.get_resource_name in a deployment that publishes no parameter for the
    key: an environment override first; else the WARNING the resolver logs, then a KeyError."""

    def __init__(self):
        self.asked = []
        self.warnings = []

    def __call__(self, key):
        self.asked.append(key.param_key)
        for name in key.env_var_names:
            if os.environ.get(name):
                return os.environ[name]
        self.warnings.append(f"Resource name parameter not published under the deployment prefix: {key.param_key}")
        raise KeyError(f"Resource name parameter not found in SSM: {key.param_key}")


@pytest.fixture
def world(monkeypatch):
    """The real createAsset module, its tables answering `row` as the database's default registration."""

    def build(row, queue_env=None):
        m = _load_create_asset(fresh=True)
        real_details = m.get_default_bucket_details
        _wire(m)
        m.get_default_bucket_details = real_details
        m.database_table.get_item.return_value = {"Item": {"databaseId": "testdb1", "defaultBucketId": "b1"}}
        m.buckets_table = MagicMock()
        m.buckets_table.query.return_value = {"Items": [dict(row)]}
        resolver = _Resolver()
        m.get_resource_name = resolver
        monkeypatch.delenv(QUEUE_ENV, raising=False)
        if queue_env:
            monkeypatch.setenv(QUEUE_ENV, queue_env)
        return m, resolver

    return build


def _warnings(m):
    return [call.args[0] for call in m.logger.warning.call_args_list]


@pytest.mark.unit
class TestBucketSyncCreatesWithoutTheQueue:
    def test_an_auto_create_on_a_runtime_registration_logs_no_warning(self, world):
        """As in the bucket sync function: no queue in the environment, none published."""
        m, resolver = world(RUNTIME_ROW)
        response = _create(m, external=True, asset_id="newfolder")
        assert response.assetId == "newfolder"
        m.asset_table.put_item.assert_called_once()
        assert _warnings(m) == []
        assert resolver.warnings == []
        assert RUNTIME_QUEUE_KEY not in resolver.asked
        m.sqs_client.send_message.assert_not_called()

    def test_the_details_of_a_runtime_registration_look_nothing_up(self, world):
        m, resolver = world(dict(RUNTIME_ROW, syncCreatedQueueUrl="https://sqs.example/stale"))
        details = m.get_default_bucket_details("testdb1")
        assert resolver.asked == []
        assert details["syncCreatedQueueUrl"] is None and details["source"] == "runtime"
        assert (details["bucketName"], details["baseAssetsPrefix"]) == ("rt-bucket", "assets/")

    def test_control_an_auto_create_on_a_configuration_registration_logs_no_warning(self, world):
        m, resolver = world(STATIC_ROW)
        _create(m, external=True, asset_id="newfolder")
        assert _warnings(m) == [] and resolver.asked == []
        m.sqs_client.send_message.assert_not_called()


@pytest.mark.unit
class TestTheImportStillGetsTheQueue:
    def test_control_an_existing_key_on_a_runtime_registration_imports_through_the_runtime_queue(self, world):
        """The createAsset API function: the queue in its environment, the stored stale one never used."""
        m, resolver = world(dict(RUNTIME_ROW, syncCreatedQueueUrl="https://sqs.example/stale"),
                            queue_env=RUNTIME_QUEUE)
        _create(m, "assets/synced/")
        assert _requests(m) == [(RUNTIME_QUEUE, {"vamsImportRequest": {
            "bucket": "rt-bucket", "location": "assets/synced/", "start": True,
            "owner": {"databaseId": "testdb1", "assetId": "asset-1", "bucketId": "b1"}}})]
        # Read from the environment: no resource-name lookup.
        assert resolver.asked == [] and resolver.warnings == []
        assert _warnings(m) == []

    def test_control_an_unresolved_runtime_queue_is_logged_where_the_import_needs_it(self, world):
        m, resolver = world(RUNTIME_ROW)
        response = _create(m, "assets/synced/")
        assert response.assetId == "asset-1"
        m.sqs_client.send_message.assert_not_called()
        assert resolver.asked == [] and resolver.warnings == []
        warnings = _warnings(m)
        assert "The run-time bucket sync queue is not set on this function; no import is requested" in warnings
        assert any("names no bucket-sync queue" in warning for warning in warnings)

    def test_control_an_existing_key_on_a_configuration_registration_imports_through_its_own_queue(self, world):
        m, resolver = world(STATIC_ROW, queue_env=RUNTIME_QUEUE)
        _create(m, "projects/synced/")
        assert [url for url, _body in _requests(m)] == [STATIC_QUEUE]
        assert resolver.asked == []
