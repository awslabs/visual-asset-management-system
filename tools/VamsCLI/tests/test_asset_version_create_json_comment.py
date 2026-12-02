"""asset-version create: the comment may come from --json-input."""

import json
from unittest.mock import mock_open, patch

import pytest

from vamscli.commands.asset_version import asset_version


@pytest.fixture
def asset_version_command_mocks(generic_command_mocks):
    return generic_command_mocks('asset_version')


def test_create_json_input_supplies_comment(cli_runner, asset_version_command_mocks):
    """--json-input carries the comment, so --comment is not required."""
    with asset_version_command_mocks as mocks:
        mocks['api_client'].create_asset_version.return_value = {
            'success': True,
            'message': 'Successfully created version 2 with 2 files',
            'assetId': 'test-asset',
            'assetVersionId': '2',
            'operation': 'create',
            'timestamp': '2024-01-01T00:00:00Z',
            'skippedFiles': [],
        }
        json_data = {'useLatestFiles': True, 'comment': 'Comment from JSON'}

        with patch('builtins.open', mock_open(read_data=json.dumps(json_data))):
            result = cli_runner.invoke(asset_version, [
                'create', '-d', 'test-db', '-a', 'test-asset',
                '--json-input', 'version-data.json',
            ])

        assert result.exit_code == 0
        assert 'Missing option' not in result.output
        mocks['api_client'].create_asset_version.assert_called_once_with(
            'test-db', 'test-asset', json_data
        )


def test_create_requires_comment_without_json_input(cli_runner, asset_version_command_mocks):
    """Without --json-input, a missing --comment is still refused."""
    with asset_version_command_mocks as mocks:
        result = cli_runner.invoke(asset_version, [
            'create', '-d', 'test-db', '-a', 'test-asset',
        ])

        assert result.exit_code == 2
        assert "Missing option '--comment'" in result.output
        mocks['api_client'].create_asset_version.assert_not_called()
