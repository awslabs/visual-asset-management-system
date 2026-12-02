"""Bulk metadata delete commands exit non-zero when any item fails (issue #2106).

The --json-output body is the API response, unchanged. In text mode the success banner is left out and a
closing line counts the items that could not be deleted.
"""

import json
from unittest.mock import patch, mock_open

import pytest

from vamscli.main import cli

FAILED = {
    'success': False, 'totalItems': 1, 'successCount': 0, 'failureCount': 1,
    'successfulItems': [], 'failedItems': [{'key': 'nope', 'error': 'Metadata key not found'}],
    'message': 'Deleted 0 of 1 metadata items',
}
PARTIAL = dict(FAILED, totalItems=2, successCount=1, successfulItems=['a'], success=False)
OK = {'success': True, 'totalItems': 1, 'successCount': 1, 'failureCount': 0,
      'successfulItems': ['a'], 'failedItems': []}

# (argv, APIClient method)
COMMANDS = [
    (['metadata', 'asset', 'delete', '-d', 'db', '-a', 'as'], 'delete_asset_metadata_v2'),
    (['metadata', 'file', 'delete', '-d', 'db', '-a', 'as', '--file-path', 'f.txt', '--type', 'metadata'],
     'delete_file_metadata_v2'),
    (['metadata', 'asset-link', 'delete', '--asset-link-id', 'l1'], 'delete_asset_link_metadata_v2'),
    (['metadata', 'database', 'delete', '-d', 'db'], 'delete_database_metadata_v2'),
]


@pytest.fixture
def mocks(generic_command_mocks):
    with generic_command_mocks('metadata') as m:
        yield m['api_client']


def _invoke(cli_runner, argv, extra=()):
    data = json.dumps({'metadataKeys': ['nope']})
    with patch('builtins.open', mock_open(read_data=data)), patch('pathlib.Path.exists', return_value=True):
        return cli_runner.invoke(cli, argv + ['--json-input', '@k.json', *extra])


@pytest.mark.parametrize('argv,method', COMMANDS)
def test_failure_exits_nonzero(cli_runner, mocks, argv, method):
    getattr(mocks, method).return_value = FAILED
    result = _invoke(cli_runner, argv)
    assert result.exit_code == 1, result.output
    assert 'deleted successfully' not in result.output
    assert 'Metadata key not found' in result.output


@pytest.mark.parametrize('argv,method', COMMANDS)
def test_partial_failure_exits_nonzero(cli_runner, mocks, argv, method):
    getattr(mocks, method).return_value = PARTIAL
    assert _invoke(cli_runner, argv).exit_code == 1


@pytest.mark.parametrize('argv,method', COMMANDS)
def test_json_output_unchanged_on_failure(cli_runner, mocks, argv, method):
    getattr(mocks, method).return_value = FAILED
    result = _invoke(cli_runner, argv, ['--json-output'])
    assert result.exit_code == 1
    assert json.loads(result.output) == FAILED


@pytest.mark.parametrize('argv,method', COMMANDS)
def test_success_exits_zero(cli_runner, mocks, argv, method):
    getattr(mocks, method).return_value = OK
    result = _invoke(cli_runner, argv)
    assert result.exit_code == 0, result.output
    assert 'deleted successfully' in result.output
