# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Asset sync and the generic failure code of a run that ended on an unhandled error (in-dev D22).

The asset sync used to clear ``DataCatalogRunFailed`` on the next asset-table write and send nothing, because the
failed run's pending marker absorbed the launch: the asset stayed ``building`` with no run and no code. The code now
stays while that marker is on the record; with no marker the write clears it and starts a run.
"""

import re
from pathlib import Path

import pytest

from backend.backend.handlers.addon.assetDataCatalog import assetDataCatalogAssetSync
from backend.tests.handlers.addon.assetDataCatalog.test_asset_sync_enable import (  # noqa: F401 - the fixture
    ROOT, enable, launches, page)

pytestmark = pytest.mark.unit

INSTANCE = "2026-01-01T00:00:00Z"
GENERIC = "DataCatalogRunFailed"


def seed_failed(world, **attrs):
    world.seed_record(state="enabling", generation=3, catalogInstanceId=INSTANCE, failureReason=GENERIC, **attrs)
    world.script.listing = [page(ROOT + "raw/x.csv")]


def test_the_code_stays_while_the_failed_runs_marker_is_on_the_record(enable):
    seed_failed(enable, pendingWholeAssetRunId="run-0", pendingWholeAssetReason="capabilityEnabled",
                pendingSince="2026-12-16T00:00:00Z", plannedAt="2026-12-16T00:00:05Z")
    assert enable.module.reconcile_asset("db1", "a1") == "absorbed"
    record = enable.record()
    assert record["failureReason"] == GENERIC and record["pendingWholeAssetRunId"] == "run-0"
    assert launches(enable) == []


def test_with_no_marker_the_write_starts_a_run_and_clears_the_code(enable):
    seed_failed(enable)
    assert enable.module.reconcile_asset("db1", "a1") == "launched"
    record = enable.record()
    assert "failureReason" not in record and record["pendingWholeAssetRunId"]
    assert [reason for reason, _ in launches(enable)] == ["capabilityEnabled"]


def test_the_generic_code_equals_the_pipelines():
    root = Path(__file__).resolve().parents[5]
    text = (root / "backendPipelines/system/assetDataCatalog/lambda/catalogConstants.py").read_text(encoding="utf-8")
    assert re.search(r'^ERROR_CATALOG_RUN_FAILED = "([^"]+)"', text, re.M).group(1) == \
        assetDataCatalogAssetSync.FAILURE_RUN_FAILED
