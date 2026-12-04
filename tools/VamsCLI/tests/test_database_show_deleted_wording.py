"""`database list --show-deleted` lists only the deleted databases, and every description says so (issue #1425)."""

from vamscli.main import cli


def test_cli_help_says_only_deleted(cli_runner):
    result = cli_runner.invoke(cli, ['database', 'list', '--help'])
    assert result.exit_code == 0
    flat = ' '.join(result.output.split())
    assert 'List only deleted databases' in flat
    assert 'Include deleted databases' not in flat


def test_api_client_docstring_says_only_deleted():
    from vamscli.utils.api_client import APIClient
    assert 'ONLY the deleted databases' in APIClient.list_databases.__doc__
