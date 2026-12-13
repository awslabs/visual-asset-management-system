# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The listing tests that stub the low-level table scan list through the scan path.

`get_user_roles` reads from the listing index once the index is known to cover every row, and
scans the whole table otherwise. The suites here stub the scan, so they report the index as just
healed (the request lists by scan); `test_userRolesService_get_listing_index.py` runs the index path against an
in-memory table and is left alone.
"""

import importlib

import pytest
from unittest.mock import patch

_INDEX_SUITE = "test_userRolesService_get_listing_index"
_MODULE_NAMES = ("backend.backend.handlers.userRoles.userRolesService",
                 "handlers.userRoles.userRolesService")


@pytest.fixture(autouse=True)
def _list_by_scan(request):
    if request.module.__name__.endswith(_INDEX_SUITE):
        yield
        return
    patches = []
    for name in _MODULE_NAMES:
        try:
            module = importlib.import_module(name)
        except Exception:
            continue
        patches.append(patch.object(module, "_check_index_coverage", return_value="healed"))
    for p in patches:
        p.start()
    try:
        yield
    finally:
        for p in patches:
            p.stop()
