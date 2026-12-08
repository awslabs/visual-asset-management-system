"""Tests for auth routes commands (API route listing)."""

import json
import pytest

from vamscli.main import cli
from vamscli.utils.exceptions import AuthRoutesError


_FULL_ROUTES_RESPONSE = {
    'routes': [
        {'path': '/database', 'methods': ['GET', 'POST'], 'category': 'databases'},
        {'path': '/assets', 'methods': ['GET', 'POST'], 'category': 'assets'},
        {'path': '/auth/routes/api', 'methods': ['GET'], 'category': 'auth'},
    ]
}

_ALLOWED_ROUTES_RESPONSE = {
    'routes': [
        {'path': '/database', 'methods': ['GET'], 'category': 'databases'},
    ],
    'userId': 'test-user',
}


class TestAuthRoutesList:
    """Tests for auth routes list command."""

    def test_list_success(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('auth') as mocks:
            mocks['api_client'].list_api_routes.return_value = _FULL_ROUTES_RESPONSE
            result = cli_runner.invoke(cli, ['auth', 'routes', 'list'])
            assert result.exit_code == 0
            assert '/database' in result.output
            assert 'databases' in result.output

    def test_list_json_output(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('auth') as mocks:
            mocks['api_client'].list_api_routes.return_value = _FULL_ROUTES_RESPONSE
            result = cli_runner.invoke(cli, ['auth', 'routes', 'list', '--json-output'])
            assert result.exit_code == 0
            data = json.loads(result.output)
            assert len(data['routes']) == 3
            assert data['routes'][0]['path'] == '/database'

    def test_list_empty(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('auth') as mocks:
            mocks['api_client'].list_api_routes.return_value = {'routes': []}
            result = cli_runner.invoke(cli, ['auth', 'routes', 'list'])
            assert result.exit_code == 0

    def test_list_error(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('auth') as mocks:
            mocks['api_client'].list_api_routes.side_effect = AuthRoutesError("boom")
            result = cli_runner.invoke(cli, ['auth', 'routes', 'list'])
            assert result.exit_code != 0

    def test_list_no_setup(self, cli_runner, no_setup_command_mocks):
        with no_setup_command_mocks('auth') as mocks:
            result = cli_runner.invoke(cli, ['auth', 'routes', 'list'])
            assert result.exit_code != 0


class TestAuthRoutesAllowed:
    """Tests for auth routes allowed command."""

    def test_allowed_success(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('auth') as mocks:
            mocks['api_client'].list_allowed_api_routes.return_value = _ALLOWED_ROUTES_RESPONSE
            result = cli_runner.invoke(cli, ['auth', 'routes', 'allowed'])
            assert result.exit_code == 0
            assert '/database' in result.output

    def test_allowed_json_output(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('auth') as mocks:
            mocks['api_client'].list_allowed_api_routes.return_value = _ALLOWED_ROUTES_RESPONSE
            result = cli_runner.invoke(cli, ['auth', 'routes', 'allowed', '--json-output'])
            assert result.exit_code == 0
            data = json.loads(result.output)
            assert data['userId'] == 'test-user'
            assert data['routes'][0]['methods'] == ['GET']

    def test_allowed_error(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('auth') as mocks:
            mocks['api_client'].list_allowed_api_routes.side_effect = AuthRoutesError("boom")
            result = cli_runner.invoke(cli, ['auth', 'routes', 'allowed'])
            assert result.exit_code != 0

    def test_allowed_without_scope_sends_no_scope(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('auth') as mocks:
            mocks['api_client'].list_allowed_api_routes.return_value = _ALLOWED_ROUTES_RESPONSE
            result = cli_runner.invoke(cli, ['auth', 'routes', 'allowed'])
            assert result.exit_code == 0
            mocks['api_client'].list_allowed_api_routes.assert_called_once_with(
                database_id=None, asset_id=None)

    def test_allowed_with_database_and_asset(self, cli_runner, generic_command_mocks):
        scoped = dict(_ALLOWED_ROUTES_RESPONSE, scope={'databaseId': 'db1', 'assetId': 'asset1'})
        with generic_command_mocks('auth') as mocks:
            mocks['api_client'].list_allowed_api_routes.return_value = scoped
            result = cli_runner.invoke(cli, ['auth', 'routes', 'allowed', '-d', 'db1', '-a', 'asset1'])
            assert result.exit_code == 0
            assert 'Decided for database db1, asset asset1' in result.output
            mocks['api_client'].list_allowed_api_routes.assert_called_once_with(
                database_id='db1', asset_id='asset1')

    def test_allowed_with_database_json_output(self, cli_runner, generic_command_mocks):
        scoped = dict(_ALLOWED_ROUTES_RESPONSE, scope={'databaseId': 'GLOBAL'})
        with generic_command_mocks('auth') as mocks:
            mocks['api_client'].list_allowed_api_routes.return_value = scoped
            result = cli_runner.invoke(
                cli, ['auth', 'routes', 'allowed', '--database-id', 'GLOBAL', '--json-output'])
            assert result.exit_code == 0
            assert json.loads(result.output)['scope'] == {'databaseId': 'GLOBAL'}

    def test_allowed_asset_without_database_is_refused_before_any_call(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('auth') as mocks:
            result = cli_runner.invoke(cli, ['auth', 'routes', 'allowed', '-a', 'asset1'])
            assert result.exit_code != 0
            assert '--asset-id requires --database-id' in result.output
            mocks['api_client'].list_allowed_api_routes.assert_not_called()


class TestListAllowedApiRoutesClient:
    """APIClient.list_allowed_api_routes sends the scope as query parameters."""

    def _client(self):
        from unittest.mock import MagicMock
        from vamscli.utils.api_client import APIClient
        client = APIClient.__new__(APIClient)
        response = MagicMock()
        response.json.return_value = {'routes': [], 'userId': 'u'}
        client.get = MagicMock(return_value=response)
        return client

    @pytest.mark.parametrize('kwargs, params', [
        ({}, None),
        ({'database_id': 'db1'}, {'databaseId': 'db1'}),
        ({'database_id': 'db1', 'asset_id': 'a 1'}, {'databaseId': 'db1', 'assetId': 'a 1'}),
    ])
    def test_query_parameters(self, kwargs, params):
        client = self._client()
        client.list_allowed_api_routes(**kwargs)
        assert client.get.call_args.kwargs['params'] == params
