# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The v2.6 to v2.7 ``vectorBackfill`` step asks the reindexer to skip files already indexed (#2165).

The step (infra/deploymentDataMigration/v2.6_to_v2.7/upgrade/v2.6_to_v2.7_migration.py) is tested from the
backend's side because the migration tree carries no committed tests (infra Development Rule 6).
By default the payload carries ``skipIndexed: true``; ``--reanalyze-all`` and ``--clear-vectors`` omit it.
"""

import importlib.util
import pathlib
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[4]
UPGRADE_DIR = REPO_ROOT / "infra" / "deploymentDataMigration" / "v2.6_to_v2.7" / "upgrade"


def _load():
    sys.path.insert(0, str(UPGRADE_DIR))
    try:
        spec = importlib.util.spec_from_file_location("v26_to_v27_migration_for_skip_tests",
                                                      UPGRADE_DIR / "v2.6_to_v2.7_migration.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(str(UPGRADE_DIR))


M = _load()


def _run_step(reanalyze_all=False, clear_vectors=False, dry_run=False, body=None):
    plan = SimpleNamespace(action='run', function_name='vectorReindexer-test', reason='')
    result = {'statusCode': 200, 'body': body or {
        'operation': 'enqueue', 'reindexRunId': 'r1', 'phase': 'done', 'dryRun': dry_run, 'deleted': 0,
        'enqueued': 3, 'chunks': 1, 'continued': False, 'invocations': 1, 'skipped': 2}}
    args = SimpleNamespace(limit=None, async_invoke=False)
    with patch.object(M, 'plan_vector_backfill', return_value=plan), \
            patch.object(M, '_session', return_value=MagicMock()), \
            patch.object(M, 'invoke_vector_reindexer', return_value=result) as invoke:
        step = M.run_vector_backfill_step(
            {}, args, 'p', None, 'us-east-1', dry_run, clear_vectors,
            state=MagicMock(), reanalyze_all=reanalyze_all)
    return step, invoke.call_args.args[2]


@pytest.mark.unit
class TestSkipIndexedPayload:
    def test_the_default_run_skips_files_already_indexed(self):
        step, payload = _run_step()
        assert step.rc == 0
        assert payload == {'operation': 'enqueue', 'dryRun': False, 'refreshLocationIndex': True, 'skipIndexed': True}

    def test_a_dry_run_sends_the_flag_too_so_the_second_dry_run_counts_zero(self):
        _step, payload = _run_step(dry_run=True)
        assert payload == {'operation': 'enqueue', 'dryRun': True, 'refreshLocationIndex': True, 'skipIndexed': True}

    def test_reanalyze_all_sends_no_flag(self):
        _step, payload = _run_step(reanalyze_all=True)
        assert payload == {'operation': 'enqueue', 'dryRun': False, 'refreshLocationIndex': True}

    def test_clear_vectors_sends_no_flag_and_clears(self):
        _step, payload = _run_step(clear_vectors=True)
        assert payload == {'operation': 'both', 'dryRun': False, 'refreshLocationIndex': True}

    def test_the_builder_never_combines_the_flag_with_a_clear(self):
        assert M.build_vector_reindexer_payload(True, False, None, skip_indexed=True) == {
            'operation': 'both', 'dryRun': False, 'refreshLocationIndex': True}
        assert M.build_vector_reindexer_payload(False, False, 5, skip_indexed=True) == {
            'operation': 'enqueue', 'dryRun': False, 'limit': 5, 'refreshLocationIndex': True, 'skipIndexed': True}

    def test_the_other_caller_of_the_builder_is_unchanged(self):
        # metadataBackfill (vector search off) builds its payload without skipIndexed: the reindexer
        # refuses skipIndexed while vector search is off.
        assert M.build_vector_reindexer_payload(False, True) == {'operation': 'enqueue', 'dryRun': True, 'refreshLocationIndex': True}


@pytest.mark.unit
class TestFlagAndSummary:
    def test_the_parser_has_reanalyze_all_off_by_default(self):
        parser = M.build_parser()
        assert parser.parse_args(['--config', 'c.json']).reanalyze_all is False
        assert parser.parse_args(['--config', 'c.json', '--reanalyze-all']).reanalyze_all is True

    def test_the_summary_prints_the_skipped_count(self):
        with patch.object(M, 'logger') as log:
            M.describe_vector_backfill_result(
                {'statusCode': 200, 'body': {'reindexRunId': 'r1', 'chunks': 1, 'phase': 'done', 'deleted': 0,
                                             'enqueued': 3, 'invocations': 1, 'continued': False,
                                             'skipped': 2}},
                'fn', False, False, skip_indexed=True)
        text = "\n".join(str(c.args[0]) for c in log.info.call_args_list)
        assert "Skipped:" in text and "2 file(s) already indexed" in text
