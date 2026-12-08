# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A version revert that restores metadata also needs the metadata routes' DELETE permission."""

import json
from unittest.mock import MagicMock, patch

import pytest

from tests.handlers.assets.test_assetVersions_authz_fail_closed import (
    ROUTES,
    _asset,
    _DB,
    _ASSET,
    _invoke,
    _load_asset_versions,
)

_REVERT = next(r for r in ROUTES if r[0] == "revertAssetVersion")
_REVERT_WITH_METADATA = _REVERT[:4] + ({"comment": "c", "revertMetadata": True},) + _REVERT[5:]


def _enforcer(route_delete_allowed, asset_delete_allowed=True):
    """An enforcer whose route POST is allowed, route DELETE and asset DELETE as given."""
    enforcer = MagicMock()

    def enforce_api(event, method=""):
        return True if method != "DELETE" else route_delete_allowed

    def enforce(obj, action):
        return True if action != "DELETE" else asset_delete_allowed

    enforcer.return_value.enforceAPI.side_effect = enforce_api
    enforcer.return_value.enforce.side_effect = enforce
    return enforcer


@pytest.mark.unit
class TestRevertMetadataNeedsDelete:
    def test_route_delete_missing_is_refused_before_any_write(self):
        enforcer = _enforcer(route_delete_allowed=False)
        response, spy = _invoke(_REVERT_WITH_METADATA, authorizer={"cognito:username": "alice"},
                                enforcer=enforcer)
        assert response["statusCode"] == 403
        # The generic refusal body: no reason, no existence information
        assert json.loads(response["body"]) == {"message": "Not Authorized"}
        spy.assert_not_called()
        # The denial is decided (and audited) by enforceAPI on the metadata route with the DELETE method
        denied = [c for c in enforcer.return_value.enforceAPI.call_args_list if c.args[1:] == ("DELETE",)]
        assert len(denied) == 1
        assert denied[0].args[0]["requestContext"]["http"]["path"] == f"/database/{_DB}/assets/{_ASSET}/metadata"

    def test_an_event_without_a_request_context_is_decided_by_the_enforcer_not_a_key_error(self):
        m = _load_asset_versions()
        enforcer = _enforcer(route_delete_allowed=False)
        event = {"lambdaCrossCall": True, "pathParameters": {"databaseId": _DB, "assetId": _ASSET,
                                                              "assetVersionId": "1"},
                 "body": json.dumps({"comment": "c", "revertMetadata": True})}
        business = MagicMock()
        with patch.object(m, "request_to_claims", MagicMock(return_value={"tokens": ["SYSTEM_USER"], "roles": []})), \
                patch.object(m, "logger", MagicMock()), patch.object(m, "CasbinEnforcer", enforcer), \
                patch.object(m, "revert_asset_version", business):
            response = m.handle_revert_version(event, MagicMock())
        assert response["statusCode"] == 403
        business.assert_not_called()

    def test_route_delete_checked_against_the_metadata_route(self):
        enforcer = _enforcer(route_delete_allowed=True)
        _invoke(_REVERT_WITH_METADATA, authorizer={"cognito:username": "alice"}, enforcer=enforcer)
        delete_calls = [c for c in enforcer.return_value.enforceAPI.call_args_list if c.args[1:] == ("DELETE",)]
        assert len(delete_calls) == 1
        assert delete_calls[0].args[0]["requestContext"]["http"]["path"] == \
            f"/database/{_DB}/assets/{_ASSET}/metadata"

    def test_route_delete_allowed_is_served(self):
        response, spy = _invoke(_REVERT_WITH_METADATA, authorizer={"cognito:username": "alice"},
                                enforcer=_enforcer(route_delete_allowed=True))
        assert response["statusCode"] == 200
        spy.assert_called_once()

    def test_revert_without_metadata_needs_no_delete(self):
        response, spy = _invoke(_REVERT, authorizer={"cognito:username": "alice"},
                                enforcer=_enforcer(route_delete_allowed=False, asset_delete_allowed=False))
        assert response["statusCode"] == 200
        spy.assert_called_once()

    def test_asset_delete_missing_is_refused_before_a_version_is_reserved(self):
        m = _load_asset_versions()
        request = m.RevertAssetVersionRequestModel(assetVersionId="1", comment="c", revertMetadata=True)
        reserve = MagicMock()
        with patch.object(m, "get_asset_with_permissions", MagicMock(return_value=_asset())), \
                patch.object(m, "CasbinEnforcer", _enforcer(True, asset_delete_allowed=False)), \
                patch.object(m, "reserve_next_asset_version", reserve):
            with pytest.raises(m.VAMSAuthorizationDeniedResponse):
                m.revert_asset_version(_DB, _ASSET, request, {"tokens": ["alice"]})
        reserve.assert_not_called()
