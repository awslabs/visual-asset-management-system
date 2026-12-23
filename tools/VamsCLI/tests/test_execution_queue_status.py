"""#3000: `vamscli execution queue-status` reads GET /workflows/executions/queue and prints the per-lane figures;
--json-output is the API message alone."""

import json
from unittest.mock import MagicMock

from vamscli.constants import API_WORKFLOW_EXECUTIONS_QUEUE
from vamscli.main import cli
from vamscli.utils.api_client import APIClient

ON = {'enabled': True, 'fairness': 'perAsset', 'maxQueueWaitHours': 24, 'lanes': [
    {'lane': 'user', 'inFlight': 5, 'queued': 7, 'oldestQueuedAgeSeconds': 42, 'maxInFlight': 5, 'maxQueued': 5000},
    {'lane': 'system', 'inFlight': 0, 'queued': 0, 'oldestQueuedAgeSeconds': 0, 'maxInFlight': 0, 'maxQueued': 5000}]}


class TestQueueStatusCommand:
    def test_prints_each_lane(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_queue_status.return_value = {'message': ON}
            result = cli_runner.invoke(cli, ['execution', 'queue-status'])
        assert result.exit_code == 0
        assert 'Lane user: 5 in flight (cap 5), 7 waiting (max 5000), oldest waiting 42 s' in result.output
        assert 'Lane system: 0 in flight (cap unlimited)' in result.output

    def test_json_output_is_the_message_only(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_queue_status.return_value = {'message': ON}
            result = cli_runner.invoke(cli, ['execution', 'queue-status', '--json-output'])
        assert result.exit_code == 0
        assert json.loads(result.output) == ON

    def test_says_when_the_queue_is_off(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_queue_status.return_value = {'message': {'enabled': False, 'lanes': []}}
            result = cli_runner.invoke(cli, ['execution', 'queue-status'])
        assert result.exit_code == 0
        assert 'not enabled on this deployment' in result.output


class TestQueueStatusClient:
    def test_reads_the_queue_route(self):
        client = APIClient.__new__(APIClient)
        client._pwe_request = MagicMock(return_value={'message': ON})
        assert client.get_execution_queue_status() == {'message': ON}
        client._pwe_request.assert_called_once_with('GET', API_WORKFLOW_EXECUTIONS_QUEUE)
