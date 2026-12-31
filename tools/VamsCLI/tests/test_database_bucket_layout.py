"""`vamscli database get` and `database list` print where a database's files live: its bucket registration's
name, base prefix and folder layout (`bucketLayout`, answered from 2.8.0; #1735), as the web's Databases table
shows them. A server before 2.8.0 answers no `bucketLayout` and no line is printed; `--json-output` carries the
API's answer unchanged."""

import json

from vamscli.commands.database import database

ROW = {'databaseId': 'survey', 'bucketName': 'scans', 'baseAssetsPrefix': 'lidar/',
       'bucketLayout': '{databaseId}/{assetId}'}


class TestDatabaseGet:
    def test_prints_the_layout(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('database') as mocks:
            mocks['api_client'].get_database.return_value = dict(ROW)
            result = cli_runner.invoke(database, ['get', '-d', 'survey'])
            assert result.exit_code == 0, result.output
            assert '  Base Assets Prefix: lidar/' in result.output
            assert '  Bucket Layout: {databaseId}/{assetId}' in result.output

    def test_an_earlier_server_prints_no_layout_line(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('database') as mocks:
            mocks['api_client'].get_database.return_value = {k: v for k, v in ROW.items() if k != 'bucketLayout'}
            result = cli_runner.invoke(database, ['get', '-d', 'survey'])
            assert result.exit_code == 0, result.output
            assert 'Bucket Layout' not in result.output

    def test_json_output_carries_the_field(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('database') as mocks:
            mocks['api_client'].get_database.return_value = dict(ROW, bucketLayout='{assetId}')
            result = cli_runner.invoke(database, ['get', '-d', 'survey', '--json-output'])
            assert result.exit_code == 0, result.output
            assert json.loads(result.output)['bucketLayout'] == '{assetId}'


class TestDatabaseList:
    def test_prints_each_databases_prefix_and_layout(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('database') as mocks:
            mocks['api_client'].list_databases.return_value = {'Items': [
                dict(ROW),
                {'databaseId': 'default', 'bucketName': 'assets', 'baseAssetsPrefix': '/', 'bucketLayout': '{assetId}'},
                {'databaseId': 'loose', 'bucketName': None, 'bucketLayout': None},
            ]}
            result = cli_runner.invoke(database, ['list'])
            assert result.exit_code == 0, result.output
            assert 'Base Assets Prefix: lidar/' in result.output
            assert 'Bucket Layout: {databaseId}/{assetId}' in result.output
            assert 'Bucket Layout: {assetId}' in result.output
            assert result.output.count('Bucket Layout:') == 2

    def test_json_output_carries_the_field(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('database') as mocks:
            mocks['api_client'].list_databases.return_value = {'Items': [dict(ROW)]}
            result = cli_runner.invoke(database, ['list', '--json-output'])
            assert result.exit_code == 0, result.output
            assert json.loads(result.output)['Items'][0]['bucketLayout'] == '{databaseId}/{assetId}'
