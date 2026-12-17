# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Round 2 of the coverage diff and the reconcile sweep (static review findings H1, M1 to M5, L1, L4)."""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError, ReadTimeoutError

from backend.backend.handlers.addon.assetDataCatalog import (  # noqa: F401 - imported at collection, before fixtures
    assetDataCatalogReconcileSweep, dataCatalogCoverageDiff, dataCatalogState)
from backend.backend.handlers.addon.assetDataCatalog.dataCatalogCoverageDiff import (
    CoverageListingTooLargeError, run_coverage_diff)
from backend.backend.handlers.addon.assetDataCatalog.dataCatalogFileRouting import PruneInvokeError, invoke_prune
from backend.backend.handlers.addon.assetDataCatalog.dataCatalogKeys import asset_key
from backend.tests.handlers.addon.assetDataCatalog import test_assetDataCatalogReconcileSweep as base
from backend.tests.handlers.addon.assetDataCatalog.dataCatalogSubscriberHarness import (
    UPLOAD_STAMP, put_object, seed_data_catalog_asset, seed_file_record)
from backend.tests.handlers.addon.assetDataCatalog.test_assetDataCatalogReconcileSweep import (  # noqa: F401
    asset_record, asset_sync_messages, decode_start_after, entry, invoke,
    seed_record, sweep_env)
from backend.tests.handlers.addon.assetDataCatalog.test_dataCatalogCoverageDiff import (  # noqa: F401
    diff_env, file_rows, prune_payloads)

pytestmark = pytest.mark.unit


def _error(code):
    return ClientError({"Error": {"Code": code, "Message": "x"}}, "Op")


class _EmptyPages:
    """A table whose Scan evaluates many items and matches none: ``pages`` empty pages, each with a
    ``LastEvaluatedKey``; counts the pages it served in this invocation."""

    def __init__(self, real, pages):
        self._real, self.pages, self.served = real, pages, 0

    def __getattr__(self, name):
        return getattr(self._real, name)

    def scan(self, **kwargs):
        start = kwargs.get("ExclusiveStartKey")
        index = int(start["databaseId:assetId"][1:]) + 1 if start else 0
        self.served += 1
        if index >= self.pages:
            return {"Items": []}
        return {"Items": [], "LastEvaluatedKey": {"databaseId:assetId": f"p{index}", "recordKey": "ASSET"}}


def _context(table, pages_per_invocation):
    def remaining():
        return 100_000 if table.served >= pages_per_invocation else 900_000

    return SimpleNamespace(function_name="assetDataCatalogReconcileSweep", aws_request_id="r1",
                           get_remaining_time_in_millis=remaining)


# --------------------------------------------------------------------------------------------------------------
# H1: the position is the last page read, not the last match
# --------------------------------------------------------------------------------------------------------------

def test_h1_a_filtered_scan_with_empty_pages_keeps_its_position_when_time_runs_out(sweep_env, monkeypatch):
    table = _EmptyPages(sweep_env.state_table, pages=50)
    monkeypatch.setattr(assetDataCatalogReconcileSweep, "state_table", table)
    out = assetDataCatalogReconcileSweep.lambda_handler(
        {"operation": "enqueue", "backfillDeregistered": True}, _context(table, 4))
    body = json.loads(base.self_invocations()[0]["Payload"])
    phase, last_key = decode_start_after(body["startAfter"])
    assert out["continued"] is True and phase == "deregisteredRecords"
    assert last_key == {"databaseId:assetId": "p3", "recordKey": "ASSET"}     # the last page read, not None


def test_h1_a_pass_over_many_empty_pages_reaches_the_orphans_phase(sweep_env, monkeypatch):
    table = _EmptyPages(sweep_env.state_table, pages=50)
    monkeypatch.setattr(assetDataCatalogReconcileSweep, "state_table", table)
    base.seed_orphan_table()
    event, invocations = {"operation": "both", "backfillDeregistered": True}, 0
    while True:
        table.served = 0
        invocations += 1
        base._events.clear()
        out = assetDataCatalogReconcileSweep.lambda_handler(event, _context(table, 8))
        if not out["continued"]:
            break
        event = json.loads(base.self_invocations()[0]["Payload"])
        assert invocations < 20
    assert invocations <= 8                      # 50 pages at 8 a pass, not 200 passes from the start of the phase
    assert base.glue.delete_table.call_count == 1       # the phase after the scan ran


def test_h1_the_asset_scan_resumes_from_its_last_page_too(sweep_env, monkeypatch):
    table = _EmptyPages(sweep_env.asset_table, pages=30)
    monkeypatch.setattr(assetDataCatalogReconcileSweep, "asset_table", table)
    assetDataCatalogReconcileSweep.lambda_handler({"operation": "enqueue"}, _context(table, 5))
    phase, last_key = decode_start_after(json.loads(base.self_invocations()[0]["Payload"])["startAfter"])
    assert phase == "assetScan" and last_key == {"databaseId:assetId": "p4", "recordKey": "ASSET"}


def test_h1_scans_ask_for_full_pages_unless_the_operator_gives_a_limit(sweep_env, mocker):
    scan = mocker.spy(sweep_env.asset_table, "scan")
    invoke({"operation": "enqueue"})
    assert scan.call_args_list
    assert all("Limit" not in c.kwargs for c in scan.call_args_list)
    scan.reset_mock()
    invoke({"operation": "enqueue", "limit": 7})
    assert {c.kwargs.get("Limit") for c in scan.call_args_list} == {7}


# --------------------------------------------------------------------------------------------------------------
# M4: the deregistered-records phase reads the sparse index
# --------------------------------------------------------------------------------------------------------------

def test_m4_the_deregistered_phase_queries_the_index_and_never_scans_the_state_table(sweep_env, mocker):
    base.seed_record(state="deregistered", appendPendingRunIds={"r1"}, openRuns=[])
    scan = mocker.spy(sweep_env.state_table, "scan")
    query = mocker.spy(sweep_env.state_table, "query")
    invoke({"operation": "enqueue"})
    assert scan.call_count == 0
    assert "DeregisteredAssetsGSI" in {c.kwargs.get("IndexName") for c in query.call_args_list}
    assert "appendPendingRunIds" not in asset_record()                  # the record the index returned was swept


def test_m4_a_record_without_the_index_attribute_is_found_only_by_the_backfill(sweep_env):
    base.seed_record(state="deregistered", appendPendingRunIds={"r1"}, openRuns=[])
    sweep_env.state_table.update_item(Key=dataCatalogState.catalog_state_key("db1", "a1", "ASSET"),
                                      UpdateExpression="REMOVE deregisteredListPartition")
    invoke({"operation": "enqueue"})
    assert asset_record()["appendPendingRunIds"] == {"r1"}              # an old row is not in the sparse index
    invoke({"operation": "enqueue", "backfillDeregistered": True, "dryRun": True})
    assert "deregisteredListPartition" not in asset_record()            # a dry run changes nothing
    invoke({"operation": "enqueue", "backfillDeregistered": True})
    rec = asset_record()
    assert rec["deregisteredListPartition"] == "assetDeregistered" and "appendPendingRunIds" not in rec


# --------------------------------------------------------------------------------------------------------------
# M2: the orphan phase resumes, and matches names exactly
# --------------------------------------------------------------------------------------------------------------

def _orphan_names(count):
    return [f"a_{asset_key('dbX', f'orphan{i}')}_t" for i in range(count)]


def test_m2_orphans_resume_from_glues_token_and_purge_each_table_once(sweep_env, monkeypatch):
    names = _orphan_names(7)
    base.glue_tables.extend(names)
    base.glue_page_size = 2
    state = {"pages": 0}
    context = SimpleNamespace(function_name="assetDataCatalogReconcileSweep", aws_request_id="r1",
                              get_remaining_time_in_millis=lambda: 100_000 if state["pages"] >= 2 else 900_000)
    original = base.glue.get_tables.side_effect

    def counted(**kwargs):
        state["pages"] += 1
        return original(**kwargs)

    base.glue.get_tables.side_effect = counted
    event, invocations = {"operation": "purgeOrphans"}, 0
    while True:
        state["pages"] = 0
        invocations += 1
        base._events.clear()
        out = assetDataCatalogReconcileSweep.lambda_handler(event, context)
        if not out["continued"]:
            break
        body = json.loads(base.self_invocations()[0]["Payload"])
        phase, key = decode_start_after(body["startAfter"])
        assert phase == "orphans" and key["stage"] in ("tables", "partitions")
        event = body
        assert invocations < 10
    deleted = [c.kwargs["Name"] for c in base.glue.delete_table.call_args_list]
    assert sorted(deleted) == sorted(names) and len(set(deleted)) == 7 and invocations > 1


def test_m2_only_names_of_the_form_a_hex_underscore_are_purged(sweep_env):
    base.glue_tables.extend(["xa_" + asset_key("d", "x") + "_t", "data_x", "a_" + "g" * 32 + "_t", "a_short", "file_index",
                        "a_" + asset_key("d", "ok") + "_t"])
    invoke({"operation": "purgeOrphans"})
    assert [c.kwargs["Name"] for c in base.glue.delete_table.call_args_list] == ["a_" + asset_key("d", "ok") + "_t"]


# --------------------------------------------------------------------------------------------------------------
# M3: a failing step never keeps the others from running
# --------------------------------------------------------------------------------------------------------------

def test_m3_a_schema_read_that_answers_403_does_not_keep_open_runs_from_being_cleaned(sweep_env, mocker, prune_stub):
    sweep_env.s3.head_object  # noqa: B018 - the client the sweep reads is the moto client
    mocker.patch.object(sweep_env.s3, "head_object", side_effect=_error("403"))
    seed_record(openRuns=[entry(age=41401)], appendPendingRunIds={"r9"})
    out = invoke({"operation": "enqueue"})
    rec = asset_record()
    assert rec["openRuns"] == [] and "appendPendingRunIds" not in rec
    assert [a for a in out["actions"] if a["action"] == "stepFailed"] == [
        {"action": "stepFailed", "databaseId": "db1", "assetId": "a1", "step": "schemaCheck", "error": "403"}]


def test_m3_a_failing_step_is_isolated_from_the_next_record(sweep_env, mocker):
    mocker.patch.object(sweep_env.s3, "head_object", side_effect=_error("500"))
    seed_data_catalog_asset(asset="a2")
    seed_record(asset="a2", openRuns=[entry(age=41401)])
    invoke({"operation": "enqueue"})
    assert dataCatalogState.get_asset_record(sweep_env.state_table, "db1", "a2")["openRuns"] == []


# --------------------------------------------------------------------------------------------------------------
# L4: no bodies are queued while the subscriber mappings are off
# --------------------------------------------------------------------------------------------------------------

def test_l4_no_reconcile_body_is_sent_while_the_subscriber_mappings_are_off(sweep_env, monkeypatch):
    monkeypatch.setenv("ASSET_DATA_CATALOG_SUBSCRIBERS_ENABLED", "false")
    base.delete_record("db1", "a1")
    out = invoke({"operation": "enqueue"})
    assert asset_sync_messages() == []
    assert out["actions"] == [{"action": "syntheticRecord", "databaseId": "db1", "assetId": "a1",
                               "reason": "noRecord", "held": True}]
    monkeypatch.setenv("ASSET_DATA_CATALOG_SUBSCRIBERS_ENABLED", "true")
    invoke({"operation": "enqueue"})
    assert len(asset_sync_messages()) == 1


# --------------------------------------------------------------------------------------------------------------
# M5: a listing too large for a diff
# --------------------------------------------------------------------------------------------------------------

def test_m5_the_sweep_reports_a_listing_too_large_once_and_leaves_no_flag(sweep_env):
    seed_record(coverageCheckDue=True)
    base.run_coverage_diff.side_effect = CoverageListingTooLargeError("big")
    out = invoke({"operation": "enqueue"})
    assert [a["error"] for a in out["actions"] if a["action"] == "stepFailed"] == ["listingTooLarge"]


def test_m5_a_listing_too_large_does_not_set_the_flag_again(diff_env, monkeypatch):
    seed_data_catalog_asset(coverageCheckDue=True)
    monkeypatch.setattr(dataCatalogCoverageDiff, "MAX_LIST_PAGES", 1)
    for index in range(3):
        put_object(f"a1/f{index}.csv", b"x", UPLOAD_STAMP)
    real = diff_env.s3_client.list_objects_v2
    monkeypatch.setattr(diff_env.s3_client, "list_objects_v2", lambda **kw: real(**{**kw, "MaxKeys": 1}))
    with pytest.raises(CoverageListingTooLargeError):
        run_coverage_diff(diff_env, "db1", "a1", "a1/")
    assert "coverageCheckDue" not in asset_record()


# --------------------------------------------------------------------------------------------------------------
# M1: a prune that fails leaves a retry signal
# --------------------------------------------------------------------------------------------------------------

def test_m1_a_failed_removal_prune_keeps_the_signal_and_the_next_diff_repeats_it(diff_env, prune_stub):
    seed_file_record("/gone.csv", "v1")
    prune_stub.raise_next(PruneInvokeError("timed out"))
    with pytest.raises(PruneInvokeError):
        run_coverage_diff(diff_env, "db1", "a1", "a1/")
    rec = asset_record()
    assert rec["coverageCheckDue"] is True and rec["pruneDue"] is True
    assert file_rows("/gone.csv") == []                                  # the row is gone: only the signal remains
    prune_stub.payloads.clear()
    result = run_coverage_diff(diff_env, "db1", "a1", "a1/")             # nothing differs any more
    assert prune_stub.payloads == [{"operation": "removeFiles", "databaseId": "db1", "assetId": "a1",
                                    "relativeFileKeys": [], "tableNames": [], "generationSeen": 4}]
    assert "pruneDue" not in asset_record() and (result.outcome, result.removed) == ("ran", 0)
    prune_stub.payloads.clear()
    run_coverage_diff(diff_env, "db1", "a1", "a1/")
    assert prune_stub.payloads == []                                     # settled: no more calls


def test_m1_a_failed_orphan_or_restore_prune_asks_for_another_diff(diff_env, prune_stub):
    from backend.tests.handlers.addon.assetDataCatalog.dataCatalogSubscriberHarness import seed_table_record
    seed_table_record("file_index", "bbbbbbbbbbbb")
    prune_stub.raise_next(PruneInvokeError("down"))
    with pytest.raises(PruneInvokeError):
        run_coverage_diff(diff_env, "db1", "a1", "a1/")
    assert asset_record()["coverageCheckDue"] is True


def test_m1_a_read_timeout_of_the_prune_invoke_is_a_prune_invoke_error():
    client = MagicMock()
    client.invoke.side_effect = ReadTimeoutError(endpoint_url="https://lambda")
    with pytest.raises(PruneInvokeError):
        invoke_prune(client, "prune", {"operation": "removeFiles"})


# --------------------------------------------------------------------------------------------------------------
# L1: rows of live but excluded keys do not pin the removal window
# --------------------------------------------------------------------------------------------------------------

def test_l1_live_but_excluded_rows_do_not_starve_a_real_removal(diff_env, monkeypatch):
    monkeypatch.setattr(dataCatalogCoverageDiff, "MAX_REMOVALS_PER_DIFF", 1)
    seed_data_catalog_asset(asset="n1", root_key="a1/sub/")
    for name in ("a", "b", "c"):
        put_object(f"a1/sub/{name}.csv", b"x", UPLOAD_STAMP)
        seed_file_record(f"/sub/{name}.csv", "v1")
    seed_file_record("/zz.csv", "v1")                                    # sorts after the live ones; its object is gone
    result = run_coverage_diff(diff_env, "db1", "a1", "a1/")
    assert result.removed == 1 and file_rows("/zz.csv") == [] and len(file_rows("/sub/a.csv")) == 1


@pytest.mark.parametrize("code", ["AccessDeniedException", "TooManyRequestsException"])
def test_d12_a_client_error_of_the_real_prune_invoke_leaves_the_retry_signal(diff_env, monkeypatch, code):
    monkeypatch.setattr(dataCatalogCoverageDiff.dataCatalogFileRouting, "invoke_prune", invoke_prune)
    diff_env.lambda_client.invoke.side_effect = _error(code)
    seed_file_record("/gone.csv", "v1")
    with pytest.raises(PruneInvokeError):
        run_coverage_diff(diff_env, "db1", "a1", "a1/")
    rec = asset_record()
    assert rec["coverageCheckDue"] is True and rec["pruneDue"] is True
