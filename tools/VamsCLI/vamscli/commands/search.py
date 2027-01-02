"""Search commands for VamsCLI - Dual-Index OpenSearch Support."""

import json
import csv
import sys
from io import StringIO
from typing import Dict, Any, List, Optional
import click

from ..utils.decorators import requires_setup_and_auth, get_profile_manager_from_context
from ..utils.api_client import APIClient
from ..utils.json_output import output_status, output_result, output_error, output_info
from ..utils.exceptions import (
    SearchError, SearchDisabledError, SearchUnavailableError, 
    InvalidSearchParametersError, SearchQueryError, SearchMappingError
)
from ..utils.features import is_feature_enabled
from ..constants import (FEATURE_NOOPENSEARCH, FEATURE_USAGEMETRICS, FEATURE_VECTORSEARCH,
                         USAGE_METRICS_DISABLED_MESSAGE, VECTOR_SEARCH_DISABLED_MESSAGE)

# Shown under a keyword search 503 (OpenSearch enabled but unreachable for now).
_KEYWORD_SEARCH_RETRY_HINT = "Retry in a moment; if it keeps failing, contact your administrator."

# Bounds of the POST /search/nlp request model (backend/backend/models/vectorsearch.py:
# MAX_QUERY_LENGTH, MAX_DATABASE_IDS, MAX_SIZE), applied before the request is sent.
NLP_MAX_QUERY_LENGTH = 1000
NLP_MAX_DATABASE_IDS = 100
NLP_MAX_SIZE = 100


def _load_json_input(json_input_path: str) -> Dict[str, Any]:
    """Load JSON input from file."""
    try:
        with open(json_input_path, 'r') as f:
            return json.load(f)
    except FileNotFoundError:
        raise InvalidSearchParametersError(f"JSON input file not found: {json_input_path}")
    except json.JSONDecodeError as e:
        raise InvalidSearchParametersError(f"Invalid JSON in input file: {e}")
    except Exception as e:
        raise InvalidSearchParametersError(f"Failed to load JSON input: {e}")


def _parse_tags_list(tags_str: str) -> List[str]:
    """Parse comma-separated tags list."""
    if not tags_str:
        return []
    return [tag.strip() for tag in tags_str.split(',') if tag.strip()]


def _parse_entity_types(entity_types_str: str) -> List[str]:
    """Parse comma-separated entity types list."""
    if not entity_types_str:
        return []
    
    valid_types = {"asset", "file"}
    types = [t.strip().lower() for t in entity_types_str.split(',') if t.strip()]
    
    # Validate entity types
    invalid_types = [t for t in types if t not in valid_types]
    if invalid_types:
        raise InvalidSearchParametersError(
            f"Invalid entity types: {', '.join(invalid_types)}. "
            f"Valid types are: {', '.join(valid_types)}"
        )
    
    return types


def _parse_geo_options(
    geo_point: Optional[str],
    geo_bbox: Optional[str],
    geo_geojson: Optional[str],
    geo_relation: Optional[str],
) -> Optional[Dict[str, Any]]:
    """
    Build the geoSearch request payload from CLI options.

    Exactly one of --geo-point, --geo-bbox, or --geo-geojson may be supplied.
    Formats:
      --geo-point   "lat,lon" or "lat,lon,radiusMeters"
      --geo-bbox    "topLeftLat,topLeftLon,bottomRightLat,bottomRightLon"
      --geo-geojson Path to a file containing a GeoJSON Geometry / Feature / FeatureCollection
    """
    provided = [opt for opt in (geo_point, geo_bbox, geo_geojson) if opt]
    if not provided:
        return None
    if len(provided) > 1:
        raise InvalidSearchParametersError(
            "Only one of --geo-point, --geo-bbox, or --geo-geojson may be specified."
        )

    geo_search: Dict[str, Any] = {}
    if geo_relation:
        geo_search["relation"] = geo_relation

    if geo_point:
        parts = [p.strip() for p in geo_point.split(",") if p.strip()]
        if len(parts) not in (2, 3):
            raise InvalidSearchParametersError(
                "--geo-point must be 'lat,lon' or 'lat,lon,radiusMeters'."
            )
        try:
            point = {"lat": float(parts[0]), "lon": float(parts[1])}
            if len(parts) == 3:
                point["radiusMeters"] = float(parts[2])
        except ValueError:
            raise InvalidSearchParametersError("--geo-point values must be numeric.")
        geo_search["point"] = point
    elif geo_bbox:
        parts = [p.strip() for p in geo_bbox.split(",") if p.strip()]
        if len(parts) != 4:
            raise InvalidSearchParametersError(
                "--geo-bbox must be 'topLeftLat,topLeftLon,bottomRightLat,bottomRightLon'."
            )
        try:
            geo_search["bbox"] = {
                "topLeft": {"lat": float(parts[0]), "lon": float(parts[1])},
                "bottomRight": {"lat": float(parts[2]), "lon": float(parts[3])},
            }
        except ValueError:
            raise InvalidSearchParametersError("--geo-bbox values must be numeric.")
    elif geo_geojson:
        try:
            with open(geo_geojson, 'r') as f:
                geo_search["geoJson"] = json.load(f)
        except FileNotFoundError:
            raise InvalidSearchParametersError(f"GeoJSON file not found: {geo_geojson}")
        except (json.JSONDecodeError, RecursionError) as e:
            # A deeply nested file exhausts the parser's stack, which surfaces as RecursionError
            # rather than as a decode error and would otherwise leave a traceback.
            raise InvalidSearchParametersError(f"Invalid GeoJSON: {e}")

    return geo_search


def _parse_filters(filters_str: Optional[str]) -> List[Dict[str, Any]]:
    """
    Parse filters from string input.
    
    Supports two formats:
    1. JSON array format: '[{"query_string": {"query": "field:value"}}]'
    2. Query string format: 'field1:"value1" AND field2:"value2"'
    
    Args:
        filters_str: Filter string in JSON or query string format
        
    Returns:
        List of filter dictionaries for OpenSearch
        
    Raises:
        InvalidSearchParametersError: If filter format is invalid
    """
    if not filters_str:
        return []
    
    filters_str = filters_str.strip()
    
    # Try JSON format first
    if filters_str.startswith('['):
        try:
            filters = json.loads(filters_str)
            if not isinstance(filters, list):
                raise InvalidSearchParametersError(
                    "JSON filters must be an array. "
                    "Example: '[{\"query_string\": {\"query\": \"field:value\"}}]'"
                )
            return filters
        except json.JSONDecodeError as e:
            raise InvalidSearchParametersError(f"Invalid JSON filter format: {e}")
    
    # Otherwise treat as query string format
    # Convert query string to OpenSearch filter
    return [{
        "query_string": {
            "query": filters_str
        }
    }]


def _check_usage_range(downloads_min: Optional[int], downloads_max: Optional[int],
                       upload_from: Optional[str], upload_to: Optional[str]) -> None:
    """Refuse an inverted or malformed usage range before the request is sent."""
    from datetime import datetime
    if downloads_min is not None and downloads_max is not None and downloads_min > downloads_max:
        raise click.UsageError("--downloads-min must not exceed --downloads-max")
    for name, value in (("--last-upload-from", upload_from), ("--last-upload-to", upload_to)):
        if value is not None:
            try:
                datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            except ValueError:
                raise click.UsageError(f"{name} must be an ISO 8601 date or date-time, for example 2026-12-31")


def _usage_filter_clauses(downloads_min: Optional[int], downloads_max: Optional[int],
                          upload_from: Optional[str] = None, upload_to: Optional[str] = None
                          ) -> List[Dict[str, Any]]:
    """Keyword-search filter clauses for the Total Downloads and Last Upload Date options. An asset or file
    without downloads has no counter field and reads as zero, so a range that includes zero also matches
    records without the field (as the web filters do)."""
    _check_usage_range(downloads_min, downloads_max, upload_from, upload_to)
    clauses: List[Dict[str, Any]] = []
    if downloads_min is not None or downloads_max is not None:
        low = "*" if downloads_min is None else str(downloads_min)
        high = "*" if downloads_max is None else str(downloads_max)
        query = f"num_um_dl_count:[{low} TO {high}]"
        if (downloads_min or 0) == 0:
            query = f"({query} OR (*:* AND NOT _exists_:num_um_dl_count))"
        clauses.append({"query_string": {"query": query}})
    if upload_from is not None or upload_to is not None:
        low = "*" if upload_from is None else f'"{upload_from.strip()}"'
        high = "*" if upload_to is None else f'"{upload_to.strip()}"'
        clauses.append({"query_string": {"query": f"date_um_ul_last:[{low} TO {high}]"}})
    return clauses


def _build_sort_config(sort_field: Optional[str], sort_desc: bool) -> List[Any]:
    """Build sort configuration for search request."""
    if not sort_field:
        return ["_score"]
    
    return [{"field": sort_field, "order": "desc" if sort_desc else "asc"}]


def _format_total(result: Dict[str, Any]) -> str:
    """Return the search total for display, with a trailing '+' when it is a lower bound.

    The API reports ``hits.total.relation == "gte"`` when the true total is at least ``value``
    (for example when the caller's permissions can only be counted as a minimum). An absent or
    non-dict total (older backends) is shown as a plain number.
    """
    hits = result.get("hits", {}) if isinstance(result, dict) else {}
    total = hits.get("total", {}) if isinstance(hits, dict) else {}
    if isinstance(total, dict):
        value = total.get("value", 0)
        lower_bound = total.get("relation") == "gte"
    else:
        value = total if total is not None else 0
        lower_bound = False
    return f"{value}+" if lower_bound else f"{value}"


def _warning_lines(result: Dict[str, Any]) -> List[str]:
    """``Warning: <code>: <message>`` lines for the response's ``warnings``, in the API's order.

    The routes send ``{code, message}``; the message is what a person can act on. The keyword routes
    send ``truncated:time`` when the search's time bound stopped the permission checks before the page
    was full; the natural-language route sends its own codes.
    """
    lines = []
    for warning in (result.get("warnings") if isinstance(result, dict) else None) or []:
        if isinstance(warning, dict):
            code, message = warning.get("code", ""), warning.get("message", "")
            text = f"{code}: {message}" if code and message else (code or message)
        else:
            text = str(warning)
        lines.append(f"Warning: {text}")
    return lines


def _format_table_output(result: Dict[str, Any], entity_type: str) -> str:
    """
    Format search results as a table.
    
    Args:
        result: Search result from API
        entity_type: Type of entity ('asset', 'file', or 'mixed')
        
    Returns:
        Formatted table string
    """
    hits = result.get("hits", {}).get("hits", [])
    
    if not hits:
        return "No results found."
    
    # Build table rows - include all fields from _source
    rows = []
    all_keys = set()
    
    # First pass: collect all unique keys from all results
    for hit in hits:
        source = hit.get("_source", {})
        all_keys.update(source.keys())
    
    # Sort keys for consistent column order
    sorted_keys = sorted(all_keys)
    
    # Second pass: build rows with all fields
    for hit in hits:
        source = hit.get("_source", {})
        row = {}
        
        for key in sorted_keys:
            value = source.get(key, "")
            # Handle list values (like tags)
            if isinstance(value, list):
                value = ", ".join(str(v) for v in value)
            # Handle dict values
            elif isinstance(value, dict):
                value = json.dumps(value)
            row[key] = str(value) if value else ""
        
        rows.append(row)
    
    if not rows:
        return "No results found."
    
    # Get headers (sorted keys)
    headers = sorted_keys
    
    # Calculate column widths
    col_widths = {h: len(h) for h in headers}
    for row in rows:
        for header in headers:
            col_widths[header] = max(col_widths[header], len(str(row.get(header, ""))))
    
    # Build table
    output = []
    
    # Header row
    header_row = " | ".join(h.ljust(col_widths[h]) for h in headers)
    output.append(header_row)
    
    # Separator
    separator = "-+-".join("-" * col_widths[h] for h in headers)
    output.append(separator)
    
    # Data rows
    for row in rows:
        data_row = " | ".join(str(row.get(h, "")).ljust(col_widths[h]) for h in headers)
        output.append(data_row)
    
    return "\n".join(output)


def _format_csv_output(result: Dict[str, Any], entity_type: str) -> str:
    """
    Format search results as CSV.
    
    Args:
        result: Search result from API
        entity_type: Type of entity ('asset', 'file', or 'mixed')
        
    Returns:
        CSV formatted string
    """
    hits = result.get("hits", {}).get("hits", [])
    
    if not hits:
        return ""
    
    output = StringIO()
    
    # Collect all unique keys from all results
    all_keys = set()
    for hit in hits:
        source = hit.get("_source", {})
        all_keys.update(source.keys())
    
    # Sort keys for consistent column order
    fieldnames = sorted(all_keys)
    
    writer = csv.DictWriter(output, fieldnames=fieldnames)
    writer.writeheader()
    
    for hit in hits:
        source = hit.get("_source", {})
        row = {}
        
        for key in fieldnames:
            value = source.get(key, "")
            # Handle list values (like tags)
            if isinstance(value, list):
                value = ";".join(str(v) for v in value)  # Use semicolon for CSV
            # Handle dict values
            elif isinstance(value, dict):
                value = json.dumps(value)
            row[key] = str(value) if value else ""
        
        writer.writerow(row)
    
    return output.getvalue()


def _format_nlp_table_output(result: Dict[str, Any]) -> str:
    """
    Format natural-language search hits as a table.

    Projects each hit onto score / database / asset / file / class, plus a segment column
    (the best-matching window or chunk label) when any hit was found through an in-file segment.
    """
    hits = result.get("hits", {}).get("hits", [])
    if not hits:
        return "No results found."

    show_segment = any((hit.get("_vector") or {}).get("bestSegment") for hit in hits)
    headers = ["score", "database", "asset", "file", "class"] + (["segment"] if show_segment else [])

    rows = []
    for hit in hits:
        source = hit.get("_source", {}) or {}
        vector = hit.get("_vector", {}) or {}
        score = hit.get("_score")
        row = {
            "score": f"{score:.3f}" if isinstance(score, (int, float)) else "",
            "database": str(source.get("str_databaseid", "")),
            "asset": str(source.get("str_assetname") or source.get("str_assetid", "")),
            "file": str(source.get("str_key", "")),
            "class": str(vector.get("fileClass", "")),
        }
        if show_segment:
            row["segment"] = str((vector.get("bestSegment") or {}).get("segmentLabel", ""))
        rows.append(row)

    col_widths = {h: len(h) for h in headers}
    for row in rows:
        for header in headers:
            col_widths[header] = max(col_widths[header], len(row[header]))

    output = [
        " | ".join(h.ljust(col_widths[h]) for h in headers),
        "-+-".join("-" * col_widths[h] for h in headers),
    ]
    output.extend(" | ".join(row[h].ljust(col_widths[h]) for h in headers) for row in rows)
    return "\n".join(output)


def _format_mapping_table(mapping: Dict[str, Any]) -> str:
    """
    Format search mapping as a table.
    
    Args:
        mapping: Search mapping from API
        
    Returns:
        Formatted table string
    """
    mappings = mapping.get("mappings", {})
    
    if not mappings:
        return "No mapping information available."
    
    rows = []
    
    for index_name, index_data in mappings.items():
        properties = index_data.get("mappings", {}).get("properties", {})
        
        for field_name, field_info in properties.items():
            field_type = field_info.get("type", "unknown")
            row = {
                "Index": index_name,
                "Field": field_name,
                "Type": field_type
            }
            rows.append(row)
    
    if not rows:
        return "No fields found in mapping."
    
    # Get headers
    headers = ["Index", "Field", "Type"]
    
    # Calculate column widths
    col_widths = {h: len(h) for h in headers}
    for row in rows:
        for header in headers:
            col_widths[header] = max(col_widths[header], len(str(row.get(header, ""))))
    
    # Build table
    output = []
    
    # Header row
    header_row = " | ".join(h.ljust(col_widths[h]) for h in headers)
    output.append(header_row)
    
    # Separator
    separator = "-+-".join("-" * col_widths[h] for h in headers)
    output.append(separator)
    
    # Data rows
    for row in rows:
        data_row = " | ".join(str(row.get(h, "")).ljust(col_widths[h]) for h in headers)
        output.append(data_row)
    
    return "\n".join(output)


def _format_mapping_csv(mapping: Dict[str, Any]) -> str:
    """
    Format search mapping as CSV.
    
    Args:
        mapping: Search mapping from API
        
    Returns:
        CSV formatted string
    """
    mappings = mapping.get("mappings", {})
    
    if not mappings:
        return ""
    
    output = StringIO()
    fieldnames = ["index", "field_name", "field_type"]
    writer = csv.DictWriter(output, fieldnames=fieldnames)
    writer.writeheader()
    
    for index_name, index_data in mappings.items():
        properties = index_data.get("mappings", {}).get("properties", {})
        
        for field_name, field_info in properties.items():
            field_type = field_info.get("type", "unknown")
            writer.writerow({
                "index": index_name,
                "field_name": field_name,
                "field_type": field_type
            })
    
    return output.getvalue()


def _check_search_availability(profile_manager, json_output: bool = False):
    """Check if keyword search is available (not disabled by NOOPENSEARCH feature)."""
    if is_feature_enabled(FEATURE_NOOPENSEARCH, profile_manager):
        if is_feature_enabled(FEATURE_VECTORSEARCH, profile_manager):
            raise SearchDisabledError(
                "Keyword search is disabled for this environment (no OpenSearch). "
                "Use 'vamscli search nlp' for natural-language search, or 'vamscli assets list'."
            )
        raise SearchDisabledError(
            "Search functionality is disabled for this environment. "
            "Use 'vamscli assets list' instead."
        )


@click.group()
def search():
    """
    Search assets and files using OpenSearch dual-index system.
    
    Note: Search functionality requires OpenSearch to be enabled. If search is disabled
    (NOOPENSEARCH feature is enabled), use 'vamscli assets list' instead.
    The 'nlp' subcommand is the exception: it is gated by the VECTORSEARCH feature switch and
    works whether or not OpenSearch is deployed.
    
    The search system uses separate indexes for assets and files, allowing for optimized
    queries and better performance.
    
    Examples:
        vamscli search assets -q "model" --filters 'str_databaseid.keyword:"my-db"'
        vamscli search files --filters 'str_fileext:"gltf"'
        vamscli search simple -q "training" --entity-types asset
        vamscli search nlp -q "rusty pipe near the north tank"
        vamscli search mapping
    """
    pass


@search.command()
@click.option('-q', '--query', help='General text search query')
@click.option('--metadata-query',
              help='Metadata search query (field:value format, supports AND/OR); a value in double quotes '
                   'is matched exactly')
@click.option('--metadata-mode', type=click.Choice(['key', 'value', 'both']), default='both',
              help='Metadata search mode: key (field names), value (field values), or both (default: both)')
@click.option('--include-metadata/--no-metadata', default=True,
              help='Include metadata fields in general search (default: include)')
@click.option('--explain-results', is_flag=True, help='Include match explanations in results')
@click.option('--sort-field', help='Field to sort by (e.g., str_assetname, str_description)')
@click.option('--sort-desc', is_flag=True, help='Sort in descending order')
@click.option('--from', 'from_offset', type=int, default=0, help='Pagination start offset (default: 0)')
@click.option('--size', type=int, default=100, help='Number of results per page (default: 100, max: 2000)')
@click.option('--filters', help='Advanced filters in JSON array or query string format (see examples)')
@click.option('--include-archived', is_flag=True, help='Include archived assets')
@click.option('--favorites-only', is_flag=True,
              help='Only your own favorite assets (needs the USAGEMETRICS feature switch)')
@click.option('--include-metrics', is_flag=True, help='Add isFavorite (your star) to each asset hit')
@click.option('--downloads-min', type=click.IntRange(min=0), help='Only results with at least this many downloads')
@click.option('--downloads-max', type=click.IntRange(min=0), help='Only results with at most this many downloads')
@click.option('--last-upload-from', help='Only assets last uploaded on or after this ISO date or date-time')
@click.option('--last-upload-to', help='Only assets last uploaded on or before this ISO date or date-time')
@click.option('--geo-point', help="Geo point filter: 'lat,lon' or 'lat,lon,radiusMeters'")
@click.option('--geo-bbox', help="Geo bounding box filter: 'topLeftLat,topLeftLon,bottomRightLat,bottomRightLon'")
@click.option('--geo-geojson', help='Path to a GeoJSON file (Geometry, Feature, or FeatureCollection) for the geo filter')
@click.option('--geo-relation', type=click.Choice(['intersects', 'within', 'contains', 'disjoint']),
              default='intersects', help='Spatial relation for the geo filter (default: intersects)')
@click.option('--output-format', type=click.Choice(['table', 'json', 'csv']), default='table',
              help='Output format (default: table)')
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
def assets(ctx: click.Context, query: Optional[str], metadata_query: Optional[str],
           metadata_mode: str, include_metadata: bool, explain_results: bool,
           sort_field: Optional[str], sort_desc: bool, from_offset: int, size: int,
           filters: Optional[str], include_archived: bool, favorites_only: bool, include_metrics: bool,
           downloads_min: Optional[int], downloads_max: Optional[int],
           last_upload_from: Optional[str], last_upload_to: Optional[str],
           geo_point: Optional[str], geo_bbox: Optional[str], geo_geojson: Optional[str],
           geo_relation: str,
           output_format: str, json_output: bool):
    """
    Search assets using OpenSearch with advanced filter support.
    
    Search across all assets with flexible filtering, metadata search, and sorting options.
    Supports general text search, metadata-specific search, and various output formats.
    
    Filter Examples:
        Query String Format:
            --filters 'str_databaseid.keyword:"my-db"'
            --filters 'str_databaseid.keyword:"my-db" AND str_assettype:"3d-model"'
            --filters 'list_tags:("training" OR "simulation")'
            --filters 'str_assetname:model* AND str_databaseid.keyword:"db-123"'
        
        JSON Format:
            --filters '[{"query_string": {"query": "str_databaseid.keyword:\\"my-db\\""}}]'
            --filters '[{"query_string": {"query": "str_assettype.keyword:\\"3d-model\\""}}, {"query_string": {"query": "bool_isdistributable:true"}}]'
    
    Metadata Search Examples:
        Metadata is stored in one flat object per record, named MD_, with the keys carried
        verbatim: {"product": "Training"} is indexed as "MD_": {"product": "Training"}. File
        attributes use AB_ the same way, on the file index only. A key may be written bare,
        with the MD_/AB_ entity prefix, or with a type prefix -- all three address the same
        field. Do not write MD_.product; the dot belongs to the internal query path and a
        query using it matches nothing.

        --metadata-query "product:Training"                     # Exact field:value match
        --metadata-query "MD_product:Training"                  # Same field, entity prefix
        --metadata-query "MD_str_product:Training"              # Same field, type prefix
        --metadata-query "MD_str_product:Train*"                # Wildcard search
        --metadata-query "MD_str_product:A AND MD_num_version:1" # Multiple conditions
        --metadata-query "product" --metadata-mode key          # Search field names only
        --metadata-query "Training" --metadata-mode value       # Search values only
        --metadata-query '"SBXC-325"'                           # Exactly this value (quoted)
    
    General Examples:
        vamscli search assets -q "training model" --filters 'str_databaseid.keyword:"my-db"'
        vamscli search assets --filters 'str_assettype:"3d-model" AND list_tags:"training"'
        vamscli search assets -q "model" --metadata-query "MD_str_category:Training"
        vamscli search assets -q "model" --output-format csv > results.csv
        vamscli search assets -q "model" --explain-results --json-output

    Geospatial Examples:
        vamscli search assets --geo-point "47.6062,-122.3321,5000"
        vamscli search assets --geo-bbox "47.7,-122.5,47.5,-122.2" --geo-relation within
        vamscli search assets --geo-geojson ./aoi.geojson --geo-relation intersects

    Favorites and usage Examples (usage counters in search can lag the API by a minute or more):
        vamscli search assets --favorites-only --include-metrics
        vamscli search assets --sort-field num_um_dl_count --sort-desc
        vamscli search assets --filters 'num_um_fav_count:>=3'
        vamscli search assets --sort-field date_um_dl_last --sort-desc
    """
    # Setup/auth already validated by decorator
    profile_manager = get_profile_manager_from_context(ctx)
    config = profile_manager.load_config()
    api_client = APIClient(config['api_gateway_url'], profile_manager)
    
    # Handle legacy jsonOutput flag
    if output_format == 'json':
        json_output = True
    # Status lines are for a human reading a terminal; csv output is redirected to a file.
    status_quiet = json_output or output_format == 'csv'
    
    try:
        # Check if search is available
        _check_search_availability(profile_manager, json_output)
        
        output_status("Building search request...", status_quiet)
        
        # Build search request using new SearchRequestModel format
        if favorites_only and not profile_manager.has_feature_switch(FEATURE_USAGEMETRICS):
            raise click.ClickException(USAGE_METRICS_DISABLED_MESSAGE)

        search_request = {
            "entityTypes": ["asset"],  # Asset search only
            "from": from_offset,
            "size": size,
            "includeArchived": include_archived,
            "explainResults": explain_results,
            "includeMetadataInSearch": include_metadata,
            "sort": _build_sort_config(sort_field, sort_desc)
        }
        if favorites_only:
            search_request["favoritesOnly"] = True
        if include_metrics:
            search_request["includeMetrics"] = True
        
        # Add general query
        if query:
            search_request["query"] = query
        
        # Add metadata query
        if metadata_query:
            search_request["metadataQuery"] = metadata_query
            search_request["metadataSearchMode"] = metadata_mode
        
        # Parse and add filters
        if filters:
            parsed_filters = _parse_filters(filters)
            search_request["filters"] = parsed_filters
        usage_clauses = _usage_filter_clauses(downloads_min, downloads_max, last_upload_from, last_upload_to)
        if usage_clauses:
            search_request["filters"] = list(search_request.get("filters", [])) + usage_clauses

        # Parse and add geospatial filter
        geo_search = _parse_geo_options(geo_point, geo_bbox, geo_geojson, geo_relation)
        if geo_search:
            search_request["geoSearch"] = geo_search

        output_status("Executing search...", status_quiet)

        # Execute search
        result = api_client.search_query(search_request)

        # Handle output format
        if json_output:
            output_result(result, json_output)
        elif output_format == 'table':
            total = _format_total(result)

            def format_assets_table(data):
                """Format assets search results for CLI display."""
                lines = [f"\nFound {total} assets\n"]
                lines.append(_format_table_output(data, "asset"))
                lines.extend(_warning_lines(data))
                return '\n'.join(lines)
            
            output_result(
                result,
                json_output,
                success_message=f"✓ Search completed. Found {total} assets.",
                cli_formatter=format_assets_table
            )
        elif output_format == 'csv':
            csv_output = _format_csv_output(result, "asset")
            # CSV output goes directly to stdout without formatting
            click.echo(csv_output)
        
        return result
    
    except SearchDisabledError as e:
        # The refusal itself names what to use instead (search nlp where vector search is on), so no
        # second, narrower hint follows it.
        output_error(e, json_output, error_type="Search Disabled")
        raise click.ClickException(str(e))
    except SearchUnavailableError as e:
        # A 503 from the keyword search route: OpenSearch is enabled but could not answer now. The
        # server's message says so; the request itself was valid.
        output_error(
            e,
            json_output,
            error_type="Search Unavailable",
            helpful_message=_KEYWORD_SEARCH_RETRY_HINT
        )
        raise click.ClickException(str(e))
    except InvalidSearchParametersError as e:
        output_error(
            e,
            json_output,
            error_type="Invalid Parameters",
            helpful_message="Check your search parameters and try again."
        )
        raise click.ClickException(str(e))
    except SearchQueryError as e:
        output_error(
            e,
            json_output,
            error_type="Search Query Error",
            helpful_message="Use 'vamscli search mapping' to see available search fields."
        )
        raise click.ClickException(str(e))


@search.command()
@click.option('-q', '--query', help='General text search query')
@click.option('--metadata-query',
              help='Metadata search query (field:value format, supports AND/OR); a value in double quotes '
                   'is matched exactly')
@click.option('--metadata-mode', type=click.Choice(['key', 'value', 'both']), default='both',
              help='Metadata search mode: key (field names), value (field values), or both (default: both)')
@click.option('--include-metadata/--no-metadata', default=True,
              help='Include metadata fields in general search (default: include)')
@click.option('--explain-results', is_flag=True, help='Include match explanations in results')
@click.option('--sort-field', help='Field to sort by (e.g., str_key, str_fileext)')
@click.option('--sort-desc', is_flag=True, help='Sort in descending order')
@click.option('--from', 'from_offset', type=int, default=0, help='Pagination start offset (default: 0)')
@click.option('--size', type=int, default=100, help='Number of results per page (default: 100, max: 2000)')
@click.option('--filters', help='Advanced filters in JSON array or query string format (see examples)')
@click.option('--include-archived', is_flag=True, help='Include archived files')
@click.option('--favorites-only', is_flag=True,
              help="Only the files of your own favorite assets (needs the USAGEMETRICS feature switch)")
@click.option('--include-metrics', is_flag=True,
              help="Add isFavorite (the star of the file's asset) to each file hit")
@click.option('--downloads-min', type=click.IntRange(min=0), help='Only results with at least this many downloads')
@click.option('--downloads-max', type=click.IntRange(min=0), help='Only results with at most this many downloads')
@click.option('--geo-point', help="Geo point filter: 'lat,lon' or 'lat,lon,radiusMeters'")
@click.option('--geo-bbox', help="Geo bounding box filter: 'topLeftLat,topLeftLon,bottomRightLat,bottomRightLon'")
@click.option('--geo-geojson', help='Path to a GeoJSON file (Geometry, Feature, or FeatureCollection) for the geo filter')
@click.option('--geo-relation', type=click.Choice(['intersects', 'within', 'contains', 'disjoint']),
              default='intersects', help='Spatial relation for the geo filter (default: intersects)')
@click.option('--output-format', type=click.Choice(['table', 'json', 'csv']), default='table',
              help='Output format (default: table)')
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
def files(ctx: click.Context, query: Optional[str], metadata_query: Optional[str],
          metadata_mode: str, include_metadata: bool, explain_results: bool,
          sort_field: Optional[str], sort_desc: bool, from_offset: int, size: int,
          filters: Optional[str], include_archived: bool, favorites_only: bool, include_metrics: bool,
          downloads_min: Optional[int], downloads_max: Optional[int],
          geo_point: Optional[str], geo_bbox: Optional[str], geo_geojson: Optional[str],
          geo_relation: str,
          output_format: str, json_output: bool):
    """
    Search files using OpenSearch with advanced filter support.
    
    Search across all asset files with flexible filtering, metadata search, and sorting options.
    Supports general text search, metadata-specific search, and various output formats.
    
    Filter Examples:
        Query String Format:
            --filters 'str_databaseid.keyword:"my-db"'
            --filters 'str_fileext:"gltf"'
            --filters 'str_fileext:"gltf" AND str_databaseid.keyword:"my-db"'
            --filters 'list_tags:("ui" OR "interface")'
            --filters 'str_key:*texture* AND str_fileext:"png"'
        
        JSON Format:
            --filters '[{"query_string": {"query": "str_fileext:\\"gltf\\""}}]'
            --filters '[{"query_string": {"query": "str_fileext.keyword:\\"png\\""}}, {"query_string": {"query": "num_filesize:[0 TO 1048576]"}}]'
    
    Examples:
        vamscli search files -q "texture" --filters 'str_databaseid.keyword:"my-db"'
        vamscli search files --filters 'str_fileext:"gltf"'
        vamscli search files -q "texture" --output-format csv > files.csv
        vamscli search files -q "texture" --json-output

    Geospatial Examples:
        vamscli search files --geo-point "47.6062,-122.3321,5000"
        vamscli search files --geo-bbox "47.7,-122.5,47.5,-122.2" --geo-relation within
        vamscli search files --geo-geojson ./aoi.geojson --geo-relation intersects
    """
    # Setup/auth already validated by decorator
    profile_manager = get_profile_manager_from_context(ctx)
    config = profile_manager.load_config()
    api_client = APIClient(config['api_gateway_url'], profile_manager)
    
    # Handle legacy jsonOutput flag
    if output_format == 'json':
        json_output = True
    # Status lines are for a human reading a terminal; csv output is redirected to a file.
    status_quiet = json_output or output_format == 'csv'
    
    try:
        # Check if search is available
        _check_search_availability(profile_manager, json_output)
        
        output_status("Building search request...", status_quiet)
        
        # Build search request using new SearchRequestModel format
        if favorites_only and not profile_manager.has_feature_switch(FEATURE_USAGEMETRICS):
            raise click.ClickException(USAGE_METRICS_DISABLED_MESSAGE)

        search_request = {
            "entityTypes": ["file"],  # File search only
            "from": from_offset,
            "size": size,
            "includeArchived": include_archived,
            "explainResults": explain_results,
            "includeMetadataInSearch": include_metadata,
            "sort": _build_sort_config(sort_field, sort_desc)
        }
        if favorites_only:
            search_request["favoritesOnly"] = True
        if include_metrics:
            search_request["includeMetrics"] = True
        
        # Add general query
        if query:
            search_request["query"] = query
        
        # Add metadata query
        if metadata_query:
            search_request["metadataQuery"] = metadata_query
            search_request["metadataSearchMode"] = metadata_mode
        
        # Parse and add filters
        if filters:
            parsed_filters = _parse_filters(filters)
            search_request["filters"] = parsed_filters
        usage_clauses = _usage_filter_clauses(downloads_min, downloads_max)
        if usage_clauses:
            search_request["filters"] = list(search_request.get("filters", [])) + usage_clauses

        # Parse and add geospatial filter
        geo_search = _parse_geo_options(geo_point, geo_bbox, geo_geojson, geo_relation)
        if geo_search:
            search_request["geoSearch"] = geo_search

        output_status("Executing search...", status_quiet)

        # Execute search
        result = api_client.search_query(search_request)

        # Handle output format
        if json_output:
            output_result(result, json_output)
        elif output_format == 'table':
            total = _format_total(result)

            def format_files_table(data):
                """Format files search results for CLI display."""
                lines = [f"\nFound {total} files\n"]
                lines.append(_format_table_output(data, "file"))
                lines.extend(_warning_lines(data))
                return '\n'.join(lines)
            
            output_result(
                result,
                json_output,
                success_message=f"✓ Search completed. Found {total} files.",
                cli_formatter=format_files_table
            )
        elif output_format == 'csv':
            csv_output = _format_csv_output(result, "file")
            # CSV output goes directly to stdout without formatting
            click.echo(csv_output)
        
        return result
    
    except SearchDisabledError as e:
        # The refusal itself names what to use instead (search nlp where vector search is on), so no
        # second, narrower hint follows it.
        output_error(e, json_output, error_type="Search Disabled")
        raise click.ClickException(str(e))
    except SearchUnavailableError as e:
        # A 503 from the keyword search route: OpenSearch is enabled but could not answer now. The
        # server's message says so; the request itself was valid.
        output_error(
            e,
            json_output,
            error_type="Search Unavailable",
            helpful_message=_KEYWORD_SEARCH_RETRY_HINT
        )
        raise click.ClickException(str(e))
    except InvalidSearchParametersError as e:
        output_error(
            e,
            json_output,
            error_type="Invalid Parameters",
            helpful_message="Check your search parameters and try again."
        )
        raise click.ClickException(str(e))
    except SearchQueryError as e:
        output_error(
            e,
            json_output,
            error_type="Search Query Error",
            helpful_message="Use 'vamscli search mapping' to see available search fields."
        )
        raise click.ClickException(str(e))


@search.command()
@click.option('-q', '--query', help='General keyword search')
@click.option('--asset-name', help='Search by asset name')
@click.option('--asset-id', help='Search by asset ID')
@click.option('--asset-type', help='Filter by asset type')
@click.option('--file-key', help='Search by file key')
@click.option('--file-ext', help='Filter by file extension')
@click.option('-d', '--database', help='Filter by database ID')
@click.option('--tags', help='Filter by tags (comma-separated)')
@click.option('--metadata-key', help='Search metadata field names')
@click.option('--metadata-value', help='Search metadata field values; a value in double quotes is matched exactly')
@click.option('--entity-types', help='Filter by entity type: asset, file, or both (comma-separated)')
@click.option('--include-archived', is_flag=True, help='Include archived items')
@click.option('--geo-point', help="Geo point filter: 'lat,lon' or 'lat,lon,radiusMeters'")
@click.option('--geo-bbox', help="Geo bounding box filter: 'topLeftLat,topLeftLon,bottomRightLat,bottomRightLon'")
@click.option('--geo-geojson', help='Path to a GeoJSON file (Geometry, Feature, or FeatureCollection) for the geo filter')
@click.option('--geo-relation', type=click.Choice(['intersects', 'within', 'contains', 'disjoint']),
              default='intersects', help='Spatial relation for the geo filter (default: intersects)')
@click.option('--from', 'from_offset', type=int, default=0, help='Pagination offset (default: 0)')
@click.option('--size', type=int, default=100, help='Results per page (default: 100, max: 2000)')
@click.option('--output-format', type=click.Choice(['table', 'json', 'csv']), default='table',
              help='Output format (default: table)')
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
def simple(ctx: click.Context, query: Optional[str], asset_name: Optional[str], asset_id: Optional[str],
           asset_type: Optional[str], file_key: Optional[str], file_ext: Optional[str],
           database: Optional[str], tags: Optional[str], metadata_key: Optional[str],
           metadata_value: Optional[str], entity_types: Optional[str], include_archived: bool,
           geo_point: Optional[str], geo_bbox: Optional[str], geo_geojson: Optional[str],
           geo_relation: str,
           from_offset: int, size: int, output_format: str, json_output: bool):
    """
    Simple search with user-friendly parameters.
    
    This command provides a simplified interface for searching using the SimpleSearchRequestModel.
    It's easier to use than the complex search commands and suitable for most search needs.
    
    Examples:
        vamscli search simple -q "training"
        vamscli search simple --asset-name "model" --entity-types asset
        vamscli search simple --file-ext "gltf" --entity-types file
        vamscli search simple --metadata-key "product" --metadata-value "Training"
        vamscli search simple -d my-database --tags "simulation,training"
        vamscli search simple -q "model" --output-format csv > results.csv
        vamscli search simple -q "model" --json-output

    Geospatial Examples:
        vamscli search simple --geo-point "47.6062,-122.3321,5000"
        vamscli search simple --geo-bbox "47.7,-122.5,47.5,-122.2" --geo-relation within
        vamscli search simple --geo-geojson ./aoi.geojson
    """
    # Setup/auth already validated by decorator
    profile_manager = get_profile_manager_from_context(ctx)
    config = profile_manager.load_config()
    api_client = APIClient(config['api_gateway_url'], profile_manager)
    
    # Handle legacy output format
    if output_format == 'json':
        json_output = True
    # Status lines are for a human reading a terminal; csv output is redirected to a file.
    status_quiet = json_output or output_format == 'csv'
    
    try:
        # Check if search is available
        _check_search_availability(profile_manager, json_output)
        
        output_status("Building simple search request...", status_quiet)
        
        # Build simple search request
        search_request = {
            "from": from_offset,
            "size": size,
            "includeArchived": include_archived
        }
        
        # Add search parameters
        if query:
            search_request["query"] = query
        if asset_name:
            search_request["assetName"] = asset_name
        if asset_id:
            search_request["assetId"] = asset_id
        if asset_type:
            search_request["assetType"] = asset_type
        if file_key:
            search_request["fileKey"] = file_key
        if file_ext:
            search_request["fileExtension"] = file_ext
        if database:
            search_request["databaseId"] = database
        if tags:
            search_request["tags"] = _parse_tags_list(tags)
        if metadata_key:
            search_request["metadataKey"] = metadata_key
        if metadata_value:
            search_request["metadataValue"] = metadata_value
        if entity_types:
            search_request["entityTypes"] = _parse_entity_types(entity_types)

        # Parse and add geospatial filter
        geo_search = _parse_geo_options(geo_point, geo_bbox, geo_geojson, geo_relation)
        if geo_search:
            search_request["geoSearch"] = geo_search

        output_status("Executing search...", status_quiet)

        # Execute simple search
        result = api_client.search_simple(search_request)
        
        # Handle output format
        if json_output:
            output_result(result, json_output)
        elif output_format == 'table':
            total = _format_total(result)
            
            def format_simple_table(data):
                """Format simple search results for CLI display."""
                lines = [f"\nFound {total} results\n"]
                lines.append(_format_table_output(data, "mixed"))
                lines.extend(_warning_lines(data))
                return '\n'.join(lines)
            
            output_result(
                result,
                json_output,
                success_message=f"✓ Search completed. Found {total} results.",
                cli_formatter=format_simple_table
            )
        elif output_format == 'csv':
            csv_output = _format_csv_output(result, "mixed")
            # CSV output goes directly to stdout without formatting
            click.echo(csv_output)
        
        return result
    
    except SearchDisabledError as e:
        # The refusal itself names what to use instead (search nlp where vector search is on), so no
        # second, narrower hint follows it.
        output_error(e, json_output, error_type="Search Disabled")
        raise click.ClickException(str(e))
    except SearchUnavailableError as e:
        # A 503 from the keyword search route: OpenSearch is enabled but could not answer now. The
        # server's message says so; the request itself was valid.
        output_error(
            e,
            json_output,
            error_type="Search Unavailable",
            helpful_message=_KEYWORD_SEARCH_RETRY_HINT
        )
        raise click.ClickException(str(e))
    except InvalidSearchParametersError as e:
        output_error(
            e,
            json_output,
            error_type="Invalid Parameters",
            helpful_message="Check your search parameters and try again."
        )
        raise click.ClickException(str(e))


@search.command()
@click.option('--output-format', type=click.Choice(['table', 'json', 'csv']), default='table',
              help='Output format (default: table)')
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
def mapping(ctx: click.Context, output_format: str, json_output: bool):
    """
    Get search index mapping (available fields and types).
    
    Retrieves the OpenSearch index mapping showing all available fields
    that can be used in search queries. The dual-index system has separate
    mappings for asset and file indexes.
    
    Examples:
        vamscli search mapping
        vamscli search mapping --output-format csv
        vamscli search mapping --json-output
    """
    # Setup/auth already validated by decorator
    profile_manager = get_profile_manager_from_context(ctx)
    config = profile_manager.load_config()
    api_client = APIClient(config['api_gateway_url'], profile_manager)
    
    # Handle legacy output format
    if output_format == 'json':
        json_output = True
    # Status lines are for a human reading a terminal; csv output is redirected to a file.
    status_quiet = json_output or output_format == 'csv'
    
    try:
        # Check if search is available
        _check_search_availability(profile_manager, json_output)
        
        output_status("Retrieving search index mappings...", status_quiet)
        
        # Get search mapping
        mapping = api_client.get_search_mapping()
        
        # Handle output format
        if json_output:
            output_result(mapping, json_output)
        elif output_format == 'table':
            def format_mapping_table_output(data):
                """Format mapping for CLI display."""
                lines = ["\nSearch Index Mappings\n"]
                lines.append(_format_mapping_table(data))
                return '\n'.join(lines)
            
            output_result(
                mapping,
                json_output,
                success_message="✓ Retrieved search index mappings.",
                cli_formatter=format_mapping_table_output
            )
        elif output_format == 'csv':
            csv_output = _format_mapping_csv(mapping)
            # CSV output goes directly to stdout without formatting
            click.echo(csv_output)
        
        return mapping
    
    except SearchDisabledError as e:
        # The refusal itself names what to use instead (search nlp where vector search is on), so no
        # second, narrower hint follows it.
        output_error(e, json_output, error_type="Search Disabled")
        raise click.ClickException(str(e))
    except SearchMappingError as e:
        output_error(
            e,
            json_output,
            error_type="Search Mapping Error",
            helpful_message="Check if search is properly configured."
        )
        raise click.ClickException(str(e))


def _validate_nlp_query(ctx: click.Context, param: click.Parameter, value: str) -> str:
    """Mirror the route model's 1-1000 character bound so the request is refused before it is sent."""
    if len(value) > NLP_MAX_QUERY_LENGTH:
        raise click.BadParameter(
            f"query is {len(value)} characters; the limit is {NLP_MAX_QUERY_LENGTH}")
    if not value.strip():
        raise click.BadParameter("query must not be blank")
    return value


def _validate_nlp_databases(ctx: click.Context, param: click.Parameter, value: tuple) -> tuple:
    """Mirror the route model's ceiling on databaseIds."""
    if len(value) > NLP_MAX_DATABASE_IDS:
        raise click.BadParameter(
            f"{len(value)} databases given; at most {NLP_MAX_DATABASE_IDS} may be searched at once")
    return value


def _require_vector_search(profile_manager) -> None:
    """Refuse `search nlp` unless the VECTORSEARCH switch is on, naming the actual reason.

    No cached switch at all means the login could not read them (``/secure-config`` refuses a user with
    no VAMS role), which says nothing about the switch. The keyword commands are suggested only where
    keyword search exists (NOOPENSEARCH off)."""
    if is_feature_enabled(FEATURE_VECTORSEARCH, profile_manager):
        return
    if not profile_manager.get_feature_switches():
        raise click.ClickException(
            "The CLI could not read this environment's feature switches for the signed-in user (the user "
            "has no VAMS role, or the login did not finish), so it cannot tell whether natural-language "
            "search is enabled. Run 'vamscli auth login' again, or ask an administrator to assign you a "
            "role.")
    message = VECTOR_SEARCH_DISABLED_MESSAGE
    if not is_feature_enabled(FEATURE_NOOPENSEARCH, profile_manager):
        message += " Use 'vamscli search assets' or 'vamscli search files' instead."
    raise click.ClickException(message)


@search.command()
@click.option('-q', '--query', required=True, callback=_validate_nlp_query,
              help='Natural-language description of what to find (1-1000 characters)')
@click.option('--entity-type', type=click.Choice(['file', 'asset']), default='file',
              help='One hit per file (default) or file hits grouped by asset')
@click.option('-d', '--database', 'databases', multiple=True, callback=_validate_nlp_databases,
              help='Restrict to a database ID (repeatable, at most 100)')
@click.option('--include-archived', is_flag=True, help='Include archived files')
@click.option('--size', type=click.IntRange(1, NLP_MAX_SIZE), default=25,
              help='Number of hits to return (1-100, default: 25)')
@click.option('--file-class', 'file_classes', multiple=True,
              help='Hard filter on the indexed file class (repeatable): image, video, audio, document, '
                   'text, data, tiles3d, raster, mesh, usd, cad, pointcloud, splat, ifc or other; 3D models are '
                   'mesh, usd or cad')
@click.option('--file-ext', 'file_exts', multiple=True,
              help='Hard filter on the file extension, e.g. glb (repeatable)')
@click.option('--no-segments', is_flag=True,
              help='Match whole-file vectors only; skip video windows and text chunks')
@click.option('--no-enrich', is_flag=True,
              help='Skip the OpenSearch enrichment step (hits then carry no OpenSearch fields)')
@click.option('--favorites-only', is_flag=True,
              help='Only your own favorite assets and their files (needs the USAGEMETRICS feature switch)')
@click.option('--include-metrics', is_flag=True,
              help='Add isFavorite and the download and upload counters to each hit')
@click.option('--downloads-min', type=click.IntRange(min=0), help='Only hits with at least this many downloads')
@click.option('--downloads-max', type=click.IntRange(min=0), help='Only hits with at most this many downloads')
@click.option('--last-upload-from', help='Assets only (--entity-type asset): last uploaded on or after this ISO date')
@click.option('--last-upload-to', help='Assets only (--entity-type asset): last uploaded on or before this ISO date')
@click.option('--filters', '--filter', 'filters',
              help='OpenSearch filters in JSON array or query string format '
                   '(ignored with a warning when OpenSearch is disabled)')
@click.option('--metadata-query',
              help='Metadata field search, key:value (OpenSearch-only, like --filters)')
@click.option('--output-format', type=click.Choice(['table', 'json', 'csv']), default='table',
              help='Output format (default: table)')
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
def nlp(ctx: click.Context, query: str, entity_type: str, databases: tuple, include_archived: bool,
        size: int, file_classes: tuple, file_exts: tuple, no_segments: bool, no_enrich: bool,
        filters: Optional[str], metadata_query: Optional[str], output_format: str, json_output: bool,
        favorites_only: bool = False, include_metrics: bool = False,
        downloads_min: Optional[int] = None, downloads_max: Optional[int] = None,
        last_upload_from: Optional[str] = None, last_upload_to: Optional[str] = None):
    """
    Search files by meaning, using a natural-language query (vector search).

    Ranks indexed file versions by how closely their embedding matches the query; _score is
    1 - distance. Works with or without OpenSearch (the NOOPENSEARCH switch does not apply);
    requires the VECTORSEARCH feature. --filters and --metadata-query are OpenSearch-only
    constraints and are ignored, with a warning in the response, when OpenSearch is disabled.

    Every reported total that is not zero is a lower bound (shown as "N+"): the vector index uses
    approximate nearest-neighbour search, so a weak match can be missed even when no window
    filled. A truncated:window or truncated:targets warning means more files may match than
    were ranked; narrow the search with -d, --file-class or --file-ext rather than raising
    --size (100 is the ceiling).

    --no-enrich skips the OpenSearch enrichment step (API field `enrich`, default on).

    Examples:
        vamscli search nlp -q "rusty pipe near the north tank"
        vamscli search nlp -q "forklift safety training video" -d plant-a -d plant-b --size 10
        vamscli search nlp -q "hydraulic schematic" --file-class document --no-segments
        vamscli search nlp -q "turbine blade" --entity-type asset --json-output
        vamscli search nlp -q "turbine blade" --no-enrich
        vamscli search nlp -q "pump" --favorites-only --include-metrics --downloads-min 5
        vamscli search nlp -q "pump" --entity-type asset --last-upload-from 2026-12-01
    """
    # Setup/auth already validated by the decorator; the feature gate names why it refuses
    profile_manager = get_profile_manager_from_context(ctx)
    _require_vector_search(profile_manager)
    config = profile_manager.load_config()
    api_client = APIClient(config['api_gateway_url'], profile_manager)

    # Handle legacy output format
    if output_format == 'json':
        json_output = True
    # Status lines are for a human reading a terminal; csv output is redirected to a file.
    status_quiet = json_output or output_format == 'csv'

    try:
        output_status("Building natural-language search request...", status_quiet)

        search_request: Dict[str, Any] = {
            "query": query,
            "entityTypes": [entity_type],
            "size": size,
            "includeArchived": include_archived,
        }
        if databases:
            search_request["databaseIds"] = list(databases)
        if file_classes:
            search_request["fileClasses"] = list(file_classes)
        if file_exts:
            search_request["fileExtensions"] = list(file_exts)
        if no_segments:
            search_request["includeSegments"] = False
        if no_enrich:
            search_request["enrich"] = False
        if filters:
            search_request["filters"] = _parse_filters(filters)
        if metadata_query:
            search_request["metadataQuery"] = metadata_query
            search_request["metadataSearchMode"] = "both"
        # Usage options (answered from the usage tables, not the index): only the fields asked are sent
        _check_usage_range(downloads_min, downloads_max, last_upload_from, last_upload_to)
        if (last_upload_from or last_upload_to) and entity_type != "asset":
            raise click.UsageError("--last-upload-from and --last-upload-to need --entity-type asset")
        if favorites_only and not profile_manager.has_feature_switch(FEATURE_USAGEMETRICS):
            raise click.ClickException(USAGE_METRICS_DISABLED_MESSAGE)
        if favorites_only:
            search_request["favoritesOnly"] = True
        if include_metrics:
            search_request["includeMetrics"] = True
        for field, value in (("totalDownloadsMin", downloads_min), ("totalDownloadsMax", downloads_max),
                             ("lastUploadFrom", last_upload_from), ("lastUploadTo", last_upload_to)):
            if value is not None:
                search_request[field] = value

        output_status("Executing search...", status_quiet)

        result = api_client.search_nlp(search_request)

        # Handle output format
        if json_output:
            output_result(result, json_output)
        elif output_format == 'table':
            total_info = result.get("hits", {}).get("total", {}) or {}
            total = total_info.get("value", 0)
            bound = "+" if total_info.get("relation") == "gte" else ""
            noun = "assets" if entity_type == "asset" else "files"

            def format_nlp_table(data):
                """Format natural-language search results for CLI display."""
                lines = [f"\nFound {total}{bound} {noun}\n", _format_nlp_table_output(data)]
                lines.extend(_warning_lines(data))
                return '\n'.join(lines)

            output_result(
                result,
                json_output,
                success_message=f"✓ Search completed. Found {total}{bound} {noun}.",
                cli_formatter=format_nlp_table
            )
        elif output_format == 'csv':
            # CSV output goes directly to stdout without formatting
            click.echo(_format_csv_output(result, entity_type))

        return result

    except SearchUnavailableError as e:
        # The server's message says why (the index is being built, the filters could not be applied, or
        # search is busy); every case is retried later.
        output_error(
            e,
            json_output,
            error_type="Search Unavailable",
            helpful_message="Retry in a few minutes."
        )
        raise click.ClickException(str(e))
    except InvalidSearchParametersError as e:
        output_error(
            e,
            json_output,
            error_type="Invalid Parameters",
            helpful_message="Check your search parameters and try again."
        )
        raise click.ClickException(str(e))
