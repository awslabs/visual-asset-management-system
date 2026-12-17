"""Execution input files are shown by their path in the asset, not the stored bucket key (#2353)."""

import json

import pytest

from vamscli.main import cli
from vamscli.utils.asset_paths import AssetPathResolver, path_in_asset


@pytest.mark.parametrize("location,key,expected", [
    ("a1/", "/a1/models/x.glb", "/models/x.glb"),
    ("team1/a1/", "/team1/a1/x.glb", "/x.glb"),
    ("db1/a1/", "db1/a1/sub/x.glb", "/sub/x.glb"),
    ("shared/folder/", "/shared/folder/x.glb", "/x.glb"),
    ("a1/", "/a1/", "/"),
    ("in/model.glb", "/in/model.glb", "/model.glb"),
    ("in/model.glb", "/in/model.glb/model.glb", "/model.glb/model.glb"),
    ("in/model.glb", "/in/model.glb/tex/a.png", "/tex/a.png"),
    ("in/model.glb", "/in/model.glb.previewFile.png", "/model.glb.previewFile.png"),
])
def test_path_in_asset(location, key, expected):
    assert path_in_asset(key, location) == expected


@pytest.mark.parametrize("location,key", [("", "/a1/x"), (None, "/a1/x"), ("other/", "/a1/x"), ("a1/", ""),
                                          ("a1/", "/a1")])
def test_path_in_asset_unknown(location, key):
    assert path_in_asset(key, location) is None


def test_resolver_looks_each_asset_up_once_and_survives_failures():
    calls = []

    def fetch(db, asset, show_archived):
        assert show_archived is True
        calls.append((db, asset))
        if asset == "gone":
            raise RuntimeError("denied")
        return {"assetLocation": {"Key": "team1/a1/"}}

    r = AssetPathResolver(fetch)
    assert r.describe("db", "a1", "/team1/a1/x.glb") == "/x.glb"
    assert r.describe("db", "a1", "/team1/a1/y.glb") == "/y.glb"
    assert r.describe("db", "gone", "/k") == "  (stored key: /k)"
    assert r.describe("db", "gone", "/k") == "  (stored key: /k)"
    assert calls == [("db", "a1"), ("db", "gone")]


DETAILS = {'executionId': 'e1', 'workflowDatabaseId': 'db1', 'workflowId': 'wf', 'executionStatus': 'COMPLETED',
           'inputFiles': [{'databaseId': 'db1', 'assetId': 'a1', 'inputAssetFileKey': '/team1/a1/m/x.glb',
                           'versionId': 'v1'}]}


class TestDetailsText:
    def test_details_show_path_in_asset(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_details.return_value = {'message': DETAILS}
            mocks['api_client'].get_asset.return_value = {'assetLocation': {'Key': 'team1/a1/'}}
            result = cli_runner.invoke(cli, ['execution', 'details', 'e1'])
            assert result.exit_code == 0, result.output
            assert 'db1:a1/m/x.glb  (v v1)' in result.output
            assert '/team1/' not in result.output

    def test_details_label_the_stored_key_when_asset_unreadable(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_details.return_value = {'message': DETAILS}
            mocks['api_client'].get_asset.side_effect = Exception('denied')
            result = cli_runner.invoke(cli, ['execution', 'details', 'e1'])
            assert result.exit_code == 0, result.output
            assert 'db1:a1  (stored key: /team1/a1/m/x.glb)  (v v1)' in result.output

    def test_json_output_is_unchanged_and_makes_no_asset_lookup(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_details.return_value = {'message': DETAILS}
            result = cli_runner.invoke(cli, ['execution', 'details', 'e1', '--json-output'])
            assert result.exit_code == 0, result.output
            assert json.loads(result.output) == DETAILS
            mocks['api_client'].get_asset.assert_not_called()


class TestListsText:
    def test_details_files_input_rows(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('execution') as mocks:
            mocks['api_client'].get_execution_details_files.return_value = {'message': {
                'Items': [{'databaseId': 'db1', 'assetId': 'a1', 'inputAssetFileKey': '/db1/a1/x.glb'}]}}
            mocks['api_client'].get_asset.return_value = {'assetLocation': {'Key': 'db1/a1/'}}
            result = cli_runner.invoke(cli, ['execution', 'details', 'files', 'e1', '--collection', 'input'])
            assert result.exit_code == 0, result.output
            assert 'db1:a1/x.glb' in result.output
            assert '/db1/a1/x.glb' not in result.output

    def test_asset_execution_list(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('workflow') as mocks:
            mocks['api_client'].list_workflow_executions.return_value = {'message': {'Items': [{
                'workflowExecutionId': 'e1', 'executionStatus': 'COMPLETED',
                'inputAssetFileKey': '/team1/a1/x.glb'}]}}
            mocks['api_client'].get_asset.return_value = {'assetLocation': {'Key': 'team1/a1/'}}
            result = cli_runner.invoke(cli, ['workflow', 'list-executions', '-d', 'db1', '-a', 'a1'])
            assert result.exit_code == 0, result.output
            assert 'Input File: /x.glb' in result.output


def test_details_resolve_an_archived_asset(cli_runner, generic_command_mocks):
    def get_asset(database_id, asset_id, show_archived=False):
        if not show_archived:
            raise RuntimeError('Asset not found')
        return {'assetLocation': {'Key': 'team1/a1/'}}

    with generic_command_mocks('execution') as mocks:
        mocks['api_client'].get_execution_details.return_value = {'message': DETAILS}
        mocks['api_client'].get_asset.side_effect = get_asset
        result = cli_runner.invoke(cli, ['execution', 'details', 'e1'])
        assert result.exit_code == 0, result.output
        assert 'db1:a1/m/x.glb  (v v1)' in result.output
