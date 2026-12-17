# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""The asset export's continuation token is opaque and tied to the caller and the export
(common.pagingToken)."""
from unittest.mock import patch

import pytest

from common import pagingToken
from backend.tests.pagingTokenAssertions import assert_token_reveals_nothing, cursor_of, legacy_token, token_for

# The fail-closed suite's loader: assetExportService cannot be imported normally because the root
# conftest registers a mock `handlers` package that shadows the real one.
from tests.handlers.assets.test_assetExportService_authz_fail_closed import (  # noqa: E402
    _load_asset_export_service,
)


@pytest.mark.unit
class TestAssetExportToken:
    """R1: the export's continuation token carries the asset tree; the client can neither read nor
    edit it, and it resumes only the export it was issued for."""

    TREE = [{"assetId": "asset-hidden-root", "databaseId": "db-hidden-x"}]

    def _service(self):
        return _load_asset_export_service()

    def test_the_token_names_no_asset(self):
        svc = self._service()
        token = svc.create_pagination_token(0, self.TREE)
        assert_token_reveals_nothing(token, "asset-hidden-root", "db-hidden-x", "assetTree")
        assert svc.parse_pagination_token(token)["assetTree"] == self.TREE

    @pytest.mark.parametrize("make", [
        lambda svc, tree: legacy_token({"lastAssetIndex": 0, "assetTree": tree}),
        lambda svc, tree: token_for({"lastAssetIndex": 0, "assetTree": tree}, user="bob", purpose="assetExport"),
        lambda svc, tree: token_for({"lastAssetIndex": 0, "assetTree": tree}, path="/other", purpose="assetExport"),
        lambda svc, tree: token_for({"lastAssetIndex": 0, "assetTree": tree}),
    ], ids=["earlier-format", "other-user", "other-asset-route", "listing-token"])
    def test_a_token_not_issued_for_this_export_is_refused(self, make):
        svc = self._service()
        with pytest.raises(pagingToken.InvalidPagingTokenError) as refused:
            svc.parse_pagination_token(make(svc, self.TREE))
        assert refused.value.status_code == 400

    def test_an_expired_export_token_is_refused(self):
        svc = self._service()
        token = svc.create_pagination_token(0, self.TREE)
        later = pagingToken.time.time() + pagingToken.TOKEN_TTL_SECONDS + 5
        with patch.object(pagingToken.time, "time", return_value=later):
            with pytest.raises(pagingToken.InvalidPagingTokenError):
                svc.parse_pagination_token(token)

    def test_the_file_resume_point_survives_the_round_trip(self):
        svc = self._service()
        token = svc.create_pagination_token(2, self.TREE, file_resume_after_key="k/file9.glb")
        assert cursor_of(token, purpose="assetExport")["fileResumeAfterKey"] == "k/file9.glb"
