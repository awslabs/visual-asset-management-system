"""`vamscli search assets|files --favorites-only` and `search assets --include-metrics` (#3103): the request
fields sent and the feature gate."""

import pytest

from vamscli.main import cli


@pytest.fixture
def mocks(generic_command_mocks):
    class Fresh:
        """A new mock context per use: one test may run the command more than once."""
        def __call__(self):
            return generic_command_mocks('search')

        def __enter__(self):
            self._ctx = self()
            return self._ctx.__enter__()

        def __exit__(self, *args):
            return self._ctx.__exit__(*args)
    return Fresh()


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


# --- Total Downloads and Last Upload Date options, file includeMetrics, natural-language parity (#3103) ---

def _filters(m):
    return [f["query_string"]["query"] for f in m['api_client'].search_query.call_args[0][0].get("filters", [])]


def test_files_include_metrics_is_sent(cli_runner, mocks):
    result, m = _run(cli_runner, mocks, ['files', '--include-metrics'])
    assert result.exit_code == 0, result.output
    assert m['api_client'].search_query.call_args[0][0]['includeMetrics'] is True


def test_downloads_range_becomes_a_filter_that_keeps_records_without_a_counter_when_zero_fits(cli_runner, mocks):
    result, m = _run(cli_runner, mocks, ['assets', '--downloads-max', '5'])
    assert result.exit_code == 0, result.output
    assert _filters(m) == ["(num_um_dl_count:[* TO 5] OR (*:* AND NOT _exists_:num_um_dl_count))"]


def test_downloads_minimum_above_zero_is_a_plain_range(cli_runner, mocks):
    result, m = _run(cli_runner, mocks, ['files', '--downloads-min', '3', '--downloads-max', '9'])
    assert result.exit_code == 0, result.output
    assert _filters(m) == ["num_um_dl_count:[3 TO 9]"]


def test_last_upload_range_on_assets_is_added_to_existing_filters(cli_runner, mocks):
    result, m = _run(cli_runner, mocks, ['assets', '--filters', 'str_assettype:"x"',
                                         '--last-upload-from', '2026-12-01', '--last-upload-to', '2026-12-30'])
    assert result.exit_code == 0, result.output
    assert _filters(m) == ['str_assettype:"x"', 'date_um_ul_last:["2026-12-01" TO "2026-12-30"]']


def test_inverted_or_malformed_ranges_are_refused_before_a_request(cli_runner, mocks):
    for args in (['--downloads-min', '5', '--downloads-max', '2'], ['--last-upload-from', 'soon']):
        result, m = _run(cli_runner, mocks, ['assets'] + args)
        assert result.exit_code != 0 and not m['api_client'].search_query.called


def test_files_has_no_last_upload_option(cli_runner, mocks):
    result, _ = _run(cli_runner, mocks, ['files', '--last-upload-from', '2026-12-01'])
    assert result.exit_code != 0


def _run_nlp(cli_runner, mocks, args, usage_on=True):
    with mocks() as m:
        m['profile_manager'].has_feature_switch.side_effect = lambda name: (
            name == 'VECTORSEARCH' or (usage_on and name == 'USAGEMETRICS'))
        m['api_client'].search_nlp.return_value = RESULT
        result = cli_runner.invoke(cli, ['search', 'nlp', '-q', 'pump'] + args)
    return result, m


def test_nlp_sends_the_usage_fields_only_when_asked(cli_runner, mocks):
    result, m = _run_nlp(cli_runner, mocks, [])
    assert result.exit_code == 0, result.output
    request = m['api_client'].search_nlp.call_args[0][0]
    assert not {'favoritesOnly', 'includeMetrics', 'totalDownloadsMin', 'lastUploadFrom'} & set(request)
    result, m = _run_nlp(cli_runner, mocks, ['--entity-type', 'asset', '--favorites-only', '--include-metrics',
                                             '--downloads-min', '2', '--downloads-max', '8',
                                             '--last-upload-from', '2026-12-01', '--last-upload-to', '2026-12-30'])
    assert result.exit_code == 0, result.output
    request = m['api_client'].search_nlp.call_args[0][0]
    assert request['favoritesOnly'] is True and request['includeMetrics'] is True
    assert (request['totalDownloadsMin'], request['totalDownloadsMax']) == (2, 8)
    assert (request['lastUploadFrom'], request['lastUploadTo']) == ('2026-12-01', '2026-12-30')


def test_nlp_last_upload_needs_asset_entity_and_favorites_need_the_switch(cli_runner, mocks):
    result, m = _run_nlp(cli_runner, mocks, ['--last-upload-from', '2026-12-01'])
    assert result.exit_code != 0 and not m['api_client'].search_nlp.called
    result, m = _run_nlp(cli_runner, mocks, ['--favorites-only'], usage_on=False)
    assert result.exit_code != 0 and not m['api_client'].search_nlp.called
