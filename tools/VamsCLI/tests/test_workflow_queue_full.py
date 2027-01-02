"""#3000 Lane L D5: a 429 that says the workflow execution queue is full is not retried and reaches the user as
"Workflow Queue Full", not as throttling; a throttling 429 keeps the backoff."""

import json
from unittest.mock import MagicMock

import pytest
import requests

from vamscli import constants
from vamscli.main import cli
from vamscli.utils.api_client import APIClient
from vamscli.utils.exceptions import RetryExhaustedError, WorkflowQueueFullError

BASE = "https://api.example.com"


def _response(body, status):
    response = requests.Response()
    response.status_code = status
    response.url = BASE
    response._content = json.dumps(body).encode("utf-8")
    response.headers["Content-Type"] = "application/json"
    return response


def _client():
    profile_manager = MagicMock()
    profile_manager.is_override_token.return_value = False
    profile_manager.is_token_expired.return_value = False
    profile_manager.load_auth_profile.return_value = {"access_token": "t"}
    profile_manager.get_feature_switches_info.return_value = {"has_feature_switches": True, "enabled": []}
    return APIClient(BASE, profile_manager=profile_manager)


def _wire(monkeypatch, client, response):
    sends = []

    def request(method, url, **kwargs):
        sends.append(method)
        return response
    monkeypatch.setattr(client.session, "request", request)
    return sends


FULL_BODY = {"message": constants.WORKFLOW_QUEUE_FULL_API_MESSAGE,
             "code": constants.WORKFLOW_QUEUE_FULL_ERROR_CODE}


class TestQueueFull429:
    @pytest.mark.parametrize("body", [FULL_BODY, {"message": constants.WORKFLOW_QUEUE_FULL_API_MESSAGE},
                                      {"message": "anything", "code": constants.WORKFLOW_QUEUE_FULL_ERROR_CODE}])
    def test_a_full_queue_is_not_retried_and_raises_queue_full(self, monkeypatch, body):
        client = _client()
        sends = _wire(monkeypatch, client, _response(body, 429))
        with pytest.raises(WorkflowQueueFullError) as raised:
            client.execute_workflow("db", "wf", {"inputs": []})
        assert len(sends) == 1
        assert "queue is full" in str(raised.value)

    def test_a_throttling_429_keeps_the_backoff(self, monkeypatch):
        client = _client()
        sends = _wire(monkeypatch, client, _response({"message": "Too Many Requests"}, 429))
        monkeypatch.setattr("vamscli.utils.retry_config.RetryConfig.sleep_with_progress", lambda *a, **k: None)
        with pytest.raises(RetryExhaustedError):
            client.execute_workflow("db", "wf", {"inputs": []})
        assert len(sends) > 1

    def test_the_constants_match_the_backend(self):
        assert constants.WORKFLOW_QUEUE_FULL_API_MESSAGE == "The workflow execution queue is full. Try again later."
        assert constants.WORKFLOW_QUEUE_FULL_ERROR_CODE == "WORKFLOW_EXECUTION_QUEUE_FULL"


class TestWorkflowExecuteCommand:
    def test_the_command_says_the_queue_is_full(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('workflow') as mocks:
            mocks['api_client'].execute_workflow.side_effect = WorkflowQueueFullError(
                constants.WORKFLOW_QUEUE_FULL_API_MESSAGE)
            result = cli_runner.invoke(cli, ['workflow', 'execute', '--workflow-database-id', 'global', '-w', 'wf',
                                             '--input-file', 'db:a:/model.glb', '--json-output'])
            assert result.exit_code != 0
            assert "queue is full" in result.output
            assert "throttling" not in result.output.lower()
