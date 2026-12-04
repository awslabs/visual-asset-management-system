"""`asset-version create` and `revert` refuse a missing comment before any request (issues #2153, #2209)."""

import json

import pytest

from vamscli.main import cli

from tests.test_asset_version_commands import asset_version_command_mocks  # noqa: F401 - fixture

OK = {'message': 'ok', 'assetVersionId': '2'}


def _args(command, *extra):
    base = ['asset-version', command, '-d', 'db', '-a', 'asset']
    return base + (['-v', '1'] if command == 'revert' else []) + list(extra)


def _client_call(mocks, command):
    return mocks['api_client'].revert_asset_version if command == 'revert' else mocks['api_client'].create_asset_version


@pytest.mark.parametrize("command", ["create", "revert"])
class TestCommentRequired:
    def test_no_comment_is_a_usage_error_and_sends_nothing(self, command, cli_runner, asset_version_command_mocks):  # noqa: F811
        with asset_version_command_mocks as mocks:
            result = cli_runner.invoke(cli, _args(command))
        assert result.exit_code == 2
        assert 'comment' in result.output.lower()
        assert not _client_call(mocks, command).called

    def test_json_input_without_a_comment_is_refused_before_a_request(self, command, cli_runner, asset_version_command_mocks):  # noqa: F811
        with asset_version_command_mocks as mocks:
            result = cli_runner.invoke(cli, _args(command, '--json-input', json.dumps({'useLatestFiles': True})))
        assert result.exit_code == 2
        assert not _client_call(mocks, command).called

    def test_an_empty_comment_in_json_input_is_refused(self, command, cli_runner, asset_version_command_mocks):  # noqa: F811
        with asset_version_command_mocks as mocks:
            result = cli_runner.invoke(cli, _args(command, '--json-input', json.dumps({'comment': '  '})))
        assert result.exit_code == 2
        assert not _client_call(mocks, command).called

    def test_the_comment_inside_json_input_is_sent(self, command, cli_runner, asset_version_command_mocks):  # noqa: F811
        with asset_version_command_mocks as mocks:
            _client_call(mocks, command).return_value = OK
            result = cli_runner.invoke(cli, _args(command, '--json-input', json.dumps({'comment': 'from json'})))
        assert result.exit_code == 0, result.output
        assert _client_call(mocks, command).call_args[0][-1]['comment'] == 'from json'

    def test_the_comment_flag_is_sent(self, command, cli_runner, asset_version_command_mocks):  # noqa: F811
        with asset_version_command_mocks as mocks:
            _client_call(mocks, command).return_value = OK
            result = cli_runner.invoke(cli, _args(command, '--comment', 'flag'))
        assert result.exit_code == 0, result.output
        assert _client_call(mocks, command).call_args[0][-1]['comment'] == 'flag'
