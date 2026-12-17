# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A version revert that restores metadata also needs the metadata routes' DELETE permission."""

import json
from unittest.mock import MagicMock, patch

import pytest

from tests.handlers.assets.test_assetVersions_authz_fail_closed import (
    ROUTES,
    _asset,
    _BASE,
    _DB,
    _ASSET,
    _invoke,
    _load_asset_versions,
    _real_request_to_claims,
    _rest_event,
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


_ASSET_METADATA_PATH = f"/database/{_DB}/assets/{_ASSET}/metadata"
_FILE_METADATA_PATH = f"/database/{_DB}/assets/{_ASSET}/metadata/file"
_VERSION_FILES = [{"relativeKey": "model.glb", "versionId": "v1", "size": 1, "etag": "e"}]
_STOP = "stopped at the first write"


def _route_enforcer(refused_paths=(), object_delete_allowed=True):
    """Route DELETE refused on ``refused_paths`` and allowed elsewhere; every other check allowed."""
    enforcer = MagicMock()

    def enforce_api(event, method=""):
        return not (method == "DELETE" and event["requestContext"]["http"]["path"] in refused_paths)

    def enforce(obj, action):
        return action != "DELETE" or object_delete_allowed

    enforcer.return_value.enforceAPI.side_effect = enforce_api
    enforcer.return_value.enforce.side_effect = enforce
    return enforcer


def _revert(body, enforcer, version_files=_VERSION_FILES, authorizer=None):
    """Runs a revert through lambda_handler and the real business function, with the version's stored
    rows read as given and the run stopped at the first write (reserving the new version).

    Returns (response, the first write, the S3 copy, the enforcer's route DELETE paths)."""
    m = _load_asset_versions()
    event = _rest_event("POST", f"{_BASE}/revertAssetVersion/1",
                        {"databaseId": _DB, "assetId": _ASSET, "assetVersionId": "1"}, body=body,
                        authorizer={"cognito:username": "alice"} if authorizer is None else authorizer)
    reserve = MagicMock(side_effect=m.VAMSGeneralErrorResponse(_STOP))
    copy = MagicMock()
    nested = MagicMock()
    nested.keep.return_value = True
    with patch.object(m, "request_to_claims", _real_request_to_claims()), \
            patch.object(m, "logger", MagicMock()), patch.object(m, "CasbinEnforcer", enforcer), \
            patch.object(m, "get_asset_with_permissions", MagicMock(return_value=_asset())), \
            patch.object(m, "get_asset_s3_location", MagicMock(return_value=("bucket-1", f"{_ASSET}/"))), \
            patch.object(m, "nested_locations_for", MagicMock(return_value=nested)), \
            patch.object(m, "get_asset_version_metadata", MagicMock(return_value={"assetVersionId": "1"})), \
            patch.object(m, "get_asset_file_versions", MagicMock(
                return_value={"files": version_files} if version_files is not None else None)), \
            patch.object(m, "reserve_next_asset_version", reserve), \
            patch.object(m, "mark_asset_version_revert_started", MagicMock()), \
            patch.object(m, "copy_s3_object_version", copy):
        response = m.lambda_handler(event, MagicMock())
    route_deletes = [c.args[0]["requestContext"]["http"]["path"]
                     for c in enforcer.return_value.enforceAPI.call_args_list if c.args[1:] == ("DELETE",)]
    return response, reserve, copy, route_deletes


def _reached_the_first_write(response, reserve):
    return reserve.called and _STOP in response["body"]


def _refused_before_any_write(response, reserve, copy):
    return (response["statusCode"] == 403 and json.loads(response["body"]) == {"message": "Not Authorized"}
            and not reserve.called and not copy.called)


@pytest.mark.unit
class TestRevertThatRestoresFileMetadataNeedsTheFileMetadataDelete:
    """A revert with ``revertMetadata`` to a version that holds files also replaces those files' metadata
    and attributes, so the file metadata route's DELETE decides it too."""

    def test_file_metadata_delete_missing_is_refused_before_any_write(self):
        enforcer = _route_enforcer(refused_paths=(_FILE_METADATA_PATH,))
        response, reserve, copy, route_deletes = _revert({"comment": "c", "revertMetadata": True}, enforcer)
        assert _refused_before_any_write(response, reserve, copy), response
        # Both metadata routes were checked, by the same route check, the file route's refusing
        assert route_deletes == [_ASSET_METADATA_PATH, _FILE_METADATA_PATH]

    def test_asset_metadata_delete_missing_is_refused_before_the_file_route_is_checked(self):
        enforcer = _route_enforcer(refused_paths=(_ASSET_METADATA_PATH,))
        response, reserve, copy, route_deletes = _revert({"comment": "c", "revertMetadata": True}, enforcer)
        assert _refused_before_any_write(response, reserve, copy), response
        assert route_deletes == [_ASSET_METADATA_PATH]

    def test_both_metadata_deletes_allowed_reaches_the_first_write(self):
        enforcer = _route_enforcer()
        response, reserve, copy, route_deletes = _revert({"comment": "c", "revertMetadata": True}, enforcer)
        assert _reached_the_first_write(response, reserve), response
        assert route_deletes == [_ASSET_METADATA_PATH, _FILE_METADATA_PATH]

    def test_object_delete_missing_is_refused_before_the_file_route_is_checked(self):
        enforcer = _route_enforcer(object_delete_allowed=False)
        response, reserve, copy, route_deletes = _revert({"comment": "c", "revertMetadata": True}, enforcer)
        assert _refused_before_any_write(response, reserve, copy), response
        assert route_deletes == [_ASSET_METADATA_PATH]

    @pytest.mark.parametrize("version_files", [[], None, [{"relativeKey": "/", "versionId": "v0"}]],
                             ids=["no-files", "no-file-rows", "only-a-row-that-names-no-file"])
    def test_a_version_without_files_needs_no_file_metadata_delete(self, version_files):
        """Such a revert restores only the asset's own metadata and attributes; the version list counts
        the same files (``fileCount`` 0), so the web offers the option on the asset metadata route alone."""
        enforcer = _route_enforcer(refused_paths=(_FILE_METADATA_PATH,))
        response, reserve, copy, route_deletes = _revert(
            {"comment": "c", "revertMetadata": True}, enforcer, version_files=version_files)
        assert _reached_the_first_write(response, reserve), response
        assert route_deletes == [_ASSET_METADATA_PATH]

    @pytest.mark.parametrize("body", [{"comment": "c", "revertMetadata": False}, {"comment": "c"}],
                             ids=["revertMetadata-false", "revertMetadata-absent"])
    def test_a_revert_without_metadata_needs_neither_delete(self, body):
        enforcer = _route_enforcer(refused_paths=(_ASSET_METADATA_PATH, _FILE_METADATA_PATH),
                                   object_delete_allowed=False)
        response, reserve, copy, route_deletes = _revert(body, enforcer)
        assert _reached_the_first_write(response, reserve), response
        assert route_deletes == []

    def test_a_cross_call_without_a_request_context_is_decided_by_the_enforcer(self):
        """A SYSTEM_USER cross-call carries no requestContext; both route checks still decide it."""
        m = _load_asset_versions()
        enforcer = _route_enforcer(refused_paths=(_FILE_METADATA_PATH,))
        event = {"lambdaCrossCall": True, "pathParameters": {"databaseId": _DB, "assetId": _ASSET,
                                                              "assetVersionId": "1"},
                 "body": json.dumps({"comment": "c", "revertMetadata": True})}
        reserve = MagicMock()
        with patch.object(m, "request_to_claims", MagicMock(return_value={"tokens": ["SYSTEM_USER"], "roles": []})), \
                patch.object(m, "logger", MagicMock()), patch.object(m, "CasbinEnforcer", enforcer), \
                patch.object(m, "get_asset_with_permissions", MagicMock(return_value=_asset())), \
                patch.object(m, "get_asset_s3_location", MagicMock(return_value=("bucket-1", f"{_ASSET}/"))), \
                patch.object(m, "nested_locations_for", MagicMock()), \
                patch.object(m, "get_asset_version_metadata", MagicMock(return_value={"assetVersionId": "1"})), \
                patch.object(m, "get_asset_file_versions", MagicMock(return_value={"files": _VERSION_FILES})), \
                patch.object(m, "reserve_next_asset_version", reserve):
            response = m.handle_revert_version(event, MagicMock())
        assert response["statusCode"] == 403
        reserve.assert_not_called()

    def test_a_direct_call_without_the_request_event_is_refused(self):
        """The business function cannot decide the file metadata route without the request: it refuses."""
        m = _load_asset_versions()
        request = m.RevertAssetVersionRequestModel(assetVersionId="1", comment="c", revertMetadata=True)
        reserve = MagicMock()
        with patch.object(m, "get_asset_with_permissions", MagicMock(return_value=_asset())), \
                patch.object(m, "CasbinEnforcer", _route_enforcer()), \
                patch.object(m, "get_asset_s3_location", MagicMock(return_value=("bucket-1", f"{_ASSET}/"))), \
                patch.object(m, "nested_locations_for", MagicMock()), \
                patch.object(m, "get_asset_version_metadata", MagicMock(return_value={"assetVersionId": "1"})), \
                patch.object(m, "get_asset_file_versions", MagicMock(return_value={"files": _VERSION_FILES})), \
                patch.object(m, "reserve_next_asset_version", reserve):
            with pytest.raises(m.VAMSAuthorizationDeniedResponse):
                m.revert_asset_version(_DB, _ASSET, request, {"tokens": ["alice"]})
        reserve.assert_not_called()

    def test_an_empty_token_list_is_refused_by_the_file_route_check(self):
        m = _load_asset_versions()
        request = m.RevertAssetVersionRequestModel(assetVersionId="1", comment="c", revertMetadata=True)
        reserve = MagicMock()
        enforcer = _route_enforcer()
        with patch.object(m, "get_asset_with_permissions", MagicMock(return_value=_asset())), \
                patch.object(m, "CasbinEnforcer", enforcer), \
                patch.object(m, "get_asset_s3_location", MagicMock(return_value=("bucket-1", f"{_ASSET}/"))), \
                patch.object(m, "nested_locations_for", MagicMock()), \
                patch.object(m, "get_asset_version_metadata", MagicMock(return_value={"assetVersionId": "1"})), \
                patch.object(m, "get_asset_file_versions", MagicMock(return_value={"files": _VERSION_FILES})), \
                patch.object(m, "reserve_next_asset_version", reserve):
            with pytest.raises(m.VAMSAuthorizationDeniedResponse):
                m.revert_asset_version(_DB, _ASSET, request, {"tokens": []}, event={"requestContext": {}})
        reserve.assert_not_called()
        enforcer.return_value.enforceAPI.assert_not_called()
