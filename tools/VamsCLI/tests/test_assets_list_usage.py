"""`vamscli assets list --favorites-only --include-metrics` (#3103): the query parameters sent, the feature gate,
and how the usage fields are shown (null is "unavailable", never zero)."""

import json
from unittest.mock import Mock

import pytest

from vamscli.main import cli


@pytest.fixture
def mocks(generic_command_mocks):
    return generic_command_mocks('assets')


def _response(body):
    response = Mock()
    response.json.return_value = body
    return response


ASSET = {'assetId': 'a1', 'databaseId': 'db1', 'assetName': 'Pump', 'description': 'd',
         'isDistributable': True, 'tags': []}


def _run(cli_runner, mocks, args, body, switch=True):
    with mocks as m:
        m['profile_manager'].has_feature_switch.return_value = switch
        m['api_client'].get.return_value = _response(body)
        result = cli_runner.invoke(cli, ['assets', 'list'] + args)
    return result, m


class TestParameters:
    def test_without_the_flags_nothing_new_is_sent(self, cli_runner, mocks):
        result, m = _run(cli_runner, mocks, ['-d', 'db1'], {'Items': [ASSET]})

        assert result.exit_code == 0
        params = m['api_client'].get.call_args.kwargs['params']
        assert 'favoritesOnly' not in params and 'includeMetrics' not in params
        assert 'Favorite:' not in result.output

    @pytest.mark.parametrize('route', [['-d', 'db1'], []], ids=['database', 'global'])
    def test_both_flags_are_sent(self, cli_runner, mocks, route):
        result, m = _run(cli_runner, mocks, route + ['--favorites-only', '--include-metrics'], {'Items': []})

        assert result.exit_code == 0
        params = m['api_client'].get.call_args.kwargs['params']
        assert params['favoritesOnly'] == 'true' and params['includeMetrics'] == 'true'

    def test_auto_paginate_sends_them_on_every_page(self, cli_runner, mocks):
        with mocks as m:
            m['profile_manager'].has_feature_switch.return_value = True
            m['api_client'].get.side_effect = [_response({'Items': [], 'NextToken': 't1'}),
                                               _response({'Items': [ASSET]})]
            result = cli_runner.invoke(cli, ['assets', 'list', '--favorites-only', '--auto-paginate'])

        assert result.exit_code == 0
        calls = m['api_client'].get.call_args_list
        assert len(calls) == 2
        assert all(c.kwargs['params']['favoritesOnly'] == 'true' for c in calls)
        assert calls[1].kwargs['params']['startingToken'] == 't1'


class TestFeatureGate:
    def test_favorites_only_stops_before_any_request_when_the_switch_is_off(self, cli_runner, mocks):
        result, m = _run(cli_runner, mocks, ['--favorites-only'], {'Items': []}, switch=False)

        assert result.exit_code != 0
        assert 'USAGEMETRICS feature switch is off' in result.output
        assert not m['api_client'].get.called

    def test_include_metrics_alone_is_not_gated(self, cli_runner, mocks):
        result, m = _run(cli_runner, mocks, ['--include-metrics'], {'Items': [ASSET]}, switch=False)

        assert result.exit_code == 0
        assert m['api_client'].get.called


class TestOutput:
    def test_usage_fields_are_shown(self, cli_runner, mocks):
        asset = {**ASSET, 'isFavorite': True, 'favCount': 3, 'metrics': {'dl': {'count': 7}, 'fav': {'count': 3}}}
        result, _ = _run(cli_runner, mocks, ['--include-metrics'], {'Items': [asset]})

        assert result.exit_code == 0
        assert 'Favorite: Yes' in result.output and 'Favorites: 3' in result.output
        assert 'Usage Metrics:' in result.output

    def test_null_reads_as_unavailable_never_zero(self, cli_runner, mocks):
        asset = {**ASSET, 'isFavorite': None, 'favCount': None, 'metrics': None}
        result, _ = _run(cli_runner, mocks, ['--include-metrics'], {'Items': [asset]})

        assert 'Favorite: unavailable' in result.output and 'Favorites: unavailable' in result.output
        assert 'Favorites: 0' not in result.output

    def test_an_empty_favorites_page_with_a_token_says_more_remain(self, cli_runner, mocks):
        result, _ = _run(cli_runner, mocks, ['--favorites-only'], {'Items': [], 'NextToken': 'tok'})

        assert result.exit_code == 0
        assert 'No favorite assets on this page.' in result.output and 'tok' in result.output

    def test_json_output_is_the_api_answer(self, cli_runner, mocks):
        body = {'Items': [{**ASSET, 'isFavorite': False, 'favCount': 0, 'metrics': {}}]}
        result, _ = _run(cli_runner, mocks, ['--include-metrics', '--json-output'], body)

        assert json.loads(result.output) == body
