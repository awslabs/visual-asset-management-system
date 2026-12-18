"""Asset capability options of `assets create|update|get`, and the `code` of the capability 400s.

The capability ids here are synthetic: the CLI names no capability, the API registry decides.
"""

import json
from unittest.mock import MagicMock

import pytest
import requests

from vamscli.main import cli
from vamscli.utils.api_client import APIClient
from vamscli.utils.exceptions import InvalidAssetDataError, InvalidDatabaseDataError

from tests.test_assets import assets_command_mocks  # noqa: F401  (fixture)

BASE = "https://x.execute-api.us-east-1.amazonaws.com/api"
CREATE = ['assets', 'create', '-d', 'db1', '--name', 'A name', '--description', 'A description', '--distributable']


def _created(mocks):
    mocks['api_client'].create_asset.return_value = {'assetId': 'a1', 'message': 'ok'}
    return lambda: mocks['api_client'].create_asset.call_args[0][0]


class TestCreateCapabilities:
    def test_repeatable_option_sends_the_ids_in_order(self, cli_runner, assets_command_mocks):
        with assets_command_mocks as mocks:
            payload = _created(mocks)
            result = cli_runner.invoke(cli, CREATE + ['--capability', 'a1c', '--capability', 'b2c'])
            assert result.exit_code == 0, result.output
            assert payload()['assetCapabilities'] == ['a1c', 'b2c']

    def test_no_option_sends_no_key(self, cli_runner, assets_command_mocks):
        with assets_command_mocks as mocks:
            payload = _created(mocks)
            assert cli_runner.invoke(cli, CREATE).exit_code == 0
            assert 'assetCapabilities' not in payload()

    def test_no_default_capabilities_sends_empty_list(self, cli_runner, assets_command_mocks):
        with assets_command_mocks as mocks:
            payload = _created(mocks)
            result = cli_runner.invoke(cli, CREATE + ['--no-default-capabilities'])
            assert result.exit_code == 0, result.output
            assert payload()['assetCapabilities'] == []

    def test_capability_with_no_default_capabilities_exits_2(self, cli_runner, assets_command_mocks):
        with assets_command_mocks as mocks:
            _created(mocks)
            result = cli_runner.invoke(cli, CREATE + ['--capability', 'a1c', '--no-default-capabilities'])
            assert result.exit_code == 2
            assert 'Cannot use both --capability and --no-default-capabilities' in result.output
            mocks['api_client'].create_asset.assert_not_called()

    def test_json_input_value_kept_without_option(self, cli_runner, assets_command_mocks):
        with assets_command_mocks as mocks:
            payload = _created(mocks)
            body = json.dumps({'assetName': 'n', 'description': 'desc here', 'isDistributable': True,
                               'assetCapabilities': ['fromJson']})
            result = cli_runner.invoke(cli, ['assets', 'create', '-d', 'db1', '--json-input', body])
            assert result.exit_code == 0, result.output
            assert payload()['assetCapabilities'] == ['fromJson']

    def test_option_overrides_json_input_value(self, cli_runner, assets_command_mocks):
        with assets_command_mocks as mocks:
            payload = _created(mocks)
            body = json.dumps({'assetName': 'n', 'description': 'desc here', 'isDistributable': True,
                               'assetCapabilities': ['fromJson']})
            result = cli_runner.invoke(cli, ['assets', 'create', '-d', 'db1', '--json-input', body,
                                             '--capability', 'fromOption'])
            assert result.exit_code == 0, result.output
            assert payload()['assetCapabilities'] == ['fromOption']

    def test_help_names_codes_and_403(self, cli_runner):
        for command in ('create', 'update'):
            out = ' '.join(cli_runner.invoke(cli, ['assets', command, '--help']).output.split())
            assert '--capability' in out
            for token in ('CAPABILITY_NOT_AVAILABLE', 'CAPABILITY_NOT_AVAILABLE_FOR_ASSET', '403'):
                assert token in out


class TestUpdateCapabilities:
    UPDATE = ['assets', 'update', 'a1', '-d', 'db1']

    def _payload(self, mocks):
        mocks['api_client'].update_asset.return_value = {'assetId': 'a1'}
        return lambda: mocks['api_client'].update_asset.call_args[0][2]

    def test_repeatable_option_replaces(self, cli_runner, assets_command_mocks):
        with assets_command_mocks as mocks:
            payload = self._payload(mocks)
            result = cli_runner.invoke(cli, self.UPDATE + ['--capability', 'a1c', '--capability', 'b2c'])
            assert result.exit_code == 0, result.output
            assert payload() == {'assetCapabilities': ['a1c', 'b2c']}

    def test_clear_sends_empty_list_and_satisfies_at_least_one(self, cli_runner, assets_command_mocks):
        with assets_command_mocks as mocks:
            payload = self._payload(mocks)
            result = cli_runner.invoke(cli, self.UPDATE + ['--clear-capabilities'])
            assert result.exit_code == 0, result.output
            assert payload() == {'assetCapabilities': []}

    def test_conflict_exits_2_with_message(self, cli_runner, assets_command_mocks):
        with assets_command_mocks as mocks:
            self._payload(mocks)
            result = cli_runner.invoke(cli, self.UPDATE + ['--capability', 'x', '--clear-capabilities'])
            assert result.exit_code == 2
            assert 'Cannot use both --capability and --clear-capabilities' in result.output
            mocks['api_client'].update_asset.assert_not_called()

    def test_at_least_one_message_names_the_new_options(self, cli_runner, assets_command_mocks):
        with assets_command_mocks as mocks:
            self._payload(mocks)
            result = cli_runner.invoke(cli, self.UPDATE)
            assert result.exit_code == 2
            assert '--capability' in result.output and '--clear-capabilities' in result.output

    def test_option_overrides_json_input(self, cli_runner, assets_command_mocks):
        with assets_command_mocks as mocks:
            payload = self._payload(mocks)
            body = json.dumps({'assetName': 'n', 'assetCapabilities': ['fromJson']})
            result = cli_runner.invoke(cli, self.UPDATE + ['--json-input', body, '--clear-capabilities'])
            assert result.exit_code == 0, result.output
            assert payload() == {'assetName': 'n', 'assetCapabilities': []}


class TestGetCapabilities:
    def test_json_output_echoes_the_field(self, cli_runner, assets_command_mocks):
        with assets_command_mocks as mocks:
            mocks['api_client'].get_asset.return_value = {'assetId': 'a1', 'assetCapabilities': ['a1c']}
            result = cli_runner.invoke(cli, ['assets', 'get', 'a1', '-d', 'db1', '--json-output'])
            assert result.exit_code == 0, result.output
            assert json.loads(result.output)['assetCapabilities'] == ['a1c']

    @pytest.mark.parametrize('value,expected', [(['a1c', 'b2c'], 'Capabilities: a1c, b2c'),
                                                ([], 'Capabilities: None'), (None, 'Capabilities: None')])
    def test_human_output(self, cli_runner, assets_command_mocks, value, expected):
        with assets_command_mocks as mocks:
            asset = {'assetId': 'a1', 'assetName': 'n'}
            if value is not None:
                asset['assetCapabilities'] = value
            mocks['api_client'].get_asset.return_value = asset
            result = cli_runner.invoke(cli, ['assets', 'get', 'a1', '-d', 'db1'])
            assert result.exit_code == 0, result.output
            assert expected in result.output


# --- the `code` of the capability 400s, read through APIClient with only session.request replaced ---

def _client(monkeypatch, status, body):
    profile_manager = MagicMock()
    profile_manager.is_override_token.return_value = False
    profile_manager.is_token_expired.return_value = False
    profile_manager.load_auth_profile.return_value = {"access_token": "token"}
    client = APIClient(BASE, profile_manager=profile_manager)
    response = requests.Response()
    response.status_code = status
    response.reason = "Bad Request"
    response.url = BASE + "/x"
    response._content = json.dumps(body).encode("utf-8")
    response.headers["Content-Type"] = "application/json"
    monkeypatch.setattr(client.session, "request", lambda method, url, **kw: response)
    monkeypatch.setattr(client, "_try_refresh_token", lambda token_before=None: False)
    return client


CODES = ['CAPABILITY_NOT_AVAILABLE', 'CAPABILITY_NOT_ALLOWED_IN_DATABASE', 'CAPABILITY_NOT_AVAILABLE_FOR_ASSET',
         'CAPABILITY_NOT_AVAILABLE_FOR_DATABASE', 'CAPABILITY_DEFAULT_NOT_ALLOWED']


class TestCapabilityErrorCode:
    @pytest.mark.parametrize('code', CODES)
    def test_asset_400_keeps_code(self, monkeypatch, code):
        client = _client(monkeypatch, 400, {'message': 'refused', 'code': code})
        for call in (lambda: client.create_asset({'databaseId': 'db1'}),
                     lambda: client.update_asset('db1', 'a1', {'assetCapabilities': ['x']})):
            with pytest.raises(InvalidAssetDataError) as raised:
                call()
            assert f'[{code}]' in str(raised.value)
            assert 'refused' in str(raised.value)
            assert raised.value.json_fields == {'code': code}

    @pytest.mark.parametrize('code', CODES)
    def test_database_400_keeps_code(self, monkeypatch, code):
        client = _client(monkeypatch, 400, {'message': 'refused', 'code': code})
        for call in (lambda: client.create_database({'databaseId': 'db1'}),
                     lambda: client.update_database({'databaseId': 'db1', 'description': 'd'})):
            with pytest.raises(InvalidDatabaseDataError) as raised:
                call()
            assert f'[{code}]' in str(raised.value)
            assert raised.value.json_fields == {'code': code}

    def test_unrelated_code_or_none_is_left_alone(self, monkeypatch):
        for body in ({'message': 'bad', 'code': 'SOMETHING_ELSE'}, {'message': 'bad'}):
            client = _client(monkeypatch, 400, body)
            with pytest.raises(InvalidAssetDataError) as raised:
                client.update_asset('db1', 'a1', {'assetName': 'n'})
            assert str(raised.value) == 'Invalid update data: bad'
            assert getattr(raised.value, 'json_fields', None) is None

    def test_cli_prints_code_and_json_error_carries_it(self, cli_runner, assets_command_mocks):
        error = InvalidAssetDataError('Invalid update data: refused [CAPABILITY_NOT_AVAILABLE]')
        error.json_fields = {'code': 'CAPABILITY_NOT_AVAILABLE'}
        with assets_command_mocks as mocks:
            mocks['api_client'].update_asset.side_effect = error
            text = cli_runner.invoke(cli, ['assets', 'update', 'a1', '-d', 'db1', '--clear-capabilities'])
            assert text.exit_code != 0
            assert 'CAPABILITY_NOT_AVAILABLE' in text.output
            as_json = cli_runner.invoke(cli, ['assets', 'update', 'a1', '-d', 'db1', '--clear-capabilities',
                                              '--json-output'])
            assert json.loads(as_json.output)['code'] == 'CAPABILITY_NOT_AVAILABLE'


class TestCodeWinsOverWordingMatch:
    """The `code` is read first, so server wording cannot send a capability refusal down another mapping."""

    @pytest.mark.parametrize('message', ['asset already exists here', 'Bucket b1 not found'])
    @pytest.mark.parametrize('code', CODES)
    def test_asset_and_database_400(self, monkeypatch, code, message):
        client = _client(monkeypatch, 400, {'message': message, 'code': code})
        for call, error in ((lambda: client.create_asset({'databaseId': 'db1'}), InvalidAssetDataError),
                            (lambda: client.update_asset('db1', 'a1', {'assetName': 'n'}), InvalidAssetDataError),
                            (lambda: client.create_database({'databaseId': 'db1'}), InvalidDatabaseDataError),
                            (lambda: client.update_database({'databaseId': 'db1', 'description': 'd'}),
                             InvalidDatabaseDataError)):
            with pytest.raises(error) as raised:
                call()
            assert type(raised.value) is error
            assert raised.value.json_fields == {'code': code}

    def test_without_a_capability_code_the_wording_mappings_are_unchanged(self, monkeypatch):
        from vamscli.utils.exceptions import (AssetAlreadyExistsError, DatabaseAlreadyExistsError,
                                              BucketNotFoundError)
        body = {'message': 'asset already exists here'}
        with pytest.raises(AssetAlreadyExistsError):
            _client(monkeypatch, 400, body).create_asset({'databaseId': 'db1'})
        with pytest.raises(DatabaseAlreadyExistsError):
            _client(monkeypatch, 400, body).create_database({'databaseId': 'db1'})
        with pytest.raises(BucketNotFoundError):
            _client(monkeypatch, 400, {'message': 'Bucket b1 not found', 'code': 'SOMETHING_ELSE'}) \
                .update_database({'databaseId': 'db1', 'description': 'd'})


class TestHelpNamesComeFromConstants:
    def test_help_lists_every_code_of_its_command(self, cli_runner):
        from vamscli import constants
        out = ' '.join(cli_runner.invoke(cli, ['assets', 'update', '--help']).output.split())
        for name in ('NOT_AVAILABLE', 'NOT_ALLOWED_IN_DATABASE', 'NOT_AVAILABLE_FOR_ASSET'):
            assert getattr(constants, f'ERROR_CODE_CAPABILITY_{name}') in out
        from vamscli.commands.database import database
        out = ' '.join(cli_runner.invoke(database, ['update', '--help']).output.split())
        for name in ('NOT_AVAILABLE', 'NOT_AVAILABLE_FOR_DATABASE', 'DEFAULT_NOT_ALLOWED'):
            assert getattr(constants, f'ERROR_CODE_CAPABILITY_{name}') in out


SECURE_CONFIG_CAPABILITIES = [
    {'id': 'synthCap', 'kind': 'optIn', 'label': 'Synthetic', 'description': 'A synthetic capability.',
     'filesConsidered': [], 'produces': [], 'removalEffect': 'Nothing is deleted.', 'available': True},
    {'id': 'otherCap', 'kind': 'optOut', 'label': 'Other', 'description': '', 'filesConsidered': [],
     'produces': [], 'removalEffect': '', 'available': False},
]


class TestCapabilitiesCommand:
    """`assets capabilities` lists what the deployment offers, from the same /secure-config answer the web reads."""

    def test_json_output_carries_the_entries_unchanged(self, cli_runner, assets_command_mocks):
        with assets_command_mocks as mocks:
            mocks['api_client'].get_secure_config.return_value = {
                'featuresEnabled': 'X', 'assetCapabilities': SECURE_CONFIG_CAPABILITIES}
            result = cli_runner.invoke(cli, ['assets', 'capabilities', '--json-output'])
            assert result.exit_code == 0, result.output
            assert json.loads(result.output[result.output.index('{'):]) == {
                'assetCapabilities': SECURE_CONFIG_CAPABILITIES}
            mocks['api_client'].get_secure_config.assert_called_once()

    def test_text_output_names_each_capability_and_whether_it_is_available(self, cli_runner, assets_command_mocks):
        with assets_command_mocks as mocks:
            mocks['api_client'].get_secure_config.return_value = {'assetCapabilities': SECURE_CONFIG_CAPABILITIES}
            result = cli_runner.invoke(cli, ['assets', 'capabilities'])
            assert result.exit_code == 0, result.output
            assert 'synthCap  (optIn, available)' in result.output
            assert 'otherCap  (optOut, not available)' in result.output
            assert 'If removed: Nothing is deleted.' in result.output

    @pytest.mark.parametrize('answer', [{}, {'assetCapabilities': None}, {'assetCapabilities': 'x'}])
    def test_a_deployment_that_lists_none_gives_an_empty_list(self, cli_runner, assets_command_mocks, answer):
        with assets_command_mocks as mocks:
            mocks['api_client'].get_secure_config.return_value = answer
            result = cli_runner.invoke(cli, ['assets', 'capabilities', '--json-output'])
            assert result.exit_code == 0, result.output
            assert json.loads(result.output[result.output.index('{'):]) == {'assetCapabilities': []}
