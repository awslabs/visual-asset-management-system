"""Capability list options of `database create|update`, and the capability lists in `get` and `list`.

The capability ids here are synthetic: the CLI names no capability, the API registry decides.
"""

import json

import pytest

from vamscli.commands.database import database
from vamscli.utils.exceptions import InvalidDatabaseDataError

from tests.test_database_commands import database_command_mocks  # noqa: F401  (fixture)

CREATE = ['create', '-d', 'db1', '--description', 'A database', '--default-bucket-id', 'b1']
UPDATE = ['update', '-d', 'db1']


def _payload(mocks, method):
    getattr(mocks['api_client'], method).return_value = {'databaseId': 'db1'}
    return lambda: getattr(mocks['api_client'], method).call_args[0][0]


class TestCreate:
    def test_lists_are_repeatable(self, cli_runner, database_command_mocks):
        with database_command_mocks as mocks:
            payload = _payload(mocks, 'create_database')
            result = cli_runner.invoke(database, CREATE + ['--allowed-capability', 'a1c', '--allowed-capability',
                                                           'b2c', '--default-capability', 'a1c'])
            assert result.exit_code == 0, result.output
            assert payload()['allowedAssetCapabilities'] == ['a1c', 'b2c']
            assert payload()['defaultAssetCapabilities'] == ['a1c']

    def test_no_option_sends_no_key(self, cli_runner, database_command_mocks):
        with database_command_mocks as mocks:
            payload = _payload(mocks, 'create_database')
            assert cli_runner.invoke(database, CREATE).exit_code == 0
            assert 'allowedAssetCapabilities' not in payload()
            assert 'defaultAssetCapabilities' not in payload()

    def test_clear_flags_send_empty_lists(self, cli_runner, database_command_mocks):
        with database_command_mocks as mocks:
            payload = _payload(mocks, 'create_database')
            result = cli_runner.invoke(database, CREATE + ['--clear-allowed-capabilities',
                                                           '--clear-default-capabilities'])
            assert result.exit_code == 0, result.output
            assert payload()['allowedAssetCapabilities'] == []
            assert payload()['defaultAssetCapabilities'] == []

    def test_option_overrides_json_input(self, cli_runner, database_command_mocks):
        with database_command_mocks as mocks:
            payload = _payload(mocks, 'create_database')
            body = json.dumps({'databaseId': 'x', 'description': 'd', 'defaultBucketId': 'b1',
                               'allowedAssetCapabilities': ['fromJson'], 'defaultAssetCapabilities': ['fromJson']})
            result = cli_runner.invoke(database, ['create', '-d', 'db1', '--json-input', body,
                                                  '--allowed-capability', 'opt'])
            assert result.exit_code == 0, result.output
            assert payload()['allowedAssetCapabilities'] == ['opt']
            assert payload()['defaultAssetCapabilities'] == ['fromJson']


class TestUpdate:
    def test_lists_and_clears(self, cli_runner, database_command_mocks):
        with database_command_mocks as mocks:
            payload = _payload(mocks, 'update_database')
            result = cli_runner.invoke(database, UPDATE + ['--allowed-capability', 'a1c', '--clear-default-capabilities'])
            assert result.exit_code == 0, result.output
            assert payload() == {'databaseId': 'db1', 'allowedAssetCapabilities': ['a1c'],
                                 'defaultAssetCapabilities': []}

    @pytest.mark.parametrize('flag', ['--clear-allowed-capabilities', '--clear-default-capabilities'])
    def test_a_clear_flag_alone_satisfies_at_least_one(self, cli_runner, database_command_mocks, flag):
        with database_command_mocks as mocks:
            _payload(mocks, 'update_database')
            assert cli_runner.invoke(database, UPDATE + [flag]).exit_code == 0

    def test_at_least_one_message_names_the_options(self, cli_runner, database_command_mocks):
        with database_command_mocks as mocks:
            _payload(mocks, 'update_database')
            result = cli_runner.invoke(database, UPDATE)
            for option in ('--allowed-capability', '--default-capability', '--clear-allowed-capabilities',
                           '--clear-default-capabilities'):
                assert option in result.output

    @pytest.mark.parametrize('args,message', [
        (['--allowed-capability', 'x', '--clear-allowed-capabilities'],
         'Cannot use both --allowed-capability and --clear-allowed-capabilities'),
        (['--default-capability', 'x', '--clear-default-capabilities'],
         'Cannot use both --default-capability and --clear-default-capabilities')])
    @pytest.mark.parametrize('command', [CREATE, UPDATE])
    def test_conflicts_exit_2(self, cli_runner, database_command_mocks, command, args, message):
        with database_command_mocks as mocks:
            _payload(mocks, 'update_database')
            _payload(mocks, 'create_database')
            result = cli_runner.invoke(database, command + args)
            assert result.exit_code == 2
            assert message in result.output
            mocks['api_client'].update_database.assert_not_called()
            mocks['api_client'].create_database.assert_not_called()

    def test_option_overrides_json_input(self, cli_runner, database_command_mocks):
        with database_command_mocks as mocks:
            payload = _payload(mocks, 'update_database')
            body = json.dumps({'databaseId': 'x', 'defaultAssetCapabilities': ['fromJson']})
            result = cli_runner.invoke(database, ['update', '-d', 'db1', '--json-input', body,
                                                  '--default-capability', 'opt'])
            assert result.exit_code == 0, result.output
            assert payload() == {'databaseId': 'db1', 'defaultAssetCapabilities': ['opt']}

    def test_400_prints_server_message_and_code(self, cli_runner, database_command_mocks):
        error = InvalidDatabaseDataError('Invalid database data: not allowed [CAPABILITY_DEFAULT_NOT_ALLOWED]')
        error.json_fields = {'code': 'CAPABILITY_DEFAULT_NOT_ALLOWED'}
        with database_command_mocks as mocks:
            mocks['api_client'].update_database.side_effect = error
            result = cli_runner.invoke(database, UPDATE + ['--default-capability', 'x'])
            assert result.exit_code != 0
            assert 'not allowed' in result.output and 'CAPABILITY_DEFAULT_NOT_ALLOWED' in result.output
            as_json = cli_runner.invoke(database, UPDATE + ['--default-capability', 'x', '--json-output'])
            assert json.loads(as_json.output)['code'] == 'CAPABILITY_DEFAULT_NOT_ALLOWED'


class TestReads:
    RECORD = {'databaseId': 'db1', 'description': 'd', 'allowedAssetCapabilities': ['a1c', 'b2c'],
              'defaultAssetCapabilities': ['a1c']}

    def test_get_json_output_echoes_both_keys(self, cli_runner, database_command_mocks):
        with database_command_mocks as mocks:
            mocks['api_client'].get_database.return_value = self.RECORD
            result = cli_runner.invoke(database, ['get', '-d', 'db1', '--json-output'])
            assert result.exit_code == 0, result.output
            data = json.loads(result.output)
            assert data['allowedAssetCapabilities'] == ['a1c', 'b2c']
            assert data['defaultAssetCapabilities'] == ['a1c']

    def test_list_json_output_echoes_both_keys(self, cli_runner, database_command_mocks):
        with database_command_mocks as mocks:
            mocks['api_client'].list_databases.return_value = {'Items': [self.RECORD]}
            result = cli_runner.invoke(database, ['list', '--json-output'])
            assert result.exit_code == 0, result.output
            item = json.loads(result.output)['Items'][0]
            assert item['allowedAssetCapabilities'] == ['a1c', 'b2c']

    def test_human_output_get_and_list(self, cli_runner, database_command_mocks):
        with database_command_mocks as mocks:
            mocks['api_client'].get_database.return_value = self.RECORD
            mocks['api_client'].list_databases.return_value = {'Items': [self.RECORD, {'databaseId': 'old'}]}
            got = cli_runner.invoke(database, ['get', '-d', 'db1'])
            assert 'Allowed Capabilities: a1c, b2c' in got.output
            assert 'Default Capabilities: a1c' in got.output
            listed = cli_runner.invoke(database, ['list'])
            assert 'Allowed Capabilities: a1c, b2c' in listed.output
            assert 'Allowed Capabilities: None' in listed.output  # a record from an older API
