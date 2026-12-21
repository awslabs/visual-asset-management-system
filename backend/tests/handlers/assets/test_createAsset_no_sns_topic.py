# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Asset create makes no Amazon SNS topic (#1557).

Every create (the API, the web app, bucket sync) used to create one topic per asset, so a deployment with many
assets reached the account's SNS topic quota. The topic is now created on the asset's first subscription
(`subscriptionService.create_sns_subscriptions`); the asset row carries no `snsTopic` until then, which every
reader (send email, compliance notifications, permanent delete) already treats as "no subscribers".
"""

import os
from unittest.mock import MagicMock

import pytest

from tests.handlers.assets.test_createAsset_history import _load

_CREATE_ASSET_PATH = os.path.join(os.path.dirname(__file__), "..", "..", "..", "backend", "handlers", "assets",
                                  "createAsset.py")


def _create(m):
    m.asset_table = MagicMock()
    m.asset_table.get_item.return_value = {}
    m.database_table = MagicMock()
    m.database_table.get_item.return_value = {"Item": {"databaseId": "testdb1"}}
    m.validate_tags_exist = MagicMock(return_value=True)
    m.verify_all_required_tags_satisfied = MagicMock(return_value=True)
    m.get_default_bucket_details = MagicMock(return_value={
        "bucketId": "b1", "bucketName": "bucket", "baseAssetsPrefix": ""})
    m.check_s3_prefix_exists = MagicMock(return_value=False)
    m.create_prefix_folder = MagicMock()
    m.create_initial_version_record = MagicMock(return_value="0")
    m.save_asset_details = MagicMock()
    m.update_asset_count = MagicMock()
    m.write_asset_history_record = MagicMock()
    request = m.CreateAssetRequestModel(
        databaseId="testdb1", assetName="Asset One", description="test description", isDistributable=True, tags=[])
    m.create_asset(request, {"tokens": ["user1"]}, False)
    return m.save_asset_details.call_args[0][0]


@pytest.mark.unit
class TestCreateAssetMakesNoTopic:
    def test_the_saved_asset_row_carries_no_topic(self):
        saved = _create(_load())
        assert "snsTopic" not in saved
        assert saved["assetId"]

    def test_the_module_has_no_sns_client_and_no_topic_helper(self):
        """Read from the source: the loaded module copy is shared, and an attribute another suite sets on it
        would make an attribute check depend on test order."""
        source = open(_CREATE_ASSET_PATH).read()
        assert "def create_sns_topic_for_asset" not in source
        assert "create_topic(" not in source
        assert "boto3.client('sns'" not in source and 'boto3.client("sns"' not in source

    def test_a_bucket_sync_create_makes_no_topic_either(self):
        m = _load()
        m.asset_table = MagicMock()
        m.asset_table.get_item.return_value = {}
        m.database_table = MagicMock()
        m.database_table.get_item.return_value = {"Item": {"databaseId": "testdb1"}}
        m.validate_tags_exist = MagicMock(return_value=True)
        m.verify_all_required_tags_satisfied = MagicMock(return_value=True)
        m.get_default_bucket_details = MagicMock(return_value={
            "bucketId": "b1", "bucketName": "bucket", "baseAssetsPrefix": ""})
        m.check_s3_prefix_exists = MagicMock(return_value=True)
        m.assert_existing_key_not_owned = MagicMock()
        m.create_initial_version_record = MagicMock(return_value="0")
        m.save_asset_details = MagicMock()
        m.update_asset_count = MagicMock()
        m.write_asset_history_record = MagicMock()
        request = m.CreateAssetRequestModel(
            databaseId="testdb1", assetName="folder-a", assetId="folder-a", description="test description",
            isDistributable=True, tags=[])
        m.create_asset(request, {"tokens": ["SYSTEM_USER"]}, True)
        assert "snsTopic" not in m.save_asset_details.call_args[0][0]
