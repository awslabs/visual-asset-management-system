# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The v2.6 to v2.7 ``searchValueCopies`` step re-sends every search document so it carries the lower-cased value
copies (#1302). The migration tree carries no committed tests (infra Development Rule 6), so it is tested here.
"""

import importlib.util
import io
import json
import logging
import pathlib
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
UPGRADE_DIR = REPO_ROOT / "infra" / "deploymentDataMigration" / "v2.6_to_v2.7" / "upgrade"


def _load(name, file):
    sys.path.insert(0, str(UPGRADE_DIR))
    try:
        spec = importlib.util.spec_from_file_location(name, UPGRADE_DIR / file)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(str(UPGRADE_DIR))


SVC = _load("search_value_copies_under_test", "search_value_copies.py")
LOG = logging.getLogger("svc-test")


def _lambda(body=None, status=200, function_error=None):
    client = MagicMock()
    response = {"StatusCode": status, "Payload": io.BytesIO(json.dumps({"statusCode": 200, "body": json.dumps(
        body or {"results": {"assets": {"total_count": 3, "success_count": 3, "failed_count": 0},
                             "files": {"total_count": 5, "success_count": 5, "failed_count": 0}}})}).encode())}
    if function_error:
        response["FunctionError"] = function_error
    client.invoke.return_value = response
    return client


@pytest.mark.unit
class TestPlan:
    def test_the_published_reindexer_is_used(self):
        plan = SVC.plan_search_value_copies("vams-crOsReindexer", None)
        assert (plan.action, plan.function_name) == ("run", "vams-crOsReindexer")

    def test_the_config_override_wins(self):
        assert SVC.plan_search_value_copies("published", "mine").function_name == "mine"

    def test_without_a_reindexer_the_step_is_skipped_successfully(self):
        plan = SVC.plan_search_value_copies(None, None)
        assert plan.action == "skip"
        result = SVC.run_step(None, plan, False, None, False, LOG)
        assert result["rc"] == 0 and "OpenSearch is not enabled" in result["outcome"]


@pytest.mark.unit
class TestRun:
    def test_the_payload_overwrites_in_place_and_never_clears(self):
        assert SVC.build_reindexer_payload(False) == {"operation": "both", "dry_run": False, "clear_indexes": False,
                                                          "refresh_location_index": True}
        assert SVC.build_reindexer_payload(True, 10) == {"operation": "both", "dry_run": True,
                                                         "clear_indexes": False, "refresh_location_index": True,
                                                         "limit": 10}

    def test_a_dry_run_asks_the_reindexer_to_count(self):
        client = _lambda()
        plan = SVC.ValueCopiesPlan("run", "fn")
        result = SVC.run_step(client, plan, True, None, False, LOG)
        sent = json.loads(client.invoke.call_args.kwargs["Payload"])
        assert sent["dry_run"] is True and sent["clear_indexes"] is False
        assert result["rc"] == 0 and "dry run" in result["outcome"]

    def test_a_real_run_reports_totals_and_is_idempotent_by_construction(self):
        client = _lambda()
        plan = SVC.ValueCopiesPlan("run", "fn")
        first = SVC.run_step(client, plan, False, None, False, LOG)
        client.invoke.return_value["Payload"] = io.BytesIO(json.dumps({"statusCode": 200, "body": json.dumps({
            "results": {"assets": {"total_count": 3, "success_count": 3, "failed_count": 0}}})}).encode())
        second = SVC.run_step(client, plan, False, None, False, LOG)
        assert first["rc"] == second["rc"] == 0
        assert "assets: total 3" in first["outcome"]
        assert json.loads(client.invoke.call_args_list[0].kwargs["Payload"]) == \
            json.loads(client.invoke.call_args_list[1].kwargs["Payload"])

    def test_a_failed_document_fails_the_step(self):
        client = _lambda({"results": {"files": {"total_count": 5, "success_count": 4, "failed_count": 1}}})
        result = SVC.run_step(client, SVC.ValueCopiesPlan("run", "fn"), False, None, False, LOG)
        assert result["rc"] == 1 and "1 document" in result["outcome"]

    def test_a_reindexer_that_lists_failures_fails_the_step(self):
        """#2389: a 200 answer with a `failures` list is a partial run, not a completed one."""
        body = {"failures": ["1 error(s) during files reindex"],
                "results": {"assets": {"total_count": 3, "success_count": 3, "failed_count": 0},
                            "files": {"total_count": 5, "success_count": 5, "failed_count": 0}}}
        result = SVC.run_step(_lambda(body), SVC.ValueCopiesPlan("run", "fn"), False, None, False, LOG)
        assert result["rc"] == 1 and "did not finish" in result["outcome"]

    def test_a_scan_that_aborted_fails_the_step(self):
        body = {"results": {"assets": {"total_count": 3, "success_count": 3, "failed_count": 0},
                            "files": {"total_count": 500, "success_count": 500, "failed_count": 0, "aborted": True,
                                      "errors": [{"bucket": "b", "error": "Aborted mid-scan"}]}}}
        result = SVC.run_step(_lambda(body), SVC.ValueCopiesPlan("run", "fn"), False, None, False, LOG)
        assert result["rc"] == 1 and "did not finish" in result["outcome"]

    def test_the_payload_asks_for_an_uncached_marker_read(self):
        """#2388: the marker is written seconds before the invoke; a warm reindexer may hold a cached "not ready"."""
        assert SVC.build_reindexer_payload(False)["refresh_location_index"] is True
        client = _lambda()
        SVC.run_step(client, SVC.ValueCopiesPlan("run", "fn"), False, None, False, LOG)
        assert json.loads(client.invoke.call_args.kwargs["Payload"])["refresh_location_index"] is True

    def test_a_walk_without_the_location_index_fails_a_real_run_and_only_warns_a_dry_run(self):
        body = {"locationIndexUsed": False,
                "results": {"assets": {"total_count": 3, "success_count": 3, "failed_count": 0},
                            "files": {"total_count": 5, "success_count": 5, "failed_count": 0}}}
        real = SVC.run_step(_lambda(body), SVC.ValueCopiesPlan("run", "fn"), False, None, False, LOG)
        assert real["rc"] == 1 and "did not finish" in real["outcome"]
        dry = SVC.run_step(_lambda(body), SVC.ValueCopiesPlan("run", "fn"), True, None, False, LOG)
        assert dry["rc"] == 0

    def test_a_function_error_fails_the_step(self):
        client = _lambda(function_error="Unhandled")
        assert SVC.run_step(client, SVC.ValueCopiesPlan("run", "fn"), False, None, False, LOG)["rc"] == 1

    def test_async_invocation_submits_and_returns(self):
        client = MagicMock()
        client.invoke.return_value = {"StatusCode": 202}
        result = SVC.run_step(client, SVC.ValueCopiesPlan("run", "fn"), False, None, True, LOG)
        assert client.invoke.call_args.kwargs["InvocationType"] == "Event"
        assert result["rc"] == 0


@pytest.mark.unit
class TestWiring:
    SCRIPT = (UPGRADE_DIR / "v2.6_to_v2.7_migration.py").read_text(encoding="utf-8")

    def test_the_step_is_selectable_and_runs_before_the_vector_backfill(self):
        import re
        steps = re.findall(r"'([A-Za-z]+)'", re.search(r"^STEP_CHOICES\s*=\s*\(([^)]*)\)", self.SCRIPT, re.M).group(1))
        assert "searchValueCopies" in steps
        assert steps.index("searchValueCopies") < steps.index("vectorBackfill")
        main = self.SCRIPT[self.SCRIPT.index("\ndef main("):]
        assert main.index("run_search_value_copies_step(") < main.index("run_vector_backfill_step(")

    def test_a_real_run_is_gated_by_the_account_confirmation(self):
        main = self.SCRIPT[self.SCRIPT.index("\ndef main("):]
        assert "or reindexes_search" in main and "reindexes_search=reindexes_search" in main

    def test_the_config_names_the_override(self):
        config = json.loads((UPGRADE_DIR / "v2.6_to_v2.7_migration_config.json").read_text(encoding="utf-8"))
        assert config["os_reindexer_function_name"] is None

    def test_the_main_script_step_reads_the_published_name_and_skips_without_it(self):
        migration = _load("migration_under_test_value_copies", "v2.6_to_v2.7_migration.py")
        args = SimpleNamespace(limit=None, async_invoke=False)
        plan = SVC.ValueCopiesPlan("skip", reason=SVC.SKIPPED_NO_OPENSEARCH)
        step = migration.run_search_value_copies_step({}, args, "p", None, "us-east-1", True, plan=plan)
        assert step.rc == 0 and "OpenSearch is not enabled" in step.outcome
