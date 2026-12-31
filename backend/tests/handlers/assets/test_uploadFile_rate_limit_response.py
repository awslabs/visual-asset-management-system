# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A rate-limited upload initialization answers 429 with Retry-After: 60 and the refusal message."""

import json
from unittest.mock import MagicMock

import pytest

from backend.backend.models import common as response_models
from tests.handlers.assets.test_uploadFile_denied_before_existence import (
    AUTHENTICATED,
    REQUEST,
    STORED_ASSET,
    _Enforcer,
    _uploadFile,
)


@pytest.mark.unit
def test_a_rate_limited_initialization_answers_the_same_429(monkeypatch):
    _Enforcer.object_verdict = True
    _Enforcer.object_calls = []
    monkeypatch.setattr(_uploadFile, "CasbinEnforcer", _Enforcer)
    monkeypatch.setattr(_uploadFile, "request_to_claims", lambda event: AUTHENTICATED)
    monkeypatch.setattr(_uploadFile, "get_asset_details", lambda databaseId, assetId: dict(STORED_ASSET))
    limit = _uploadFile.VAMSGeneralErrorResponse(
        f"Rate limit exceeded. Maximum {_uploadFile.MAX_ALLOWED_UPLOAD_PERUSER_PERMINUTE} "
        "upload initializations per user per minute allowed.")

    def refuse(*args, **kwargs):
        raise limit

    monkeypatch.setattr(_uploadFile, "initialize_upload", refuse)
    event = {
        "body": json.dumps({**REQUEST, "files": [{"relativeKey": "/model.glb", "file_size": 2048}]}),
        "requestContext": {"http": {"path": "/uploads", "method": "POST"}},
        "pathParameters": None,
        "headers": {},
    }

    response = _uploadFile.lambda_handler(event, MagicMock())

    assert response["statusCode"] == 429
    assert response["headers"] == {**response_models.commonHeaders(), "Retry-After": "60"}
    assert json.loads(response["body"]) == {"message": str(limit)}
