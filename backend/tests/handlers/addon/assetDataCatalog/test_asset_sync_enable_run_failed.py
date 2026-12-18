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


# --------------------------------------------------------------------------------------------------------------
# The cool-down after a failed whole-asset run (C-M2): an asset-table write starts no new run for a while
# --------------------------------------------------------------------------------------------------------------

def failed_ago(world, seconds):
    from backend.backend.handlers.addon.assetDataCatalog import dataCatalogState
    seed_failed(world, lastRunFailedAt=dataCatalogState.iso_at(world.module._now_epoch() - seconds))


def test_an_asset_table_write_right_after_a_failed_run_starts_no_run(enable):
    failed_ago(enable, 60)
    before = enable.record()
    assert enable.module.reconcile_asset("db1", "a1", cool_down=True) == "coolingDown"
    assert launches(enable) == [] and enable.record() == before


def test_a_write_after_the_cool_down_starts_a_run(enable):
    failed_ago(enable, assetDataCatalogAssetSync.RUN_FAILED_COOLDOWN_SECONDS + 60)
    assert enable.module.reconcile_asset("db1", "a1", cool_down=True) == "launched"
    assert [reason for reason, _ in launches(enable)] == ["capabilityEnabled"]


def test_the_sweep_and_a_sent_reconcile_body_retry_at_once(enable):
    failed_ago(enable, 60)
    assert enable.module.reconcile_asset("db1", "a1") == "launched"
    assert [reason for reason, _ in launches(enable)] == ["capabilityEnabled"]


def test_a_record_with_no_failure_time_is_not_cooled_down(enable):
    seed_failed(enable)
    assert enable.module.reconcile_asset("db1", "a1", cool_down=True) == "launched"


def test_the_stream_path_asks_for_the_cool_down(enable, monkeypatch):
    calls = []
    monkeypatch.setattr(enable.module, "reconcile_asset",
                        lambda database_id, asset_id, deregister_pass=1, cool_down=False:
                        calls.append(cool_down) or "unchanged")
    monkeypatch.setattr(enable.module, "_modify_agrees_with_record", lambda *args: False)
    message = {"eventSourceARN": "arn:aws:dynamodb:us-east-1:111122223333:table/" + enable.module.asset_table_name
               + "/stream/x", "dynamodb": {"Keys": {"databaseId": {"S": "db1"}, "assetId": {"S": "a1"}}}}
    enable.module.process_stream_record(message)
    assert calls == [True]
    enable.module._on_reconcile({"reconcileType": "asset", "databaseId": "db1", "assetId": "a1"})
    assert calls == [True, False]

