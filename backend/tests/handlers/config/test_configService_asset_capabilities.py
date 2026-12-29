# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""`GET /secure-config` lists the asset capabilities of the registry with the system-wide `available` flag.

Driven by synthetic probe capabilities. The flag says nothing about a database or an asset; the API decides
those on each write.
"""

import json
from unittest.mock import MagicMock, patch

import pytest

from backend.backend.handlers.config import configService
from tests.assetCapabilityProbes import ALPHA, BETA, DELTA, EPSILON, GAMMA, install
from tests.handlers.config.test_configService import _make_paginator, config_event  # noqa: F401


def _get(config_event):
    client = MagicMock()
    client.get_paginator.return_value = _make_paginator([])
    enforcer = MagicMock()
    enforcer.enforceAPI.return_value = True
    with patch.object(configService, "dynamodb_client", client), \
         patch.object(configService, "CasbinEnforcer", return_value=enforcer), \
         patch.object(configService, "request_to_claims", return_value={"tokens": ["u"], "roles": []}), \
         patch.object(configService, "location_service_api_key_arn_ssm_param", None), \
         patch.object(configService, "web_deployed_url_ssm_param", None):
        return configService.lambda_handler(config_event, MagicMock())


@pytest.mark.unit
class TestSecureConfigCapabilities:
    def test_available_and_unavailable_are_listed_and_retired_is_omitted(self, config_event, monkeypatch):
        install(monkeypatch, namespace=configService.secure_config_entries.__globals__)
        response = _get(config_event)
        assert response["statusCode"] == 200
        entries = {entry["id"]: entry for entry in json.loads(response["body"])["assetCapabilities"]}
        assert set(entries) == {ALPHA, BETA, DELTA, EPSILON}
        assert GAMMA not in entries
        assert entries[ALPHA]["available"] is True and entries[DELTA]["available"] is False
        assert entries[ALPHA]["label"] == f"{ALPHA} label"
        assert entries[ALPHA]["filesConsidered"] == ["files"] and entries[ALPHA]["produces"] == ["output"]
        assert entries[ALPHA]["removalEffect"] == "Removal effect."
        # No internal fields leave the API.
        assert "governingRoute" not in entries[ALPHA] and "eligibility" not in entries[ALPHA]

    def test_a_deployment_without_the_variable_lists_every_entry_unavailable(self, config_event, monkeypatch):
        install(monkeypatch, namespace=configService.secure_config_entries.__globals__)
        monkeypatch.delenv("VAMS_AVAILABLE_ASSET_CAPABILITIES")
        entries = json.loads(_get(config_event)["body"])["assetCapabilities"]
        assert entries and not any(entry["available"] for entry in entries)

    def test_the_shipped_registry_lists_the_add_on_lane_and_the_other_fields_are_unchanged(
            self, config_event, monkeypatch):
        import common.addonAssetCapabilities as addon_lane
        monkeypatch.delenv("VAMS_AVAILABLE_ASSET_CAPABILITIES", raising=False)
        body = json.loads(_get(config_event)["body"])
        shipped = [entry["id"] for entry in addon_lane.ADDON_ASSET_CAPABILITIES]
        assert shipped  # anti-vacuous: the add-on lane holds an entry
        assert [entry["id"] for entry in body["assetCapabilities"]] == shipped
        # No variable on the function: every entry is listed and none is available (fail closed).
        assert not any(entry["available"] for entry in body["assetCapabilities"])
        assert set(body) == {"featuresEnabled", "locationServiceApiUrl", "webDeployedUrl", "runtimeBucketRegions",
                             "assetCapabilities"}
