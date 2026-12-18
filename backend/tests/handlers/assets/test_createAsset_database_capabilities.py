# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Asset create against the database's allowed and default capability lists (spec 17.19 item 5), driven
only by synthetic probe capabilities.

Omitted or null `assetCapabilities`: the database's defaults that are still available, allowed and eligible,
the rest left off and never rejected. `[]`: none. A list: each id must be allowed by the database.
"""

import pytest

from tests.assetCapabilityProbes import ALPHA, BETA, DELTA, EPSILON, GAMMA, logged_text
from tests.handlers.assets.test_createAsset_capabilities import (  # noqa: F401  (wired is a fixture)
    DB, _create, _nothing_written, _saved, wired,
)

THIRD = "probeThird"


def _database(allowed, default):
    return {"databaseId": DB, "allowedAssetCapabilities": allowed, "defaultAssetCapabilities": default}


@pytest.mark.unit
class TestTriState:
    def test_omitted_and_null_store_the_database_defaults(self, wired):
        m, state = wired
        state["database"] = _database([ALPHA, BETA], [ALPHA, BETA])
        _create(m, None)
        assert _saved(m)["assetCapabilities"] == [ALPHA, BETA]

    def test_null_in_the_request_model_is_the_same_as_omitted(self, wired):
        m, state = wired
        state["database"] = _database([ALPHA], [ALPHA])
        request = m.CreateAssetRequestModel(databaseId=DB, assetName="Asset One", description="test description",
                                            isDistributable=True, tags=[], assetCapabilities=None)
        m.create_asset(request, {"tokens": ["u1"]}, False)
        assert _saved(m)["assetCapabilities"] == [ALPHA]

    def test_an_empty_list_is_none(self, wired):
        m, state = wired
        state["database"] = _database([ALPHA, BETA], [ALPHA, BETA])
        _create(m, [])
        assert _saved(m)["assetCapabilities"] == []

    def test_a_named_list_replaces_the_defaults(self, wired):
        m, state = wired
        state["database"] = _database([ALPHA, BETA], [ALPHA])
        _create(m, [BETA])
        assert _saved(m)["assetCapabilities"] == [BETA]

    def test_a_database_without_the_lists_gives_no_default_and_refuses_every_named_id(self, wired):
        m, state = wired
        state["database"] = {"databaseId": DB}
        _create(m, None)
        assert _saved(m)["assetCapabilities"] == []
        for written in (m.save_asset_details, m.create_prefix_folder, m.create_initial_version_record):
            written.reset_mock()
        with pytest.raises(m.CapabilityNotAvailableError) as caught:
            _create(m, [ALPHA])
        assert caught.value.error_code == "CAPABILITY_NOT_ALLOWED_IN_DATABASE"
        _nothing_written(m)


@pytest.mark.unit
class TestDefaultsAreLeftOffNeverRejected:
    def test_unavailable_and_retired_defaults_are_left_off(self, wired):
        m, state = wired
        state["database"] = _database([ALPHA, GAMMA, DELTA], [ALPHA, GAMMA, DELTA])
        _create(m, None)
        assert _saved(m)["assetCapabilities"] == [ALPHA]

    def test_a_default_the_asset_is_not_eligible_for_is_left_off(self, wired):
        m, state = wired
        state["bucket"]["bucketRegion"] = "eu-west-1"  # probeAlpha needs a same-Region bucket
        state["database"] = _database([ALPHA, BETA], [ALPHA, BETA])
        _create(m, None)
        assert _saved(m)["assetCapabilities"] == [BETA]

    def test_a_default_outside_the_allowed_list_is_left_off(self, wired):
        m, state = wired
        state["database"] = _database([BETA], [ALPHA, BETA])
        _create(m, None)
        assert _saved(m)["assetCapabilities"] == [BETA]

    def test_a_default_whose_location_check_returns_a_reason_is_left_off(self, wired, monkeypatch):
        m, state = wired
        monkeypatch.setitem(m.resolve_create_capabilities.__globals__, "ADDON_ASSET_CAPABILITY_LOCATION_CHECKS",
                            {EPSILON: lambda facts: "not here"})
        state["database"] = _database([ALPHA, EPSILON], [ALPHA, EPSILON])
        _create(m, None)
        assert _saved(m)["assetCapabilities"] == [ALPHA]

    def test_a_default_the_derived_root_rule_refuses_is_left_off(self, wired):
        m, state = wired
        state["database"] = _database([ALPHA, BETA], [ALPHA, BETA])
        _create(m, None, bucketExistingKey="elsewhere/")  # probeBeta needs the derived root
        assert _saved(m)["assetCapabilities"] == [ALPHA]

    def test_the_same_refusal_of_a_named_id_is_a_400(self, wired):
        m, state = wired
        state["database"] = _database([ALPHA, BETA], [ALPHA, BETA])
        with pytest.raises(m.CapabilityNotAvailableError) as caught:
            _create(m, [BETA], bucketExistingKey="elsewhere/")
        assert caught.value.error_code == "CAPABILITY_NOT_AVAILABLE_FOR_ASSET"
        _nothing_written(m)

    def test_defaults_are_not_probed_against_a_governing_route(self, wired):
        m, state = wired
        state["database"] = _database([ALPHA], [ALPHA])
        from tests.handlers.assets.test_createAsset_capabilities import _Enforcer
        event = {"requestContext": {"http": {"method": "POST", "path": "/assets"}},
                 "body": '{"databaseId": "%s", "assetName": "Asset One", "description": "test description",'
                         ' "isDistributable": true, "tags": []}' % DB}
        m.lambda_handler(event, None)
        assert _Enforcer.probes == []
        assert _saved(m)["assetCapabilities"] == [ALPHA]


@pytest.mark.unit
class TestNamedIdsMustBeAllowed:
    def test_an_id_outside_the_allowed_list_is_refused_with_its_code_and_message(self, wired):
        m, state = wired
        state["database"] = _database([ALPHA, BETA], [])
        with pytest.raises(m.CapabilityNotAvailableError) as caught:
            _create(m, [EPSILON])
        assert caught.value.error_code == "CAPABILITY_NOT_ALLOWED_IN_DATABASE"
        assert caught.value.message == f"Capability {EPSILON} is not allowed in this database."
        assert DB not in caught.value.message
        _nothing_written(m)

    def test_the_database_id_reaches_only_the_log(self, wired):
        m, state = wired
        state["database"] = _database([ALPHA], [])
        logger = m.resolve_create_capabilities.__globals__["logger"]
        with pytest.raises(m.CapabilityNotAvailableError):
            _create(m, [EPSILON])
        assert DB in logged_text(logger)

    def test_an_id_no_probe_defines_is_the_generic_unavailable_answer(self, wired):
        m, state = wired
        state["database"] = _database([ALPHA, "unknownCap"], [])
        with pytest.raises(m.CapabilityNotAvailableError) as caught:
            _create(m, ["unknownCap"])
        assert caught.value.error_code == "CAPABILITY_NOT_AVAILABLE"
        assert "unknownCap" not in caught.value.message
        _nothing_written(m)

    def test_a_named_id_is_checked_and_defaults_are_not_probed_for_it(self, wired):
        m, state = wired
        state["database"] = _database([ALPHA, BETA], [BETA])
        _create(m, [ALPHA])
        assert _saved(m)["assetCapabilities"] == [ALPHA]


@pytest.mark.unit
class TestInProcessCreates:
    def test_an_in_process_create_as_bucket_sync_calls_it_gets_the_defaults(self, wired):
        m, state = wired
        state["database"] = _database([ALPHA, BETA], [BETA])
        request = m.CreateAssetRequestModel(databaseId=DB, assetName="Asset One", description="test description",
                                            isDistributable=True, tags=[])
        m.create_asset(request, {"tokens": ["SYSTEM_USER"]}, True)
        assert _saved(m)["assetCapabilities"] == [BETA]
