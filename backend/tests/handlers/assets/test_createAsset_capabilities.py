# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Asset create with `assetCapabilities`, driven only by synthetic probe capabilities.

An explicit list is validated as if every id were added, before anything is written to S3 or the tables: each
id must be available system-wide, allowed by the database record the create already read, and eligible for
the asset's bucket and location. Omitted, null and empty store `[]`.
"""

import json
from unittest.mock import MagicMock

import pytest

from tests.assetCapabilityProbes import (
    ALPHA, ALPHA_ROUTE, BETA, DELTA, EPSILON, GAMMA, install, logged_text,
)
from tests.handlers.assets.test_createAsset_history import _load

DB = "testdb1"
GOOD_BUCKET = {"bucketId": "b1", "bucketName": "bucket", "baseAssetsPrefix": "", "bucketRegion": "us-east-1",
               "isVersioningEnabled": True}
ALL = [ALPHA, BETA, GAMMA, DELTA, EPSILON]


def _request(m, capabilities=None, **extra):
    fields = dict(databaseId=DB, assetName="Asset One", description="test description", isDistributable=True,
                  tags=[], **extra)
    if capabilities is not None:
        fields["assetCapabilities"] = capabilities
    return m.CreateAssetRequestModel(**fields)


class _Enforcer:
    probes = []
    denied = set()

    def __init__(self, claims):
        pass

    def enforceAPI(self, event):
        return True

    def enforce(self, obj, action):
        return True

    def enforceAPIPath(self, path, method, audit_event=None):
        _Enforcer.probes.append((method, path, audit_event))
        return path not in _Enforcer.denied


@pytest.fixture
def wired(monkeypatch):
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    m = _load()
    ns = m.resolve_create_capabilities.__globals__
    install(monkeypatch, namespace=ns)
    _Enforcer.probes = []
    _Enforcer.denied = set()
    state = {"ns": ns, "bucket": dict(GOOD_BUCKET), "database": {"databaseId": DB, "allowedAssetCapabilities": ALL}}
    m.asset_table = MagicMock()
    m.asset_table.get_item.return_value = {}
    m.database_table = MagicMock()
    m.database_table.get_item.side_effect = lambda **kw: {"Item": state["database"]}
    m.validate_tags_exist = MagicMock(return_value=True)
    m.verify_all_required_tags_satisfied = MagicMock(return_value=True)
    m.get_default_bucket_details = MagicMock(side_effect=lambda database_id: dict(state["bucket"]))
    m.check_s3_prefix_exists = MagicMock(return_value=False)
    m.check_s3_key_exists = MagicMock(return_value=False)
    m.check_s3_folder_has_objects = MagicMock(return_value=True)
    m.assert_existing_key_not_owned = MagicMock()
    m.assert_location_unique_in_database = MagicMock()
    m.assert_derived_asset_key_not_owned = MagicMock()
    m.create_prefix_folder = MagicMock(return_value="marker-v1")
    m.s3_client = MagicMock()
    m.create_initial_version_record = MagicMock(return_value="0")
    m.save_asset_details = MagicMock()
    m.update_asset_count = MagicMock()
    m.write_asset_history_record = MagicMock()
    m.request_existing_files_import = MagicMock()
    m.index_ready = MagicMock(return_value=False)
    m.live_co_owners = MagicMock(return_value=[])
    m.log_action = MagicMock()
    m.CasbinEnforcer = _Enforcer
    m.request_to_claims = lambda event: {"tokens": ["u1"]}
    return m, state


def _nothing_written(m):
    m.create_prefix_folder.assert_not_called()
    m.create_initial_version_record.assert_not_called()
    m.save_asset_details.assert_not_called()


def _create(m, capabilities=None, **extra):
    return m.create_asset(_request(m, capabilities, **extra), {"tokens": ["u1"]}, False)


def _saved(m):
    return m.save_asset_details.call_args.args[0]


@pytest.mark.unit
class TestOutcomesRefuseBeforeAnyWrite:
    def test_an_unknown_id(self, wired):
        m, _ = wired
        with pytest.raises(m.CapabilityNotAvailableError) as caught:
            _create(m, ["unknownCap"])
        assert caught.value.error_code == "CAPABILITY_NOT_AVAILABLE"
        _nothing_written(m)

    @pytest.mark.parametrize("capability_id", [GAMMA, DELTA])
    def test_a_retired_or_unavailable_id(self, wired, capability_id):
        m, _ = wired
        with pytest.raises(m.CapabilityNotAvailableError) as caught:
            _create(m, [capability_id])
        assert caught.value.error_code == "CAPABILITY_NOT_AVAILABLE"
        _nothing_written(m)

    @pytest.mark.parametrize("database", [
        {"databaseId": DB}, {"databaseId": DB, "allowedAssetCapabilities": []},
        {"databaseId": DB, "allowedAssetCapabilities": [BETA]}])
    def test_an_id_the_database_does_not_allow(self, wired, database):
        m, state = wired
        state["database"] = database
        with pytest.raises(m.CapabilityNotAvailableError) as caught:
            _create(m, [ALPHA])
        assert caught.value.error_code == "CAPABILITY_NOT_ALLOWED_IN_DATABASE"
        assert DB not in caught.value.message
        _nothing_written(m)

    def test_an_other_region_bucket(self, wired):
        m, state = wired
        state["bucket"]["bucketRegion"] = "eu-west-1"
        with pytest.raises(m.CapabilityNotAvailableError) as caught:
            _create(m, [ALPHA])
        assert caught.value.error_code == "CAPABILITY_NOT_AVAILABLE_FOR_ASSET"
        _nothing_written(m)

    def test_an_unversioned_bucket(self, wired):
        m, state = wired
        state["bucket"]["isVersioningEnabled"] = False
        with pytest.raises(m.CapabilityNotAvailableError) as caught:
            _create(m, [BETA])
        assert caught.value.error_code == "CAPABILITY_NOT_AVAILABLE_FOR_ASSET"
        _nothing_written(m)

    def test_a_disconnected_registration_answers_the_409_not_a_capability_code(self, wired):
        m, _ = wired
        m.get_default_bucket_details = MagicMock(side_effect=m.BucketNotConnectedError("not connected"))
        with pytest.raises(m.BucketNotConnectedError):
            _create(m, ["unknownCap"])
        _nothing_written(m)


@pytest.mark.unit
class TestPassingCreate:
    def test_a_named_list_is_stored_sorted_and_returned(self, wired):
        m, _ = wired
        response = _create(m, [EPSILON, ALPHA, ALPHA][:2])
        assert _saved(m)["assetCapabilities"] == [ALPHA, EPSILON]
        assert response.assetCapabilities == [ALPHA, EPSILON]

    @pytest.mark.parametrize("capabilities", [None, []])
    def test_omitted_null_and_empty_store_an_empty_list(self, wired, capabilities):
        m, state = wired
        state["database"] = {"databaseId": DB}  # a database with no lists
        response = _create(m, capabilities)
        assert _saved(m)["assetCapabilities"] == []
        assert response.assetCapabilities == []

    def test_the_history_snapshot_carries_the_list(self, wired):
        m, _ = wired
        _create(m, [BETA])
        assert m.write_asset_history_record.call_args.args[-1]["assetCapabilities"] == [BETA]

    def test_derived_root_only_passes_on_a_derived_location_without_an_existing_key(self, wired):
        m, _ = wired
        _create(m, [BETA])
        assert _saved(m)["assetLocation"]["Key"].endswith("/")

    @pytest.mark.parametrize("existing_key", ["{asset}/", "{asset}", "/{asset}/"])
    def test_a_bucket_existing_key_equal_to_the_derived_location_passes_derived_root_only(
            self, wired, existing_key):
        m, _ = wired
        derived = m.derive_location(GOOD_BUCKET, DB, "asset-1")
        _create(m, [BETA], bucketExistingKey=existing_key.format(asset=derived.strip("/")), assetId="asset-1")
        assert _saved(m)["assetCapabilities"] == [BETA]

    def test_a_bucket_existing_key_elsewhere_is_refused_by_derived_root_only(self, wired):
        m, _ = wired
        with pytest.raises(m.CapabilityNotAvailableError) as caught:
            _create(m, [BETA], bucketExistingKey="elsewhere/folder/", assetId="asset-1")
        assert caught.value.error_code == "CAPABILITY_NOT_AVAILABLE_FOR_ASSET"
        _nothing_written(m)
        # The same key passes a capability that has no derived-root rule.
        _create(m, [EPSILON], bucketExistingKey="elsewhere/folder/", assetId="asset-1")
        assert _saved(m)["assetCapabilities"] == [EPSILON]

    def test_the_layout_of_the_registration_decides_the_derived_location(self, wired):
        m, state = wired
        state["bucket"]["assetLayout"] = "{databaseId}/{assetId}"
        derived = m.derive_location(state["bucket"], DB, "asset-1")
        assert derived.strip("/").split("/")[-2:] == [DB, "asset-1"]
        _create(m, [BETA], assetId="asset-1")
        assert _saved(m)["assetLocation"]["Key"] == derived


@pytest.mark.unit
class TestLocationChecks:
    def test_the_check_receives_the_seven_facts_for_the_prospective_key(self, wired, monkeypatch):
        m, state = wired
        recorded = []
        install(monkeypatch, location_checks={EPSILON: lambda facts: recorded.append(dict(facts)) or None},
                namespace=state["ns"])
        _create(m, [EPSILON], assetId="asset-1")
        assert len(recorded) == 1
        facts = recorded[0]
        assert set(facts) == {"location", "isStored", "isDerived", "indexReady", "coOwners",
                              "hasLocationAttributes", "pendingMove"}
        assert facts["location"] == m.derive_location(GOOD_BUCKET, DB, "asset-1")
        assert facts["isStored"] is True and facts["hasLocationAttributes"] is True
        assert facts["pendingMove"] is False and facts["isDerived"] is True
        assert facts["coOwners"] == []
        m.live_co_owners.assert_not_called()  # the index is not ready

    def test_co_owners_are_read_once_the_index_is_ready(self, wired, monkeypatch):
        m, state = wired
        recorded = []
        install(monkeypatch, location_checks={EPSILON: lambda facts: recorded.append(dict(facts)) or None},
                namespace=state["ns"])
        m.index_ready = MagicMock(return_value=True)
        m.live_co_owners = MagicMock(return_value=[MagicMock(asset_id="other")])
        _create(m, [EPSILON], assetId="asset-1")
        assert recorded[0]["coOwners"] == ["other"] and recorded[0]["indexReady"] is True

    def test_a_refusing_check_writes_nothing(self, wired, monkeypatch):
        m, state = wired
        install(monkeypatch, location_checks={EPSILON: lambda facts: "probeReason"}, namespace=state["ns"])
        with pytest.raises(m.CapabilityNotAvailableError) as caught:
            _create(m, [EPSILON])
        assert caught.value.error_code == "CAPABILITY_NOT_AVAILABLE_FOR_ASSET"
        _nothing_written(m)

    def test_no_check_registered_builds_no_facts_and_reads_no_index(self, wired):
        m, _ = wired
        _create(m, [BETA])
        m.index_ready.assert_not_called()


def _event(body):
    return {
        "requestContext": {"http": {"method": "POST", "path": "/database/x/assets"}},
        "body": json.dumps(body),
    }


BODY = {"databaseId": DB, "assetName": "Asset One", "description": "test description", "isDistributable": True}


@pytest.mark.unit
class TestHandler:
    def test_a_refusal_is_a_400_with_its_code_and_no_requested_text(self, wired):
        m, _ = wired
        response = m.lambda_handler(_event({**BODY, "assetCapabilities": ["unknownCap"]}), None)
        assert response["statusCode"] == 400
        body = json.loads(response["body"])
        assert body["code"] == "CAPABILITY_NOT_AVAILABLE"
        assert "unknownCap" not in body["message"]
        _nothing_written(m)

    def test_a_governed_id_is_probed_with_the_rendered_route_and_the_asset_id_that_is_stored(self, wired):
        m, _ = wired
        response = m.lambda_handler(_event({**BODY, "assetCapabilities": [ALPHA]}), None)
        assert response["statusCode"] == 200, response
        stored_id = _saved(m)["assetId"]
        assert [(method, path) for method, path, _ in _Enforcer.probes] == [
            ("POST", ALPHA_ROUTE.format(databaseId=DB, assetId=stored_id))]
        assert json.loads(response["body"])["assetId"] == stored_id

    def test_a_named_asset_id_is_probed_as_named(self, wired):
        m, _ = wired
        m.lambda_handler(_event({**BODY, "assetId": "asset-1", "assetCapabilities": [ALPHA]}), None)
        assert _Enforcer.probes[0][1] == ALPHA_ROUTE.format(databaseId=DB, assetId="asset-1")

    def test_a_denied_probe_is_a_403_with_nothing_written(self, wired):
        m, _ = wired
        _Enforcer.denied = {ALPHA_ROUTE.format(databaseId=DB, assetId="asset-1")}
        response = m.lambda_handler(_event({**BODY, "assetId": "asset-1", "assetCapabilities": [ALPHA]}), None)
        assert response["statusCode"] == 403
        _nothing_written(m)

    def test_a_caller_without_the_route_gets_a_400_never_a_403_for_a_refused_id(self, wired):
        """Validation answers first, so a 403 cannot tell a governed id from an unknown or retired one."""
        m, state = wired
        state["database"] = {"databaseId": DB, "allowedAssetCapabilities": [ALPHA, BETA, GAMMA, DELTA]}
        _Enforcer.denied = {ALPHA_ROUTE.format(databaseId=DB, assetId="asset-1")}
        for refused in ("unknownCap", GAMMA, DELTA, EPSILON):  # unknown, retired, unavailable, not allowed
            response = m.lambda_handler(_event({**BODY, "assetId": "asset-1", "assetCapabilities": [refused]}), None)
            assert response["statusCode"] == 400, refused
        # ineligible: ALPHA needs a same-Region bucket
        state["bucket"]["bucketRegion"] = "eu-west-1"
        response = m.lambda_handler(_event({**BODY, "assetId": "asset-1", "assetCapabilities": [ALPHA]}), None)
        assert response["statusCode"] == 400
        assert _Enforcer.probes == []
        _nothing_written(m)

    def test_a_valid_governed_id_without_the_route_is_a_403_after_validation_and_before_any_write(self, wired):
        m, _ = wired
        _Enforcer.denied = {ALPHA_ROUTE.format(databaseId=DB, assetId="asset-1")}
        response = m.lambda_handler(_event({**BODY, "assetId": "asset-1", "assetCapabilities": [ALPHA]}), None)
        assert response["statusCode"] == 403
        assert json.loads(response["body"]) == {"message": "Not Authorized"}
        assert len(_Enforcer.probes) == 1
        _nothing_written(m)
        m.s3_client.put_object.assert_not_called()

    def test_a_holder_creates_the_governed_asset(self, wired):
        m, _ = wired
        response = m.lambda_handler(_event({**BODY, "assetId": "asset-1", "assetCapabilities": [ALPHA]}), None)
        assert response["statusCode"] == 200
        assert _saved(m)["assetCapabilities"] == [ALPHA]

    def test_ids_without_a_route_and_requests_without_capabilities_are_not_probed(self, wired):
        m, _ = wired
        m.lambda_handler(_event({**BODY, "assetCapabilities": [BETA]}), None)
        m.lambda_handler(_event(BODY), None)
        assert _Enforcer.probes == []

    def test_the_audit_record_carries_the_stored_list(self, wired):
        m, _ = wired
        m.lambda_handler(_event({**BODY, "assetCapabilities": [BETA]}), None)
        assert m.log_action.call_args.kwargs["changes"]["assetCapabilities"] == [BETA]
        m.lambda_handler(_event(BODY), None)
        assert m.log_action.call_args.kwargs["changes"]["assetCapabilities"] == []

    def test_a_bad_id_shape_is_a_plain_validation_error(self, wired):
        m, _ = wired
        response = m.lambda_handler(_event({**BODY, "assetCapabilities": ["Bad"]}), None)
        assert response["statusCode"] == 400
        assert "code" not in json.loads(response["body"])
