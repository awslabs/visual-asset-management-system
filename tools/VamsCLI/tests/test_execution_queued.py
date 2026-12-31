"""#3000: QUEUED executions (a run waiting for a slot of the workflow execution queue) in the execution list
and details. QUEUED is shown as it is, the queue and run times are printed when present, and the JSON output is
the API message unchanged."""

import json

from vamscli.main import cli

QUEUED_ITEM = {'workflowExecutionId': 'q1', 'workflowId': 'wf1', 'workflowDatabaseId': 'db1',
               'executionStatus': 'QUEUED', 'executionStartDate': '2026-12-23T10:00:00Z',
               'queuedAt': '2026-12-23T10:00:00Z', 'runStartDate': ''}
RAN_ITEM = dict(QUEUED_ITEM, workflowExecutionId='q2', executionStatus='SUCCEEDED',
                runStartDate='2026-12-23T10:07:00Z')
QUEUED_DETAILS = dict(QUEUED_ITEM, pipelines=[], inputFiles=[])


class TestQueuedExecutionList:
    def test_list_shows_queued_and_the_run_start_of_a_run_that_waited(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].list_executions.return_value = {'message': {'Items': [QUEUED_ITEM, RAN_ITEM]}}
            result = cli_runner.invoke(cli, ['execution', 'list'])
            assert result.exit_code == 0
            assert 'Status: QUEUED' in result.output
            assert 'Ran from: 2026-12-23T10:07:00Z' in result.output

    def test_the_status_filter_accepts_queued(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].list_executions.return_value = {'message': {'Items': []}}
            result = cli_runner.invoke(cli, ['execution', 'list', '--status', 'QUEUED'])
            assert result.exit_code == 0
            assert mocks['api_client'].list_executions.call_args.kwargs['params']['status'] == 'QUEUED'

    def test_json_output_passes_the_queue_fields_through(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].list_executions.return_value = {'message': {'Items': [QUEUED_ITEM]}}
            result = cli_runner.invoke(cli, ['execution', 'list', '--json-output'])
            assert result.exit_code == 0
            item = json.loads(result.output)['Items'][0]
            assert item['executionStatus'] == 'QUEUED' and item['queuedAt'] == '2026-12-23T10:00:00Z'


class TestQueuedExecutionDetails:
    def test_details_say_the_run_is_waiting(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_details.return_value = {'message': QUEUED_DETAILS}
            result = cli_runner.invoke(cli, ['execution', 'details', 'q1'])
            assert result.exit_code == 0
            assert 'Status: QUEUED' in result.output
            assert 'Queued: 2026-12-23T10:00:00Z' in result.output
            assert 'Waiting for a slot in the workflow execution queue.' in result.output

    def test_details_of_a_run_that_never_waited_have_no_queue_lines(self, cli_runner, generic_command_mocks):
        plain = {'workflowExecutionId': 'e1', 'workflowId': 'wf1', 'workflowDatabaseId': 'db1',
                 'executionStatus': 'RUNNING', 'pipelines': [], 'inputFiles': []}
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_details.return_value = {'message': plain}
            result = cli_runner.invoke(cli, ['execution', 'details', 'e1'])
            assert result.exit_code == 0
            assert 'Queued:' not in result.output and 'Waiting for a slot' not in result.output

    def test_the_step_of_a_queued_run_is_listed_as_new_not_running(self, cli_runner, generic_command_mocks):
        """Lane L D3: the API presents every step of a QUEUED run as NEW; the CLI prints what the API says."""
        details = dict(QUEUED_DETAILS, pipelines=[{'pipelineId': 'p1', 'pipelineExecutionId': 'P0',
                                                   'executionStatus': 'NEW', 'executionStartDate': ''}])
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_details.return_value = {'message': details}
            result = cli_runner.invoke(cli, ['execution', 'details', 'q1'])
            assert result.exit_code == 0
            assert '[NEW]' in result.output and '[RUNNING]' not in result.output
