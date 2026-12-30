"""`vamscli search assets|files --favorites-only` and `search assets --include-metrics` (#3103): the request
fields sent and the feature gate."""

import pytest

from vamscli.main import cli


@pytest.fixture
def mocks(generic_command_mocks):
    return generic_command_mocks('search')


RESULT = {"hits": {"hits": [], "total": {"value": 0}}}


def _run(cli_runner, mocks, args, usage_on=True):
    with mocks as m:
        m['profile_manager'].has_feature_switch.side_effect = lambda name: usage_on and name == 'USAGEMETRICS'
        m['api_client'].search_query.return_value = RESULT
        result = cli_runner.invoke(cli, ['search'] + args)
    return result, m


@pytest.mark.parametrize('command', ['assets', 'files'])
def test_favorites_only_is_sent(cli_runner, mocks, command):
    result, m = _run(cli_runner, mocks, [command, '--favorites-only'])
    assert result.exit_code == 0, result.output
    assert m['api_client'].search_query.call_args[0][0]['favoritesOnly'] is True


def test_include_metrics_is_sent_on_asset_search(cli_runner, mocks):
    result, m = _run(cli_runner, mocks, ['assets', '--include-metrics'])
    assert result.exit_code == 0, result.output
    assert m['api_client'].search_query.call_args[0][0]['includeMetrics'] is True


def test_without_the_flags_nothing_new_is_sent(cli_runner, mocks):
    result, m = _run(cli_runner, mocks, ['assets', '-q', 'x'])
    request = m['api_client'].search_query.call_args[0][0]
    assert 'favoritesOnly' not in request and 'includeMetrics' not in request


@pytest.mark.parametrize('command', ['assets', 'files'])
def test_favorites_only_stops_before_any_request_when_the_switch_is_off(cli_runner, mocks, command):
    result, m = _run(cli_runner, mocks, [command, '--favorites-only'], usage_on=False)
    assert result.exit_code != 0
    assert 'USAGEMETRICS feature switch is off' in result.output
    assert not m['api_client'].search_query.called


def test_a_usage_sort_field_is_passed_as_given(cli_runner, mocks):
    result, m = _run(cli_runner, mocks, ['assets', '--sort-field', 'num_um_dl_count', '--sort-desc'])
    assert result.exit_code == 0, result.output
    assert 'num_um_dl_count' in str(m['api_client'].search_query.call_args[0][0]['sort'])
