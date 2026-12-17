# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""classify_database_asset_access wraps the enforcer's classify and logs counts only."""

import os
from unittest.mock import patch

import pytest

from common.assetScopeClassification import classify_database_asset_access
from common import assetScopeClassification


class _Enforcer:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def classify(self, *args):
        self.calls.append(args)
        return self.result


@pytest.mark.unit
class TestAssetScopeClassification:
    def test_the_module_is_the_registered_real_module(self):
        assert classify_database_asset_access is assetScopeClassification.classify_database_asset_access
        assert assetScopeClassification.__file__.replace(os.sep, "/").endswith("common/assetScopeClassification.py")

    def test_classifies_and_logs_counts_only(self):
        enforcer = _Enforcer({"db1": "FULL", "db2": "PARTIAL"})
        with patch.object(assetScopeClassification, "logger") as logger:
            result = classify_database_asset_access(enforcer, ["db1", "db2"])
        assert result == {"db1": "FULL", "db2": "PARTIAL"}
        assert enforcer.calls == [("asset", "GET", ["db1", "db2"])]
        extra = logger.info.call_args.kwargs["extra"]
        assert extra["classCounts"] == {"FULL": 1, "NONE": 0, "PARTIAL": 1}
        assert "db1" not in str(logger.info.call_args) and "db2" not in str(logger.info.call_args)
