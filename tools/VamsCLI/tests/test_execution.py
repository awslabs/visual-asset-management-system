"""Tests for execution operations commands (list, details, logs, abort, rerun, permanent-delete)."""

import json
import pytest
from unittest.mock import patch

from vamscli.main import cli
from vamscli.utils.exceptions import (
    ExecutionNotFoundError, ExecutionInProgressError, InvalidExecutionDataError,
)


class TestExecutionList:
    def test_list_shows_output_target(self, cli_runner, generic_command_mocks):
        """The list projects the run's output target (from the execution's configuration row), so the
        CLI reports where the outputs landed without a second call."""
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].list_executions.return_value = {
                'message': {'Items': [{'workflowExecutionId': 'e1', 'workflowId': 'wf1',
                                       'workflowDatabaseId': 'db1', 'executionStatus': 'SUCCEEDED',
                                       'outputLocationType': 'asset',
                                       'outputAssetId': 'aOut', 'outputDatabaseId': 'dbOut'}]}}
            result = cli_runner.invoke(cli, ['execution', 'list'])
            assert result.exit_code == 0
            assert 'Output Type: asset' in result.output
            assert 'dbOut:aOut' in result.output

    def test_trigger_type_is_forwarded_verbatim_including_system_reindex(self, cli_runner, generic_command_mocks):
        """The filter is a stored-form equality on the server, so the CLI must not normalise it."""
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].list_executions.return_value = {'message': {'Items': []}}
            result = cli_runner.invoke(cli, ['execution', 'list', '--trigger-type', 'System-Reindex'])
            assert result.exit_code == 0, result.output
            params = mocks['api_client'].list_executions.call_args.kwargs['params']
            assert params['triggerType'] == 'System-Reindex'

    def test_trigger_type_help_names_the_three_stored_values(self, cli_runner):
        result = cli_runner.invoke(cli, ['execution', 'list', '--help'])
        assert result.exit_code == 0
        # Click rewraps help text, so compare on a whitespace-normalised view.
        assert 'Manual / File-Upload / System-Reindex' in " ".join(result.output.split())

    def test_list_omits_output_target_for_results_only(self, cli_runner, generic_command_mocks):
        """A results-only run writes no files and has no destination asset, so the output lines are
        omitted rather than printed as N/A."""
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].list_executions.return_value = {
                'message': {'Items': [{'workflowExecutionId': 'e1', 'workflowId': 'wf1',
                                       'workflowDatabaseId': 'db1',
                                       'executionStatus': 'SUCCEEDED'}]}}
            result = cli_runner.invoke(cli, ['execution', 'list'])
            assert result.exit_code == 0
            assert 'Output Type:' not in result.output
            assert 'Output Asset:' not in result.output

    def test_list_success(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].list_executions.return_value = {
                'message': {'Items': [{'workflowExecutionId': 'e1', 'workflowId': 'wf1',
                                       'workflowDatabaseId': 'db1', 'executionStatus': 'SUCCEEDED'}]}}
            result = cli_runner.invoke(cli, ['execution', 'list'])
            assert result.exit_code == 0
            assert 'e1' in result.output

    def test_list_filters_passed(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].list_executions.return_value = {'message': {'Items': []}}
            result = cli_runner.invoke(cli, [
                'execution', 'list', '-w', 'wf1', '--status', 'RUNNING', '--group-id', 'grp1'])
            assert result.exit_code == 0
            params = mocks['api_client'].list_executions.call_args.kwargs['params']
            assert params['workflowId'] == 'wf1'
            assert params['status'] == 'RUNNING'
            assert params['groupId'] == 'grp1'

    def test_list_json_output(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].list_executions.return_value = {
                'message': {'Items': [{'workflowExecutionId': 'e1'}]}}
            result = cli_runner.invoke(cli, ['execution', 'list', '--json-output'])
            assert result.exit_code == 0
            data = json.loads(result.output)
            assert data['Items'][0]['workflowExecutionId'] == 'e1'

    def test_list_empty_page_surfaces_next_token(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].list_executions.return_value = {
                'message': {'Items': [], 'NextToken': 'tok-abc'}}
            result = cli_runner.invoke(cli, ['execution', 'list', '--status', 'FAILED'])
            assert result.exit_code == 0
            assert 'tok-abc' in result.output
            assert 'more pages available' in result.output

    def test_list_auto_paginate(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].list_executions.side_effect = [
                {'message': {'Items': [{'workflowExecutionId': 'e1'}], 'NextToken': 'tok'}},
                {'message': {'Items': [{'workflowExecutionId': 'e2'}]}},
            ]
            result = cli_runner.invoke(cli, ['execution', 'list', '--auto-paginate'])
            assert result.exit_code == 0
            assert mocks['api_client'].list_executions.call_count == 2

    def test_list_auto_paginate_max_items_keeps_the_token(self, cli_runner, generic_command_mocks):
        """A script chunking a large deployment resumes from the outstanding token; without it the
        next chunk has to re-walk every page already fetched."""
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].list_executions.return_value = {
                'message': {'Items': [{'workflowExecutionId': 'e1'}], 'NextToken': 'tok-resume'}}
            result = cli_runner.invoke(cli, [
                'execution', 'list', '--auto-paginate', '--max-items', '1', '--json-output'])
            assert result.exit_code == 0
            assert mocks['api_client'].list_executions.call_count == 1
            data = json.loads(result.output)
            assert data['NextToken'] == 'tok-resume'
            assert '--starting-token tok-resume' in data['note']

    def test_list_auto_paginate_omits_the_token_when_the_walk_completed(self, cli_runner,
                                                                      generic_command_mocks):
        # A token on a completed walk would send the caller after a page that does not exist.
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].list_executions.return_value = {
                'message': {'Items': [{'workflowExecutionId': 'e1'}]}}
            result = cli_runner.invoke(cli, [
                'execution', 'list', '--auto-paginate', '--json-output'])
            assert result.exit_code == 0
            data = json.loads(result.output)
            assert 'NextToken' not in data and 'note' not in data

    def test_list_no_setup(self, cli_runner, no_setup_command_mocks):
        with no_setup_command_mocks('execution'):
            result = cli_runner.invoke(cli, ['execution', 'list'])
            assert result.exit_code != 0


# The two bounds the service reports when a page comes back shorter than pageSize. Both are the
# service's own wording, kept verbatim so a test double is the same shape the endpoint returns.
_ENTITY_BOUND_WARNING = (
    "This page reached the limit of 500 distinct assets resolved for permission checks, so some "
    "executions were not evaluated and are not listed. Narrow the filters or continue with "
    "NextToken to see the rest.")
_WORK_BUDGET_WARNING = (
    "This page stopped at its per-request work budget after reading 20 pages of the execution "
    "index, so executions that match may not be listed. Narrow the filters or continue with "
    "NextToken to see the rest.")


class TestExecutionListWarnings:
    """A short page is a stated bound, not an absence of matches.

    The service fills a page by walking its query and stops on either of two bounds — the cap on
    distinct assets resolved for permission checks, or the per-request work budget — naming whichever
    fired in `warnings`. Human-readable output printed neither, so both bounds were invisible outside
    --json-output and a short page read as "that is all there is".
    """

    def test_both_bounds_are_rendered(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].list_executions.return_value = {
                'message': {'Items': [{'workflowExecutionId': 'e1'}],
                            'warnings': [_ENTITY_BOUND_WARNING, _WORK_BUDGET_WARNING]}}
            result = cli_runner.invoke(cli, ['execution', 'list'])
            assert result.exit_code == 0
            assert 'Warnings (2)' in result.output
            assert 'distinct assets resolved for permission checks' in result.output
            assert 'per-request work budget' in result.output

    def test_an_empty_page_with_a_token_still_renders_the_bound(self, cli_runner,
                                                                generic_command_mocks):
        """The case the CLI most needed it: 0 rows plus a continuation. Without the block the output
        is "No executions on this page", which reads as a filter that matched nothing."""
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].list_executions.return_value = {
                'message': {'Items': [], 'NextToken': 'tok-abc',
                            'warnings': [_WORK_BUDGET_WARNING]}}
            result = cli_runner.invoke(cli, ['execution', 'list', '--status', 'ABORTED'])
            assert result.exit_code == 0
            assert 'No executions on this page' in result.output
            assert 'tok-abc' in result.output
            assert 'per-request work budget' in result.output

    def test_an_empty_page_with_no_token_still_renders_the_bound(self, cli_runner,
                                                                 generic_command_mocks):
        # A bound can fire on a query the index reported as exhausted, so there is no token to hint
        # that the listing is incomplete — the warning is then the only signal.
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].list_executions.return_value = {
                'message': {'Items': [], 'warnings': [_ENTITY_BOUND_WARNING]}}
            result = cli_runner.invoke(cli, ['execution', 'list'])
            assert result.exit_code == 0
            assert 'No executions found.' in result.output
            assert 'distinct assets resolved for permission checks' in result.output

    def test_a_clean_page_prints_no_warnings_header(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].list_executions.return_value = {
                'message': {'Items': [{'workflowExecutionId': 'e1'}]}}
            result = cli_runner.invoke(cli, ['execution', 'list'])
            assert result.exit_code == 0
            assert 'Warnings' not in result.output

    def test_json_output_carries_both_bounds_in_order(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].list_executions.return_value = {
                'message': {'Items': [], 'NextToken': 'tok',
                            'warnings': [_ENTITY_BOUND_WARNING, _WORK_BUDGET_WARNING]}}
            result = cli_runner.invoke(cli, ['execution', 'list', '--json-output'])
            assert result.exit_code == 0
            data = json.loads(result.output)
            # The entity bound stays at index 0: it is the pre-existing message and callers index it.
            assert data['warnings'] == [_ENTITY_BOUND_WARNING, _WORK_BUDGET_WARNING]

    def test_auto_paginate_accumulates_every_page_deduplicated(self, cli_runner,
                                                               generic_command_mocks):
        """The aggregate is rebuilt from the accumulated items alone, so each page's warnings have to
        be collected explicitly or a 200-page walk loses every bound that fired."""
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].list_executions.side_effect = [
                {'message': {'Items': [{'workflowExecutionId': 'e1'}], 'NextToken': 't1',
                             'warnings': [_ENTITY_BOUND_WARNING]}},
                {'message': {'Items': [{'workflowExecutionId': 'e2'}],
                             'warnings': [_ENTITY_BOUND_WARNING, _WORK_BUDGET_WARNING]}},
            ]
            result = cli_runner.invoke(cli, ['execution', 'list', '--auto-paginate',
                                             '--json-output'])
            assert result.exit_code == 0
            data = json.loads(result.output)
            assert data['totalItems'] == 2
            # Reported once each, in the order first seen.
            assert data['warnings'] == [_ENTITY_BOUND_WARNING, _WORK_BUDGET_WARNING]

    def test_auto_paginate_renders_the_accumulated_bounds(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].list_executions.return_value = {
                'message': {'Items': [{'workflowExecutionId': 'e1'}],
                            'warnings': [_WORK_BUDGET_WARNING]}}
            result = cli_runner.invoke(cli, ['execution', 'list', '--auto-paginate'])
            assert result.exit_code == 0
            assert 'Warnings (1)' in result.output
            assert 'per-request work budget' in result.output

    def test_auto_paginate_clean_walk_adds_no_warnings_key(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].list_executions.return_value = {
                'message': {'Items': [{'workflowExecutionId': 'e1'}]}}
            result = cli_runner.invoke(cli, ['execution', 'list', '--auto-paginate',
                                             '--json-output'])
            assert result.exit_code == 0
            assert 'warnings' not in json.loads(result.output)


class TestExecutionListAppliedDateWindow:
    """The listing is lower-bounded by start date, and every page echoes the bound applied.

    The service substitutes a 90-day default when the caller sets none, so an older execution is
    absent by design. That echo is the only statement of which window was used: dropping it, or
    never rendering it, turns a bounded listing into what reads as the complete history.
    """

    _START = '2026-06-03T00:00:00Z'
    _END = '2026-09-01T00:00:00Z'

    def test_single_page_renders_the_applied_window(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].list_executions.return_value = {
                'message': {'Items': [{'workflowExecutionId': 'e1'}],
                            'filterStartDate': self._START}}
            result = cli_runner.invoke(cli, ['execution', 'list'])
            assert result.exit_code == 0
            assert self._START in result.output

    def test_empty_page_renders_the_applied_window(self, cli_runner, generic_command_mocks):
        """The case it matters most: "No executions found." on a defaulted 90-day window reads as
        "no such execution" when the run is simply older than the bound."""
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].list_executions.return_value = {
                'message': {'Items': [], 'filterStartDate': self._START}}
            result = cli_runner.invoke(cli, ['execution', 'list'])
            assert result.exit_code == 0
            assert 'No executions found.' in result.output
            assert self._START in result.output

    def test_upper_bound_is_rendered_when_the_caller_set_one(self, cli_runner,
                                                             generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].list_executions.return_value = {
                'message': {'Items': [{'workflowExecutionId': 'e1'}],
                            'filterStartDate': self._START, 'filterEndDate': self._END}}
            result = cli_runner.invoke(cli, ['execution', 'list'])
            assert result.exit_code == 0
            assert self._START in result.output
            assert self._END in result.output

    def test_a_response_without_the_echo_renders_no_window_line(self, cli_runner,
                                                               generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].list_executions.return_value = {
                'message': {'Items': [{'workflowExecutionId': 'e1'}]}}
            result = cli_runner.invoke(cli, ['execution', 'list'])
            assert result.exit_code == 0
            assert 'Start date filter applied' not in result.output

    def test_auto_paginate_carries_the_echo_into_the_aggregate(self, cli_runner,
                                                               generic_command_mocks):
        """The aggregate is rebuilt from the accumulated items, so the echo has to be carried across
        explicitly — otherwise the one mode whose purpose is a complete listing is the only one that
        never states its own bounds."""
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].list_executions.side_effect = [
                {'message': {'Items': [{'workflowExecutionId': 'e1'}], 'NextToken': 't1',
                             'filterStartDate': self._START, 'filterEndDate': self._END}},
                {'message': {'Items': [{'workflowExecutionId': 'e2'}],
                             'filterStartDate': self._START, 'filterEndDate': self._END}},
            ]
            result = cli_runner.invoke(cli, ['execution', 'list', '--auto-paginate',
                                             '--json-output'])
            assert result.exit_code == 0
            data = json.loads(result.output)
            assert data['totalItems'] == 2
            assert data['filterStartDate'] == self._START
            assert data['filterEndDate'] == self._END

    def test_auto_paginate_renders_the_carried_window(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].list_executions.return_value = {
                'message': {'Items': [{'workflowExecutionId': 'e1'}],
                            'filterStartDate': self._START}}
            result = cli_runner.invoke(cli, ['execution', 'list', '--auto-paginate'])
            assert result.exit_code == 0
            assert self._START in result.output

    def test_auto_paginate_adds_no_window_keys_when_the_service_echoed_none(
            self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].list_executions.return_value = {
                'message': {'Items': [{'workflowExecutionId': 'e1'}]}}
            result = cli_runner.invoke(cli, ['execution', 'list', '--auto-paginate',
                                             '--json-output'])
            assert result.exit_code == 0
            data = json.loads(result.output)
            assert 'filterStartDate' not in data
            assert 'filterEndDate' not in data


class TestExecutionDetails:
    def test_details_success(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_details.return_value = {
                'message': {'workflowExecutionId': 'e1', 'workflowId': 'wf1', 'workflowDatabaseId': 'db1',
                            'executionStatus': 'SUCCEEDED',
                            'pipelines': [{'name': 'p1', 'executionStatus': 'SUCCEEDED'}],
                            'inputFiles': [{'databaseId': 'db1', 'assetId': 'a1', 'inputAssetFileKey': '/f.glb'}],
                            'outputs': {'files': [{'relativeFilePath': '/out.glb'}]}}}
            result = cli_runner.invoke(cli, ['execution', 'details', 'e1'])
            assert result.exit_code == 0
            assert 'e1' in result.output
            assert 'p1' in result.output

    def test_details_not_found(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_details.side_effect = ExecutionNotFoundError("nope")
            result = cli_runner.invoke(cli, ['execution', 'details', 'bad'])
            assert result.exit_code != 0

    @pytest.mark.parametrize("current, expected", [
        (True, 'Workflow version: 3 (latest)\n'),
        (False, 'Workflow version: 3 (superseded)\n'),
        (None, 'Workflow version: 3\n'),
    ])
    def test_details_shows_the_workflow_version_the_run_started_on(
            self, cli_runner, generic_command_mocks, current, expected):
        with generic_command_mocks('execution') as mocks:
            result = self._details(mocks, cli_runner, {
                'workflowExecutionId': 'e1', 'workflowVersion': 3,
                'workflowVersionCurrent': current})
            assert result.exit_code == 0
            assert expected in result.output

    def test_details_says_when_a_run_recorded_no_workflow_version(self, cli_runner,
                                                                   generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            result = self._details(mocks, cli_runner, {
                'workflowExecutionId': 'e1', 'workflowVersion': None,
                'workflowVersionCurrent': None})
            assert result.exit_code == 0
            assert 'Workflow version: not recorded' in result.output

    def test_details_omits_the_version_line_when_the_service_does_not_report_it(
            self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            result = self._details(mocks, cli_runner, {'workflowExecutionId': 'e1'})
            assert result.exit_code == 0
            assert 'Workflow version' not in result.output

    def test_details_json_output_passes_the_workflow_version_fields_through(
            self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_details.return_value = {'message': {
                'workflowExecutionId': 'e1', 'workflowVersion': 3, 'workflowVersionCurrent': False}}
            result = cli_runner.invoke(cli, ['execution', 'details', 'e1', '--json-output'])
            assert result.exit_code == 0
            data = json.loads(result.output)
            assert data['workflowVersion'] == 3
            assert data['workflowVersionCurrent'] is False

    def _details(self, mocks, cli_runner, message):
        mocks['api_client'].get_execution_details.return_value = {'message': message}
        return cli_runner.invoke(cli, ['execution', 'details', 'e1'])

    def test_details_marks_a_truncated_input_section(self, cli_runner, generic_command_mocks):
        """A shortened section must be marked where it is rendered — a user must never read a partial
        list as the complete set."""
        with generic_command_mocks('execution') as mocks:
            result = self._details(mocks, cli_runner, {
                'workflowExecutionId': 'e1',
                'inputFiles': [{'databaseId': 'db1', 'assetId': 'a1', 'inputAssetFileKey': '/f.glb'}],
                'truncatedCollections': ['inputFiles']})
            assert result.exit_code == 0
            assert 'Input files (1) [PARTIAL - more rows exist]' in result.output

    def test_details_does_not_mark_a_complete_section(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            result = self._details(mocks, cli_runner, {
                'workflowExecutionId': 'e1',
                'inputFiles': [{'databaseId': 'db1', 'assetId': 'a1', 'inputAssetFileKey': '/f.glb'}],
                'truncatedCollections': []})
            assert result.exit_code == 0
            assert 'PARTIAL' not in result.output
            assert 'Truncated collections' not in result.output

    def test_details_reports_metadata_counts_and_their_truncation(self, cli_runner,
                                                                  generic_command_mocks):
        """The rows themselves are only in --json-output, so the counts (and their partial state) are
        what makes a truncated metadata section visible in CLI output."""
        with generic_command_mocks('execution') as mocks:
            result = self._details(mocks, cli_runner, {
                'workflowExecutionId': 'e1',
                'inputMetadata': [{'assetId': 'a1', 'metadata': {'k': 'v'}}],
                'inputDatabaseMetadata': [{'databaseId': 'src', 'metadata': {'k': 'v'}}],
                'truncatedCollections': ['inputMetadata']})
            assert result.exit_code == 0
            assert 'Input metadata: 1 row(s) [PARTIAL - more rows exist]' in result.output
            # The database collection was NOT truncated, so it carries no marker.
            assert 'Input database metadata: 1 row(s)\n' in result.output

    def test_details_shows_the_config_body_s3_location_when_truncated(self, cli_runner,
                                                                     generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            result = self._details(mocks, cli_runner, {
                'workflowExecutionId': 'e1',
                'pipelines': [{'name': 'p1', 'executionStatus': 'SUCCEEDED',
                               'renderedConfigTruncated': True,
                               'renderedConfigLocation': {'bucket': 'run-bkt',
                                                          'key': 'executions/e1/input/1/config.json'}}]})
            assert result.exit_code == 0
            assert 'Config body: truncated in this response' in result.output
            assert 's3://run-bkt/executions/e1/input/1/config.json' in result.output
            assert 'Run bucket ID' not in result.output

    def test_details_names_the_run_bucket_registration_when_recorded(self, cli_runner,
                                                                     generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            result = self._details(mocks, cli_runner, {
                'workflowExecutionId': 'e1',
                'pipelines': [{'name': 'p1', 'executionStatus': 'SUCCEEDED',
                               'renderedConfigLocation': {'bucket': 'run-bkt',
                                                          'key': 'vams/executions/e1/input/1/config.json',
                                                          'bucketId': 'reg-1',
                                                          'relativeKey': 'executions/e1/input/1/config.json'}}]})
            assert result.exit_code == 0
            assert 's3://run-bkt/vams/executions/e1/input/1/config.json' in result.output
            assert 'Run bucket ID: reg-1' in result.output

    def test_details_omits_the_config_location_when_not_truncated(self, cli_runner,
                                                                  generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            result = self._details(mocks, cli_runner, {
                'workflowExecutionId': 'e1',
                'pipelines': [{'name': 'p1', 'executionStatus': 'SUCCEEDED',
                               'renderedConfigTruncated': False}]})
            assert result.exit_code == 0
            assert 'Config body' not in result.output
            assert 's3://' not in result.output

    def test_details_lists_every_captured_source_database_not_just_the_named_one(
            self, cli_runner, generic_command_mocks):
        """A run WITH input files derives its databases from those files, so the named id is empty
        while the captured list is what the run read. Rendering only the named id would report no
        database metadata source at all."""
        with generic_command_mocks('execution') as mocks:
            result = self._details(mocks, cli_runner, {
                'workflowExecutionId': 'e1',
                'metadataSourceDatabaseId': '',
                'metadataSourceDatabases': ['db-a', 'db-b'],
                'metadataSourceAssets': []})
            assert result.exit_code == 0
            assert 'Metadata sources:' in result.output
            assert 'Databases captured: db-a, db-b' in result.output
            assert 'Named database' not in result.output

    def test_details_shows_the_named_database_and_source_assets(self, cli_runner,
                                                               generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            result = self._details(mocks, cli_runner, {
                'workflowExecutionId': 'e1',
                'metadataSourceDatabaseId': 'src-db',
                'metadataSourceDatabases': ['src-db'],
                'metadataSourceAssets': [{'databaseId': 'src-db', 'assetId': 'a1'}]})
            assert result.exit_code == 0
            assert 'Named database: src-db' in result.output
            assert 'Asset: src-db:a1' in result.output

    def test_details_omits_the_source_section_when_the_run_read_none(self, cli_runner,
                                                                    generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            result = self._details(mocks, cli_runner, {
                'workflowExecutionId': 'e1',
                'metadataSourceDatabaseId': '',
                'metadataSourceDatabases': [],
                'metadataSourceAssets': []})
            assert result.exit_code == 0
            assert 'Metadata sources:' not in result.output

    def test_details_marks_truncated_database_metadata_independently(self, cli_runner,
                                                                    generic_command_mocks):
        """inputDatabaseMetadata is trimmed on its own, so it must carry its own marker rather than
        inheriting the asset/file collection's state."""
        with generic_command_mocks('execution') as mocks:
            result = self._details(mocks, cli_runner, {
                'workflowExecutionId': 'e1',
                'inputMetadata': [{'assetId': 'a1'}],
                'inputDatabaseMetadata': [{'databaseId': 'src'}],
                'truncatedCollections': ['inputDatabaseMetadata']})
            assert result.exit_code == 0
            assert 'Input metadata: 1 row(s)\n' in result.output
            assert 'Input database metadata: 1 row(s) [PARTIAL - more rows exist]' in result.output
            assert 'Truncated collections: inputDatabaseMetadata' in result.output

    def test_details_flags_an_empty_but_truncated_database_metadata_collection(
            self, cli_runner, generic_command_mocks):
        """Zero rows with the collection named as truncated is not "no database metadata" — it is a
        section the response could not carry, and must not read as complete."""
        with generic_command_mocks('execution') as mocks:
            result = self._details(mocks, cli_runner, {
                'workflowExecutionId': 'e1',
                'inputDatabaseMetadata': [],
                'truncatedCollections': ['inputDatabaseMetadata']})
            assert result.exit_code == 0
            assert 'Input database metadata: 0 row(s) [PARTIAL - more rows exist]' in result.output

    def test_details_default_sends_no_query_parameters(self, cli_runner, generic_command_mocks):
        """The default call is the cheap one: no includeSubExecutions, so the server derives no
        stage status and reads no Step Functions history."""
        with generic_command_mocks('execution') as mocks:
            result = self._details(mocks, cli_runner, {'workflowExecutionId': 'e1'})
            assert result.exit_code == 0, result.output
            call = mocks['api_client'].get_execution_details.call_args
            assert call.args == ('e1',)
            assert call.kwargs['params'] is None

    def test_details_include_sub_executions_sends_the_flag(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_details.return_value = {
                'message': {'workflowExecutionId': 'e1'}}
            result = cli_runner.invoke(cli, ['execution', 'details', 'e1', '--include-sub-executions'])
            assert result.exit_code == 0, result.output
            call = mocks['api_client'].get_execution_details.call_args
            assert call.args == ('e1',)
            assert call.kwargs['params'] == {'includeSubExecutions': 'true'}

    def test_details_renders_sub_processes_with_stage_status(self, cli_runner, generic_command_mocks):
        """A registered sub-process and its stages reach the human-readable output — status, span,
        a caught failure marked as such, and the error text — so where inside a step a run failed is
        visible without --json-output."""
        with generic_command_mocks('execution') as mocks:
            result = self._details(mocks, cli_runner, {
                'workflowExecutionId': 'e1',
                'pipelines': [{'name': 'p1', 'executionStatus': 'FAILED', 'subExecutions': [{
                    'resourceType': 'stepFunctionsExecution', 'label': 'thumbnail processing',
                    'stageName': '', 'resourceName': 'PipelineJob_1', 'status': 'FAILED',
                    'startDate': '2026-09-11T10:00:00Z', 'stopDate': '2026-09-11T10:02:00Z',
                    'error': 'States.TaskFailed', 'cause': '', 'stageSource': 'definition',
                    'stagesTruncated': False, 'historyTruncated': False,
                    'stages': [
                        {'stageName': 'ConstructPipelineTask', 'stateType': 'Task',
                         'status': 'SUCCEEDED', 'startDate': '2026-09-11T10:00:00Z',
                         'stopDate': '2026-09-11T10:00:05Z', 'error': '', 'cause': '', 'attempts': 1},
                        {'stageName': 'Preview3dThumbnailBatchJob', 'stateType': 'Task',
                         'status': 'FAILED', 'caught': True, 'startDate': '2026-09-11T10:00:05Z',
                         'stopDate': '2026-09-11T10:02:00Z', 'error': 'States.TaskFailed',
                         'cause': 'Essential container in task exited', 'attempts': 1,
                         'batch': {'jobId': 'j-1', 'logStreamName': 'thumb/default/abc'}},
                    ]}]}]})
            assert result.exit_code == 0, result.output
            assert 'Sub-processes (1):' in result.output
            assert 'thumbnail processing (PipelineJob_1) [FAILED]' in result.output
            assert 'ConstructPipelineTask [SUCCEEDED] 2026-09-11T10:00:00Z → 2026-09-11T10:00:05Z' in result.output
            assert 'Preview3dThumbnailBatchJob [FAILED (caught)]' in result.output
            assert 'States.TaskFailed' in result.output

    def test_details_renders_the_available_log_sources(self, cli_runner, generic_command_mocks):
        """Every log source the step has is listed with the logId that `execution logs --log-id`
        takes; a source with no stage shows '-' so the columns stay readable."""
        with generic_command_mocks('execution') as mocks:
            result = self._details(mocks, cli_runner, {
                'workflowExecutionId': 'e1',
                'pipelines': [{'name': 'p1', 'executionStatus': 'SUCCEEDED', 'availableLogs': [
                    # pragma: allowlist nextline secret
                    {'logId': '3f9a0c1d2e4b5a67', 'kind': 'invocation', 'label': 'vams-open',
                     'sourceType': 'lambda', 'stageName': '', 'logGroupName': '/aws/lambda/vams-open',
                     'logStreamName': '', 'logStreamPrefix': ''},
                    # pragma: allowlist nextline secret
                    {'logId': '9b8c7d6e5f4a3b21', 'kind': 'registered', 'label': 'Batch container',
                     'sourceType': 'batch', 'stageName': 'Preview3dThumbnailBatchJob',
                     'logGroupName': '/aws/batch/job', 'logStreamName': '',
                     'logStreamPrefix': 'thumb/default/'},
                ]}]})
            assert result.exit_code == 0, result.output
            assert 'Logs available (2):' in result.output
            assert '3f9a0c1d2e4b5a67  invocation  lambda  -  /aws/lambda/vams-open' in result.output
            assert ('9b8c7d6e5f4a3b21  registered  batch  Preview3dThumbnailBatchJob  /aws/batch/job'
                    in result.output)

    def test_details_marks_truncated_sub_process_reporting_and_shows_warnings(
            self, cli_runner, generic_command_mocks):
        """A capped read is marked where it is rendered, and a best-effort failure (a throttled
        describe) is shown rather than swallowed, so a short stage list is never read as complete."""
        with generic_command_mocks('execution') as mocks:
            result = self._details(mocks, cli_runner, {
                'workflowExecutionId': 'e1',
                'pipelines': [{'name': 'p1', 'executionStatus': 'RUNNING',
                               'subExecutions': [{'resourceType': 'stepFunctionsExecution',
                                                  'label': 'potree processing', 'resourceName': 'PJ_2',
                                                  'status': 'RUNNING', 'startDate': '2026-09-11T10:00:00Z',
                                                  'stopDate': '', 'error': '', 'cause': '',
                                                  'stageSource': 'history', 'stagesTruncated': True,
                                                  'historyTruncated': True, 'stages': []}],
                               'subExecutionsTruncated': True,
                               'subExecutionWarnings': ['DescribeStateMachine throttled for PJ_2']}]})
            assert result.exit_code == 0, result.output
            assert '(stages truncated in this response)' in result.output
            assert '(history truncated: later stages may be missing)' in result.output
            assert '(Sub-processes truncated in this response)' in result.output
            assert 'Sub-process warning: DescribeStateMachine throttled for PJ_2' in result.output

    def test_details_omits_sub_process_sections_when_absent(self, cli_runner, generic_command_mocks):
        # Control: a step with neither key (a default call, or an SQS step) prints no empty headers.
        with generic_command_mocks('execution') as mocks:
            result = self._details(mocks, cli_runner, {
                'workflowExecutionId': 'e1',
                'pipelines': [{'name': 'p1', 'executionStatus': 'SUCCEEDED'}]})
            assert result.exit_code == 0, result.output
            assert 'Sub-processes' not in result.output
            assert 'Logs available' not in result.output


class TestExecutionDetailsMetadata:
    def test_input_collection_is_the_default(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_details_metadata.return_value = {'message': {
                'Items': [{'databaseId': 'db1', 'assetId': 'a1', 'filePath': '/f.glb',
                           'scope': 'asset', 'metadata': {'k': 'v'}, 'pipelineId': 'p1'}],
                'collection': 'input'}}
            result = cli_runner.invoke(cli, ['execution', 'details', 'metadata', 'e1'])
            assert result.exit_code == 0
            params = mocks['api_client'].get_execution_details_metadata.call_args.kwargs['params']
            assert params['collection'] == 'input'
            assert 'db1:a1/f.glb' in result.output
            assert 'scope=asset' in result.output
            assert '[p1]' in result.output

    def test_a_row_a_whole_asset_expansion_added_is_marked(self, cli_runner, generic_command_mocks):
        # The expanded file was context for the step, not one of its inputs; a row without the flag
        # (from a service that predates it) reads as not expanded.
        rows = [
            {'pipelineId': 'p1', 'databaseId': 'db1', 'assetId': 'a1', 'filePath': '/',
             'scope': 'asset', 'metadata': {'k': 'v'}, 'attributes': {}, 'expanded': False},
            {'pipelineId': 'p1', 'databaseId': 'db1', 'assetId': 'a1', 'filePath': '/m.glb',
             'scope': 'asset', 'metadata': {'k': 'v'}, 'attributes': {}, 'expanded': True},
            {'pipelineId': 'p1', 'databaseId': 'db1', 'assetId': 'a1', 'filePath': '/x.glb',
             'scope': 'asset', 'metadata': {'k': 'v'}},
        ]
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_details_metadata.return_value = {'message': {
                'Items': rows, 'collection': 'input'}}
            result = cli_runner.invoke(cli, ['execution', 'details', 'metadata', 'e1'])
            assert result.exit_code == 0, result.output
            lines = {line.split()[0]: line for line in result.output.splitlines()
                     if line.startswith('  db1:')}
            assert set(lines) == {'db1:a1/', 'db1:a1/m.glb', 'db1:a1/x.glb'}
            assert '(expanded)' in lines['db1:a1/m.glb']
            assert '(expanded)' not in lines['db1:a1/']
            assert '(expanded)' not in lines['db1:a1/x.glb']

    def test_json_output_carries_the_expanded_flag(self, cli_runner, generic_command_mocks):
        rows = [{'pipelineId': 'p1', 'databaseId': 'db1', 'assetId': 'a1', 'filePath': '/m.glb',
                 'scope': 'asset', 'metadata': {}, 'attributes': {'u': 'mm'}, 'expanded': True}]
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_details_metadata.return_value = {'message': {
                'Items': rows, 'collection': 'input'}}
            result = cli_runner.invoke(
                cli, ['execution', 'details', 'metadata', 'e1', '--json-output'])
            assert result.exit_code == 0, result.output
            assert json.loads(result.output)['Items'][0]['expanded'] is True

    def test_output_collection_renders_the_output_row_shape(self, cli_runner, generic_command_mocks):
        """The output collection's rows have different fields (targetFilePath/metadataKey/
        metadataValue), so rendering them with the input columns would print only '?'."""
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_details_metadata.return_value = {'message': {
                'Items': [{'targetFilePath': '/out.glb', 'metadataKey': 'triangles',
                           'metadataValue': '1200', 'pipelineId': 'p1'}],
                'collection': 'output'}}
            result = cli_runner.invoke(cli, [
                'execution', 'details', 'metadata', 'e1', '--collection', 'output'])
            assert result.exit_code == 0
            assert mocks['api_client'].get_execution_details_metadata.call_args.kwargs[
                'params']['collection'] == 'output'
            assert '/out.glb' in result.output
            assert 'triangles=1200' in result.output

    def test_output_rows_sharing_a_key_are_told_apart_by_type(self, cli_runner, generic_command_mocks):
        """A key written to one file as both file metadata and a file attribute is two rows; the
        table must show which is which, and --json-output must carry the field unchanged."""
        items = [
            {'targetFilePath': '/out.glb', 'metadataKey': 'units', 'metadataValue': 'mm',
             'metadataType': 'metadata', 'pipelineId': 'p1'},
            {'targetFilePath': '/out.glb', 'metadataKey': 'units', 'metadataValue': 'm',
             'metadataType': 'attribute', 'pipelineId': 'p1'},
        ]
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_details_metadata.return_value = {'message': {
                'Items': items, 'collection': 'output'}}
            result = cli_runner.invoke(cli, [
                'execution', 'details', 'metadata', 'e1', '--collection', 'output'])
            assert result.exit_code == 0
            assert 'type=metadata  units=mm' in result.output
            assert 'type=attribute  units=m' in result.output

            json_result = cli_runner.invoke(cli, [
                'execution', 'details', 'metadata', 'e1', '--collection', 'output', '--json-output'])
            assert json_result.exit_code == 0
            parsed = json.loads(json_result.output)
            assert [i['metadataType'] for i in parsed['Items']] == ['metadata', 'attribute']

    def test_input_database_collection_passed_through(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_details_metadata.return_value = {'message': {
                'Items': [], 'collection': 'inputDatabase'}}
            result = cli_runner.invoke(cli, [
                'execution', 'details', 'metadata', 'e1', '--collection', 'inputDatabase'])
            assert result.exit_code == 0
            assert mocks['api_client'].get_execution_details_metadata.call_args.kwargs[
                'params']['collection'] == 'inputDatabase'

    def test_unknown_collection_rejected_before_the_call(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            result = cli_runner.invoke(cli, [
                'execution', 'details', 'metadata', 'e1', '--collection', 'bogus'])
            assert result.exit_code != 0
            mocks['api_client'].get_execution_details_metadata.assert_not_called()

    def test_pipeline_id_filter_passed(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_details_metadata.return_value = {'message': {
                'Items': [], 'collection': 'input'}}
            result = cli_runner.invoke(cli, [
                'execution', 'details', 'metadata', 'e1', '--pipeline-id', 'p1'])
            assert result.exit_code == 0
            assert mocks['api_client'].get_execution_details_metadata.call_args.kwargs[
                'params']['pipelineId'] == 'p1'

    def test_page_size_above_the_cap_is_clamped(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_details_metadata.return_value = {'message': {
                'Items': [], 'collection': 'input'}}
            result = cli_runner.invoke(cli, [
                'execution', 'details', 'metadata', 'e1', '--page-size', '5000'])
            assert result.exit_code == 0
            assert mocks['api_client'].get_execution_details_metadata.call_args.kwargs[
                'params']['pageSize'] == 500

    def test_starting_token_resumes(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_details_metadata.return_value = {'message': {
                'Items': [], 'collection': 'input'}}
            result = cli_runner.invoke(cli, [
                'execution', 'details', 'metadata', 'e1', '--starting-token', 'tok-abc'])
            assert result.exit_code == 0
            assert mocks['api_client'].get_execution_details_metadata.call_args.kwargs[
                'params']['startingToken'] == 'tok-abc'

    def test_next_token_is_surfaced_for_manual_paging(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_details_metadata.return_value = {'message': {
                'Items': [{'databaseId': 'db1', 'assetId': 'a1', 'filePath': '/f.glb',
                           'scope': 'asset', 'metadata': {}}],
                'collection': 'input', 'NextToken': 'tok-next'}}
            result = cli_runner.invoke(cli, ['execution', 'details', 'metadata', 'e1'])
            assert result.exit_code == 0
            assert 'tok-next' in result.output

    def test_auto_paginate_stops_when_next_token_is_absent(self, cli_runner, generic_command_mocks):
        """NextToken absent is the ONLY end-of-walk signal, and every page's rows must be kept —
        a walk that stopped early or dropped a page would under-report the collection."""
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_details_metadata.side_effect = [
                {'message': {'Items': [{'databaseId': 'db1', 'assetId': 'a1', 'filePath': '/1',
                                        'scope': 'asset', 'metadata': {}}],
                             'collection': 'input', 'NextToken': 'tok1'}},
                {'message': {'Items': [{'databaseId': 'db1', 'assetId': 'a2', 'filePath': '/2',
                                        'scope': 'asset', 'metadata': {}}],
                             'collection': 'input'}},
            ]
            result = cli_runner.invoke(cli, [
                'execution', 'details', 'metadata', 'e1', '--auto-paginate', '--json-output'])
            assert result.exit_code == 0
            assert mocks['api_client'].get_execution_details_metadata.call_count == 2
            data = json.loads(result.output)
            assert [row['assetId'] for row in data['Items']] == ['a1', 'a2']
            # The second request resumes with the first page's token.
            second = mocks['api_client'].get_execution_details_metadata.call_args_list[1]
            assert second.kwargs['params']['startingToken'] == 'tok1'

    def test_auto_paginate_stops_at_max_items(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_details_metadata.return_value = {'message': {
                'Items': [{'databaseId': 'db1', 'assetId': 'a1', 'filePath': '/1',
                           'scope': 'asset', 'metadata': {}}],
                'collection': 'input', 'NextToken': 'tok'}}
            result = cli_runner.invoke(cli, [
                'execution', 'details', 'metadata', 'e1', '--auto-paginate', '--max-items', '1',
                '--json-output'])
            assert result.exit_code == 0
            assert mocks['api_client'].get_execution_details_metadata.call_count == 1
            data = json.loads(result.output)
            assert 'More may be available' in data['note']
            # The outstanding token is the only way to continue the walk.
            assert data['NextToken'] == 'tok'
            assert '--starting-token tok' in data['note']

    def test_auto_paginate_rejects_a_starting_token(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            result = cli_runner.invoke(cli, [
                'execution', 'details', 'metadata', 'e1', '--auto-paginate',
                '--starting-token', 'tok'])
            assert result.exit_code != 0
            mocks['api_client'].get_execution_details_metadata.assert_not_called()

    def test_json_output_is_the_page_payload(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_details_metadata.return_value = {'message': {
                'Items': [{'databaseId': 'db1', 'assetId': 'a1', 'filePath': '/f.glb',
                           'scope': 'asset', 'metadata': {'k': 'v'}, 'pipelineId': 'p1'}],
                'collection': 'input', 'NextToken': 'tok'}}
            result = cli_runner.invoke(cli, [
                'execution', 'details', 'metadata', 'e1', '--json-output'])
            assert result.exit_code == 0
            data = json.loads(result.output)
            assert data['collection'] == 'input'
            assert data['NextToken'] == 'tok'
            assert data['Items'][0]['metadata'] == {'k': 'v'}

    def test_not_found(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_details_metadata.side_effect = \
                ExecutionNotFoundError("nope")
            result = cli_runner.invoke(cli, ['execution', 'details', 'metadata', 'bad'])
            assert result.exit_code != 0

    def test_invalid_token_reports_the_collection_pinning(self, cli_runner, generic_command_mocks):
        """A token issued for one collection/pipelineId is refused by the service, so the error must
        say which inputs a resume has to match."""
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_details_metadata.side_effect = \
                InvalidExecutionDataError("startingToken is invalid.")
            result = cli_runner.invoke(cli, [
                'execution', 'details', 'metadata', 'e1', '--starting-token', 'stale'])
            assert result.exit_code != 0
            assert '--collection' in result.output

    @pytest.mark.parametrize('command, method', [
        ('metadata', 'get_execution_details_metadata'), ('files', 'get_execution_details_files')])
    def test_a_400_without_a_token_does_not_blame_a_token(self, cli_runner, generic_command_mocks, command,
                                                          method):
        """The route also answers 400 for an invalid --pipeline-id or --page-size."""
        with generic_command_mocks('execution') as mocks:
            getattr(mocks['api_client'], method).side_effect = InvalidExecutionDataError(
                "pipelineId is invalid.")
            result = cli_runner.invoke(cli, ['execution', 'details', command, 'e1', '--pipeline-id', 'x y'])
            assert result.exit_code != 0
            assert 'pipelineId is invalid' in result.output
            assert 'pagination token' not in result.output

    @pytest.mark.parametrize('command', ['metadata', 'files'])
    @pytest.mark.parametrize('option, value', [('--page-size', '0'), ('--page-size', '-5'),
                                               ('--max-items', '0')])
    def test_a_page_size_below_one_is_refused(self, cli_runner, generic_command_mocks, command, option, value):
        with generic_command_mocks('execution') as mocks:
            result = cli_runner.invoke(cli, ['execution', 'details', command, 'e1', option, value,
                                             '--auto-paginate'])
            assert result.exit_code == 2
            mocks['api_client'].get_execution_details_metadata.assert_not_called()
            mocks['api_client'].get_execution_details_files.assert_not_called()

    def test_empty_collection_message(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_details_metadata.return_value = {'message': {
                'Items': [], 'collection': 'output'}}
            result = cli_runner.invoke(cli, [
                'execution', 'details', 'metadata', 'e1', '--collection', 'output'])
            assert result.exit_code == 0
            assert 'No output metadata rows found.' in result.output

    def test_no_setup(self, cli_runner, no_setup_command_mocks):
        with no_setup_command_mocks('execution'):
            result = cli_runner.invoke(cli, ['execution', 'details', 'metadata', 'e1'])
            assert result.exit_code != 0


class TestExecutionLogs:
    def test_logs_truncated_success(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_logs.return_value = {
                'message': {'mode': 'truncated', 'executionLog': 'log text', 'executionError': ''}}
            result = cli_runner.invoke(cli, ['execution', 'logs', 'e1'])
            assert result.exit_code == 0
            assert 'log text' in result.output
            assert mocks['api_client'].get_execution_logs.call_args.kwargs['params']['mode'] == 'truncated'

    def test_logs_full_mode(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_logs.return_value = {
                'message': {'mode': 'full', 'events': [{'timestamp': 1, 'message': 'evt'}]}}
            result = cli_runner.invoke(cli, ['execution', 'logs', 'e1', '--mode', 'full', '--limit', '10'])
            assert result.exit_code == 0
            params = mocks['api_client'].get_execution_logs.call_args.kwargs['params']
            assert params['mode'] == 'full'
            assert params['limit'] == 10

    def test_logs_not_found(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_logs.side_effect = ExecutionNotFoundError("nope")
            result = cli_runner.invoke(cli, ['execution', 'logs', 'bad'])
            assert result.exit_code != 0

    @pytest.mark.parametrize("option,value", [
        ('--filter-pattern', 'ERROR'),
        ('--limit', '500'),
        ('--start-time', '1'),
        ('--end-time', '2'),
        ('--next-token', 'tok'),
        ('--log-id', '3f9a0c1d2e4b5a67'),  # pragma: allowlist secret
        ('--stage-name', 'Convert'),
    ])
    def test_logs_rejects_a_full_mode_option_in_truncated_mode(self, cli_runner,
                                                               generic_command_mocks, option, value):
        """S6-TOOLS-017. `--mode` defaults to truncated, and these five were dropped there with no
        diagnostic. An operator typing `execution logs abc --limit 500 --filter-pattern ERROR` got the
        short stored log with no ERROR filtering, exit 0, and no mention that both options were
        discarded — so "no matching error events" was the conclusion.

        Rejected rather than warned: `output_warning` is suppressed under `--json-output`, which is
        exactly where an unfiltered log read as an empty result.
        The two source-scoped options (--log-id, --stage-name) read a live source, so they join the rule.
        """
        with generic_command_mocks('execution') as mocks:
            result = cli_runner.invoke(cli, ['execution', 'logs', 'e1', option, value])
            assert result.exit_code != 0
            mocks['api_client'].get_execution_logs.assert_not_called()
            assert option in result.output
            assert '--mode full' in result.output

    def test_logs_accepts_the_full_mode_options_with_full_mode(self, cli_runner,
                                                               generic_command_mocks):
        """Positive control for the rejection above: with --mode full every option reaches the API."""
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_logs.return_value = {'message': {'mode': 'full'}}
            result = cli_runner.invoke(cli, [
                'execution', 'logs', 'e1', '--mode', 'full', '--filter-pattern', 'ERROR',
                '--limit', '500', '--start-time', '1', '--end-time', '2', '--next-token', 'tok'])
            assert result.exit_code == 0, result.output
            params = mocks['api_client'].get_execution_logs.call_args.kwargs['params']
            assert params == {'mode': 'full', 'filterPattern': 'ERROR', 'limit': 500,
                              'startTime': 1, 'endTime': 2, 'nextToken': 'tok'}

    def test_logs_truncated_mode_still_takes_the_pipeline_scope(self, cli_runner,
                                                               generic_command_mocks):
        """--pipeline-execution-id applies in BOTH modes, so it must not be swept into the rejection."""
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_logs.return_value = {'message': {'mode': 'truncated'}}
            result = cli_runner.invoke(cli, [
                'execution', 'logs', 'e1', '--pipeline-execution-id', 'pe1'])
            assert result.exit_code == 0, result.output
            params = mocks['api_client'].get_execution_logs.call_args.kwargs['params']
            assert params == {'mode': 'truncated', 'pipelineExecutionId': 'pe1'}

    def test_logs_rejects_a_zero_limit(self, cli_runner, generic_command_mocks):
        """`if limit:` dropped `--limit 0` rather than rejecting it, so the request silently used the
        server default."""
        with generic_command_mocks('execution') as mocks:
            result = cli_runner.invoke(cli, [
                'execution', 'logs', 'e1', '--mode', 'full', '--limit', '0'])
            assert result.exit_code != 0
            mocks['api_client'].get_execution_logs.assert_not_called()

    def test_logs_start_time_zero_is_sent(self, cli_runner, generic_command_mocks):
        """Epoch 0 is a legal window bound; `if start_time:` dropped it."""
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_logs.return_value = {'message': {'mode': 'full'}}
            result = cli_runner.invoke(cli, [
                'execution', 'logs', 'e1', '--mode', 'full', '--start-time', '0'])
            assert result.exit_code == 0, result.output
            params = mocks['api_client'].get_execution_logs.call_args.kwargs['params']
            assert params['startTime'] == 0

    def test_logs_full_mode_renders_the_per_step_and_history_logs(self, cli_runner,
                                                                  generic_command_mocks):
        """subProcessEvents and sfnHistoryEvents must reach the human-readable output.

        These carry the step invocation log (a Lambda step's own CloudWatch log) and the state
        transition timeline — the logs that explain a launch that failed before the pipeline started.
        Rendering only `events` left them reachable solely via --json-output.
        """
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_logs.return_value = {'message': {
                'mode': 'full',
                'pipelineExecutionId': 'p1',
                'events': [{'timestamp': 1, 'message': 'main-evt'}],
                'sfnHistoryEvents': [{'timestamp': 2, 'message': 'TaskStateEntered: Convert'}],
                'subProcessEvents': [{
                    'timestamp': 3, 'message': 'lambda-evt',
                    'logGroupName': '/aws/lambda/vams-fn'}],
            }}
            result = cli_runner.invoke(cli, ['execution', 'logs', 'e1', '--mode', 'full'])
            assert result.exit_code == 0
            assert 'main-evt' in result.output
            assert 'TaskStateEntered: Convert' in result.output
            assert 'lambda-evt' in result.output
            # The originating log group is named: subProcessEvents mix several groups, so an
            # unlabelled line cannot be attributed to the step's own log vs a registered one.
            assert '/aws/lambda/vams-fn' in result.output

    def test_logs_warnings_are_shown_not_swallowed(self, cli_runner, generic_command_mocks):
        # A log VAMS could not read. Hiding it makes partial output look complete.
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_logs.return_value = {'message': {
                'mode': 'full',
                'events': [{'timestamp': 1, 'message': 'evt'}],
                'warnings': ['Step invocation log retrieval failed for arn:...: AccessDenied'],
            }}
            result = cli_runner.invoke(cli, ['execution', 'logs', 'e1', '--mode', 'full'])
            assert result.exit_code == 0
            assert 'Warnings' in result.output
            assert 'AccessDenied' in result.output

    def test_logs_omits_empty_sections(self, cli_runner, generic_command_mocks):
        # An execution type with no invocation log (SQS/EventBridge/DeadlineCloud) returns no
        # subProcessEvents; an empty section header would read as "there is a log and it is blank".
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_logs.return_value = {'message': {
                'mode': 'full', 'events': [{'timestamp': 1, 'message': 'evt'}]}}
            result = cli_runner.invoke(cli, ['execution', 'logs', 'e1', '--mode', 'full'])
            assert result.exit_code == 0
            assert 'Sub-Process Logs' not in result.output
            assert 'Warnings' not in result.output
            assert 'Log sources' not in result.output

    @pytest.mark.parametrize("option,value", [
        ('--log-id', '3f9a0c1d2e4b5a67'),  # pragma: allowlist secret
        ('--stage-name', 'Convert'),
    ])
    def test_logs_rejects_a_source_scoped_option_without_a_pipeline_scope(
            self, cli_runner, generic_command_mocks, option, value):
        """--log-id and --stage-name read a single step's sources; the server answers 400 without
        --pipeline-execution-id, and the CLI says so before making the call."""
        with generic_command_mocks('execution') as mocks:
            result = cli_runner.invoke(cli, ['execution', 'logs', 'e1', '--mode', 'full', option, value])
            assert result.exit_code != 0
            mocks['api_client'].get_execution_logs.assert_not_called()
            assert option in result.output
            assert '--pipeline-execution-id' in result.output

    def test_logs_forwards_log_id_and_stage_name_with_a_pipeline_scope(self, cli_runner,
                                                                       generic_command_mocks):
        """Positive control for the rejections above: full mode plus the step scope sends both."""
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_logs.return_value = {'message': {'mode': 'full'}}
            result = cli_runner.invoke(cli, [
                'execution', 'logs', 'e1', '--mode', 'full', '--pipeline-execution-id', 'pe1',
                # pragma: allowlist nextline secret
                '--log-id', '3f9a0c1d2e4b5a67', '--stage-name', 'Convert'])
            assert result.exit_code == 0, result.output
            params = mocks['api_client'].get_execution_logs.call_args.kwargs['params']
            assert params == {'mode': 'full', 'pipelineExecutionId': 'pe1',
                              # pragma: allowlist nextline secret
                              'logId': '3f9a0c1d2e4b5a67', 'stageName': 'Convert'}

    def test_logs_full_mode_renders_the_log_sources(self, cli_runner, generic_command_mocks):
        """logSources says which logs the step has and whether each could be read. Without it a
        denied or empty container log is indistinguishable from a step that wrote nothing."""
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_logs.return_value = {'message': {
                'mode': 'full', 'pipelineExecutionId': 'pe1',
                'events': [{'timestamp': 1, 'message': 'evt'}],
                'logSources': [
                    # pragma: allowlist nextline secret
                    {'logId': '3f9a0c1d2e4b5a67', 'kind': 'invocation', 'label': 'vams-open',
                     'sourceType': 'lambda', 'stageName': '', 'logGroupName': '/aws/lambda/vams-open',
                     'logStreamName': '', 'logStreamPrefix': '', 'status': 'read', 'eventCount': 3},
                    # pragma: allowlist nextline secret
                    {'logId': '9b8c7d6e5f4a3b21', 'kind': 'registered', 'label': 'Batch container',
                     'sourceType': 'batch', 'stageName': 'Preview3dThumbnailBatchJob',
                     'logGroupName': '/aws/batch/job', 'logStreamName': '',
                     'logStreamPrefix': 'thumb/default/', 'status': 'denied', 'eventCount': 0},
                ]}}
            result = cli_runner.invoke(cli, [
                'execution', 'logs', 'e1', '--mode', 'full', '--pipeline-execution-id', 'pe1'])
            assert result.exit_code == 0, result.output
            assert 'Log sources (2)' in result.output
            assert '3f9a0c1d2e4b5a67  invocation  lambda  -  /aws/lambda/vams-open  [read 3]' in result.output
            assert ('9b8c7d6e5f4a3b21  registered  batch  Preview3dThumbnailBatchJob  /aws/batch/job  [denied]'
                    in result.output)

    def test_logs_sub_process_lines_carry_their_log_id(self, cli_runner, generic_command_mocks):
        """Each Sub-Process Logs line ends with the logId of its source, so a line can be traced to
        the Log sources row (and re-read alone with --log-id); the log-group tail stays."""
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_logs.return_value = {'message': {
                'mode': 'full', 'pipelineExecutionId': 'pe1',
                'subProcessEvents': [{
                    # pragma: allowlist nextline secret
                    'timestamp': 3, 'message': 'lambda-evt', 'logId': '3f9a0c1d2e4b5a67',
                    'logGroupName': '/aws/lambda/vams-fn'}],
            }}
            result = cli_runner.invoke(cli, [
                'execution', 'logs', 'e1', '--mode', 'full', '--pipeline-execution-id', 'pe1'])
            assert result.exit_code == 0, result.output
            assert '/aws/lambda/vams-fn' in result.output
            assert '[3f9a0c1d2e4b5a67]' in result.output


class TestExecutionAbort:
    def test_abort_single_success(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].abort_execution.return_value = {'message': 'Execution aborted'}
            result = cli_runner.invoke(cli, ['execution', 'abort', 'e1'])
            assert result.exit_code == 0
            assert mocks['api_client'].abort_execution.call_args.kwargs['group_id'] is None

    def test_abort_group_success(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].abort_execution.return_value = {
                'message': {'groupId': 'grp1', 'results': [{'executionId': 'e1', 'status': 'aborted'}]}}
            result = cli_runner.invoke(cli, ['execution', 'abort', 'e1', '--group-id', 'grp1', '--yes'])
            assert result.exit_code == 0
            assert mocks['api_client'].abort_execution.call_args.kwargs['group_id'] == 'grp1'

    def test_abort_group_shows_the_counts_of_a_bounded_answer(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].abort_execution.return_value = {
                'message': {'groupId': 'grp1', 'results': [{'executionId': 'e9', 'status': 'aborted'}],
                            'abortedThisCall': 1, 'alreadyTerminalCount': 400, 'moreRemaining': True,
                            'remainingCount': 700}}
            result = cli_runner.invoke(cli, ['execution', 'abort', 'e1', '--group-id', 'grp1', '--yes'])
            assert result.exit_code == 0, result.output
            assert 'Already finished: 400' in result.output
            assert '(700 not reached by this call)' in result.output
            json_result = cli_runner.invoke(
                cli, ['execution', 'abort', 'e1', '--group-id', 'grp1', '--yes', '--json-output'])
            assert '"alreadyTerminalCount": 400' in json_result.output

    def test_abort_group_reads_an_older_answer_without_the_counts(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].abort_execution.return_value = {
                'message': {'groupId': 'grp1', 'moreRemaining': True,
                            'results': [{'executionId': 'e1', 'status': 'skipped-terminal'}]}}
            result = cli_runner.invoke(cli, ['execution', 'abort', 'e1', '--group-id', 'grp1', '--yes'])
            assert result.exit_code == 0, result.output
            assert 'e1: skipped-terminal' in result.output
            assert 'Already finished' not in result.output
            assert 'More executions remain; run again' in result.output

    def test_abort_group_displays_member_warnings(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].abort_execution.return_value = {
                'message': {'groupId': 'grp1', 'results': [{'executionId': 'e1', 'status': 'aborted'}]},
                'warnings': ['e1: Sub-process may still be running']}
            result = cli_runner.invoke(cli, ['execution', 'abort', 'e1', '--group-id', 'grp1', '--yes'])
            assert result.exit_code == 0, result.output
            assert 'Warnings:' in result.output
            assert 'e1: Sub-process may still be running' in result.output

    def test_abort_group_requires_confirmation(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            result = cli_runner.invoke(cli, ['execution', 'abort', 'e1', '--group-id', 'grp1'],
                                       input='n\n')
            assert result.exit_code != 0
            mocks['api_client'].abort_execution.assert_not_called()

    def test_abort_carries_warnings(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].abort_execution.return_value = {
                'message': 'Execution aborted', 'warnings': ['Sub-process abort failed']}
            result = cli_runner.invoke(cli, ['execution', 'abort', 'e1', '--json-output'])
            assert result.exit_code == 0
            assert json.loads(result.output)['warnings'] == ['Sub-process abort failed']

    NOT_ABORTABLE = [{'resourceType': 'slurmJob', 'label': 'Mock Slurm job',
                      'stageName': 'MockTrain', 'locator': 'slurm-00001'}]

    def test_abort_json_carries_not_abortable_beside_warnings(self, cli_runner, generic_command_mocks):
        """D5. The abort projection kept only `message` + `warnings`, so the registered sub-processes an
        abort left running (`notAbortable`, the structured half of the same answer) never reached the
        CLI JSON — and so never reached the MCP server or the connectors, which read this output
        (root CLAUDE.md Pattern 7)."""
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].abort_execution.return_value = {
                'message': 'Execution aborted',
                'warnings': ["Sub-process of type 'slurmJob' (slurm-00001) could not be aborted"],
                'notAbortable': self.NOT_ABORTABLE}
            result = cli_runner.invoke(cli, ['execution', 'abort', 'e1', '--json-output'])
            assert result.exit_code == 0
            payload = json.loads(result.output)
            assert payload['message'] == 'Execution aborted'
            assert payload['notAbortable'] == self.NOT_ABORTABLE
            assert payload['warnings'] == [
                "Sub-process of type 'slurmJob' (slurm-00001) could not be aborted"]

    def test_abort_cli_mode_names_what_was_left_running(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].abort_execution.return_value = {
                'message': 'Execution aborted', 'notAbortable': self.NOT_ABORTABLE}
            result = cli_runner.invoke(cli, ['execution', 'abort', 'e1'])
            assert result.exit_code == 0
            assert 'Left running (VAMS cannot stop these sub-process types): ' \
                   'Mock Slurm job (slurmJob, in MockTrain)' in result.output

    def test_abort_carries_every_sibling_of_message_generically(self, cli_runner, generic_command_mocks):
        """The projection carries whatever the handler returns beside `message`, so a field added
        upstream reaches `--json-output` without a CLI release — the gap D5 closed must not reopen for
        the next sibling. Empty siblings are dropped, so a clean abort keeps its historical shape."""
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].abort_execution.return_value = {
                'message': 'Execution aborted', 'warnings': [], 'notAbortable': [],
                'futureField': {'k': 'v'}}
            result = cli_runner.invoke(cli, ['execution', 'abort', 'e1', '--json-output'])
            assert result.exit_code == 0
            payload = json.loads(result.output)
            assert payload['futureField'] == {'k': 'v'}
            assert 'warnings' not in payload and 'notAbortable' not in payload

    def test_abort_group_json_carries_siblings_onto_the_unwrapped_message(
            self, cli_runner, generic_command_mocks):
        """A group abort's `message` is a dict; siblings are merged onto it after unwrapping."""
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].abort_execution.return_value = {
                'message': {'groupId': 'grp1', 'results': [{'executionId': 'e1', 'status': 'aborted'}]},
                'notAbortable': self.NOT_ABORTABLE}
            result = cli_runner.invoke(cli, ['execution', 'abort', 'e1', '--group-id', 'grp1',
                                             '--yes', '--json-output'])
            assert result.exit_code == 0
            payload = json.loads(result.output)
            assert payload['groupId'] == 'grp1'
            assert payload['notAbortable'] == self.NOT_ABORTABLE
            assert 'message' not in payload

    GROUP_NOT_ABORTABLE = [{'executionId': 'e2', **NOT_ABORTABLE[0]}]
    GROUP_ABORT_RESULT = {
        'message': {'groupId': 'grp1', 'results': [{'executionId': 'e1', 'status': 'aborted'},
                                                   {'executionId': 'e2', 'status': 'aborted'}]},
        'warnings': ['e1: Sub-process may still be running'],
        'notAbortable': GROUP_NOT_ABORTABLE}

    def test_abort_group_json_carries_member_attributed_not_abortable_and_warnings(
            self, cli_runner, generic_command_mocks):
        """A group abort reports each member's entries with its `executionId` beside the member-prefixed
        warnings; `--json-output` carries both unchanged onto the unwrapped group message."""
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].abort_execution.return_value = dict(self.GROUP_ABORT_RESULT)
            result = cli_runner.invoke(cli, ['execution', 'abort', 'e1', '--group-id', 'grp1',
                                             '--yes', '--json-output'])
            assert result.exit_code == 0, result.output
            payload = json.loads(result.output)
            assert payload['groupId'] == 'grp1'
            assert payload['notAbortable'] == self.GROUP_NOT_ABORTABLE
            assert payload['warnings'] == ['e1: Sub-process may still be running']

    def test_abort_group_cli_mode_names_what_each_member_left_running(
            self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].abort_execution.return_value = dict(self.GROUP_ABORT_RESULT)
            result = cli_runner.invoke(cli, ['execution', 'abort', 'e1', '--group-id', 'grp1', '--yes'])
            assert result.exit_code == 0, result.output
            assert 'Warnings:' in result.output
            assert '  - e1: Sub-process may still be running' in result.output
            assert 'Left running (VAMS cannot stop these sub-process types): ' \
                   'e2: Mock Slurm job (slurmJob, in MockTrain)' in result.output

    def test_abort_group_cli_mode_shows_the_reason_a_member_abort_failed(
            self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].abort_execution.return_value = {
                'message': {'groupId': 'grp1', 'abortedThisCall': 1, 'alreadyTerminalCount': 2,
                            'results': [{'executionId': 'e1', 'status': 'aborted'},
                                        {'executionId': 'e2', 'status': 'error',
                                         'message': 'Abort refused for this run'}]}}
            result = cli_runner.invoke(cli, ['execution', 'abort', 'e1', '--group-id', 'grp1', '--yes'])
            assert result.exit_code == 0, result.output
            assert '  e1: aborted' in result.output
            assert '  e2: error - Abort refused for this run' in result.output
            assert 'Already finished: 2' in result.output

    NOT_RUNNING = 'Execution was not running (status SUCCEEDED), so it was not aborted.'

    def test_abort_of_a_finished_run_prints_the_not_running_message(self, cli_runner, generic_command_mocks):
        """Issue #344: the handler says a finished run was not aborted; the CLI prints that sentence
        and adds no line of its own claiming the run was aborted."""
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].abort_execution.return_value = {'message': self.NOT_RUNNING}
            result = cli_runner.invoke(cli, ['execution', 'abort', 'e1'])
            assert result.exit_code == 0, result.output
            assert self.NOT_RUNNING in result.output
            assert 'Execution aborted' not in result.output

    def test_abort_of_a_finished_run_json_carries_the_not_running_message(
            self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].abort_execution.return_value = {
                'message': self.NOT_RUNNING, 'warnings': ['Sub-process abort failed']}
            result = cli_runner.invoke(cli, ['execution', 'abort', 'e1', '--json-output'])
            assert result.exit_code == 0, result.output
            payload = json.loads(result.output)
            assert payload['message'] == self.NOT_RUNNING
            assert payload['warnings'] == ['Sub-process abort failed']

    def test_abort_requires_target(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution'):
            result = cli_runner.invoke(cli, ['execution', 'abort'])
            assert result.exit_code != 0

    def test_abort_not_found(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].abort_execution.side_effect = ExecutionNotFoundError("nope")
            result = cli_runner.invoke(cli, ['execution', 'abort', 'bad'])
            assert result.exit_code != 0

    def test_abort_group_json_without_yes_refuses(self, cli_runner, generic_command_mocks):
        """S6-TOOLS-001 / S6-TOOLS-015. The guard was `if group_id and not yes and not json_output:`,
        so `--json-output` short-circuited the whole confirmation and the group abort ran unconfirmed
        — in exactly the non-interactive mode automation uses, and against the command's own
        docstring, which says `--yes` is required there.

        Every destructive-path test in this class previously supplied `--yes`, so the combination
        whose behaviour contradicted the contract was the one combination untested.
        """
        with generic_command_mocks('execution') as mocks:
            result = cli_runner.invoke(cli, [
                'execution', 'abort', 'e1', '--group-id', 'grp1', '--json-output'])
            assert result.exit_code != 0
            mocks['api_client'].abort_execution.assert_not_called()
            payload = json.loads(result.output)
            assert payload['error'] == 'Confirmation required'
            assert payload['groupId'] == 'grp1'

    def test_abort_single_json_without_yes_still_works(self, cli_runner, generic_command_mocks):
        """Negative control: only the group fan-out is confirmed. Aborting one named execution must
        not start demanding a flag it never needed, or every existing caller breaks."""
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].abort_execution.return_value = {'message': 'Execution aborted'}
            result = cli_runner.invoke(cli, ['execution', 'abort', 'e1', '--json-output'])
            assert result.exit_code == 0
            mocks['api_client'].abort_execution.assert_called_once()


class TestExecutionRerun:
    def test_rerun_success(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].rerun_execution.return_value = {'message': {'executionId': 'e2'}}
            result = cli_runner.invoke(cli, ['execution', 'rerun', 'e1'])
            assert result.exit_code == 0
            assert 'e2' in result.output

    def test_rerun_with_group(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].rerun_execution.return_value = {'message': {'executionId': 'e2', 'executionGroupId': 'grp1'}}
            result = cli_runner.invoke(cli, ['execution', 'rerun', 'e1', '--execution-group-id', 'grp1'])
            assert result.exit_code == 0
            assert mocks['api_client'].rerun_execution.call_args.kwargs['execution_group_id'] == 'grp1'

    def test_rerun_unavailable(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].rerun_execution.side_effect = InvalidExecutionDataError("unavailable")
            result = cli_runner.invoke(cli, ['execution', 'rerun', 'e1'])
            assert result.exit_code != 0

    def test_rerun_surfaces_response_warnings(self, cli_runner, generic_command_mocks):
        """A re-run goes through the execute path, so it returns that handler's warnings — e.g. a
        metadata capture the per-entity cap bounded, meaning the re-run's inputs differ."""
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].rerun_execution.return_value = {'message': {
                'executionId': 'e2',
                'warnings': ["Metadata for asset 'a1' was truncated at the per-entity cap."]}}
            result = cli_runner.invoke(cli, ['execution', 'rerun', 'e1'])
            assert result.exit_code == 0
            assert 'Warnings:' in result.output
            assert 'truncated at the per-entity cap' in result.output

    def test_rerun_warnings_reach_json_output(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].rerun_execution.return_value = {'message': {
                'executionId': 'e2', 'warnings': ['Metadata truncated.']}}
            result = cli_runner.invoke(cli, ['execution', 'rerun', 'e1', '--json-output'])
            assert result.exit_code == 0
            assert json.loads(result.output)['warnings'] == ['Metadata truncated.']


class TestExecutionPermanentDelete:
    def test_permanent_delete_success(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].permanent_delete_execution.return_value = {
                'message': 'Execution records permanently deleted'}
            result = cli_runner.invoke(cli, ['execution', 'permanent-delete', 'e1', '--yes'])
            assert result.exit_code == 0

    def test_permanent_delete_in_progress(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].permanent_delete_execution.side_effect = ExecutionInProgressError("in progress")
            result = cli_runner.invoke(cli, ['execution', 'permanent-delete', 'e1', '--yes'])
            assert result.exit_code != 0

    def test_permanent_delete_json_with_yes(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].permanent_delete_execution.return_value = {'message': 'deleted'}
            result = cli_runner.invoke(cli, [
                'execution', 'permanent-delete', 'e1', '--yes', '--json-output'])
            assert result.exit_code == 0
            mocks['api_client'].permanent_delete_execution.assert_called_once()

    def test_permanent_delete_not_found(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].permanent_delete_execution.side_effect = ExecutionNotFoundError("nope")
            result = cli_runner.invoke(cli, ['execution', 'permanent-delete', 'bad', '--yes'])
            assert result.exit_code != 0

    def test_permanent_delete_json_without_yes_refuses(self, cli_runner, generic_command_mocks):
        """S6-TOOLS-001 / S6-TOOLS-015. `if not yes and not json_output:` meant
        `vamscli execution permanent-delete e1 --json-output` irreversibly deleted the execution's
        DynamoDB records with no confirmation and exited 0 — the guard could have been removed
        entirely without a single test failing.
        """
        with generic_command_mocks('execution') as mocks:
            result = cli_runner.invoke(cli, ['execution', 'permanent-delete', 'e1', '--json-output'])
            assert result.exit_code != 0
            mocks['api_client'].permanent_delete_execution.assert_not_called()
            payload = json.loads(result.output)
            assert payload['error'] == 'Confirmation required'
            assert payload['executionId'] == 'e1'

    def test_permanent_delete_interactive_without_yes_prompts(self, cli_runner,
                                                              generic_command_mocks):
        """The interactive path must still prompt rather than refuse outright."""
        with generic_command_mocks('execution') as mocks:
            result = cli_runner.invoke(cli, ['execution', 'permanent-delete', 'e1'], input='n\n')
            assert result.exit_code != 0
            mocks['api_client'].permanent_delete_execution.assert_not_called()
            assert 'Permanently delete' in result.output


class TestDestructiveGuardsHoldInJsonMode:
    """Every command that gates an irreversible action behind `--yes` must refuse under
    `--json-output` when the flag is missing, rather than skipping the gate.

    S6-TOOLS-015 asked for a parametrized guard rather than one test per command, because the failure
    was a shape — `not json_output` inside the guard — and it can reappear on the next such command.
    """

    ARGV_WITHOUT_YES = [
        pytest.param(
            ['execution', 'permanent-delete', 'e1', '--json-output'],
            'permanent_delete_execution', id='execution-permanent-delete'),
        pytest.param(
            ['execution', 'abort', 'e1', '--group-id', 'grp1', '--json-output'],
            'abort_execution', id='execution-abort-group'),
        pytest.param(
            ['pipeline', 'template', 'delete', '-d', 'db1', '-p', 'p1', '-t', 't1', '--json-output'],
            'delete_pipeline_template', id='pipeline-template-delete'),
    ]

    @pytest.mark.parametrize("argv,api_method", ARGV_WITHOUT_YES)
    def test_refuses_and_calls_nothing(self, cli_runner, generic_command_mocks, argv, api_method):
        module = argv[0]  # the commands/ module name matches the top-level group here
        with generic_command_mocks(module) as mocks:
            result = cli_runner.invoke(cli, argv)
            assert result.exit_code != 0, f"{argv} proceeded without --yes"
            getattr(mocks['api_client'], api_method).assert_not_called()
            assert json.loads(result.output)['error'] == 'Confirmation required'

    @pytest.mark.parametrize("argv,api_method", ARGV_WITHOUT_YES)
    def test_proceeds_with_yes(self, cli_runner, generic_command_mocks, argv, api_method):
        """Positive control: the refusal above must be caused by the missing flag, not by the command
        being broken in JSON mode altogether."""
        module = argv[0]  # the commands/ module name matches the top-level group here
        with generic_command_mocks(module) as mocks:
            getattr(mocks['api_client'], api_method).return_value = {'message': 'ok'}
            result = cli_runner.invoke(cli, argv + ['--yes'])
            assert result.exit_code == 0, result.output
            getattr(mocks['api_client'], api_method).assert_called_once()


class TestExecutionListOutputTypes:
    """#858: the list projects the run's outputTypes subset (File / Metadata / Result)."""

    def test_output_types_rendered_when_present(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].list_executions.return_value = {
                'message': {'Items': [{'workflowExecutionId': 'e1', 'workflowId': 'wf1',
                                       'workflowDatabaseId': 'db1', 'executionStatus': 'SUCCEEDED',
                                       'outputTypes': ['File', 'Result']}]}}
            result = cli_runner.invoke(cli, ['execution', 'list'])
            assert result.exit_code == 0
            assert 'Output Types: File, Result' in result.output

    def test_output_types_omitted_when_empty(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].list_executions.return_value = {
                'message': {'Items': [{'workflowExecutionId': 'e1', 'workflowId': 'wf1',
                                       'workflowDatabaseId': 'db1', 'executionStatus': 'SUCCEEDED',
                                       'outputTypes': []}]}}
            result = cli_runner.invoke(cli, ['execution', 'list'])
            assert result.exit_code == 0
            assert 'Output Types:' not in result.output


class TestExecutionDetailsGroup:
    """#858: `execution details` is a nested group. The no-subcommand form keeps the whole-view
    behavior; the shipped `execution details-metadata` is renamed to `execution details metadata`."""

    def test_details_no_subcommand_is_the_whole_view(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_details.return_value = {
                'message': {'workflowExecutionId': 'e1', 'workflowId': 'wf1',
                            'workflowDatabaseId': 'db1', 'executionStatus': 'SUCCEEDED'}}
            result = cli_runner.invoke(cli, ['execution', 'details', 'e1'])
            assert result.exit_code == 0, result.output
            assert 'Execution ID: e1' in result.output
            mocks['api_client'].get_execution_details.assert_called_once()

    def test_details_no_subcommand_honors_include_sub_executions(self, cli_runner,
                                                                 generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_details.return_value = {
                'message': {'workflowExecutionId': 'e1', 'workflowId': 'wf1',
                            'workflowDatabaseId': 'db1'}}
            result = cli_runner.invoke(
                cli, ['execution', 'details', 'e1', '--include-sub-executions'])
            assert result.exit_code == 0, result.output
            params = mocks['api_client'].get_execution_details.call_args.kwargs['params']
            assert params == {'includeSubExecutions': 'true'}

    def test_details_with_no_id_is_a_usage_error(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution'):
            result = cli_runner.invoke(cli, ['execution', 'details'])
            assert result.exit_code != 0
            assert "EXECUTION_ID" in result.output

    def test_the_old_details_metadata_invocation_now_fails(self, cli_runner, generic_command_mocks):
        """BREAKING: the flat `execution details-metadata` no longer exists — it was renamed to the
        nested `execution details metadata`. The old form must fail (Click routes `details-metadata`
        as the whole-view id, then has no such further command), not silently succeed."""
        with generic_command_mocks('execution') as mocks:
            result = cli_runner.invoke(cli, ['execution', 'details-metadata', 'e1'])
            assert result.exit_code != 0
            # The whole-view detail read is NOT performed for the old flat form.
            mocks['api_client'].get_execution_details_metadata.assert_not_called()

    def test_details_metadata_subcommand_works(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_details_metadata.return_value = {
                'message': {'Items': [], 'collection': 'input'}}
            result = cli_runner.invoke(cli, ['execution', 'details', 'metadata', 'e1'])
            assert result.exit_code == 0, result.output
            mocks['api_client'].get_execution_details_metadata.assert_called_once()

    def test_details_help_usage_names_the_execution_id(self, cli_runner):
        result = cli_runner.invoke(cli, ['execution', 'details', '--help'])
        assert result.exit_code == 0, result.output
        usage = result.output.split('\n\n', 1)[0]
        assert 'EXECUTION_ID' in usage
        # The subcommand list keeps one line per subcommand rather than reflowing into a paragraph.
        assert any(line.strip().startswith('files ') for line in result.output.splitlines())
        assert any(line.strip().startswith('results ') for line in result.output.splitlines())


class TestExecutionDetailsFiles:
    """#858: `execution details files --collection input|output`."""

    def test_files_input_collection(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_details_files.return_value = {
                'message': {'Items': [{'databaseId': 'db', 'assetId': 'a1',
                                       'inputAssetFileKey': '/in.glb', 'versionId': 'v1'}],
                            'collection': 'input'}}
            result = cli_runner.invoke(
                cli, ['execution', 'details', 'files', 'e1', '--collection', 'input'])
            assert result.exit_code == 0, result.output
            params = mocks['api_client'].get_execution_details_files.call_args.kwargs['params']
            assert params['collection'] == 'input'
            assert '/in.glb' in result.output

    def test_files_output_collection_shows_pipeline(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_details_files.return_value = {
                'message': {'Items': [{'relativeFilePath': '/out.glb', 'fileType': 'file',
                                       'fileSize': 10, 'pipelineId': 'pA'}],
                            'collection': 'output'}}
            result = cli_runner.invoke(
                cli, ['execution', 'details', 'files', 'e1', '--collection', 'output'])
            assert result.exit_code == 0, result.output
            assert '/out.glb' in result.output
            assert 'pA' in result.output

    def test_files_invalid_collection_rejected(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            result = cli_runner.invoke(
                cli, ['execution', 'details', 'files', 'e1', '--collection', 'inputDatabase'])
            assert result.exit_code != 0  # files has no inputDatabase collection
            mocks['api_client'].get_execution_details_files.assert_not_called()

    def test_files_json_output(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_details_files.return_value = {
                'message': {'Items': [{'relativeFilePath': '/out.glb'}], 'collection': 'output'}}
            result = cli_runner.invoke(
                cli, ['execution', 'details', 'files', 'e1', '--collection', 'output',
                      '--json-output'])
            assert result.exit_code == 0, result.output
            data = json.loads(result.output)
            assert data['Items'][0]['relativeFilePath'] == '/out.glb'


class TestExecutionDetailsResults:
    """#858: `execution details results` returns the full concatenated result text."""

    def test_results_prints_full_text(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_results.return_value = {
                'message': {'resultContent': 'the full result', 'resultContentTruncated': False,
                            'resultRowCount': 1, 'resultContentBytes': 15}}
            result = cli_runner.invoke(cli, ['execution', 'details', 'results', 'e1'])
            assert result.exit_code == 0, result.output
            assert 'the full result' in result.output
            assert '1 row(s)' in result.output

    def test_results_truncation_is_reported(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_results.return_value = {
                'message': {'resultContent': 'partial', 'resultContentTruncated': True,
                            'resultRowCount': 3, 'resultContentBytes': 5 * 1024 * 1024}}
            result = cli_runner.invoke(cli, ['execution', 'details', 'results', 'e1'])
            assert result.exit_code == 0, result.output
            assert 'TRUNCATED' in result.output

    def test_results_empty_run(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_results.return_value = {
                'message': {'resultContent': '', 'resultContentTruncated': False,
                            'resultRowCount': 0, 'resultContentBytes': 0}}
            result = cli_runner.invoke(cli, ['execution', 'details', 'results', 'e1'])
            assert result.exit_code == 0, result.output
            assert '0 row(s)' in result.output

    def test_results_output_file_writes_full_bytes(self, cli_runner, generic_command_mocks,
                                                   tmp_path):
        out = tmp_path / "result.txt"
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_results.return_value = {
                'message': {'resultContent': 'disk content', 'resultContentTruncated': False,
                            'resultRowCount': 1, 'resultContentBytes': 12}}
            result = cli_runner.invoke(
                cli, ['execution', 'details', 'results', 'e1', '--output', str(out)])
            assert result.exit_code == 0, result.output
            assert out.read_text() == 'disk content'
            assert f"Wrote 12 byte(s) to {out}" in result.output

    def test_results_json_output(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_results.return_value = {
                'message': {'resultContent': 'x', 'resultContentTruncated': False,
                            'resultRowCount': 1, 'resultContentBytes': 1}}
            result = cli_runner.invoke(
                cli, ['execution', 'details', 'results', 'e1', '--json-output'])
            assert result.exit_code == 0, result.output
            data = json.loads(result.output)
            assert data['resultContent'] == 'x'

    def test_results_output_file_with_json_output_writes_file_and_pure_json(
            self, cli_runner, generic_command_mocks, tmp_path):
        """-o is honoured under --json-output too: the file is written AND stdout stays pure JSON."""
        out = tmp_path / "result.txt"
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_results.return_value = {
                'message': {'resultContent': 'json mode content', 'resultContentTruncated': False,
                            'resultRowCount': 1, 'resultContentBytes': 17}}
            result = cli_runner.invoke(
                cli, ['execution', 'details', 'results', 'e1', '-o', str(out), '--json-output'])
            assert result.exit_code == 0, result.output
            assert out.read_text() == 'json mode content'
            data = json.loads(result.stdout)
            assert data['resultContent'] == 'json mode content'

    @pytest.mark.parametrize("json_flag", [[], ['--json-output']])
    def test_results_output_file_write_failure_is_a_clean_error(
            self, cli_runner, generic_command_mocks, tmp_path, json_flag):
        """An unwritable --output path fails with a stated error and a non-zero exit, not a traceback."""
        bad = tmp_path / "missing-dir" / "result.txt"
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_results.return_value = {
                'message': {'resultContent': 'x', 'resultContentTruncated': False,
                            'resultRowCount': 1, 'resultContentBytes': 1}}
            result = cli_runner.invoke(
                cli, ['execution', 'details', 'results', 'e1', '-o', str(bad)] + json_flag)
            assert result.exit_code != 0
            assert not isinstance(result.exception, OSError), result.exception
            if json_flag:
                # JSON mode: stdout is a single JSON error object (output_error's JSON contract).
                err = json.loads(result.stdout)
                assert err.get('error')
            else:
                assert 'Could not write results' in result.output
            assert not bad.exists()


class TestExecutionDetailsResultsPaging:
    """#858: `execution details results` follows the service's NextToken paging."""

    PAGES = [
        {'message': {'resultContent': 'first-', 'resultContentTruncated': False,
                     'resultRowCount': 2, 'resultContentBytes': 6, 'NextToken': 'tok-2'}},
        {'message': {'resultContent': 'second-', 'resultContentTruncated': True,
                     'resultRowCount': 1, 'resultContentBytes': 7, 'NextToken': 'tok-3'}},
        {'message': {'resultContent': 'third', 'resultContentTruncated': False,
                     'resultRowCount': 1, 'resultContentBytes': 5}},
    ]

    def _tokens_sent(self, mock):
        return [(c.kwargs.get('params') or {}).get('startingToken')
                for c in mock.get_execution_results.call_args_list]

    def test_auto_paginate_concatenates_every_page(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_results.side_effect = list(self.PAGES)
            result = cli_runner.invoke(
                cli, ['execution', 'details', 'results', 'e1', '--auto-paginate', '--json-output'])
            assert result.exit_code == 0, result.output
            data = json.loads(result.output)
            assert data['resultContent'] == 'first-second-third'
            assert data['resultRowCount'] == 4
            assert data['resultContentBytes'] == 18
            assert data['resultContentTruncated'] is True
            assert data['pageCount'] == 3
            assert 'NextToken' not in data
            assert self._tokens_sent(mocks['api_client']) == [None, 'tok-2', 'tok-3']

    def test_output_file_auto_paginates_by_default(self, cli_runner, generic_command_mocks,
                                                   tmp_path):
        out = tmp_path / "result.txt"
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_results.side_effect = list(self.PAGES)
            result = cli_runner.invoke(cli, ['execution', 'details', 'results', 'e1', '-o', str(out)])
            assert result.exit_code == 0, result.output
            assert out.read_text() == 'first-second-third'
            assert 'in 3 page(s)' in result.output

    def test_output_file_with_no_auto_paginate_writes_one_page(self, cli_runner,
                                                               generic_command_mocks, tmp_path):
        out = tmp_path / "result.txt"
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_results.side_effect = list(self.PAGES)
            result = cli_runner.invoke(cli, ['execution', 'details', 'results', 'e1', '-o', str(out),
                                             '--no-auto-paginate'])
            assert result.exit_code == 0, result.output
            assert out.read_text() == 'first-'
            assert 'tok-2' in result.output

    def test_one_page_json_carries_next_token(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_results.side_effect = list(self.PAGES)
            result = cli_runner.invoke(
                cli, ['execution', 'details', 'results', 'e1', '--json-output'])
            assert result.exit_code == 0, result.output
            data = json.loads(result.output)
            assert data['resultContent'] == 'first-'
            assert data['NextToken'] == 'tok-2'
            assert mocks['api_client'].get_execution_results.call_count == 1

    def test_starting_token_reads_that_page(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_results.side_effect = list(self.PAGES[1:])
            result = cli_runner.invoke(cli, ['execution', 'details', 'results', 'e1',
                                             '--starting-token', 'tok-2'])
            assert result.exit_code == 0, result.output
            assert 'second-' in result.output
            assert 'More results remain' in result.output
            assert self._tokens_sent(mocks['api_client']) == ['tok-2']

    def test_auto_paginate_from_a_starting_token_reads_to_the_end(self, cli_runner,
                                                                 generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_results.side_effect = list(self.PAGES[1:])
            result = cli_runner.invoke(cli, ['execution', 'details', 'results', 'e1',
                                             '--starting-token', 'tok-2', '--auto-paginate',
                                             '--json-output'])
            assert result.exit_code == 0, result.output
            assert json.loads(result.output)['resultContent'] == 'second-third'
            assert self._tokens_sent(mocks['api_client']) == ['tok-2', 'tok-3']

    def test_auto_paginate_stops_at_the_page_cap_and_says_where(self, cli_runner,
                                                                generic_command_mocks):
        endless = {'message': {'resultContent': 'x', 'resultContentTruncated': False,
                               'resultRowCount': 1, 'resultContentBytes': 1, 'NextToken': 'again'}}
        with generic_command_mocks('execution') as mocks, \
                patch('vamscli.commands.execution.MAX_EXECUTION_AUTO_PAGINATE_PAGES', 3):
            mocks['api_client'].get_execution_results.return_value = endless
            result = cli_runner.invoke(cli, ['execution', 'details', 'results', 'e1',
                                             '--auto-paginate', '--json-output'])
            assert result.exit_code == 0, result.output
            data = json.loads(result.output)
            assert data['pageCount'] == 3
            assert data['NextToken'] == 'again'
            assert 'Stopped after 3 pages' in data['note']


class TestAPageThatFailsKeepsWhatWasRead:
    """A page that fails part way through an auto-paginated read keeps what was read and names the
    token that re-reads the failed page."""

    PAGES = TestExecutionDetailsResultsPaging.PAGES

    def test_results_to_a_file_keep_the_pages_written(self, cli_runner, generic_command_mocks, tmp_path):
        from vamscli.utils.exceptions import APIError

        out = tmp_path / "result.txt"
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_results.side_effect = [
                self.PAGES[0], APIError("Server error (503): try again later")]
            result = cli_runner.invoke(cli, ['execution', 'details', 'results', 'e1', '-o', str(out),
                                             '--json-output'])
            assert result.exit_code == 1
            assert out.read_text() == 'first-'
            error = json.loads(result.stdout)
            assert (error['startingToken'], error['pagesRead'], error['rowsWritten'], error['outputFile']) == (
                'tok-2', 1, 2, str(out))

            mocks['api_client'].get_execution_results.side_effect = [
                self.PAGES[0], APIError("Server error (503): try again later")]
            text = cli_runner.invoke(cli, ['execution', 'details', 'results', 'e1', '-o', str(out)])
            assert text.exit_code == 1
            assert "Resume with --starting-token tok-2" in text.output

    def test_results_stream_each_page_to_the_file_as_it_arrives(self, cli_runner, generic_command_mocks,
                                                                tmp_path):
        out = tmp_path / "result.txt"
        seen = []

        def page(execution_id, params=None):
            seen.append(out.read_text() if out.exists() else None)
            return self.PAGES[len(seen) - 1]

        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_results.side_effect = page
            result = cli_runner.invoke(cli, ['execution', 'details', 'results', 'e1', '-o', str(out)])
        assert result.exit_code == 0, result.output
        # The file is created once the first page has arrived.
        assert seen == [None, 'first-', 'first-second-'] and out.read_text() == 'first-second-third'

    def test_a_first_page_that_fails_leaves_an_existing_file_as_it_was(self, cli_runner, generic_command_mocks,
                                                                       tmp_path):
        from vamscli.utils.exceptions import APIError

        out = tmp_path / "result.txt"
        out.write_text("an earlier run's results")
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_results.side_effect = APIError("Server error (503): try again later")
            result = cli_runner.invoke(cli, ['execution', 'details', 'results', 'e1', '-o', str(out)])
        assert result.exit_code == 1
        assert out.read_text() == "an earlier run's results"

    def test_a_first_page_that_fails_names_no_token(self, cli_runner, generic_command_mocks, tmp_path):
        from vamscli.utils.exceptions import ExecutionNotFoundError

        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_results.side_effect = ExecutionNotFoundError("Execution not found")
            result = cli_runner.invoke(cli, ['execution', 'details', 'results', 'e1', '-o',
                                             str(tmp_path / "r.txt"), '--json-output'])
        assert result.exit_code == 1
        assert 'startingToken' not in json.loads(result.stdout)

    def test_files_name_the_token_of_the_page_that_failed(self, cli_runner, generic_command_mocks):
        from vamscli.utils.exceptions import APIError

        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_details_files.side_effect = [
                {'message': {'Items': [{'relativeFilePath': '/a'}], 'NextToken': 'f-2'}},
                APIError("Server error (503): try again later")]
            result = cli_runner.invoke(cli, ['execution', 'details', 'files', 'e1', '--collection', 'output',
                                             '--auto-paginate', '--json-output'])
        assert result.exit_code == 1
        error = json.loads(result.stdout)
        assert (error['startingToken'], error['rowsRead']) == ('f-2', 1)
