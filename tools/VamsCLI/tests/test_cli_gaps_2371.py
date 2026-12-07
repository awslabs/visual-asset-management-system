"""CLI gaps from the v2.7.0 review: disconnected buckets, bucket status, NL search enrich,
assetLocation naming, and docs-site coverage of every click option (#2371-#2374, #2399)."""

import glob
import json
import os
from pathlib import Path
from unittest.mock import patch

import click
import pytest

from vamscli.commands.database import database
from vamscli.constants import BUCKET_QUERY_SHOW_DISCONNECTED, BUCKET_STATUS_ACTIVE
from vamscli.main import cli


class TestListBucketsShowDisconnected:
    def test_help_lists_the_option(self, cli_runner):
        result = cli_runner.invoke(database, ['list-buckets', '--help'])
        assert result.exit_code == 0
        assert '--show-disconnected' in result.output

    def test_default_sends_no_query_parameter(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('database') as mocks:
            mocks['api_client'].list_buckets.return_value = {'Items': []}
            result = cli_runner.invoke(database, ['list-buckets'])
            assert result.exit_code == 0
            mocks['api_client'].list_buckets.assert_called_once_with({})

    def test_flag_sends_show_disconnected_and_prints_status(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('database') as mocks:
            mocks['api_client'].list_buckets.return_value = {
                'Items': [{'bucketId': 'b1', 'bucketName': 'gone', 'baseAssetsPrefix': '/',
                           'status': 'disconnected'}]}
            result = cli_runner.invoke(database, ['list-buckets', '--show-disconnected'])
            assert result.exit_code == 0
            mocks['api_client'].list_buckets.assert_called_once_with({BUCKET_QUERY_SHOW_DISCONNECTED: 'true'})
            assert 'Status: disconnected' in result.output

    def test_flag_is_sent_on_every_auto_paginated_page(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('database') as mocks:
            mocks['api_client'].list_buckets.side_effect = [
                {'Items': [{'bucketId': 'b1'}], 'NextToken': 't'},
                {'Items': [{'bucketId': 'b2'}]},
            ]
            result = cli_runner.invoke(database, ['list-buckets', '--show-disconnected', '--auto-paginate'])
            assert result.exit_code == 0
            for call in mocks['api_client'].list_buckets.call_args_list:
                assert call[0][0][BUCKET_QUERY_SHOW_DISCONNECTED] == 'true'

    def test_json_output_is_pure_json(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('database') as mocks:
            mocks['api_client'].list_buckets.return_value = {'Items': [{'bucketId': 'b1', 'status': 'disconnected'}]}
            result = cli_runner.invoke(database, ['list-buckets', '--show-disconnected', '--json-output'])
            assert result.exit_code == 0
            assert json.loads(result.output)['Items'][0]['status'] == 'disconnected'

    def test_api_client_forwards_the_parameter(self):
        from vamscli.utils.api_client import APIClient
        client = APIClient.__new__(APIClient)
        seen = {}

        class _Resp:
            def json(self):
                return {'Items': []}

        def fake_get(path, include_auth=True, params=None, raise_http_errors=False):
            seen.update(path=path, params=params)
            return _Resp()

        client.get = fake_get
        client.list_buckets({BUCKET_QUERY_SHOW_DISCONNECTED: 'true'})
        assert seen['params'] == {'showDisconnected': 'true'}


class TestBucketStatusOutput:
    def test_database_get_names_a_disconnected_bucket(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('database') as mocks:
            mocks['api_client'].get_database.return_value = {
                'databaseId': 'd', 'bucketName': 'b', 'bucketStatus': 'disconnected'}
            result = cli_runner.invoke(database, ['get', '-d', 'd'])
            assert result.exit_code == 0
            assert 'Bucket Status: disconnected' in result.output

    def test_database_get_active_or_absent_status_prints_no_line(self, cli_runner, generic_command_mocks):
        for extra in ({'bucketStatus': BUCKET_STATUS_ACTIVE}, {}):
            with generic_command_mocks('database') as mocks:
                mocks['api_client'].get_database.return_value = {'databaseId': 'd', 'bucketName': 'b', **extra}
                result = cli_runner.invoke(database, ['get', '-d', 'd'])
                assert result.exit_code == 0
                assert 'Bucket Status' not in result.output

    def test_database_get_json_output_carries_the_field_unchanged(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('database') as mocks:
            mocks['api_client'].get_database.return_value = {
                'databaseId': 'd', 'bucketName': 'b', 'bucketStatus': 'disconnected'}
            result = cli_runner.invoke(database, ['get', '-d', 'd', '--json-output'])
            assert result.exit_code == 0
            assert json.loads(result.output)['bucketStatus'] == 'disconnected'
            assert 'Bucket Status:' not in result.output

    def test_database_list_names_a_disconnected_bucket(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('database') as mocks:
            mocks['api_client'].list_databases.return_value = {
                'Items': [{'databaseId': 'd', 'bucketName': 'b', 'bucketStatus': 'disconnected'}]}
            result = cli_runner.invoke(database, ['list'])
            assert result.exit_code == 0
            assert 'Bucket Status: disconnected' in result.output

    def test_asset_formatter(self):
        from vamscli.commands.assets import format_asset_output
        text = format_asset_output({'assetId': 'a', 'bucketStatus': 'disconnected',
                                    'assetLocation': {'Key': 'a/'}})
        assert 'Bucket Status: disconnected' in text
        assert 'Bucket Status' not in format_asset_output({'assetId': 'a', 'bucketStatus': 'active'})
        assert 'Bucket Status' not in format_asset_output({'assetId': 'a'})
        assert json.loads(format_asset_output({'assetId': 'a', 'bucketStatus': 'disconnected'}, True))['bucketStatus'] == 'disconnected'


@pytest.fixture
def search_command_mocks(generic_command_mocks):
    return generic_command_mocks('search')


class TestSearchNlpNoEnrich:
    def _run(self, cli_runner, search_command_mocks, extra):
        with search_command_mocks as mocks:
            mocks['api_client'].search_nlp.return_value = {'hits': {'total': {'value': 0, 'relation': 'eq'}, 'hits': []},
                                                           'warnings': []}
            result = cli_runner.invoke(cli, ['search', 'nlp', '-q', 'pump'] + extra)
            assert result.exit_code == 0, result.output
            return mocks['api_client'].search_nlp.call_args[0][0]

    def test_default_omits_enrich(self, cli_runner, search_command_mocks):
        assert 'enrich' not in self._run(cli_runner, search_command_mocks, [])

    def test_no_enrich_sends_false(self, cli_runner, search_command_mocks):
        assert self._run(cli_runner, search_command_mocks, ['--no-enrich'])['enrich'] is False

    def test_help_lists_the_option(self, cli_runner):
        assert '--no-enrich' in cli_runner.invoke(cli, ['search', 'nlp', '--help']).output


class TestSyncAssetPath:
    def test_result_carries_assetPath_beside_assetLocation(self):
        from vamscli.utils.sync_engine import normalize_asset_location
        # both result keys are built from the same normalised value
        src = Path(__file__).resolve().parents[1] / 'vamscli' / 'commands' / 'sync.py'
        text = src.read_text()
        assert text.count("'assetPath': normalize_asset_location(asset_location)") == 2
        assert normalize_asset_location('textures') == '/textures/'

    def test_help_says_inside_the_asset(self, cli_runner):
        for sub in ('push', 'pull'):
            out = cli_runner.invoke(cli, ['sync', 'file', sub, '--help']).output
            assert 'INSIDE the asset' in ' '.join(out.split())


def _docs_root() -> Path:
    return Path(__file__).resolve().parents[3] / 'documentation' / 'docusaurus-site' / 'docs'


@pytest.mark.skipif(not _docs_root().is_dir(), reason='docs site not present (packaged CLI test run)')
class TestDocsSiteCoversEveryOption:
    """Every `--option` of every command is named on a docs-site page that names the command."""

    def test_every_option_is_documented(self):
        pages = [Path(f).read_text(encoding='utf-8') for f in glob.glob(str(_docs_root() / '**' / '*.md'), recursive=True)]
        missing = []

        def walk(cmd, path):
            if isinstance(cmd, click.Group):
                for name, sub in cmd.commands.items():
                    walk(sub, path + [name])
                return
            full = ' '.join(path)
            candidates = [t for t in pages if full in t]
            if not candidates:
                missing.append((full, '<command not documented>'))
                return
            for param in cmd.params:
                opt = next((o for o in param.opts if o.startswith('--')), None)
                if opt and opt != '--help' and not any(opt in t for t in candidates):
                    missing.append((full, opt))

        walk(cli, [])
        assert not missing, missing

    def test_version_command_is_in_the_command_reference(self):
        text = (_docs_root() / 'cli' / 'command-reference.md').read_text(encoding='utf-8')
        assert 'vamscli version' in text
