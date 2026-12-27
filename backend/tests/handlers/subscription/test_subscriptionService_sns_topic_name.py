# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Subscription recreate path must use the shared collision-safe topic name."""

import hashlib
import importlib.util
import os
import sys
import types
from unittest.mock import MagicMock, patch

import pytest

# Keep real common/models packages available before root conftest stubs handlers.
from backend.backend.handlers.subscription import subscriptionService as _seed

PACKAGE = "backend.backend.handlers.subscription"
HANDLER_PATH = os.path.join(
    os.path.dirname(os.path.abspath(_seed.__file__)), "subscriptionService.py")


MARKER = "/vams-core-us-east-1/resourceNames"


def _digest(database_id: str, asset_id: str) -> str:
    material = "|".join(f"{len(p.encode('utf-8'))}:{p}" for p in (MARKER, database_id, asset_id))
    return hashlib.sha256(material.encode('utf-8')).hexdigest()[:20]


def _load_subscription_service():
    """Load a fresh subscriptionService with auth/authz stubbed, SNS mockable."""
    stub_names = ("handlers.auth", "handlers.authz")
    saved = {name: sys.modules.get(name) for name in stub_names}

    auth_stub = types.ModuleType("handlers.auth")
    auth_stub.request_to_claims = MagicMock()
    sys.modules["handlers.auth"] = auth_stub

    authz_stub = types.ModuleType("handlers.authz")
    authz_stub.CasbinEnforcer = MagicMock()
    sys.modules["handlers.authz"] = authz_stub

    module_name = f"{PACKAGE}._sns_topic_probe"
    env = {
        "SUBSCRIPTIONS_STORAGE_TABLE_NAME": "test-subscription-table",
        "ASSET_STORAGE_TABLE_NAME": "test-asset-table",
        "USER_STORAGE_TABLE_NAME": "test-user-table",
        "AWS_REGION": "us-east-1",
        "VAMS_RESOURCE_PARAM_PREFIX": MARKER,
    }

    try:
        with patch.dict(os.environ, env), patch("boto3.client", return_value=MagicMock()), patch(
                "boto3.resource", return_value=MagicMock()):
            spec = importlib.util.spec_from_file_location(module_name, HANDLER_PATH)
            module = importlib.util.module_from_spec(spec)
            sys.modules[module_name] = module
            spec.loader.exec_module(module)
            return module
    finally:
        sys.modules.pop(module_name, None)
        for name, previous in saved.items():
            if previous is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = previous


@pytest.mark.unit
class TestSubscriptionCreateSnsTopicUsesSharedHelper:
    def test_dotted_asset_id_uses_collision_safe_name(self):
        m = _load_subscription_service()
        client = MagicMock()
        client.create_topic.return_value = {"TopicArn": "arn:sns:t"}
        m.sns_client = client
        asset_id = "x-r.1"

        with patch.dict(os.environ, {"VAMS_RESOURCE_PARAM_PREFIX": MARKER}):
            arn = m.create_sns_topic(asset_id, "testdb1")

        assert arn == "arn:sns:t"
        client.create_topic.assert_called_once_with(
            Name=f"AssetTopictestdb1-x-r-1-{_digest('testdb1', asset_id)}")

    def test_colliding_ids_get_distinct_names(self):
        m = _load_subscription_service()
        client = MagicMock()
        client.create_topic.return_value = {"TopicArn": "arn:sns:t"}
        m.sns_client = client

        with patch.dict(os.environ, {"VAMS_RESOURCE_PARAM_PREFIX": MARKER}):
            for asset_id in ("a.b", "a-b", "a b"):
                m.create_sns_topic(asset_id, "testdb1")

        names = [call.kwargs["Name"] for call in client.create_topic.call_args_list]
        assert names == [f"AssetTopictestdb1-a-b-{_digest('testdb1', a)}" for a in ("a.b", "a-b", "a b")]
        assert len(set(names)) == 3

    def test_a_new_topic_is_tagged_with_its_creator_and_stack(self):
        # The topic is not a stack resource; the tags let an administrator find it after the stack
        # and its tables are deleted.
        m = _load_subscription_service()
        client = MagicMock()
        client.create_topic.return_value = {"TopicArn": "arn:sns:t"}
        m.sns_client = client
        m.vams_stack_name = "vams-core-example-us-east-1"

        with patch.dict(os.environ, {"VAMS_RESOURCE_PARAM_PREFIX": MARKER}):
            m.create_sns_topic("a1", "testdb1")

        client.tag_resource.assert_called_once_with(ResourceArn="arn:sns:t", Tags=[
            {"Key": "VAMS:createdBy", "Value": "VAMS asset subscription"},
            {"Key": "VAMS:stack", "Value": "vams-core-example-us-east-1"},
        ])

    def test_a_refused_tag_leaves_the_topic(self):
        # A custom role without sns:TagResource, a tag policy or two first subscriptions tagging at
        # once must not fail the subscription.
        m = _load_subscription_service()
        client = MagicMock()
        client.create_topic.return_value = {"TopicArn": "arn:sns:t"}
        client.tag_resource.side_effect = RuntimeError("AuthorizationError")
        m.sns_client = client
        m.vams_stack_name = ""

        with patch.dict(os.environ, {"VAMS_RESOURCE_PARAM_PREFIX": MARKER}):
            assert m.create_sns_topic("a1", "testdb1") == "arn:sns:t"

        assert client.tag_resource.call_args.kwargs["Tags"] == [
            {"Key": "VAMS:createdBy", "Value": "VAMS asset subscription"}]

    def test_same_asset_id_in_two_databases_gets_distinct_names(self):
        m = _load_subscription_service()
        client = MagicMock()
        client.create_topic.return_value = {"TopicArn": "arn:sns:t"}
        m.sns_client = client

        with patch.dict(os.environ, {"VAMS_RESOURCE_PARAM_PREFIX": MARKER}):
            m.create_sns_topic("d-x", "abc")
            m.create_sns_topic("x", "abc-d")

        names = [call.kwargs["Name"] for call in client.create_topic.call_args_list]
        assert len(set(names)) == 2
