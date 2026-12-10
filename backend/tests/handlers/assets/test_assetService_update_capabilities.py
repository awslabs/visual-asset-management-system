# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Asset update with `assetCapabilities`, driven only by synthetic probe capabilities.

Only ids the edit ADDS are checked: available system-wide, allowed by the asset's database, eligible for the
asset. Each id added or removed whose capability names a governing route also needs that route allowed.
"""

import json
from unittest.mock import MagicMock, patch

import pytest

from tests.assetCapabilityProbes import (
    ALPHA, ALPHA_ROUTE, BETA, DELTA, EPSILON, GAMMA, install, probe_registry,
)
from tests.handlers.assets.test_assetService_tag_mutation_authz import _tag_existence_validation_stubbed
from tests.handlers.assets.test_assetService_update_tag_scope import (
    _existing_asset,
    _load_asset_service,
    _written_attributes,
)

_DB = "db-a"
_ASSET = "asset-1"
GOOD_BUCKET = {"bucketName": "bucket-1", "baseAssetsPrefix": "", "bucketRegion": "us-east-1",
               "isVersioningEnabled": True}


class _Enforcer:
    """Allows every object check; records and answers each governing-route probe."""

    probes = []
    denied_paths = set()

    def __init__(self, claims_and_roles):
        pass

    def enforce(self, obj, action):
        return True

    def enforceAPI(self, event):
        return True

    def enforceAPIPath(self, path, method, audit_event=None):
        _Enforcer.probes.append((method, path, audit_event))
        return path not in _Enforcer.denied_paths


@pytest.fixture
def wired(monkeypatch):
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    m = _load_asset_service()
    ns = m.validate_added_capabilities.__globals__
    install(monkeypatch, namespace=ns)
    _Enforcer.probes = []
    _Enforcer.denied_paths = set()
    asset = _existing_asset(_DB)
    state = {"ns": ns, "asset": asset, "bucket": dict(GOOD_BUCKET), "database": {
        "databaseId": _DB, "allowedAssetCapabilities": [ALPHA, BETA, GAMMA, DELTA, EPSILON]}}
    m.get_asset_details = MagicMock(side_effect=lambda *a, **kw: dict(state["asset"]))
    m.get_asset_bucket_details = MagicMock(side_effect=lambda a, **kw: dict(state["bucket"]))
    m.asset_table = MagicMock()
    m.db_table = MagicMock()
    m.db_table.get_item.side_effect = lambda **kw: {"Item": state["database"]} if state["database"] else {}
    m.write_asset_history_record = MagicMock()
    m.send_subscription_email = MagicMock()
    m.log_action = MagicMock()
    m.index_ready = MagicMock(return_value=False)
    m.live_co_owners = MagicMock(return_value=[])
    with patch.object(m, "CasbinEnforcer", _Enforcer):
        yield m, state


def _update(m, body, event=None):
    from botocore.exceptions import ClientError  # noqa: F401  (kept for parity with sibling tests)
    with _tag_existence_validation_stubbed():
        return m.update_asset(_DB, _ASSET, body, {"tokens": ["u1"]}, event=event or {"requestContext": {}})


def _refused(m, body):
    with pytest.raises(Exception) as caught:
        _update(m, body)
    return caught.value


@pytest.mark.unit
class TestStoredIdsSurvive:
    def test_a_description_only_save_leaves_the_list_alone(self, wired):
        m, state = wired
        state["asset"]["assetCapabilities"] = [GAMMA, "goneCap"]
        _update(m, {"description": "a new description"})
        assert "assetCapabilities" not in _written_attributes(m.asset_table)

    def test_sending_unavailable_stored_ids_back_unchanged_is_accepted_and_reads_no_database(self, wired):
        m, state = wired
        state["asset"]["assetCapabilities"] = [DELTA, GAMMA, "goneCap"]
        state["database"] = None
        _update(m, {"assetCapabilities": ["goneCap", GAMMA, DELTA], "description": "new text here"})
        assert _written_attributes(m.asset_table)["assetCapabilities"] == ["goneCap", DELTA, GAMMA]
        m.db_table.get_item.assert_not_called()
        m.get_asset_bucket_details.assert_not_called()

    def test_a_stored_id_the_registry_dropped_can_be_removed_without_a_probe(self, wired):
        m, state = wired
        state["asset"]["assetCapabilities"] = ["goneCap", BETA]
        _update(m, {"assetCapabilities": [BETA]})
        assert _written_attributes(m.asset_table)["assetCapabilities"] == [BETA]
        assert _Enforcer.probes == []

    def test_null_leaves_the_list_and_empty_clears_it(self, wired):
        m, state = wired
        state["asset"]["assetCapabilities"] = [BETA]
        _update(m, {"description": "new text here"})
        assert "assetCapabilities" not in _written_attributes(m.asset_table)
        _update(m, {"assetCapabilities": []})
        assert _written_attributes(m.asset_table)["assetCapabilities"] == []


@pytest.mark.unit
class TestAddedIdsAreChecked:
    def test_an_id_that_passes_every_side_is_written_sorted_and_deduped(self, wired):
        m, _ = wired
        _update(m, {"assetCapabilities": [EPSILON, BETA, BETA]})
        assert _written_attributes(m.asset_table)["assetCapabilities"] == [BETA, EPSILON]
        assert m.asset_table.update_item.called

    def test_an_unknown_id_is_refused_and_nothing_is_written(self, wired):
        m, _ = wired
        error = _refused(m, {"assetCapabilities": ["unknownCap"]})
        assert error.error_code == "CAPABILITY_NOT_AVAILABLE"
        m.asset_table.update_item.assert_not_called()

    @pytest.mark.parametrize("capability_id", [GAMMA, DELTA])
    def test_a_retired_or_unavailable_id_is_refused(self, wired, capability_id):
        m, _ = wired
        assert _refused(m, {"assetCapabilities": [capability_id]}).error_code == "CAPABILITY_NOT_AVAILABLE"
        m.asset_table.update_item.assert_not_called()

    @pytest.mark.parametrize("allowed", [[], None, [BETA]])
    def test_an_id_the_database_does_not_allow_is_refused(self, wired, allowed):
        m, state = wired
        state["database"] = {"databaseId": _DB, **({} if allowed is None else {"allowedAssetCapabilities": allowed})}
        assert _refused(m, {"assetCapabilities": [EPSILON]}).error_code == "CAPABILITY_NOT_ALLOWED_IN_DATABASE"
        m.asset_table.update_item.assert_not_called()

    def test_a_missing_database_record_allows_nothing(self, wired):
        m, state = wired
        state["database"] = None
        assert _refused(m, {"assetCapabilities": [EPSILON]}).error_code == "CAPABILITY_NOT_ALLOWED_IN_DATABASE"

    def test_the_database_is_read_only_when_the_request_adds_an_id(self, wired):
        m, state = wired
        state["asset"]["assetCapabilities"] = [BETA]
        _update(m, {"assetCapabilities": []})
        m.db_table.get_item.assert_not_called()
        _update(m, {"assetCapabilities": [BETA]})
        m.db_table.get_item.assert_not_called()
        _update(m, {"assetCapabilities": [BETA, EPSILON]})
        assert m.db_table.get_item.called

    def test_an_other_region_bucket_is_refused_for_the_asset(self, wired):
        m, state = wired
        state["bucket"]["bucketRegion"] = "eu-west-1"
        assert _refused(m, {"assetCapabilities": [ALPHA]}).error_code == "CAPABILITY_NOT_AVAILABLE_FOR_ASSET"
        m.asset_table.update_item.assert_not_called()

    def test_an_unversioned_bucket_is_refused_for_the_asset(self, wired):
        m, state = wired
        state["bucket"]["isVersioningEnabled"] = False
        assert _refused(m, {"assetCapabilities": [BETA]}).error_code == "CAPABILITY_NOT_AVAILABLE_FOR_ASSET"

    def test_derived_root_only_follows_the_stored_location(self, wired):
        m, state = wired
        state["asset"]["assetLocation"] = {"Key": "elsewhere/"}
        assert _refused(m, {"assetCapabilities": [BETA]}).error_code == "CAPABILITY_NOT_AVAILABLE_FOR_ASSET"
        state["asset"]["assetLocation"] = {"Key": "/asset-1/"}  # leading slashes are normalized
        _update(m, {"assetCapabilities": [BETA]})
        state["asset"]["assetLocation"] = {}
        assert _refused(m, {"assetCapabilities": [BETA]}).error_code == "CAPABILITY_NOT_AVAILABLE_FOR_ASSET"

    def test_a_disconnected_registration_is_the_409_before_any_capability_answer(self, wired):
        m, _ = wired
        m.get_asset_bucket_details = MagicMock(side_effect=m.BucketNotConnectedError("not connected"))
        with pytest.raises(m.BucketNotConnectedError):
            _update(m, {"assetCapabilities": ["unknownCap"]})
        m.asset_table.update_item.assert_not_called()

    @pytest.mark.parametrize("row_value,expected", [(True, True), (False, False), (None, False), ("true", False)])
    def test_bucket_details_carry_versioning_fail_closed_and_the_layout(self, wired, row_value, expected):
        m, _ = wired
        row = {"bucketId": "b1", "bucketName": "bucket-1", "baseAssetsPrefix": "assets/"}
        if row_value is not None:
            row["isVersioningEnabled"] = row_value
        m.buckets_table = MagicMock()
        m.buckets_table.query.return_value = {"Items": [row]}
        details = m.get_default_bucket_details("b1")
        assert details["isVersioningEnabled"] is expected
        assert "assetLayout" in details


@pytest.mark.unit
class TestLocationFacts:
    def test_a_registered_check_receives_the_seven_facts(self, wired, monkeypatch):
        m, state = wired
        recorded = []
        install(monkeypatch, location_checks={EPSILON: lambda facts: recorded.append(dict(facts)) or None},
                namespace=state["ns"])
        state["asset"]["assetLocation"] = {"Key": "/asset-1/"}
        m.index_ready = MagicMock(return_value=True)
        m.live_co_owners = MagicMock(return_value=[MagicMock(asset_id="other")])
        _update(m, {"assetCapabilities": [EPSILON]})
        assert len(recorded) == 1
        assert set(recorded[0]) == {"location", "isStored", "isDerived", "indexReady", "coOwners",
                                    "hasLocationAttributes", "pendingMove"}
        assert recorded[0]["location"] == "asset-1/" and recorded[0]["isStored"] is True
        assert recorded[0]["isDerived"] is True and recorded[0]["coOwners"] == ["other"]
        assert recorded[0]["indexReady"] is True

    def test_a_check_that_refuses_is_the_for_asset_code(self, wired, monkeypatch):
        m, state = wired
        install(monkeypatch, location_checks={EPSILON: lambda facts: "probeReason"}, namespace=state["ns"])
        assert _refused(m, {"assetCapabilities": [EPSILON]}).error_code == "CAPABILITY_NOT_AVAILABLE_FOR_ASSET"

    def test_no_id_with_a_check_builds_no_facts_and_reads_no_index(self, wired):
        m, _ = wired
        _update(m, {"assetCapabilities": [BETA]})
        m.index_ready.assert_not_called()
        m.live_co_owners.assert_not_called()


@pytest.mark.unit
class TestGoverningRouteProbe:
    def test_adding_a_governed_id_probes_the_rendered_route_with_the_event(self, wired):
        m, _ = wired
        event = {"requestContext": {"requestId": "r1"}}
        _update(m, {"assetCapabilities": [ALPHA]}, event=event)
        assert _Enforcer.probes == [("POST", ALPHA_ROUTE.format(databaseId=_DB, assetId=_ASSET), event)]

    def test_removing_a_governed_id_is_probed_too(self, wired):
        m, state = wired
        state["asset"]["assetCapabilities"] = [ALPHA]
        _update(m, {"assetCapabilities": []})
        assert len(_Enforcer.probes) == 1

    def test_a_denied_probe_is_a_403_before_any_write(self, wired):
        m, state = wired
        state["asset"]["assetCapabilities"] = [ALPHA]
        _Enforcer.denied_paths = {ALPHA_ROUTE.format(databaseId=_DB, assetId=_ASSET)}
        with pytest.raises(m.AuthorizationDenied):
            _update(m, {"assetCapabilities": [EPSILON]})
        m.asset_table.update_item.assert_not_called()

    def test_a_denied_valid_governed_add_is_a_403_with_nothing_written(self, wired):
        m, _ = wired
        _Enforcer.denied_paths = {ALPHA_ROUTE.format(databaseId=_DB, assetId=_ASSET)}
        with pytest.raises(m.AuthorizationDenied):
            _update(m, {"assetCapabilities": [ALPHA]})
        m.asset_table.update_item.assert_not_called()

    def test_a_denied_removal_of_a_governed_id_is_a_403_with_nothing_written(self, wired):
        m, state = wired
        state["asset"]["assetCapabilities"] = [ALPHA]
        _Enforcer.denied_paths = {ALPHA_ROUTE.format(databaseId=_DB, assetId=_ASSET)}
        with pytest.raises(m.AuthorizationDenied):
            _update(m, {"assetCapabilities": []})
        m.asset_table.update_item.assert_not_called()

    def test_a_caller_without_the_route_gets_the_400_for_an_id_that_is_refused(self, wired):
        """Validation answers first, so the 403 cannot tell a retired or unknown id from a governed one."""
        m, state = wired
        state["database"] = {"databaseId": _DB, "allowedAssetCapabilities": [ALPHA, BETA, GAMMA, DELTA]}
        _Enforcer.denied_paths = {ALPHA_ROUTE.format(databaseId=_DB, assetId=_ASSET)}
        for refused in ("unknownCap", GAMMA, DELTA, EPSILON):  # unknown, retired, unavailable, not allowed
            with pytest.raises(m.CapabilityNotAvailableError):
                _update(m, {"assetCapabilities": [refused]})
        # an ineligible governed id: ALPHA needs a same-Region bucket
        state["bucket"]["bucketRegion"] = "eu-west-1"
        with pytest.raises(m.CapabilityNotAvailableError):
            _update(m, {"assetCapabilities": [ALPHA]})
        assert _Enforcer.probes == []
        m.asset_table.update_item.assert_not_called()

    def test_a_valid_added_id_alongside_a_refused_one_is_still_a_400(self, wired):
        m, _ = wired
        _Enforcer.denied_paths = {ALPHA_ROUTE.format(databaseId=_DB, assetId=_ASSET)}
        with pytest.raises(m.CapabilityNotAvailableError):
            _update(m, {"assetCapabilities": [ALPHA, "unknownCap"]})

    def test_a_holder_adds_and_removes(self, wired):
        m, state = wired
        _update(m, {"assetCapabilities": [ALPHA]})
        assert _written_attributes(m.asset_table)["assetCapabilities"] == [ALPHA]
        state["asset"]["assetCapabilities"] = [ALPHA]
        _update(m, {"assetCapabilities": []})
        assert _written_attributes(m.asset_table)["assetCapabilities"] == []

    def test_removing_an_id_that_is_not_on_the_asset_is_a_no_op_without_a_probe(self, wired):
        m, state = wired
        state["asset"]["assetCapabilities"] = [BETA]
        _Enforcer.denied_paths = {ALPHA_ROUTE.format(databaseId=_DB, assetId=_ASSET)}
        _update(m, {"assetCapabilities": [BETA]})
        assert _Enforcer.probes == []

    def test_an_id_without_a_route_needs_no_probe(self, wired):
        m, _ = wired
        _update(m, {"assetCapabilities": [BETA]})
        assert _Enforcer.probes == []


@pytest.mark.unit
class TestRecordHistoryAndAudit:
    def test_a_capability_only_edit_writes_no_change_stamp(self, wired):
        m, _ = wired
        _update(m, {"assetCapabilities": [BETA]})
        kwargs = m.asset_table.update_item.call_args.kwargs
        names = set(kwargs["ExpressionAttributeNames"].values())
        assert "assetCapabilities" in names and "lastChangeSource" not in names

    def test_the_same_call_with_a_description_stamps_the_change(self, wired):
        m, _ = wired
        _update(m, {"assetCapabilities": [BETA], "description": "a new description"})
        names = set(m.asset_table.update_item.call_args.kwargs["ExpressionAttributeNames"].values())
        assert "lastChangeSource" in names

    def test_the_audit_record_has_the_new_and_the_previous_list(self, wired):
        m, state = wired
        state["asset"]["assetCapabilities"] = [BETA]
        _update(m, {"assetCapabilities": [BETA, EPSILON]})
        kwargs = m.log_action.call_args.kwargs
        assert kwargs["changes"]["assetCapabilities"] == [BETA, EPSILON]
        assert kwargs["previous"]["assetCapabilities"] == [BETA]

    def test_the_history_snapshot_carries_the_new_list(self, wired):
        m, _ = wired
        _update(m, {"assetCapabilities": [BETA]})
        assert m.build_asset_snapshot is not None
        snapshot = m.write_asset_history_record.call_args.args[-1]
        assert snapshot["assetCapabilities"] == [BETA]


@pytest.mark.unit
class TestPutHandlerMapping:
    def test_a_refusal_keeps_its_code_through_the_put_handler(self, wired):
        m, _ = wired
        event = {
            "requestContext": {"http": {"method": "PUT", "path": f"/database/{_DB}/assets/{_ASSET}"}},
            "pathParameters": {"databaseId": _DB, "assetId": _ASSET},
            "body": json.dumps({"assetCapabilities": ["unknownCap"]}),
        }
        m.claims_and_roles = {"tokens": ["u1"]}
        with _tag_existence_validation_stubbed():
            response = m.handle_put_request(event)
        assert response["statusCode"] == 400
        body = json.loads(response["body"])
        assert body["code"] == "CAPABILITY_NOT_AVAILABLE"
        assert "unknownCap" not in body["message"]
