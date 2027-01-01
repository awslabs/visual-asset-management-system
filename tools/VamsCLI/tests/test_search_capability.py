"""The --capability filter of `vamscli search assets` and `vamscli search simple` (#3001).

Covers the request body (repeatable, any-of list), the checks made before sending, help text, the generic 400
answer the server gives for an unknown id, and a deployment with search off. Nothing here names a real
capability: the ids are made up, since the registry is the server's.
"""

import json
from unittest.mock import Mock, patch

import pytest
import requests

from vamscli.main import cli
from vamscli.utils.api_client import APIClient
from vamscli.utils.exceptions import APIError

EMPTY = {"hits": {"hits": [], "total": {"value": 0}}}


@pytest.fixture
def search_command_mocks(generic_command_mocks):
    return generic_command_mocks('search')


class TestCapabilityOption:
    @pytest.mark.parametrize("command, call", [("assets", "search_query"), ("simple", "search_simple")])
    def test_the_option_is_in_help(self, cli_runner, command, call):
        result = cli_runner.invoke(cli, ['search', command, '--help'])
        assert result.exit_code == 0
        assert '--capability' in result.output
        assert 'Capability Examples' in result.output

    def test_the_files_command_has_no_capability_option(self, cli_runner):
        result = cli_runner.invoke(cli, ['search', 'files', '--help'])
        assert '--capability' not in result.output

    @patch('vamscli.commands.search.is_feature_enabled')
    @pytest.mark.parametrize("command, call", [("assets", "search_query"), ("simple", "search_simple")])
    def test_repeated_options_become_one_list(self, mock_feature, cli_runner, search_command_mocks, command, call):
        with search_command_mocks as mocks:
            mock_feature.return_value = False
            getattr(mocks['api_client'], call).return_value = EMPTY
            result = cli_runner.invoke(cli, ['search', command, '--capability', 'alphaCap', '--capability', 'betaCap'])
            assert result.exit_code == 0, result.output
            body = getattr(mocks['api_client'], call).call_args[0][0]
            assert body['assetCapabilities'] == ['alphaCap', 'betaCap']

    @patch('vamscli.commands.search.is_feature_enabled')
    @pytest.mark.parametrize("command, call", [("assets", "search_query"), ("simple", "search_simple")])
    def test_without_the_option_the_body_has_no_field(self, mock_feature, cli_runner, search_command_mocks, command, call):
        with search_command_mocks as mocks:
            mock_feature.return_value = False
            getattr(mocks['api_client'], call).return_value = EMPTY
            result = cli_runner.invoke(cli, ['search', command])
            assert result.exit_code == 0, result.output
            assert 'assetCapabilities' not in getattr(mocks['api_client'], call).call_args[0][0]

    @patch('vamscli.commands.search.is_feature_enabled')
    @pytest.mark.parametrize("bad", [['--capability', 'Bad-Id'], ['--capability', 'ab'],
                                     ['--capability', 'sameCap', '--capability', 'sameCap']])
    def test_a_malformed_or_repeated_id_is_refused_before_sending(self, mock_feature, cli_runner,
                                                                   search_command_mocks, bad):
        with search_command_mocks as mocks:
            mock_feature.return_value = False
            result = cli_runner.invoke(cli, ['search', 'assets', *bad])
            assert result.exit_code != 0
            mocks['api_client'].search_query.assert_not_called()

    @patch('vamscli.commands.search.is_feature_enabled')
    def test_more_than_32_ids_are_refused_before_sending(self, mock_feature, cli_runner, search_command_mocks):
        with search_command_mocks as mocks:
            mock_feature.return_value = False
            args = ['search', 'simple']
            for i in range(33):
                args += ['--capability', f'cap{i:03d}']
            result = cli_runner.invoke(cli, args)
            assert result.exit_code != 0
            assert 'at most 32' in result.output
            mocks['api_client'].search_simple.assert_not_called()

    @patch('vamscli.commands.search.is_feature_enabled')
    def test_json_output_shape_is_unchanged(self, mock_feature, cli_runner, search_command_mocks):
        with search_command_mocks as mocks:
            mock_feature.return_value = False
            hit = {"_source": {"str_assetid": "a1", "list_assetcapabilities": ["alphaCap"]}}
            mocks['api_client'].search_query.return_value = {"hits": {"hits": [hit], "total": {"value": 1}}}
            result = cli_runner.invoke(cli, ['search', 'assets', '--capability', 'alphaCap', '--json-output'])
            assert result.exit_code == 0, result.output
            payload = result.output[result.output.index('{'):]
            assert json.loads(payload)["hits"]["hits"][0]["_source"]["list_assetcapabilities"] == ["alphaCap"]

    @patch('vamscli.commands.search.is_feature_enabled')
    def test_a_deployment_with_search_off_keeps_the_existing_message(self, mock_feature, cli_runner,
                                                                      search_command_mocks):
        with search_command_mocks as mocks:
            mock_feature.return_value = True  # NOOPENSEARCH
            result = cli_runner.invoke(cli, ['search', 'assets', '--capability', 'alphaCap'])
            assert result.exit_code != 0
            mocks['api_client'].search_query.assert_not_called()


@pytest.mark.parametrize("method, path", [("search_query", "/search"), ("search_simple", "/search/simple")])
def test_the_servers_generic_400_for_an_unknown_id_reaches_the_user(monkeypatch, method, path):
    client = APIClient("https://example.invalid/api", Mock())
    monkeypatch.setattr(client, "_validate_token_before_request", lambda include_auth: None)
    monkeypatch.setattr(client, "_get_headers", lambda include_auth: {})
    response = requests.Response()
    response.status_code = 400
    message = "A requested capability is not available in this deployment."
    response._content = json.dumps({"message": message, "code": "CAPABILITY_NOT_AVAILABLE"}).encode()
    response.headers["Content-Type"] = "application/json"
    response.url = f"https://example.invalid/api{path}"
    monkeypatch.setattr(client.session, "request", Mock(return_value=response))
    with pytest.raises(APIError, match=f"^Invalid search parameters: {message}$"):
        getattr(client, method)({"assetCapabilities": ["unknownCap"]})
