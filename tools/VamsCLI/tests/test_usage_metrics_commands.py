"""`assets metrics`, `file metrics` and the `--include-metrics` options (#3103)."""

import json

import pytest

from vamscli.main import cli
from vamscli.utils.exceptions import APIError, AssetNotFoundError

ASSET_METRICS = {
    "databaseId": "db1", "assetId": "a1",
    "metrics": {
        "dl": {"count": 7, "fileCount": 31, "lastAt": "2026-12-26T10:15:00.000Z", "lastBy": "alice"},
        "dlViewer": {"count": 0, "fileCount": 0},
        "ul": {"count": 2, "lastAt": "2026-12-20T08:00:00.000Z"},
        "wf": {"count": 1, "lastAt": "2026-12-20T08:05:00.000Z"},
        "fav": {"count": 0},
        "newThing": {"count": 3},
    },
}


@pytest.fixture
def asset_mocks(generic_command_mocks):
    return generic_command_mocks('usage_metrics')


class TestAssetMetrics:
    def test_output(self, cli_runner, asset_mocks):
        with asset_mocks as m:
            m['api_client'].get_asset_metrics.return_value = ASSET_METRICS
            result = cli_runner.invoke(cli, ['assets', 'metrics', 'a1', '-d', 'db1'])
        assert result.exit_code == 0, result.output
        m['api_client'].get_asset_metrics.assert_called_once_with('db1', 'a1')
        assert 'Downloads: 7, 31 file(s) (last 2026-12-26T10:15:00.000Z by alice)' in result.output
        assert 'Uploads: 2 (last 2026-12-20T08:00:00.000Z)' in result.output
        assert 'Favorites: 0' in result.output
        assert 'newThing: 3' in result.output  # a metric this CLI does not know still prints

    def test_actor_only_when_returned(self, cli_runner, asset_mocks):
        data = json.loads(json.dumps(ASSET_METRICS))
        del data['metrics']['dl']['lastBy']
        with asset_mocks as m:
            m['api_client'].get_asset_metrics.return_value = data
            result = cli_runner.invoke(cli, ['assets', 'metrics', 'a1', '-d', 'db1'])
        assert ' by ' not in result.output

    def test_json_output_is_the_api_response(self, cli_runner, asset_mocks):
        with asset_mocks as m:
            m['api_client'].get_asset_metrics.return_value = ASSET_METRICS
            result = cli_runner.invoke(cli, ['assets', 'metrics', 'a1', '-d', 'db1', '--json-output'])
        assert json.loads(result.output) == ASSET_METRICS

    def test_not_found(self, cli_runner, asset_mocks):
        with asset_mocks as m:
            m['api_client'].get_asset_metrics.side_effect = AssetNotFoundError("Asset 'a1' not found")
            result = cli_runner.invoke(cli, ['assets', 'metrics', 'a1', '-d', 'db1'])
        assert result.exit_code != 0
        assert 'Asset Not Found' in result.output

    def test_not_found_json(self, cli_runner, asset_mocks):
        with asset_mocks as m:
            m['api_client'].get_asset_metrics.side_effect = AssetNotFoundError("nope")
            result = cli_runner.invoke(cli, ['assets', 'metrics', 'a1', '-d', 'db1', '--json-output'])
        assert result.exit_code == 1
        assert json.loads(result.output)['error'] == 'nope'

    def test_server_error_is_not_zero(self, cli_runner, asset_mocks):
        with asset_mocks as m:
            m['api_client'].get_asset_metrics.side_effect = APIError("Server error (500): counters unreadable")
            result = cli_runner.invoke(cli, ['assets', 'metrics', 'a1', '-d', 'db1'])
        assert result.exit_code != 0
        assert 'counters unreadable' in result.output

    def test_database_is_required(self, cli_runner, asset_mocks):
        with asset_mocks:
            assert cli_runner.invoke(cli, ['assets', 'metrics', 'a1']).exit_code == 2


def _rows(n, start=0):
    return [{"filePath": f"/f{start + i}.glb", "metrics": {"dl": {"count": 1, "fileCount": 1}}}
            for i in range(n)]


class TestFileMetrics:
    def test_manual_page(self, cli_runner, asset_mocks):
        with asset_mocks as m:
            m['api_client'].list_asset_file_metrics.return_value = {
                "databaseId": "db1", "assetId": "a1", "Items": _rows(2), "NextToken": "t2"}
            result = cli_runner.invoke(cli, ['file', 'metrics', '-d', 'db1', '-a', 'a1', '--prefix', '/m',
                                             '--page-size', '50', '--starting-token', 't1'])
        assert result.exit_code == 0, result.output
        m['api_client'].list_asset_file_metrics.assert_called_once_with(
            'db1', 'a1', {"prefix": "/m", "pageSize": 50, "startingToken": "t1"})
        assert '/f0.glb' in result.output and 'Downloads: 1, 1 file(s)' in result.output
        assert 'Next token: t2' in result.output
        assert 'no longer be in the asset' in result.output

    def test_hashed_path_row(self, cli_runner, asset_mocks):
        with asset_mocks as m:
            m['api_client'].list_asset_file_metrics.return_value = {
                "Items": [{"filePath": None, "pathHash": "abc123", "metrics": {"dl": {"count": 1}}}]}
            result = cli_runner.invoke(cli, ['file', 'metrics', '-d', 'db1', '-a', 'a1'])
        assert '(long path, hash abc123)' in result.output

    def test_empty(self, cli_runner, asset_mocks):
        with asset_mocks as m:
            m['api_client'].list_asset_file_metrics.return_value = {"Items": []}
            result = cli_runner.invoke(cli, ['file', 'metrics', '-d', 'db1', '-a', 'a1'])
        assert 'No file usage recorded.' in result.output

    def test_auto_paginate(self, cli_runner, asset_mocks):
        with asset_mocks as m:
            m['api_client'].list_asset_file_metrics.side_effect = [
                {"Items": _rows(2), "NextToken": "t1"}, {"Items": _rows(1, 2)}]
            result = cli_runner.invoke(cli, ['file', 'metrics', '-d', 'db1', '-a', 'a1', '--auto-paginate',
                                             '--json-output'])
        body = json.loads(result.output)
        assert body['totalItems'] == 3 and body['pageCount'] == 2
        assert m['api_client'].list_asset_file_metrics.call_args_list[1][0][2] == {"startingToken": "t1"}

    def test_auto_paginate_cap(self, cli_runner, asset_mocks):
        with asset_mocks as m:
            m['api_client'].list_asset_file_metrics.return_value = {"Items": _rows(5), "NextToken": "x"}
            result = cli_runner.invoke(cli, ['file', 'metrics', '-d', 'db1', '-a', 'a1', '--auto-paginate',
                                             '--max-items', '2', '--json-output'])
        body = json.loads(result.output)
        assert len(body['Items']) == 2 and 'Reached maximum of 2 items' in body['note']

    def test_token_and_auto_paginate_conflict(self, cli_runner, asset_mocks):
        with asset_mocks:
            result = cli_runner.invoke(cli, ['file', 'metrics', '-d', 'd', '-a', 'a', '--auto-paginate',
                                             '--starting-token', 't'])
        assert result.exit_code != 0

    def test_page_size_ceiling(self, cli_runner, asset_mocks):
        with asset_mocks:
            result = cli_runner.invoke(cli, ['file', 'metrics', '-d', 'd', '-a', 'a', '--page-size', '1001'])
        assert result.exit_code == 2

    def test_not_found(self, cli_runner, asset_mocks):
        with asset_mocks as m:
            m['api_client'].list_asset_file_metrics.side_effect = AssetNotFoundError("x")
            result = cli_runner.invoke(cli, ['file', 'metrics', '-d', 'd', '-a', 'a'])
        assert result.exit_code != 0 and 'Asset Not Found' in result.output


class TestIncludeMetricsOptions:
    def test_database_list_sends_and_shows(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('database') as m:
            m['api_client'].list_databases.return_value = {"Items": [
                {"databaseId": "db1", "description": "d", "assetCount": 1,
                 "metrics": {"dl": {"count": 4, "fileCount": 9}, "fav": {"count": 1}}}]}
            result = cli_runner.invoke(cli, ['database', 'list', '--include-metrics'])
        assert result.exit_code == 0, result.output
        assert m['api_client'].list_databases.call_args.kwargs['params'] == {"includeMetrics": "true"}
        assert 'Usage Metrics:' in result.output and 'Downloads: 4, 9 file(s)' in result.output

    def test_database_list_default_sends_nothing_new(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('database') as m:
            m['api_client'].list_databases.return_value = {"Items": []}
            cli_runner.invoke(cli, ['database', 'list'])
        assert m['api_client'].list_databases.call_args.kwargs['params'] == {}

    def test_database_list_null_metrics_prints_a_notice(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('database') as m:
            m['api_client'].list_databases.return_value = {"Items": [
                {"databaseId": "db1", "description": "d", "assetCount": 1, "metrics": None}]}
            result = cli_runner.invoke(cli, ['database', 'list', '--include-metrics'])
        assert 'Usage Metrics: unavailable' in result.output

    def test_database_list_null_metrics_without_the_flag_prints_nothing(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('database') as m:
            m['api_client'].list_databases.return_value = {"Items": [
                {"databaseId": "db1", "description": "d", "assetCount": 1}]}
            result = cli_runner.invoke(cli, ['database', 'list'])
        assert 'Usage Metrics' not in result.output

    def test_database_list_null_metrics_json_is_as_returned(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('database') as m:
            m['api_client'].list_databases.return_value = {"Items": [{"databaseId": "db1", "metrics": None}]}
            result = cli_runner.invoke(cli, ['database', 'list', '--include-metrics', '--json-output'])
        assert json.loads(result.output)['Items'][0]['metrics'] is None

    def test_file_list_null_metrics_notice(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('file') as m:
            m['api_client'].list_asset_files.return_value = {"items": [
                {"relativePath": "/a.glb", "size": 3, "isFolder": False, "metrics": None}]}
            result = cli_runner.invoke(cli, ['file', 'list', '-d', 'db1', '-a', 'a1', '--include-metrics'])
        assert 'Usage metrics: unavailable' in result.output

    def test_database_list_against_an_older_server_says_the_deployment_has_no_metrics(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('database') as m:
            m['api_client'].list_databases.return_value = {"Items": [
                {"databaseId": "db1", "description": "d", "assetCount": 1},
                {"databaseId": "db2", "description": "d", "assetCount": 2}]}
            result = cli_runner.invoke(cli, ['database', 'list', '--include-metrics'])
        assert 'does not return usage metrics' in result.output
        assert 'could not be read' not in result.output

    def test_database_list_with_one_unreadable_item_keeps_the_read_failure_notice(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('database') as m:
            m['api_client'].list_databases.return_value = {"Items": [
                {"databaseId": "db1", "description": "d", "assetCount": 1, "metrics": None},
                {"databaseId": "db2", "description": "d", "assetCount": 2,
                 "metrics": {"dl": {"count": 1}}}]}
            result = cli_runner.invoke(cli, ['database', 'list', '--include-metrics'])
        assert 'could not be read' in result.output
        assert 'does not return usage metrics' not in result.output

    def test_file_list_against_an_older_server_says_the_deployment_has_no_metrics(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('file') as m:
            m['api_client'].list_asset_files.return_value = {"items": [
                {"relativePath": "/a.glb", "size": 3, "isFolder": False}]}
            result = cli_runner.invoke(cli, ['file', 'list', '-d', 'db1', '-a', 'a1', '--include-metrics'])
        assert 'does not return usage metrics' in result.output

    def test_metrics_commands_name_the_switch_when_the_routes_answer_not_found(self, cli_runner, generic_command_mocks):
        from vamscli.utils.exceptions import UsageMetricsDisabledError
        from vamscli.constants import USAGE_METRICS_UNAVAILABLE_MESSAGE
        with generic_command_mocks('usage_metrics') as m:
            m['api_client'].get_asset_metrics.side_effect = UsageMetricsDisabledError(USAGE_METRICS_UNAVAILABLE_MESSAGE)
            result = cli_runner.invoke(cli, ['assets', 'metrics', 'a1', '-d', 'db1'])
        assert result.exit_code != 0
        assert 'Usage Metrics Unavailable' in result.output
        assert 'usage metrics is off' in result.output
        assert 'Asset Not Found' not in result.output

    def test_database_list_auto_paginate_sends_on_every_page(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('database') as m:
            m['api_client'].list_databases.side_effect = [
                {"Items": [{"databaseId": "a"}], "NextToken": "t"}, {"Items": [{"databaseId": "b"}]}]
            cli_runner.invoke(cli, ['database', 'list', '--include-metrics', '--auto-paginate',
                                    '--json-output'])
        for call in m['api_client'].list_databases.call_args_list:
            assert call.kwargs['params']['includeMetrics'] == 'true'

    def test_file_list_sends_and_shows(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('file') as m:
            m['api_client'].list_asset_files.return_value = {"items": [
                {"relativePath": "/a.glb", "size": 3, "isFolder": False,
                 "metrics": {"dl": {"count": 2, "fileCount": 2, "lastAt": "2026-12-26T10:00:00.000Z"}}}]}
            result = cli_runner.invoke(cli, ['file', 'list', '-d', 'db1', '-a', 'a1', '--include-metrics'])
        assert result.exit_code == 0, result.output
        assert m['api_client'].list_asset_files.call_args[0][2]['includeMetrics'] == 'true'
        assert 'Downloads: 2, 2 file(s)' in result.output

    def test_file_list_default_sends_nothing_new(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('file') as m:
            m['api_client'].list_asset_files.return_value = {"items": []}
            cli_runner.invoke(cli, ['file', 'list', '-d', 'db1', '-a', 'a1'])
        assert 'includeMetrics' not in m['api_client'].list_asset_files.call_args[0][2]

    def test_file_list_include_metrics_from_json_input(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('file') as m:
            m['api_client'].list_asset_files.return_value = {"items": []}
            cli_runner.invoke(cli, ['file', 'list', '-d', 'db1', '-a', 'a1',
                                    '--json-input', '{"include_metrics": true}'])
        assert m['api_client'].list_asset_files.call_args[0][2]['includeMetrics'] == 'true'
