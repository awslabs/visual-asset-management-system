# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The comments handlers make the Tier 2 checks the scoped route listing assumes for them.

Each case of ``tests/handlers/auth/scopedChecksHarness.py`` for this directory runs the route's handler
through its Tier 2 checks, which must be the entry of
``common.auth.scopedListingChecks.SCOPED_TIER_TWO_CHECKS`` for the route and method.
"""

import pytest

from backend.backend.handlers.comments import addComment, commentService, editComment
from tests.handlers.auth.scopedChecksHarness import assert_case, cases_for, stored_record

MODULES = {"addComment": addComment, "commentService": commentService, "editComment": editComment}


def _module(monkeypatch, name):
    module = MODULES[name]
    # The asset record reader resolves its table through common.dynamodb; answer the stored record.
    monkeypatch.setattr(module, "get_asset_object_from_id", lambda databaseId, assetId, **kwargs: {
        **stored_record(), "databaseId": databaseId, "assetId": assetId, "object__type": "asset"})
    return module


@pytest.mark.unit
@pytest.mark.parametrize("case", cases_for("comments"), ids=lambda case: case.id)
def test_the_tier_two_checks_are_the_scoped_listing_tables(monkeypatch, case):
    assert_case(monkeypatch, _module(monkeypatch, case.module.split(".")[1]), case)
