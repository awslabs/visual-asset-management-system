# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""/secure-config carries the client limits of resumable upload sessions only while they are deployed (#1528)."""

import pytest

from backend.backend.handlers.config import configService
from backend.backend.models.config import SecureConfigResponseModel


@pytest.mark.unit
class TestClientLimitsInSecureConfig:
    def test_limits_are_returned_only_while_the_feature_is_deployed(self):
        assert configService.get_upload_session_limits("GOVCLOUD,ZIPDOWNLOADS") is None
        assert configService.get_upload_session_limits("") is None
        limits = configService.get_upload_session_limits("ZIPDOWNLOADS,UPLOADSESSIONS")
        assert limits["maxFilesPerRegisterCall"] == 100 and limits["maxUrlsPerCall"] == 500

    def test_the_response_leaves_the_field_out_when_absent_and_carries_it_when_present(self):
        assert "uploadSessionLimits" not in SecureConfigResponseModel(featuresEnabled="A").dict(exclude_none=True)
        model = SecureConfigResponseModel(featuresEnabled="UPLOADSESSIONS", uploadSessionLimits={"maxUrlsPerCall": 500})
        assert model.dict(exclude_none=True)["uploadSessionLimits"] == {"maxUrlsPerCall": 500}
