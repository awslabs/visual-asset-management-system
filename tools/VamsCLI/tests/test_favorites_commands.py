"""`favorites add|remove|list` (#3103): output, --json-output shape, idempotent messages, the cap and
not-found errors, paging, the feature gate, and that only the caller's own favorites are asked for."""

import json

import pytest

from vamscli.commands.favorites import favorites
from vamscli.main import cli
from vamscli.utils.exceptions import APIError, AssetNotFoundError, FavoriteLimitError, FavoritesDisabledError

ADDED = {"databaseId": "db1", "assetId": "a1", "entityType": "asset", "isFavorite": True,
         "changed": True, "message": "Favorite added"}
ALREADY = {**ADDED, "changed": False, "message": "Already a favorite"}
REMOVED = {**ADDED, "isFavorite": False, "message": "Favorite removed"}
NOT_FAV = {**REMOVED, "changed": False, "message": "Not a favorite"}


@pytest.fixture
def mocks(generic_command_mocks):
    return generic_command_mocks('favorites')


class TestAdd:
    def test_added(self, cli_runner, mocks):
        with mocks as m:
            m['api_client'].add_favorite.return_value = ADDED
            result = cli_runner.invoke(cli, ['favorites', 'add', '-d', 'db1', '-a', 'a1'])
        assert result.exit_code == 0, result.output
        assert 'Favorite added: db1/a1' in result.output
        m['api_client'].add_favorite.assert_called_once_with('db1', 'a1')

    def test_repeat_is_reported_as_no_change(self, cli_runner, mocks):
        with mocks as m:
            m['api_client'].add_favorite.return_value = ALREADY
            result = cli_runner.invoke(cli, ['favorites', 'add', '-d', 'db1', '-a', 'a1'])
        assert result.exit_code == 0
        assert 'Already a favorite: db1/a1 (no change)' in result.output

    def test_json_output_is_pure_json(self, cli_runner, mocks):
        with mocks as m:
            m['api_client'].add_favorite.return_value = ALREADY
            result = cli_runner.invoke(cli, ['favorites', 'add', '-d', 'db1', '-a', 'a1', '--json-output'])
        assert result.exit_code == 0
        assert json.loads(result.output) == ALREADY

    def test_the_cap_is_a_clear_error(self, cli_runner, mocks):
        with mocks as m:
            m['api_client'].add_favorite.side_effect = FavoriteLimitError(
                "You have reached the limit of 5000 favorites. Remove one first.")
            result = cli_runner.invoke(cli, ['favorites', 'add', '-d', 'db1', '-a', 'a1'])
        assert result.exit_code != 0
        assert 'Favorites Limit Reached' in result.output
        assert 'limit of 5000' in result.output
        assert 'favorites remove' in result.output

    def test_cap_in_json_mode(self, cli_runner, mocks):
        with mocks as m:
            m['api_client'].add_favorite.side_effect = FavoriteLimitError("limit of 5000")
            result = cli_runner.invoke(cli, ['favorites', 'add', '-d', 'db1', '-a', 'a1', '--json-output'])
        assert result.exit_code == 1
        assert json.loads(result.output) == {"error": "limit of 5000", "error_type": "FavoriteLimitError"}

    def test_not_found(self, cli_runner, mocks):
        with mocks as m:
            m['api_client'].add_favorite.side_effect = AssetNotFoundError("Asset 'a1' not found in database 'db1'")
            result = cli_runner.invoke(cli, ['favorites', 'add', '-d', 'db1', '-a', 'a1'])
        assert result.exit_code != 0
        assert 'Asset Not Found' in result.output

    def test_requires_both_ids(self, cli_runner, mocks):
        with mocks:
            assert cli_runner.invoke(cli, ['favorites', 'add', '-d', 'db1']).exit_code == 2


class TestRemove:
    def test_removed(self, cli_runner, mocks):
        with mocks as m:
            m['api_client'].remove_favorite.return_value = REMOVED
            result = cli_runner.invoke(cli, ['favorites', 'remove', '-d', 'db1', '-a', 'a1'])
        assert result.exit_code == 0
        assert 'Favorite removed: db1/a1' in result.output
        m['api_client'].remove_favorite.assert_called_once_with('db1', 'a1')

    def test_repeat_is_reported_as_no_change(self, cli_runner, mocks):
        with mocks as m:
            m['api_client'].remove_favorite.return_value = NOT_FAV
            result = cli_runner.invoke(cli, ['favorites', 'remove', '-d', 'db1', '-a', 'a1'])
        assert result.exit_code == 0
        assert 'Not a favorite: db1/a1 (no change)' in result.output

    def test_api_error(self, cli_runner, mocks):
        with mocks as m:
            m['api_client'].remove_favorite.side_effect = APIError("Server error (500)")
            result = cli_runner.invoke(cli, ['favorites', 'remove', '-d', 'db1', '-a', 'a1'])
        assert result.exit_code != 0
        assert 'Server error' in result.output


def _page(n, token=None, start=0):
    page = {"Items": [{"entityType": "asset", "databaseId": "db1", "assetId": f"a{start + i}",
                       "assetName": f"Name {start + i}", "addedAt": "2026-12-26T10:00:00.000Z"}
                      for i in range(n)]}
    if token:
        page["NextToken"] = token
    return page


class TestList:
    def test_default_asks_for_no_filters(self, cli_runner, mocks):
        with mocks as m:
            m['api_client'].list_favorites.return_value = _page(2)
            result = cli_runner.invoke(cli, ['favorites', 'list'])
        assert result.exit_code == 0
        m['api_client'].list_favorites.assert_called_once_with({})
        assert 'Found 2 favorite(s)' in result.output
        assert 'db1/a0' in result.output and 'Name 1' in result.output

    def test_empty(self, cli_runner, mocks):
        with mocks as m:
            m['api_client'].list_favorites.return_value = {"Items": []}
            result = cli_runner.invoke(cli, ['favorites', 'list'])
        assert 'No favorites found.' in result.output

    def test_no_user_parameter_exists(self):
        """A caller reads only their own favorites: no option names another user."""
        names = {o for p in favorites.commands['list'].params for o in p.opts}
        assert not any('user' in n for n in names)

    def test_options_are_passed_to_the_api(self, cli_runner, mocks):
        with mocks as m:
            m['api_client'].list_favorites.return_value = _page(1, token="tok2")
            result = cli_runner.invoke(cli, ['favorites', 'list', '-d', 'db1', '--include-metrics',
                                             '--page-size', '25', '--starting-token', 'tok1'])
        assert result.exit_code == 0
        m['api_client'].list_favorites.assert_called_once_with(
            {"databaseId": "db1", "includeMetrics": "true", "maxItems": 25, "startingToken": "tok1"})
        assert 'Next token: tok2' in result.output

    def test_metrics_are_shown_when_returned(self, cli_runner, mocks):
        page = _page(1)
        page['Items'][0]['metrics'] = {"dl": {"count": 7, "fileCount": 31, "lastAt": "2026-12-26T10:15:00.000Z"},
                                       "fav": {"count": 2}}
        with mocks as m:
            m['api_client'].list_favorites.return_value = page
            result = cli_runner.invoke(cli, ['favorites', 'list', '--include-metrics'])
        assert 'Downloads: 7, 31 file(s) (last 2026-12-26T10:15:00.000Z)' in result.output
        assert 'Favorites: 2' in result.output
        assert ' by ' not in result.output  # no actor unless the API returned one

    def test_json_output_is_the_api_page(self, cli_runner, mocks):
        with mocks as m:
            m['api_client'].list_favorites.return_value = _page(1, token="t")
            result = cli_runner.invoke(cli, ['favorites', 'list', '--json-output'])
        assert json.loads(result.output) == _page(1, token="t")

    def test_auto_paginate_follows_tokens(self, cli_runner, mocks):
        with mocks as m:
            m['api_client'].list_favorites.side_effect = [_page(2, "t1"), _page(1, None, start=2)]
            result = cli_runner.invoke(cli, ['favorites', 'list', '--auto-paginate', '--json-output'])
        body = json.loads(result.output)
        assert [i['assetId'] for i in body['Items']] == ['a0', 'a1', 'a2']
        assert body['pageCount'] == 2 and body['totalItems'] == 3 and body['autoPaginated'] is True
        assert m['api_client'].list_favorites.call_args_list[1][0][0] == {"startingToken": "t1"}

    def test_auto_paginate_stops_at_max_items(self, cli_runner, mocks):
        with mocks as m:
            m['api_client'].list_favorites.return_value = _page(5, "more")
            result = cli_runner.invoke(
                cli, ['favorites', 'list', '--auto-paginate', '--max-items', '3', '--json-output'])
        body = json.loads(result.output)
        assert len(body['Items']) == 3
        assert 'Reached maximum of 3 items' in body['note']
        assert m['api_client'].list_favorites.call_count == 1

    def test_auto_paginate_with_token_is_refused(self, cli_runner, mocks):
        with mocks:
            result = cli_runner.invoke(cli, ['favorites', 'list', '--auto-paginate', '--starting-token', 't'])
        assert result.exit_code != 0
        assert 'Cannot use --auto-paginate with --starting-token' in result.output

    def test_page_size_over_the_api_ceiling_is_refused(self, cli_runner, mocks):
        with mocks:
            assert cli_runner.invoke(cli, ['favorites', 'list', '--page-size', '101']).exit_code == 2

    def test_invalid_token_error(self, cli_runner, mocks):
        with mocks as m:
            m['api_client'].list_favorites.side_effect = APIError("Invalid request (400): Invalid starting token")
            result = cli_runner.invoke(cli, ['favorites', 'list', '--starting-token', 'x'])
        assert result.exit_code != 0
        assert 'Invalid starting token' in result.output


class TestFeatureGate:
    @pytest.mark.parametrize("args", [['add', '-d', 'd', '-a', 'a'], ['remove', '-d', 'd', '-a', 'a'], ['list']])
    def test_off_switch_stops_before_any_request(self, cli_runner, mocks, args):
        with mocks as m:
            m['profile_manager'].has_feature_switch.return_value = False
            m['profile_manager'].get_feature_switches_info.return_value = {
                'has_feature_switches': True, 'enabled': ['WEB']}
            result = cli_runner.invoke(cli, ['favorites'] + args)
        assert result.exit_code != 0
        assert 'USAGEMETRICS feature switch is off' in result.output
        assert not m['api_client'].add_favorite.called
        assert not m['api_client'].remove_favorite.called
        assert not m['api_client'].list_favorites.called
        m['profile_manager'].has_feature_switch.assert_called_with('USAGEMETRICS')


class TestStaleSwitch:
    """The profile says favorites are on but the server answers 404 "Not found": say so, not "asset not found"."""

    @pytest.mark.parametrize("args,method", [
        (['add', '-d', 'd', '-a', 'a'], 'add_favorite'),
        (['remove', '-d', 'd', '-a', 'a'], 'remove_favorite'),
        (['list'], 'list_favorites'),
    ])
    def test_clear_message(self, cli_runner, mocks, args, method):
        from vamscli.constants import FAVORITES_UNAVAILABLE_MESSAGE
        with mocks as m:
            getattr(m['api_client'], method).side_effect = FavoritesDisabledError(FAVORITES_UNAVAILABLE_MESSAGE)
            result = cli_runner.invoke(cli, ['favorites'] + args)
        assert result.exit_code != 0
        assert 'Favorites Unavailable' in result.output
        assert 'usage metrics is off' in result.output
        assert 'Asset Not Found' not in result.output

    def test_json_mode(self, cli_runner, mocks):
        with mocks as m:
            m['api_client'].remove_favorite.side_effect = FavoritesDisabledError("off")
            result = cli_runner.invoke(cli, ['favorites', 'remove', '-d', 'd', '-a', 'a', '--json-output'])
        assert result.exit_code == 1
        assert json.loads(result.output) == {"error": "off", "error_type": "FavoritesDisabledError"}


class TestMetricsUnavailable:
    def test_list_notice_when_metrics_missing(self, cli_runner, mocks):
        with mocks as m:
            m['api_client'].list_favorites.return_value = _page(1)  # the API drops a null `metrics`
            result = cli_runner.invoke(cli, ['favorites', 'list', '--include-metrics'])
        assert 'Usage metrics: unavailable' in result.output

    def test_no_notice_without_the_flag(self, cli_runner, mocks):
        with mocks as m:
            m['api_client'].list_favorites.return_value = _page(1)
            result = cli_runner.invoke(cli, ['favorites', 'list'])
        assert 'unavailable' not in result.output


class TestOlderRoleTemplate:
    @pytest.mark.parametrize('args,method', [
        (['add', '-d', 'd', '-a', 'a'], 'add_favorite'),
        (['remove', '-d', 'd', '-a', 'a'], 'remove_favorite'),
        (['list'], 'list_favorites'),
    ])
    def test_a_403_names_the_role_template_step(self, cli_runner, mocks, args, method):
        from vamscli.utils.exceptions import PermissionDeniedError
        with mocks as m:
            getattr(m['api_client'], method).side_effect = PermissionDeniedError("Access forbidden.")
            result = cli_runner.invoke(cli, ['favorites'] + args)
        assert result.exit_code != 0
        assert 'Permission Denied' in result.output
        assert 'api-routes-favorites' in result.output and 'role constraint create' in result.output
