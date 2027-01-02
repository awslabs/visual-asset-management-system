"""Usage metrics commands for VamsCLI: `assets metrics` and `file metrics`.

The counters are written by the API as users download, upload, run workflows and favorite (usage metrics,
#3103); these commands only read them. An asset's counters answer to the same read access as the asset
itself, and `lastBy` (the last actor) comes back only when the caller may also edit the asset, so the output
shows an actor only when the API returned one. The commands are registered on the `assets` and `file`
groups in `main.py`.
"""

from typing import Any, Dict, List, Optional

import click

from ..constants import USAGE_METRICS_FILES_MAX_ITEMS, USAGE_METRICS_NOT_SUPPORTED_MESSAGE
from ..utils.api_client import APIClient
from ..utils.decorators import requires_setup_and_auth, get_profile_manager_from_context
from ..utils.exceptions import APIError, AssetNotFoundError, DatabaseNotFoundError, UsageMetricsDisabledError
from ..utils.json_output import output_error, output_result, output_status

# Display names of the metric ids the API returns today. A metric id this list does not know is shown
# under its id, so a metric added to the API later still prints.
METRIC_LABELS = {
    'dl': 'Downloads',
    'dlViewer': 'Viewer downloads',
    'ul': 'Uploads',
    'wf': 'Workflow runs',
    'fav': 'Favorites',
}

DEFAULT_AUTO_PAGINATE_MAX_ITEMS = 10000


def format_metrics_lines(metrics: Dict[str, Any], indent: str = "  ") -> List[str]:
    """One line per metric: its count, the files delivered when the metric has them, and the last time and actor."""
    lines: List[str] = []
    for metric_id, entry in (metrics or {}).items():
        if not isinstance(entry, dict):
            continue
        label = METRIC_LABELS.get(metric_id, metric_id)
        parts = [f"{entry.get('count', 0)}"]
        if entry.get('fileCount') is not None:
            parts.append(f"{entry['fileCount']} file(s)")
        text = f"{indent}{label}: " + ", ".join(parts)
        if entry.get('lastAt'):
            text += f" (last {entry['lastAt']}"
            if entry.get('lastBy'):
                text += f" by {entry['lastBy']}"
            text += ")"
        lines.append(text)
    return lines


METRICS_UNAVAILABLE_TEXT = "unavailable (the counters could not be read)"


def metrics_supported(items: Optional[List[Dict[str, Any]]]) -> bool:
    """False when the API answered a request for metrics with items that have no `metrics` key at all: a
    server that has the feature always sends the key (null for a counter read that failed), so its absence on
    every item means the server does not know `includeMetrics` (a deployment older than this CLI). An empty
    list says nothing and counts as supported."""
    listed = [item for item in (items or []) if isinstance(item, dict)]
    return not listed or any('metrics' in item for item in listed)


def item_metrics_lines(item: Dict[str, Any], requested: bool, label: Optional[str] = None,
                       indent: str = "  ", supported: bool = True) -> List[str]:
    """Metric lines of one listed item. When the caller asked for metrics (`--include-metrics`) and the API
    sent null (a counter read that failed), a notice replaces them, so a failed read is not mistaken for a
    flag that did nothing. When the whole listing carried no `metrics` key (`supported` False), the notice says
    the deployment does not return usage metrics. The JSON output is never touched."""
    metrics = item.get('metrics')
    if metrics:
        if label:
            return [f"{indent}{label}"] + format_metrics_lines(metrics, indent=indent + "  ")
        return format_metrics_lines(metrics, indent=indent)
    if requested:
        text = METRICS_UNAVAILABLE_TEXT if supported else USAGE_METRICS_NOT_SUPPORTED_MESSAGE
        return [f"{indent}{label or 'Usage metrics:'} {text}"]
    return []


def format_asset_metrics(data: Dict[str, Any]) -> str:
    lines = [f"Usage metrics for {data.get('databaseId', 'N/A')}/{data.get('assetId', 'N/A')}:"]
    metric_lines = format_metrics_lines(data.get('metrics', {}))
    lines.extend(metric_lines or ["  No metrics returned."])
    return '\n'.join(lines)


def format_file_metrics(data: Dict[str, Any]) -> str:
    items = data.get('Items', [])
    if not items:
        return "No file usage recorded."
    lines: List[str] = []
    if data.get('autoPaginated'):
        lines.append(f"Auto-paginated: Retrieved {data.get('totalItems', 0)} items in {data.get('pageCount', 0)} page(s)")
        if data.get('note'):
            lines.append(f"⚠  {data['note']}")
        lines.append("")
    lines.append(f"Found {len(items)} file(s) with recorded usage:")
    lines.append("")
    for item in items:
        # A path over the table's key limit is stored as a hash only; the API sends filePath null then.
        name = item.get('filePath') or f"(long path, hash {item.get('pathHash', 'unknown')})"
        lines.append(name)
        lines.extend(format_metrics_lines(item.get('metrics', {}), indent="    "))
    if not data.get('autoPaginated') and data.get('NextToken'):
        lines.append("")
        lines.append(f"Next token: {data['NextToken']}")
        lines.append("Use --starting-token to get the next page")
    lines.append("")
    lines.append("Rows are history: a listed path may no longer be in the asset.")
    return '\n'.join(lines)


def _api_client(ctx: click.Context) -> APIClient:
    profile_manager = get_profile_manager_from_context(ctx)
    config = profile_manager.load_config()
    return APIClient(config['api_gateway_url'], profile_manager)


def _report(error: Exception, json_output: bool, database: str, asset: str) -> None:
    """Report a failure the way the other asset commands do, then stop with a non-zero exit."""
    if isinstance(error, AssetNotFoundError):
        output_error(error, json_output, error_type="Asset Not Found",
                     helpful_message=f"Check the asset exists with 'vamscli assets get -d {database} {asset}'. "
                                     "An asset you cannot read gives the same answer.")
    elif isinstance(error, DatabaseNotFoundError):
        output_error(error, json_output, error_type="Database Not Found",
                     helpful_message="Use 'vamscli database list' to see available databases.")
    elif isinstance(error, UsageMetricsDisabledError):
        output_error(error, json_output, error_type="Usage Metrics Unavailable")
    else:
        output_error(error, json_output, error_type="API Error")
    raise click.ClickException(str(error))


@click.command('metrics')
@click.argument('asset_id')
@click.option('-d', '--database', required=True, help='Database ID containing the asset')
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
def asset_metrics(ctx: click.Context, asset_id: str, database: str, json_output: bool):
    """Show the usage counters of an asset: downloads, uploads, workflow runs and favorites.

    Each metric has a count, the number of files delivered where it counts files, and the last time
    it happened. The last user is shown only when you may also edit the asset. An asset with no
    recorded activity shows zero counts.

    \b
    Examples:
        vamscli assets metrics my-asset -d my-database
        vamscli assets metrics my-asset -d my-database --json-output
    """
    try:
        api_client = _api_client(ctx)
        output_status(f"Retrieving metrics for asset '{asset_id}'...", json_output)
        result = api_client.get_asset_metrics(database, asset_id)
        output_result(result, json_output, cli_formatter=format_asset_metrics)
        return result
    except (UsageMetricsDisabledError, AssetNotFoundError, DatabaseNotFoundError, APIError) as e:
        _report(e, json_output, database, asset_id)


@click.command('metrics')
@click.option('-d', '--database', 'database_id', required=True, help='Database ID')
@click.option('-a', '--asset', 'asset_id', required=True, help='Asset ID')
@click.option('--prefix', help='Only files whose path starts with this prefix')
@click.option('--page-size', type=click.IntRange(1, USAGE_METRICS_FILES_MAX_ITEMS),
              help=f'Number of items per page (1-{USAGE_METRICS_FILES_MAX_ITEMS})')
@click.option('--max-items', type=int,
              help=f'Maximum total items to fetch (only with --auto-paginate, default: {DEFAULT_AUTO_PAGINATE_MAX_ITEMS})')
@click.option('--starting-token', help='Token for pagination (manual pagination)')
@click.option('--auto-paginate', is_flag=True, help='Automatically fetch all items')
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
def file_metrics(ctx: click.Context, database_id: str, asset_id: str, prefix: Optional[str],
                 page_size: Optional[int], max_items: Optional[int], starting_token: Optional[str],
                 auto_paginate: bool, json_output: bool):
    """Show the per-file usage counters of an asset (downloads and viewer downloads).

    Only files with recorded usage are listed. A row is history: it stays after its file is deleted,
    archived or moved, so a listed path may no longer be in the asset.

    \b
    Examples:
        vamscli file metrics -d my-database -a my-asset
        vamscli file metrics -d my-database -a my-asset --prefix models/
        vamscli file metrics -d my-database -a my-asset --auto-paginate --max-items 5000
        vamscli file metrics -d my-database -a my-asset --starting-token "token123" --page-size 200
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
        if prefix:
            params['prefix'] = prefix
        if page_size:
            params['pageSize'] = page_size
        if token:
            params['startingToken'] = token
        return params

    try:
        api_client = _api_client(ctx)
        if auto_paginate:
            max_total_items = max_items or DEFAULT_AUTO_PAGINATE_MAX_ITEMS
            output_status(f"Retrieving file metrics (auto-paginating up to {max_total_items} items)...", json_output)
            all_items: List[Dict[str, Any]] = []
            next_token = None
            page_count = 0
            has_more_items = False
            while True:
                page_count += 1
                page = api_client.list_asset_file_metrics(database_id, asset_id, page_params(next_token))
                items = page.get('Items', [])
                remaining = max_total_items - len(all_items)
                page_had_more = len(items) > remaining
                all_items.extend(items[:remaining])
                if not json_output:
                    output_status(f"Fetched {len(all_items)} files (page {page_count})...", False)
                next_token = page.get('NextToken')
                has_more_items = page_had_more or bool(next_token)
                if not next_token or len(all_items) >= max_total_items:
                    break
            result: Dict[str, Any] = {
                'databaseId': database_id, 'assetId': asset_id,
                'Items': all_items, 'totalItems': len(all_items),
                'autoPaginated': True, 'pageCount': page_count,
            }
            if len(all_items) >= max_total_items and has_more_items:
                result['note'] = f"Reached maximum of {max_total_items} items. More items may be available."
        else:
            output_status("Retrieving file metrics...", json_output)
            result = api_client.list_asset_file_metrics(database_id, asset_id, page_params(starting_token))
        output_result(result, json_output, cli_formatter=format_file_metrics)
        return result
    except (UsageMetricsDisabledError, AssetNotFoundError, DatabaseNotFoundError, APIError) as e:
        _report(e, json_output, database_id, asset_id)
