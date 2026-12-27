"""Favorites commands for VamsCLI.

A favorite is private to the signed-in user: these commands add, remove and list your own favorites and
never another user's. Adding is idempotent (a repeat reports "already a favorite" and changes nothing), as is
removing. The API caps the number of favorites per user; at the cap an add is refused. The commands need the
deployment's usage metrics switch (USAGEMETRICS); without it the favorites routes do not exist.
"""

from typing import Any, Dict, List, Optional

import click

from ..constants import (FAVORITES_MAX_ITEMS, FAVORITES_ROLE_TEMPLATE_HINT, FEATURE_USAGEMETRICS,
                         USAGE_METRICS_DISABLED_MESSAGE)
from ..utils.api_client import APIClient
from ..utils.decorators import requires_feature, requires_setup_and_auth, get_profile_manager_from_context
from ..utils.exceptions import (APIError, AssetNotFoundError, DatabaseNotFoundError, FavoriteLimitError,
                                FavoritesDisabledError, PermissionDeniedError)
from ..utils.json_output import output_error, output_result, output_status
from .usage_metrics import DEFAULT_AUTO_PAGINATE_MAX_ITEMS, item_metrics_lines


def _api_client(ctx: click.Context) -> APIClient:
    profile_manager = get_profile_manager_from_context(ctx)
    config = profile_manager.load_config()
    return APIClient(config['api_gateway_url'], profile_manager)


def _report(error: Exception, json_output: bool, database: Optional[str] = None, asset: Optional[str] = None) -> None:
    if isinstance(error, FavoritesDisabledError):
        output_error(error, json_output, error_type="Favorites Unavailable")
    elif isinstance(error, PermissionDeniedError):
        output_error(error, json_output, error_type="Permission Denied", helpful_message=FAVORITES_ROLE_TEMPLATE_HINT)
    elif isinstance(error, FavoriteLimitError):
        output_error(error, json_output, error_type="Favorites Limit Reached",
                     helpful_message="Remove a favorite first with 'vamscli favorites remove -d <database> -a <asset>'. "
                                     "'vamscli favorites list' shows your favorites.")
    elif isinstance(error, AssetNotFoundError):
        output_error(error, json_output, error_type="Asset Not Found",
                     helpful_message="The asset does not exist, or you may not read it (the answer is the same). "
                                     "If favorites were turned on recently, run 'vamscli auth login' to refresh the "
                                     "feature switches.")
    elif isinstance(error, DatabaseNotFoundError):
        output_error(error, json_output, error_type="Database Not Found",
                     helpful_message="Use 'vamscli database list' to see available databases.")
    else:
        output_error(error, json_output, error_type="API Error")
    raise click.ClickException(str(error))


def format_favorite_state(data: Dict[str, Any]) -> str:
    """The outcome of an add or remove; `changed` false means the call found the state already as asked."""
    name = f"{data.get('databaseId', 'N/A')}/{data.get('assetId', 'N/A')}"
    message = data.get('message') or ('Favorite updated' if data.get('changed') else 'No change')
    marker = "✓" if data.get('changed') else "•"
    suffix = "" if data.get('changed') else " (no change)"
    return f"{marker} {message}: {name}{suffix}"


def format_favorites_list(data: Dict[str, Any], include_metrics: bool = False) -> str:
    items = data.get('Items', [])
    if not items:
        return "No favorites found."
    lines: List[str] = []
    if data.get('autoPaginated'):
        lines.append(f"Auto-paginated: Retrieved {data.get('totalItems', 0)} items in {data.get('pageCount', 0)} page(s)")
        if data.get('note'):
            lines.append(f"⚠  {data['note']}")
        lines.append("")
    lines.append(f"Found {len(items)} favorite(s):")
    lines.append("")
    for item in items:
        lines.append(f"{item.get('databaseId', 'N/A')}/{item.get('assetId', 'N/A')}")
        if item.get('assetName'):
            lines.append(f"  Name: {item['assetName']}")
        if item.get('addedAt'):
            lines.append(f"  Added: {item['addedAt']}")
        lines.extend(item_metrics_lines(item, include_metrics))
    if not data.get('autoPaginated') and data.get('NextToken'):
        lines.append("")
        lines.append(f"Next token: {data['NextToken']}")
        lines.append("Use --starting-token to get the next page")
    return '\n'.join(lines)


@click.group()
def favorites():
    """Manage your favorite assets (private to you)."""
    pass


@favorites.command()
@click.option('-d', '--database', 'database_id', required=True, help='Database ID')
@click.option('-a', '--asset', 'asset_id', required=True, help='Asset ID')
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
@requires_feature(FEATURE_USAGEMETRICS, USAGE_METRICS_DISABLED_MESSAGE)
def add(ctx: click.Context, database_id: str, asset_id: str, json_output: bool):
    """Add an asset to your favorites.

    Adding an asset that is already a favorite changes nothing. You need read access to the asset, and
    the API refuses an add at the per-user favorites limit.

    \b
    Examples:
        vamscli favorites add -d my-database -a my-asset
        vamscli favorites add -d my-database -a my-asset --json-output
    """
    try:
        api_client = _api_client(ctx)
        output_status(f"Adding asset '{asset_id}' to your favorites...", json_output)
        result = api_client.add_favorite(database_id, asset_id)
        output_result(result, json_output, cli_formatter=format_favorite_state)
        return result
    except (FavoritesDisabledError, FavoriteLimitError, PermissionDeniedError, AssetNotFoundError, DatabaseNotFoundError, APIError) as e:
        _report(e, json_output, database_id, asset_id)


@favorites.command()
@click.option('-d', '--database', 'database_id', required=True, help='Database ID')
@click.option('-a', '--asset', 'asset_id', required=True, help='Asset ID')
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
@requires_feature(FEATURE_USAGEMETRICS, USAGE_METRICS_DISABLED_MESSAGE)
def remove(ctx: click.Context, database_id: str, asset_id: str, json_output: bool):
    """Remove an asset from your favorites.

    Removing an asset that is not a favorite changes nothing. It works for an asset you can no longer
    read, so a stale favorite can always be cleared.

    \b
    Examples:
        vamscli favorites remove -d my-database -a my-asset
        vamscli favorites remove -d my-database -a my-asset --json-output
    """
    try:
        api_client = _api_client(ctx)
        output_status(f"Removing asset '{asset_id}' from your favorites...", json_output)
        result = api_client.remove_favorite(database_id, asset_id)
        output_result(result, json_output, cli_formatter=format_favorite_state)
        return result
    except (FavoritesDisabledError, PermissionDeniedError, AssetNotFoundError, DatabaseNotFoundError, APIError) as e:
        _report(e, json_output, database_id, asset_id)


@favorites.command('list')
@click.option('-d', '--database-id', 'database_id', help='Only favorites in this database')
@click.option('--include-metrics', is_flag=True, help="Add each asset's usage counters")
@click.option('--page-size', type=click.IntRange(1, FAVORITES_MAX_ITEMS),
              help=f'Number of items per page (1-{FAVORITES_MAX_ITEMS})')
@click.option('--max-items', type=int,
              help=f'Maximum total items to fetch (only with --auto-paginate, default: {DEFAULT_AUTO_PAGINATE_MAX_ITEMS})')
@click.option('--starting-token', help='Token for pagination (manual pagination)')
@click.option('--auto-paginate', is_flag=True, help='Automatically fetch all items')
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
@requires_feature(FEATURE_USAGEMETRICS, USAGE_METRICS_DISABLED_MESSAGE)
def list_favorites(ctx: click.Context, database_id: Optional[str], include_metrics: bool,
                   page_size: Optional[int], max_items: Optional[int], starting_token: Optional[str],
                   auto_paginate: bool, json_output: bool):
    """List your own favorite assets (never another user's).

    A favorite of an asset you can no longer read is left out of the list; clear it with
    'favorites remove'.

    \b
    Examples:
        vamscli favorites list
        vamscli favorites list -d my-database --include-metrics
        vamscli favorites list --auto-paginate --max-items 500
        vamscli favorites list --starting-token "token123" --page-size 50
    """
    if auto_paginate and starting_token:
        raise click.ClickException(
            "Cannot use --auto-paginate with --starting-token. "
            "Use --auto-paginate for automatic pagination, or --starting-token for manual pagination.")
    if max_items and not auto_paginate:
        output_status("Warning: --max-items only applies with --auto-paginate. Ignoring --max-items.", json_output)
        max_items = None

    def page_params(token: Optional[str]) -> Dict[str, Any]:
        params: Dict[str, Any] = {}
        if database_id:
            params['databaseId'] = database_id
        if include_metrics:
            params['includeMetrics'] = 'true'
        if page_size:
            params['maxItems'] = page_size  # the API's page size; the CLI's --max-items is a total
        if token:
            params['startingToken'] = token
        return params

    try:
        api_client = _api_client(ctx)
        if auto_paginate:
            max_total_items = max_items or DEFAULT_AUTO_PAGINATE_MAX_ITEMS
            output_status(f"Retrieving favorites (auto-paginating up to {max_total_items} items)...", json_output)
            all_items: List[Dict[str, Any]] = []
            next_token = None
            page_count = 0
            has_more_items = False
            while True:
                page_count += 1
                page = api_client.list_favorites(page_params(next_token))
                items = page.get('Items', [])
                remaining = max_total_items - len(all_items)
                page_had_more = len(items) > remaining
                all_items.extend(items[:remaining])
                if not json_output:
                    output_status(f"Fetched {len(all_items)} favorites (page {page_count})...", False)
                next_token = page.get('NextToken')
                has_more_items = page_had_more or bool(next_token)
                if not next_token or len(all_items) >= max_total_items:
                    break
            result: Dict[str, Any] = {
                'Items': all_items, 'totalItems': len(all_items),
                'autoPaginated': True, 'pageCount': page_count,
            }
            if len(all_items) >= max_total_items and has_more_items:
                result['note'] = f"Reached maximum of {max_total_items} items. More items may be available."
        else:
            output_status("Retrieving favorites...", json_output)
            result = api_client.list_favorites(page_params(starting_token))
        output_result(result, json_output,
                      cli_formatter=lambda data: format_favorites_list(data, include_metrics))
        return result
    except (FavoritesDisabledError, PermissionDeniedError, APIError, AssetNotFoundError, DatabaseNotFoundError) as e:
        _report(e, json_output)
