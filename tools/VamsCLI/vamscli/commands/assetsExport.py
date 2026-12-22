"""Asset export commands for VamsCLI."""

import asyncio
import json
import sys
import time
from pathlib import Path
from typing import Dict, Any, Optional, List

import click

from ..constants import (
    API_ASSET_EXPORT, DEFAULT_PARALLEL_DOWNLOADS, DEFAULT_DOWNLOAD_TIMEOUT,
    DEFAULT_EXPORT_MAX_ASSETS, MAX_EXPORT_MAX_ASSETS,
    DEFAULT_EXPORT_MAX_FILES, MAX_EXPORT_MAX_FILES
)
from ..utils.decorators import (
    requires_setup_and_auth, get_profile_manager_from_context, invoked_from_another_command
)
from ..utils.api_client import APIClient
from ..utils.json_output import output_status, output_result, output_error, output_info, output_warning
from ..utils.exceptions import (
    AssetNotFoundError, DatabaseNotFoundError, InvalidAssetDataError, APIError,
    FileDownloadError
)
from ..utils.download_manager import (
    DownloadManager, DownloadFileInfo, DownloadProgress, format_file_size, format_duration,
    parse_remote_timestamp, confined_local_paths, check_no_file_folder_collision, hint_lines,
    quoted_name, shell_quote, cli_cannot_name_asset, UNREQUESTABLE_ASSET_ID_SENTENCE, path_argument,
    confined_local_path, UNPLACEABLE_ASSET_ID_SENTENCE, file_folder_collision,
)


def layout_target(layout: str, asset_id: str, file: Dict[str, Any]) -> str:
    """The path under the local path at which a download writes ``file`` of ``asset_id`` in ``layout``:
    ``flatten`` (--flatten-downloads), ``organize`` (--organize-by-asset) or ``default`` (the asset paths)."""
    if layout == 'flatten':
        return file['fileName']
    if layout == 'organize':
        return f"{asset_id}/{file['fileName']}"
    # Preserve full structure
    return f"{asset_id}/{file['relativePath'].lstrip('/')}"


def _relative_key(asset_id: str, file: Dict[str, Any]) -> str:
    """``<assetId>/<path>`` with exactly one slash between them: the API's relativePath starts with '/'.

    Only that one leading slash is dropped, so a path with an empty first segment ('//x') stays distinct
    from '/x' in a result."""
    path = file['relativePath']
    return f"{asset_id}/{path[1:] if path.startswith('/') else path}"


def layout_places_every_file(local_path: Path, candidates: List[tuple]) -> bool:
    """Whether a download of ``candidates`` (asset id, file, target) writes every file: each target gets a local
    path of its own (``confined_local_paths``, the rule the download applies) and no file's path is also a folder
    of another's (``file_folder_collision``)."""
    placements = confined_local_paths(local_path, [(file['relativePath'], target) for _, file, target in candidates])
    return (all(path is not None for path, _ in placements)
            and file_folder_collision([target for _, _, target in candidates]) is None)


def parse_json_input(json_input: str) -> Dict[str, Any]:
    """Parse JSON input from string or file."""
    # Handle None, empty string, or Click Sentinel objects
    if not json_input or (hasattr(json_input, '__class__') and 'Sentinel' in json_input.__class__.__name__):
        return {}
    
    try:
        # Try to parse as JSON string first
        return json.loads(json_input)
    except json.JSONDecodeError:
        # If that fails, try to read as file path
        try:
            with open(json_input, 'r') as f:
                return json.load(f)
        except (FileNotFoundError, IOError):
            raise click.BadParameter(
                f"Invalid JSON input: '{json_input}' is neither valid JSON nor a readable file path"
            )


def normalize_file_extensions(extensions: List[str]) -> List[str]:
    """Normalize file extensions to include leading dot."""
    normalized = []
    for ext in extensions:
        ext = ext.strip()
        if not ext.startswith('.'):
            ext = '.' + ext
        normalized.append(ext.lower())
    return normalized


def merge_paged_asset(all_assets: List[Dict[str, Any]], index: Dict[tuple, int],
                      asset: Dict[str, Any]) -> None:
    """Add one page's asset entry to the accumulated list, merging a repeated one.

    An asset holding more files than one page's file budget is returned on more than one page,
    each entry carrying a different slice of its files and reporting `files_truncated`. Appending
    each entry would give the combined result two records for one asset, each looking like the
    whole of it, so the entries are folded together on their identity and the file lists joined.
    """
    key = (asset.get('databaseid'), asset.get('assetid'))
    if None in key:
        # An unauthorized-asset placeholder carries databaseId/assetId instead and no files.
        all_assets.append(asset)
        return

    existing_position = index.get(key)
    if existing_position is None:
        index[key] = len(all_assets)
        all_assets.append(asset)
        return

    existing = all_assets[existing_position]
    existing.setdefault('files', []).extend(asset.get('files', []))
    # The combined entry holds every file the export returned for this asset.
    existing['files_truncated'] = False


def export_with_auto_pagination(
    api_client: APIClient,
    database_id: str,
    asset_id: str,
    export_params: Dict[str, Any],
    json_output: bool
) -> Dict[str, Any]:
    """
    Automatically fetch all pages and combine results.

    Args:
        api_client: API client instance
        database_id: Database ID
        asset_id: Asset ID
        export_params: Export parameters
        json_output: Whether JSON output mode is enabled

    Returns:
        Combined export data from all pages
    """
    all_assets = []
    asset_positions = {}
    all_relationships = []
    total_assets_in_tree = 0
    next_token = None
    page_count = 0

    while True:
        page_count += 1
        
        # Status update (CLI mode only)
        if page_count == 1:
            output_status(f"Fetching page {page_count}...", json_output)
        else:
            output_status(
                f"Fetching page {page_count} (retrieved {len(all_assets)} assets so far)...",
                json_output
            )
        
        # Add pagination token to params
        if next_token:
            export_params['startingToken'] = next_token
        
        # Fetch page
        result = api_client.export_asset(database_id, asset_id, export_params)
        
        # Accumulate results
        for asset in result.get('assets', []):
            merge_paged_asset(all_assets, asset_positions, asset)

        # Relationships only on first page
        if page_count == 1 and result.get('relationships'):
            all_relationships = result.get('relationships', [])
        
        total_assets_in_tree = result.get('totalAssetsInTree', 0)
        next_token = result.get('NextToken')
        
        # Break if no more pages
        if not next_token:
            break
    
    # Return combined result
    return {
        'assets': all_assets,
        'relationships': all_relationships,
        'totalAssetsInTree': total_assets_in_tree,
        'assetsRetrieved': len(all_assets),
        'pagesRetrieved': page_count,
        'autoPaginated': True
    }


def export_single_page(
    api_client: APIClient,
    database_id: str,
    asset_id: str,
    export_params: Dict[str, Any],
    json_output: bool
) -> Dict[str, Any]:
    """
    Fetch a single page (manual pagination).
    
    Args:
        api_client: API client instance
        database_id: Database ID
        asset_id: Asset ID
        export_params: Export parameters
        json_output: Whether JSON output mode is enabled
    
    Returns:
        Single page export data
    """
    output_status("Fetching asset export data...", json_output)
    
    result = api_client.export_asset(database_id, asset_id, export_params)
    
    # Add pagination hint if more data exists (only for CLI mode)
    if result.get('NextToken') and not json_output:
        result['paginationHint'] = (
            "More data available. Use --starting-token with the returned token "
            "or use --auto-paginate to fetch all pages automatically."
        )
    
    return result


class DownloadProgressDisplay:
    """Display download progress in the terminal."""
    
    def __init__(self, hide_progress: bool = False):
        self.hide_progress = hide_progress
        self.last_update = 0
        self.update_interval = 0.5  # Update every 500ms
        
    def update(self, progress: DownloadProgress):
        """Update the progress display."""
        if self.hide_progress:
            return
            
        current_time = time.time()
        if current_time - self.last_update < self.update_interval:
            return
            
        self.last_update = current_time
        
        # Overall progress
        overall_pct = progress.overall_progress
        completed_size_str = format_file_size(progress.completed_size)
        total_size_str = format_file_size(progress.total_size)
        
        # Progress bar
        bar_width = 40
        filled = int(bar_width * overall_pct / 100)
        bar = '█' * filled + '░' * (bar_width - filled)
        
        output_info(f"\nDownload Progress: [{bar}] {overall_pct:.1f}% ({completed_size_str}/{total_size_str})", False)
        
        # Speed and ETA
        speed_str = format_file_size(int(progress.download_speed)) + "/s"
        eta = progress.estimated_time_remaining
        eta_str = format_duration(eta) if eta else "calculating..."
        
        output_info(f"Speed: {speed_str} | Active: {progress.active_downloads} | ETA: {eta_str}", False)


async def download_export_files(
    export_result: Dict[str, Any],
    local_path: Path,
    organize_by_asset: bool,
    flatten_downloads: bool,
    parallel_downloads: int,
    download_timeout: int,
    hide_progress: bool,
    json_output: bool,
    nested: bool = False,
    resume: bool = False
) -> Dict[str, Any]:
    """
    Download files from export result using presigned URLs.
    
    Args:
        export_result: Export result containing assets with presigned URLs
        local_path: Local directory for downloads
        organize_by_asset: Organize files by asset ID
        flatten_downloads: Save all files flat (ignore structure)
        parallel_downloads: Max parallel downloads
        download_timeout: Seconds a download may go without receiving data (a read timeout, no total limit)
        resume: Keep partial files and continue them (Range + If-Match)
        hide_progress: Hide progress display
        json_output: Whether JSON output mode is enabled
        nested: The export runs under another command, whose user cannot set this command's layout options,
            so a refusal names only the `assets download` commands
    
    Returns:
        Download results dictionary
    """
    # Extract download info from export result
    download_files = []
    # Files whose path would put them outside local_path, or at the local path of another file of this
    # download: reported as failed, never written.
    refused_files = []
    skipped_unauthorized = 0
    # (asset id, file, path under local_path) of every file with a download URL, in export order
    candidates = []
    
    for asset in export_result.get('assets', []):
        # Skip unauthorized assets (they don't have file data)
        if asset.get('unauthorizedAsset'):
            skipped_unauthorized += 1
            continue
        
        asset_id = asset.get('assetid')
        
        for file in asset.get('files', []):
            # Skip folders
            if file.get('isFolder'):
                continue
            
            presigned_url = file.get('presignedFileDownloadUrl')
            if not presigned_url:
                continue
            
            # Determine local path based on organization strategy
            layout = 'flatten' if flatten_downloads else 'organize' if organize_by_asset else 'default'
            candidates.append((asset_id, file, layout_target(layout, asset_id, file)))

    # Before any file is written: keeping the asset paths, no asset may hold a file and a folder of one name,
    # such as '/model.glb' and '/model.glb/notes.txt', which no local folder can hold both (#2070). A
    # flattened or per-asset download writes no folders, so it has no such pair.
    if not flatten_downloads and not organize_by_asset:
        paths_by_asset: Dict[str, List[str]] = {}
        database_of: Dict[str, str] = {}
        for asset_id, file, _ in candidates:
            paths_by_asset.setdefault(asset_id, []).append(file['relativePath'])
        for asset in export_result.get('assets', []):
            database_of.setdefault(asset.get('assetid'), asset.get('databaseid') or '<database-id>')
        # Every asset is checked before the refusal, so it names each asset that holds such a pair; with more
        # than one, the export options that cover them all are named once, before the assets
        refused_assets = [(asset_id, paths) for asset_id, paths in paths_by_asset.items()
                          if file_folder_collision(paths)]
        several = len(refused_assets) > 1
        # A layout option is offered only when that layout gives every file of the export a local path of its
        # own, as the download then places them (confined_local_paths), so following it downloads every file
        options = "" if nested or not refused_assets else " or ".join(
            option for option, layout in (("--flatten-downloads", 'flatten'), ("--organize-by-asset", 'organize'))
            if layout_places_every_file(local_path, [(asset_id, file, layout_target(layout, asset_id, file))
                                                     for asset_id, file, _ in candidates]))
        # With neither layout option offered, the export stays refused while the pair exists, so the refusal
        # says how to download the rest (#2161)
        no_layout_works = bool(refused_assets) and not nested and not options
        rest_sentence = ("Neither --flatten-downloads nor --organize-by-asset gives every file its own local path. "
                         "Download the other assets with `vamscli assets download`, and this asset's other folders "
                         "with `--file-key <folder>/ --recursive`.")
        refusals: List[str] = []
        for asset_id, paths in refused_assets:
            def hint(file_path, folder, asset_id=asset_id):
                flags = f"Export with {options}. " if options and not several else ""
                if cli_cannot_name_asset(asset_id):
                    # Every command that downloads one asset names its id, which the CLI would refuse to send,
                    # so only the export options that need no such command are offered
                    return f"{flags}{UNREQUESTABLE_ASSET_ID_SENTENCE}"
                # The default layout writes the asset's files under the folder of its id, so the commands download
                # into that folder; an id that names no folder inside the local path gets no command
                asset_dir = confined_local_path(Path(local_path), asset_id)
                if asset_dir is None:
                    return f"{flags}{UNPLACEABLE_ASSET_ID_SENTENCE}"
                relative = asset_dir.relative_to(Path(local_path))
                # Under another command the local path is that command's own working folder, so the commands
                # name the folder of the id in the current directory instead
                download_to = f"./{relative.as_posix()}" if nested else Path(local_path) / relative
                download = (f"vamscli assets download {path_argument(download_to)} "
                            f"-d {shell_quote(database_of.get(asset_id, '<database-id>'))} "
                            f"-a {shell_quote(asset_id)} --file-key")
                sentence = (f"Export with {options}, or download the file or the folder on its own:"
                            if options and not several else "Download the file or the folder on its own:")
                if no_layout_works and not several:
                    sentence = f"{rest_sentence} {sentence}"
                return hint_lines(sentence, f"{download} {shell_quote(file_path)}",
                                  f"{download} {shell_quote(folder)} --recursive")
            try:
                check_no_file_folder_collision(paths, hint=hint)
            except FileDownloadError as e:
                # The id as the refusal names its paths, so an id holding a control character prints escaped
                refusals.append(f"Asset {quoted_name(asset_id)}: {e}")
        if refusals:
            if several and not nested:
                way_out = (f"Export with {options}, or download" if options else "Download")
                refusals.insert(0, "These assets each hold a file and a folder of the same name, which no local folder "
                                   f"can hold both. {rest_sentence + ' ' if no_layout_works else ''}"
                                   f"{way_out} the file or the folder of each asset on its own:")
            raise FileDownloadError("\n".join(refusals))

    # No two files share a local path (confined_local_paths): '/x' and '//x' of one asset, or two files of
    # one name in a flattened or per-asset download, never replace each other on disk.
    placements = confined_local_paths(
        local_path, [(file['relativePath'], target) for _, file, target in candidates])
    for (asset_id, file, _), (file_local_path, refusal) in zip(candidates, placements):
        if file_local_path is None:
            refused_files.append({
                "relative_key": _relative_key(asset_id, file),
                "local_path": "",
                "error": refusal,
            })
            continue

        download_files.append(DownloadFileInfo(
            relative_key=_relative_key(asset_id, file),
            local_path=file_local_path,
            download_url=file.get('presignedFileDownloadUrl'),
            file_size=file.get('size'),
            last_modified=parse_remote_timestamp(file.get('dateCreatedCurrentVersion'))
        ))
    
    if not download_files and not refused_files:
        message = 'No files to download'
        if skipped_unauthorized > 0:
            message += f' ({skipped_unauthorized} unauthorized asset(s) skipped)'
        return {
            'overall_success': True,
            'total_files': 0,
            'successful_files': 0,
            'failed_files': 0,
            'skipped_unauthorized_assets': skipped_unauthorized,
            'message': message
        }
    
    # Create progress callback
    progress_display = DownloadProgressDisplay(hide_progress=hide_progress or json_output)

    def progress_callback(progress: DownloadProgress):  # nosemgrep: useless-inner-function
        progress_display.update(progress)
    
    # Download files using DownloadManager
    async with DownloadManager(
        api_client=None,  # Not needed for presigned URLs
        max_parallel=parallel_downloads,
        max_retries=3,
        timeout=download_timeout,
        resume=resume,
        progress_callback=progress_callback
    ) as manager:
        result = await manager.download_files(download_files)

    if refused_files:
        result['failed_downloads'] = [*(result.get('failed_downloads') or []), *refused_files]
        result['failed_files'] = result.get('failed_files', 0) + len(refused_files)
        result['total_files'] = result.get('total_files', 0) + len(refused_files)
        result['overall_success'] = False

    # Add unauthorized asset count to result
    if skipped_unauthorized > 0:
        result['skipped_unauthorized_assets'] = skipped_unauthorized

    return result


def combine_download_results(download_results: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Combine download results from multiple pages."""
    if not download_results:
        return {
            'overall_success': True,
            'total_files': 0,
            'successful_files': 0,
            'failed_files': 0
        }
    
    combined = {
        'overall_success': all(r.get('overall_success', False) for r in download_results),
        'total_files': sum(r.get('total_files', 0) for r in download_results),
        'successful_files': sum(r.get('successful_files', 0) for r in download_results),
        'failed_files': sum(r.get('failed_files', 0) for r in download_results),
        'total_size': sum(r.get('total_size', 0) for r in download_results),
        'total_size_formatted': format_file_size(sum(r.get('total_size', 0) for r in download_results)),
        'download_duration': sum(r.get('download_duration', 0) for r in download_results),
        'successful_downloads': [],
        'failed_downloads': []
    }
    
    # Combine successful and failed downloads
    for result in download_results:
        combined['successful_downloads'].extend(result.get('successful_downloads', []))
        combined['failed_downloads'].extend(result.get('failed_downloads', []))
    
    # Calculate average speed
    if combined['download_duration'] > 0:
        combined['average_speed'] = combined['total_size'] / combined['download_duration']
        combined['average_speed_formatted'] = format_file_size(int(combined['average_speed'])) + "/s"
    else:
        combined['average_speed'] = 0
        combined['average_speed_formatted'] = "0 B/s"
    
    return combined


def format_export_result_cli(data: Dict[str, Any]) -> str:
    """Format export result for CLI display."""
    lines = []
    
    # Export summary
    lines.append("Export Summary:")
    
    # Check if auto-paginated
    if data.get('autoPaginated'):
        lines.append(f"  Total assets in tree: {data.get('totalAssetsInTree', 0):,}")
        lines.append(f"  Assets retrieved: {data.get('assetsRetrieved', 0):,}")
        lines.append(f"  Pages retrieved: {data.get('pagesRetrieved', 0)}")
        
        relationships = data.get('relationships', [])
        if relationships:
            lines.append(f"  Relationships: {len(relationships):,}")
        
        # Check for unauthorized assets
        assets = data.get('assets', [])
        unauthorized_count = sum(1 for asset in assets if asset.get('unauthorizedAsset'))
        if unauthorized_count > 0:
            lines.append(f"  Unauthorized assets (skipped): {unauthorized_count:,}")
        
        lines.append("")
        lines.append("  All data has been retrieved and combined.")
    else:
        # Single page result
        lines.append(f"  Assets in this page: {data.get('assetsInThisPage', 0):,}")
        lines.append(f"  Total assets in tree: {data.get('totalAssetsInTree', 0):,}")
        
        relationships = data.get('relationships', [])
        if relationships:
            lines.append(f"  Relationships: {len(relationships):,}")
        
        # Check for unauthorized assets
        assets = data.get('assets', [])
        unauthorized_count = sum(1 for asset in assets if asset.get('unauthorizedAsset'))
        if unauthorized_count > 0:
            lines.append(f"  Unauthorized assets (skipped): {unauthorized_count:,}")
        
        # Show pagination info
        if data.get('NextToken'):
            lines.append("")
            lines.append("More data available. Use the NextToken below for the next page:")
            lines.append(f"{data['NextToken']}")
            lines.append("")
            lines.append("Or use --auto-paginate to fetch all pages automatically.")
    
    # Download summary if present
    download_results = data.get('downloadResults')
    if download_results:
        lines.append("")
        lines.append("Download Summary:")
        lines.append(f"  Total files: {download_results.get('total_files', 0):,}")
        lines.append(f"  Successfully downloaded: {download_results.get('successful_files', 0):,}")
        lines.append(f"  Failed: {download_results.get('failed_files', 0):,}")
        
        # Show skipped unauthorized assets if any
        skipped_unauthorized = download_results.get('skipped_unauthorized_assets', 0)
        if skipped_unauthorized > 0:
            lines.append(f"  Skipped (unauthorized): {skipped_unauthorized:,} asset(s)")
        
        lines.append(f"  Total size: {download_results.get('total_size_formatted', 'N/A')}")
        lines.append(f"  Duration: {format_duration(download_results.get('download_duration', 0))}")
        lines.append(f"  Average speed: {download_results.get('average_speed_formatted', 'N/A')}")
        
        # Show failed downloads
        failed_downloads = download_results.get('failed_downloads', [])
        if failed_downloads:
            lines.append("")
            lines.append(f"Failed downloads ({len(failed_downloads)}):")
            for failed in failed_downloads[:5]:
                lines.append(f"  • {failed['relative_key']}: {failed['error']}")
            
            if len(failed_downloads) > 5:
                lines.append(f"  ... and {len(failed_downloads) - 5} more")
    
    # Show sample of assets (first 3) if no downloads
    if not download_results:
        assets = data.get('assets', [])
        # Filter out unauthorized assets for display
        authorized_assets = [a for a in assets if not a.get('unauthorizedAsset')]
        
        if authorized_assets:
            lines.append("")
            lines.append(f"Sample assets (showing {min(3, len(authorized_assets))} of {len(authorized_assets)}):")
            for i, asset in enumerate(authorized_assets[:3]):
                lines.append(f"  {i+1}. {asset.get('assetname', 'N/A')} (ID: {asset.get('assetid', 'N/A')})")
                lines.append(f"     Database: {asset.get('databaseid', 'N/A')}")
                lines.append(f"     Files: {len(asset.get('files', []))}")
                if asset.get('metadata'):
                    lines.append(f"     Metadata fields: {len(asset.get('metadata', {}))}")
    
    return '\n'.join(lines)


@click.group()
def assets_export():
    """Asset export commands for comprehensive data retrieval."""
    pass


@assets_export.command(name='export')
@click.option('-d', '--database-id', required=True, help='[REQUIRED] Database ID')
@click.option('-a', '--asset-id', required=True, help='[REQUIRED] Asset ID (root of tree)')
@click.option('--auto-paginate/--no-auto-paginate', default=True,
              help='[OPTIONAL, default: True] Automatically fetch all pages and combine results')
@click.option('--max-assets', type=int, default=DEFAULT_EXPORT_MAX_ASSETS,
              help=f'[OPTIONAL, default: {DEFAULT_EXPORT_MAX_ASSETS}] Maximum assets per page '
                   f'(1-{MAX_EXPORT_MAX_ASSETS})')
@click.option('--max-files', type=int, default=DEFAULT_EXPORT_MAX_FILES,
              help=f'[OPTIONAL, default: {DEFAULT_EXPORT_MAX_FILES}] Maximum files per page '
                   f'across all of the page\'s assets (1-{MAX_EXPORT_MAX_FILES}). An asset '
                   f'holding more is returned over successive pages.')
@click.option('--starting-token',
              help='[OPTIONAL] Pagination token from previous response (manual pagination)')
@click.option('--generate-presigned-urls', is_flag=True,
              help='[OPTIONAL] Generate presigned download URLs for files')
@click.option('--download-files', is_flag=True,
              help='[OPTIONAL] Download files to local directory (requires --local-path)')
@click.option('--local-path', type=click.Path(),
              help='[OPTIONAL] Local directory for downloaded files (required with --download-files)')
@click.option('--organize-by-asset', is_flag=True,
              help='[OPTIONAL] Organize downloads by asset ID (creates subdirectories)')
@click.option('--flatten-downloads', is_flag=True,
              help='[OPTIONAL] Save all files flat (ignore folder structure)')
@click.option('--parallel-downloads', type=int, default=DEFAULT_PARALLEL_DOWNLOADS,
              help=f'[OPTIONAL, default: {DEFAULT_PARALLEL_DOWNLOADS}] Max parallel downloads')
@click.option('--download-timeout', type=int, default=DEFAULT_DOWNLOAD_TIMEOUT,
              help=f'[OPTIONAL, default: {DEFAULT_DOWNLOAD_TIMEOUT}] Seconds a download may go without receiving data before it fails and is retried (no limit on the total time)')
@click.option('--resume', is_flag=True,
              help='[OPTIONAL] Keep partial files and continue them on the next run (Range + If-Match); a file that changed in VAMS starts over')
@click.option('--hide-download-progress', is_flag=True,
              help='[OPTIONAL] Hide download progress display')
@click.option('--include-folder-files', is_flag=True,
              help='[OPTIONAL] Include folder files in export')
@click.option('--include-only-primary-type-files', is_flag=True,
              help='[OPTIONAL] Include only files with primaryType set')
@click.option('--no-file-metadata', is_flag=True,
              help='[OPTIONAL, default: False] Exclude file metadata from export')
@click.option('--no-asset-link-metadata', is_flag=True,
              help='[OPTIONAL, default: False] Exclude asset link metadata from export')
@click.option('--no-asset-metadata', is_flag=True,
              help='[OPTIONAL, default: False] Exclude asset metadata from export')
@click.option('--no-fetch-relationships', is_flag=True,
              help='[OPTIONAL, default: False] Skip fetching asset relationships (single asset mode)')
@click.option('--fetch-entire-subtrees', is_flag=True,
              help='[OPTIONAL, default: False] Fetch entire children relationship sub-trees (full tree)')
@click.option('--include-parent-relationships', is_flag=True,
              help='[OPTIONAL, default: False] Include parent relationships in the relationship data')
@click.option('--include-archived-files', is_flag=True,
              help='[OPTIONAL, default: False] Include archived files in export')
@click.option('--file-extensions', multiple=True,
              help='[OPTIONAL] Filter files by extension (e.g., .gltf .bin). Can be used multiple times.')
@click.option('--json-input', 
              help='[OPTIONAL] JSON input file path or JSON string with all parameters')
@click.option('--json-output', is_flag=True, 
              help='[OPTIONAL] Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
def export_command(
    ctx: click.Context,
    database_id: str,
    asset_id: str,
    auto_paginate: bool,
    max_assets: int,
    max_files: int,
    starting_token: Optional[str],
    generate_presigned_urls: bool,
    download_files: bool,
    local_path: Optional[str],
    organize_by_asset: bool,
    flatten_downloads: bool,
    parallel_downloads: int,
    download_timeout: int,
    resume: bool,
    hide_download_progress: bool,
    include_folder_files: bool,
    include_only_primary_type_files: bool,
    no_file_metadata: bool,
    no_asset_link_metadata: bool,
    no_asset_metadata: bool,
    no_fetch_relationships: bool,
    fetch_entire_subtrees: bool,
    include_parent_relationships: bool,
    include_archived_files: bool,
    file_extensions: List[str],
    json_input: Optional[str],
    json_output: bool
):
    """
    Export comprehensive asset data including metadata, files, and relationships.
    
    This command provides a powerful way to export complete asset information for
    downstream consumption. It supports two pagination modes:
    
    \b
    1. AUTO-PAGINATION (Default, recommended for complete exports):
       Automatically fetches all pages and combines results.
       This is enabled by default. Use --no-auto-paginate to disable.
       Example: vamscli assets export -d my-db -a root-asset
    
    \b
    2. MANUAL PAGINATION (For incremental processing):
       Fetch one page at a time using pagination tokens.
       Use --no-auto-paginate to enable manual pagination.
       Example: vamscli assets export -d my-db -a root-asset --no-auto-paginate --max-assets 100
       Then: vamscli assets export -d my-db -a root-asset --no-auto-paginate --starting-token "..."
    
    The export includes:
    - Complete asset metadata (name, description, tags, version info)
    - File information with metadata and version details
    - Asset link relationships with metadata (unless --no-fetch-relationships)
    - Optional presigned URLs for file downloads

    With --download-files, the command exits non-zero when any file failed to download, so a partial
    export is distinguishable from a complete one. `downloadResults` still reports
    `overall_success` and `failed_downloads`.

    \b
    Relationship Fetching Options:
        By default, the command fetches asset relationships (parent-child links).
        Use --no-fetch-relationships to export only the single root asset.
        Use --fetch-entire-subtrees to fetch the complete descendant tree.
        Without --fetch-entire-subtrees, only root + 1 level is fetched.
    
    \b
    Examples:
        # Export with auto-pagination (default behavior)
        vamscli assets export -d my-database -a my-asset
        
        # Export single page (manual pagination)
        vamscli assets export -d my-database -a my-asset --no-auto-paginate --max-assets 100
        
        # Export single asset without relationships
        vamscli assets export -d my-db -a my-asset --no-fetch-relationships
        
        # Export with full tree (all descendants)
        vamscli assets export -d my-db -a my-asset --fetch-entire-subtrees
        
        # Export with filters
        vamscli assets export -d my-db -a my-asset \\
          --file-extensions .gltf .bin --generate-presigned-urls
        
        # Export only primary type files
        vamscli assets export -d my-db -a my-asset \\
          --include-only-primary-type-files
        
        # Include archived files
        vamscli assets export -d my-db -a my-asset --include-archived-files
        
        # Manual pagination (first page)
        vamscli assets export -d my-db -a my-asset --no-auto-paginate --max-assets 100
        
        # Manual pagination (subsequent page)
        vamscli assets export -d my-db -a my-asset --no-auto-paginate --starting-token "eyJ..."
        
        # JSON output for downstream processing
        vamscli assets export -d my-db -a my-asset --json-output
        
        # Complex parameters via JSON input
        vamscli assets export -d my-db -a my-asset --json-input export-params.json
    """
    # Setup/auth already validated by decorator
    profile_manager = get_profile_manager_from_context(ctx)
    config = profile_manager.load_config()
    api_client = APIClient(config['api_gateway_url'], profile_manager)
    
    try:
        # Parse JSON input if provided
        if json_input:
            json_data = parse_json_input(json_input)
            
            # Override command line parameters with JSON data
            database_id = json_data.get('databaseId', database_id)
            asset_id = json_data.get('assetId', asset_id)
            auto_paginate = json_data.get('autoPaginate', auto_paginate)
            max_assets = json_data.get('maxAssets', max_assets)
            max_files = json_data.get('maxFiles', max_files)
            starting_token = json_data.get('startingToken', starting_token)
            generate_presigned_urls = json_data.get('generatePresignedUrls', generate_presigned_urls)
            download_files = json_data.get('downloadFiles', download_files)
            local_path = json_data.get('localPath', local_path)
            organize_by_asset = json_data.get('organizeByAsset', organize_by_asset)
            flatten_downloads = json_data.get('flattenDownloads', flatten_downloads)
            parallel_downloads = json_data.get('parallelDownloads', parallel_downloads)
            download_timeout = json_data.get('downloadTimeout', download_timeout)
            resume = json_data.get('resume', resume)
            hide_download_progress = json_data.get('hideDownloadProgress', hide_download_progress)
            include_folder_files = json_data.get('includeFolderFiles', include_folder_files)
            include_only_primary_type_files = json_data.get('includeOnlyPrimaryTypeFiles', include_only_primary_type_files)
            no_file_metadata = json_data.get('noFileMetadata', no_file_metadata)
            no_asset_link_metadata = json_data.get('noAssetLinkMetadata', no_asset_link_metadata)
            no_asset_metadata = json_data.get('noAssetMetadata', no_asset_metadata)
            no_fetch_relationships = json_data.get('noFetchRelationships', no_fetch_relationships)
            fetch_entire_subtrees = json_data.get('fetchEntireSubtrees', fetch_entire_subtrees)
            include_parent_relationships = json_data.get('includeParentRelationships', include_parent_relationships)
            include_archived_files = json_data.get('includeArchivedFiles', include_archived_files)
            file_extensions = json_data.get('fileExtensions', list(file_extensions) if file_extensions else [])
        
        # Validate download-related options
        if download_files and not local_path:
            raise click.ClickException(
                "Option --download-files requires --local-path to be specified. "
                "Provide a local directory path where files should be downloaded."
            )
        
        if (organize_by_asset or flatten_downloads) and not download_files:
            raise click.ClickException(
                "Options --organize-by-asset and --flatten-downloads require --download-files to be enabled."
            )
        
        if organize_by_asset and flatten_downloads:
            raise click.ClickException(
                "Options --organize-by-asset and --flatten-downloads cannot be used together. "
                "Choose one file organization strategy."
            )
        
        # Auto-enable presigned URLs if downloading
        if download_files and not generate_presigned_urls:
            generate_presigned_urls = True
            output_info("Auto-enabling --generate-presigned-urls for file downloads", json_output)
        
        # Validate mutually exclusive options
        if auto_paginate and starting_token:
            raise click.ClickException(
                "Options --auto-paginate and --starting-token cannot be used together. "
                "Use --auto-paginate for automatic pagination or --starting-token for manual pagination."
            )
        
        # Validate max_assets range
        if max_assets < 1 or max_assets > MAX_EXPORT_MAX_ASSETS:
            raise click.BadParameter(
                f"max-assets must be between 1 and {MAX_EXPORT_MAX_ASSETS}",
                param_hint="--max-assets"
            )

        # Validate max_files range
        if max_files < 1 or max_files > MAX_EXPORT_MAX_FILES:
            raise click.BadParameter(
                f"max-files must be between 1 and {MAX_EXPORT_MAX_FILES}",
                param_hint="--max-files"
            )

        # Build export parameters
        export_params = {
            'generatePresignedUrls': generate_presigned_urls,
            'includeFolderFiles': include_folder_files,
            'includeOnlyPrimaryTypeFiles': include_only_primary_type_files,
            'includeFileMetadata': not no_file_metadata,
            'includeAssetLinkMetadata': not no_asset_link_metadata,
            'includeAssetMetadata': not no_asset_metadata,
            'fetchAssetRelationships': not no_fetch_relationships,
            'fetchEntireChildrenSubtrees': fetch_entire_subtrees,
            'includeParentRelationships': include_parent_relationships,
            'includeArchivedFiles': include_archived_files,
            'maxAssets': max_assets,
            'maxFiles': max_files
        }
        
        # Add file extensions if provided
        if file_extensions:
            export_params['fileExtensions'] = normalize_file_extensions(list(file_extensions))
        
        # Add next token if provided (manual pagination)
        if starting_token:
            export_params['startingToken'] = starting_token
        
        # Execute export based on pagination mode
        if auto_paginate:
            # Auto-pagination mode
            result = export_with_auto_pagination(
                api_client,
                database_id,
                asset_id,
                export_params,
                json_output
            )
        else:
            # Manual pagination mode (single page)
            result = export_single_page(
                api_client,
                database_id,
                asset_id,
                export_params,
                json_output
            )
        
        # Determine success message
        success_msg = "✓ Export completed successfully!"
        
        # Download files if requested
        if download_files:
            output_status(f"Downloading files to {local_path}...", json_output)
            
            # Convert local_path to Path object
            download_path = Path(local_path)
            
            # Check if presigned URLs are available
            has_urls = any(
                file.get('presignedFileDownloadUrl')
                for asset in result.get('assets', [])
                for file in asset.get('files', [])
            )
            
            if not has_urls:
                output_warning(
                    "No presigned URLs found in export result. Files cannot be downloaded. "
                    "Ensure --generate-presigned-urls is enabled and the exported assets are "
                    "distributable: download URLs are withheld for an asset whose "
                    "isdistributable is false.",
                    json_output
                )
            else:
                # Download files asynchronously
                download_result = asyncio.run(
                    download_export_files(
                        result,
                        download_path,
                        organize_by_asset,
                        flatten_downloads,
                        parallel_downloads,
                        download_timeout,
                        hide_download_progress,
                        json_output,
                        nested=invoked_from_another_command(ctx),
                        resume=resume
                    )
                )
                
                # Add download results to output
                result['downloadResults'] = download_result
                
                # Update success message based on download results
                if download_result.get('failed_files', 0) > 0:
                    success_msg = "⚠ Export completed with download errors"
                else:
                    success_msg = "✓ Export and download completed successfully!"
        
        # Output result
        output_result(
            result,
            json_output,
            success_message=success_msg,
            cli_formatter=format_export_result_cli
        )

        # Same contract as `file upload` / `assets download`: a download that did not fully apply
        # must not exit 0, or a CI step cannot tell a partial export from a complete one. Only the
        # download half can partially fail; the export call itself either returns or raises.
        download_results = result.get('downloadResults')
        if (isinstance(download_results, dict)
                and download_results.get('overall_success') is False
                and not invoked_from_another_command(ctx)):
            sys.exit(1)

        return result

    except AssetNotFoundError as e:
        output_error(
            e,
            json_output,
            error_type="Asset Not Found",
            helpful_message=f"Use 'vamscli assets get -d {database_id} {asset_id}' to check if the asset exists."
        )
        raise click.ClickException(str(e))
    except DatabaseNotFoundError as e:
        output_error(
            e,
            json_output,
            error_type="Database Not Found",
            helpful_message="Use 'vamscli database list' to see available databases."
        )
        raise click.ClickException(str(e))
    except InvalidAssetDataError as e:
        output_error(
            e,
            json_output,
            error_type="Invalid Export Parameters",
            helpful_message="Check your export parameters and try again. Use --help for parameter details."
        )
        raise click.ClickException(str(e))
    except APIError as e:
        output_error(
            e,
            json_output,
            error_type="API Error",
            helpful_message="The export operation failed. Please try again or contact support if the issue persists."
        )
        raise click.ClickException(str(e))
    except FileDownloadError as e:
        # Refused before any file was written (a file and a folder of one name, #2070)
        output_error(e, json_output, error_type="File Download Error")
        raise click.ClickException(str(e))
