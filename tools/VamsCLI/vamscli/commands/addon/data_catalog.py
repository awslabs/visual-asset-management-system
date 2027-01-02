# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Asset Data Catalog add-on commands for VamsCLI.

``vamscli data-catalog`` shows an asset's catalog status and schemas, reprocesses an asset, and starts,
follows, cancels and pages queries and resolves their files. A query is a JSON document (the query DSL):
no command sends SQL. ``--where`` is a shorthand that compiles to that DSL here. A query is a core job (kind
``addon.assetDataCatalog.query``, the query id is the job id), so ``vamscli job list`` and ``vamscli job get`` show it
too; ``query start`` calls the add-on's query route (served by the jobs service), ``status`` and ``cancel`` call the
job routes, and all three print the query fields.
"""

import functools
import json
import math
import re
import sys
import time
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

import click

from ...addon_constants import (
    DATA_CATALOG_ADDON_DISABLED_MESSAGE, DATA_CATALOG_AGGREGATE_FUNCTIONS, DATA_CATALOG_ALIAS_PATTERN,
    DATA_CATALOG_BUCKETS_OVER_LIMIT_WARNING, DATA_CATALOG_BUCKET_UNITS, DATA_CATALOG_IDENT_PATTERN,
    DATA_CATALOG_MAX_BUCKET_WIDTH, DATA_CATALOG_MAX_PAGE_SIZE, DATA_CATALOG_MAX_QUERY_LIMIT,
    DATA_CATALOG_MAX_SELECT_COLUMNS, DATA_CATALOG_MAX_WHERE_ARGS, DATA_CATALOG_ROS2_JOBS_DISABLED_MESSAGE,
    DATA_CATALOG_TABLE_PATTERN, FEATURE_ASSET_DATA_CATALOG_ADDON, FEATURE_ASSET_DATA_CATALOG_ROS2_JOBS,
)
from ...utils.addon.data_catalog_exceptions import (
    DataCatalogAPIError, DataCatalogBytesBudgetExceededError, DataCatalogConcurrencyLimitError,
    DataCatalogRos2ActiveJobLimitError,
)
from ...utils.addon_group import AddonGroup
from ...utils.api_client import APIClient
from ...utils.decorators import get_profile_manager_from_context, requires_feature, requires_setup_and_auth
from ...utils.exceptions import APIError
from ...utils.json_output import output_error, output_info, output_result

# The states after which a query's status never changes. The name keeps it apart from the backend's
# TERMINAL_STATUSES, which holds the Step Functions states.
QUERY_TERMINAL_STATUSES = ("SUCCEEDED", "FAILED", "CANCELLED")

# maxQueryRuntimeSeconds (600) plus one reaper interval (300 s): the longest a query can stay QUEUED or
# RUNNING before the service ends it.
DEFAULT_WAIT_TIMEOUT_SECONDS = 900

# Polling back-off: 1, 2, 4, 8 s, then 10 s.
POLL_MAX_DELAY_SECONDS = 10

# The limits are the API's (addon_constants.py, compared with the backend model by a test); the CLI check only
# saves a round trip.
MAX_WHERE_CLAUSES = DATA_CATALOG_MAX_WHERE_ARGS
MAX_SELECT_COLUMNS = DATA_CATALOG_MAX_SELECT_COLUMNS
MAX_QUERY_LIMIT = DATA_CATALOG_MAX_QUERY_LIMIT
MAX_PAGE_SIZE = DATA_CATALOG_MAX_PAGE_SIZE

_IDENT = re.compile(DATA_CATALOG_IDENT_PATTERN)
_ALIAS = re.compile(DATA_CATALOG_ALIAS_PATTERN)
_INTEGER_TEXT = re.compile(r"^[1-9][0-9]*$")

# The alias the `--bucket` shorthand gives the bucket start column.
BUCKET_ALIAS = "bucket_start"
_TABLE = re.compile(DATA_CATALOG_TABLE_PATTERN)
_CLAUSE = re.compile(
    r"^\s*(" + DATA_CATALOG_IDENT_PATTERN.strip("^$") + r")\s*(<=|>=|!=|=|<|>)\s*(.+?)\s*$")
_OPERATORS = {"=": "eq", "!=": "ne", "<": "lt", "<=": "le", ">": "gt", ">=": "ge"}


# ---------------------------------------------------------------------------
# Input helpers
# ---------------------------------------------------------------------------


def parse_json_input(json_input: Optional[str]) -> Dict[str, Any]:
    """The query document from a JSON string or the path of a JSON file."""
    if not json_input:
        return {}
    try:
        document = json.loads(json_input)
    except json.JSONDecodeError:
        try:
            with open(json_input, "r", encoding="utf-8") as handle:
                document = json.load(handle)
        except (FileNotFoundError, IOError):
            raise click.BadParameter(
                f"Invalid JSON input: '{json_input}' is neither valid JSON nor a readable file path")
        except json.JSONDecodeError:
            raise click.BadParameter(f"Invalid JSON in file '{json_input}': file contains invalid JSON format")
    if not isinstance(document, dict):
        raise click.BadParameter("The query must be a JSON object")
    return document


def _reject_constant(name: str):
    raise ValueError(f"{name} is not a valid value")


def _clause(text: str) -> Dict[str, Any]:
    match = _CLAUSE.match(text)
    if match is None:
        raise click.BadParameter(
            f"Cannot read the --where clause {text!r}. Write <column> <op> <value> with op one of "
            "=, !=, <, <=, >, >= and a lowercase column name, for example: speed >= 2.5")
    column, operator, raw = match.groups()
    try:
        literal = json.loads(raw, parse_constant=_reject_constant)
    except ValueError:
        raise click.BadParameter(
            f"Cannot read the value in the --where clause {text!r}. Use a number, true, false or a "
            'double-quoted string, and quote strings (name = "abc")')
    if isinstance(literal, float) and not math.isfinite(literal):
        raise click.BadParameter(
            f"The value in the --where clause {text!r} is outside the range of a number the API accepts")
    if literal is None or isinstance(literal, (list, dict)):
        raise click.BadParameter(
            f"The --where clause {text!r} needs a number, true, false or a quoted string "
            '(name = "abc"); null, lists and objects are not supported by the shorthand. '
            "Use --json-input for those.")
    return {"kind": "cmp", "ref": {"column": column}, "op": _OPERATORS[operator], "literal": literal}


def compile_where(clauses: List[str]) -> Dict[str, Any]:
    """The query DSL predicate for `--where` clauses: one `cmp`, or an `and` of them (2 to 20)."""
    if not clauses:
        raise click.BadParameter("--where needs at least one clause")
    if len(clauses) > MAX_WHERE_CLAUSES:
        raise click.BadParameter(f"--where takes at most {MAX_WHERE_CLAUSES} clauses; use --json-input for more")
    compiled = [_clause(text) for text in clauses]
    return compiled[0] if len(compiled) == 1 else {"kind": "and", "args": compiled}


def _bucket_projection(text: str) -> Dict[str, Any]:
    """`--bucket <column>:<size>`: a width (an integer in the column's own unit, for example nanoseconds for
    `log_time_ns`) for an integer column, or one of second, minute, hour, day for a timestamp column."""
    column, _, size = (text or "").partition(":")
    column, size = column.strip(), size.strip()
    units = ", ".join(DATA_CATALOG_BUCKET_UNITS)
    if not _IDENT.match(column) or not size:
        raise click.BadParameter(
            f"--bucket takes <column>:<width> for an integer time column or <column>:<unit> ({units}) for a "
            "timestamp column, for example log_time_ns:1000000000 or ts:hour")
    if size in DATA_CATALOG_BUCKET_UNITS:
        return {"kind": "bucket", "ref": {"column": column}, "unit": size, "as": BUCKET_ALIAS}
    if not _INTEGER_TEXT.match(size) or int(size) > DATA_CATALOG_MAX_BUCKET_WIDTH:
        raise click.BadParameter(
            f"The --bucket width must be a whole number from 1 to {DATA_CATALOG_MAX_BUCKET_WIDTH} in the column's "
            f"own unit, or one of {units} for a timestamp column")
    return {"kind": "bucket", "ref": {"column": column}, "width": int(size), "as": BUCKET_ALIAS}


def _alias_part(name: str) -> str:
    return re.sub(r"([A-Z])", lambda m: "_" + m.group(1).lower(), name)


def _aggregate_projection(text: str) -> Dict[str, Any]:
    """`--agg <function>:<column>`, named `<function>_<column>` (for example avg_ax); `count:*` counts rows."""
    fn, _, column = (text or "").partition(":")
    fn, column = fn.strip(), column.strip()
    names = ", ".join(DATA_CATALOG_AGGREGATE_FUNCTIONS)
    if fn not in DATA_CATALOG_AGGREGATE_FUNCTIONS or not (column == "*" or _IDENT.match(column)):
        raise click.BadParameter(f"--agg takes <function>:<column> with function one of {names}, for example avg:ax")
    if column == "*":
        if fn != "count":
            raise click.BadParameter("Only count takes * (count:*); every other function names a column")
        return {"kind": "aggregate", "fn": "count", "as": "count_rows"}
    alias = f"{_alias_part(fn)}_{column}".replace("__", "_")
    if not _ALIAS.match(alias):
        raise click.BadParameter(f"The column name in --agg {text!r} is too long for a result name; use --json-input")
    return {"kind": "aggregate", "fn": fn, "ref": {"column": column}, "as": alias}


def build_bucket_query(table: str, bucket: str, aggregates: List[str], select: Optional[str], where: List[str],
                       limit: Optional[int]) -> Dict[str, Any]:
    """The aggregate query for `--bucket`: one row per time bucket (and per value of each `--select` column),
    each `--agg` per bucket, ordered by the bucket. The bucket groups itself; the `--select` columns are grouped."""
    if not aggregates:
        raise click.BadParameter("--bucket needs at least one --agg, for example --agg avg:ax")
    query = build_shorthand_query(table, select, where, "aggregate", limit)
    series = query.pop("select", [])
    projections = [*series, _bucket_projection(bucket), *(_aggregate_projection(text) for text in aggregates)]
    if len(projections) > MAX_SELECT_COLUMNS:
        raise click.BadParameter(f"A query has at most {MAX_SELECT_COLUMNS} columns; use --json-input")
    names = [item["as"] for item in projections if "as" in item]
    if len(names) != len(set(names)):
        raise click.BadParameter("Two --agg options give the same result name; give each function and column once")
    query["select"] = projections
    if series:
        query["groupBy"] = [item["ref"] for item in series]
    query["orderBy"] = [{"alias": BUCKET_ALIAS, "direction": "asc"}]
    return query


def build_shorthand_query(table: str, select: Optional[str], where: List[str],
                          mode: Optional[str] = None, limit: Optional[int] = None) -> Dict[str, Any]:
    """The query DSL document for `--table`, `--select` and `--where`."""
    if not _TABLE.match(table or ""):
        raise click.BadParameter(
            "--table must be lowercase letters, digits and underscores, starting with a letter (1 to 63 characters)")
    query: Dict[str, Any] = {"table": table}
    if select is not None:
        names = [name.strip() for name in select.split(",")]
        if not 1 <= len(names) <= MAX_SELECT_COLUMNS or not all(_IDENT.match(name) for name in names):
            raise click.BadParameter(
                f"--select takes 1 to {MAX_SELECT_COLUMNS} comma-separated lowercase column names, "
                "for example: t,x")
        query["select"] = [{"kind": "column", "ref": {"column": name}} for name in names]
    if where:
        query["where"] = compile_where(list(where))
    if mode is not None:
        query["mode"] = mode
    if limit is not None:
        query["limit"] = limit
    return query


# ---------------------------------------------------------------------------
# Waiting and output helpers
# ---------------------------------------------------------------------------


def _poll_delays() -> Iterator[int]:
    """1, 2, 4, 8 s, then 10 s for as long as the caller keeps asking."""
    delay = 1
    while True:
        yield min(delay, POLL_MAX_DELAY_SECONDS)
        delay *= 2


def _wait_for_query(api: Any, query_id: str, timeout_seconds: int, sleep: Optional[Callable[[float], None]] = None,
                    clock: Optional[Callable[[], float]] = None) -> Tuple[Dict[str, Any], bool]:
    """Poll a query until it ends or `timeout_seconds` pass. Returns `(last body, timed_out)`.

    Sleeps before each poll (the query has only just been started), `min(delay, time left)` seconds.
    A timed-out query keeps running; nothing here cancels it."""
    sleep = sleep or time.sleep
    clock = clock or time.monotonic
    started = clock()
    body: Optional[Dict[str, Any]] = None
    for delay in _poll_delays():
        remaining = timeout_seconds - (clock() - started)
        if remaining <= 0 and body is not None:
            return body, True
        sleep(max(0, min(delay, remaining)))
        body = api.get_data_catalog_query(query_id)
        if body.get("status") in QUERY_TERMINAL_STATUSES:
            return body, False
    raise AssertionError("unreachable")  # pragma: no cover


def _merge_warnings(*lists: Any) -> List[str]:
    merged: List[str] = []
    for warnings in lists:
        for warning in warnings or []:
            if warning not in merged:
                merged.append(warning)
    return merged


def _cell_text(value: Any) -> str:
    """A result cell as text: no number is converted, so every digit the API sent is printed."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, dict)):
        return json.dumps(value)
    return str(value)


def _table_text(headers: List[str], rows: List[List[str]]) -> str:
    widths = [len(header) for header in headers]
    for row in rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))
    lines = ["  ".join(header.ljust(widths[i]) for i, header in enumerate(headers)).rstrip(),
             "  ".join("-" * width for width in widths)]
    for row in rows:
        lines.append("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)).rstrip())
    return "\n".join(lines)


def _format_results_table(body: Dict[str, Any]) -> str:
    columns = [column.get("name", "") for column in body.get("columns") or []]
    rows = [[_cell_text(cell) for cell in row] for row in body.get("rows") or []]
    lines = [_table_text(columns, rows) if columns else "No columns returned."]
    lines.append(f"{len(rows)} row(s)")
    # `truncated` reports only the query's limit (a part returned as many rows as its limit, or the counts are
    # unknown), never that a next page exists: only a NextToken says that.
    if body.get("truncated"):
        lines.append("The query reached its limit, so more matching rows may exist. "
                     "Start it again with a higher --limit or a narrower --where to see them.")
    if body.get("NextToken"):
        lines.append(f"Next page: --starting-token {body['NextToken']}")
    for warning in body.get("warnings") or []:
        lines.append(f"Warning: {warning}")
    return "\n".join(lines)


def _plain_text(value: Any, limit: int = 1000) -> str:
    """A server text as one line of plain text: control characters (a terminal escape included) become ``?``."""
    text = str(value)
    return "".join(ch if ch.isprintable() else "?" for ch in text)[:limit]


def _format_status(body: Dict[str, Any]) -> str:
    lines = [f"Catalog status: {body.get('catalogStatus')}"]
    if body.get("generation") is not None:
        lines.append(f"Generation: {body['generation']}")
    if body.get("failureReason"):
        lines.append(f"Failure reason: {body['failureReason']}")
    if body.get("failureDetail"):
        lines.append(f"Failure detail: {_plain_text(body['failureDetail'])}")
    tables = body.get("tables") or []
    if tables:
        lines.append("Tables:")
        lines.extend(f"  {table.get('table')} ({table.get('source')})" for table in tables)
    else:
        lines.append("Tables: none")
    if body.get("noTableReason") == "dataFilesAtAssetRoot":
        count = body.get("rootDataFileCount")
        files = f"{count} data file(s)" if isinstance(count, int) and count > 0 else "Data files"
        lines.append(f"No data table: {files} sit directly at the asset root, and a file at the root never "
                     "forms a table. Put the data files in a sub-folder of the asset.")
    elif body.get("noTableReason") == "dataFilesSkipped":
        count = body.get("folderDataFileCount")
        files = f"{count} data file(s)" if isinstance(count, int) and count > 0 else "Data files"
        run = body.get("lastCatalogExecutionId")
        report = f" of execution {run}" if run else ""
        lines.append(f"No data table: {files} in the asset's folders were skipped by the last catalog run (for "
                     f"example an empty or unreadable file). The catalog report{report} lists each file and why.")
    elif body.get("noTableReason") == "noLiveFiles":
        lines.append("No data table: the asset has no live file outside .vams-catalog/ (for example every file is "
                     "archived). Unarchive the files, then reprocess the asset.")
    return "\n".join(lines)


def _format_schema(body: Dict[str, Any]) -> str:
    tables = body.get("tables") or []
    if not tables:
        return "No tables."
    blocks = []
    for table in tables:
        header = table.get("table", "")
        if table.get("source"):
            header += f" ({table['source']})"
        count = table.get("assetCount")
        if isinstance(count, int) and not isinstance(count, bool):
            # A logical table of the database schema: the readable assets that hold it (a query across assets).
            at_least = "at least " if table.get("assetCountTruncated") else ""
            header += f" (held by {at_least}{count} asset{'' if count == 1 else 's'})"
        rows = [[column.get("name", ""), column.get("type", "")] for column in table.get("columns") or []]
        blocks.append(f"{header}\n{_table_text(['column', 'type'], rows)}")
    if body.get("catalogedAssetCount") is not None:
        at_least = "at least " if body.get("catalogedAssetCountTruncated") else ""
        blocks.append(f"Cataloged assets: {at_least}{body['catalogedAssetCount']}")
    if body.get("logicalTablesTruncated"):
        blocks.append("More tables may exist: not every readable asset could be read in time.")
    return "\n\n".join(blocks)


# The reason an older API gave readable assets that do not hold the table at all.
NOT_A_HOLDER_REASON = "noSuchTable"
# Assets whose table reads files in place (inPlace or catalog): only extract tables join a query across assets.
IN_PLACE_REASON = "unsupportedSource"
IN_PLACE_HINT = "Tables that read files in place are not queried across assets: query them with --asset-id."


def _assets_line(body: Dict[str, Any]) -> Optional[str]:
    """For a database query over one table across assets: how many readable assets it reads, and how many it left
    out by reason (counts only, as the API gives them)."""
    included = body.get("assetsIncluded")
    if not isinstance(included, int) or isinstance(included, bool):
        return None
    # An older API counted readable assets that never held the table as noSuchTable: they were never left out,
    # so that reason is never shown (and never counted as a holder), in either path.
    excluded = {reason: count for reason, count in (body.get("assetsExcluded") or {}).items()
                if reason != NOT_A_HOLDER_REASON and isinstance(count, int) and not isinstance(count, bool)}
    parts = [f"{count} {reason}" for reason, count in sorted(excluded.items()) if count > 0]
    readable = body.get("assetsReadable")
    if not isinstance(readable, int) or isinstance(readable, bool):
        # An API before assetsReadable: the readable holders are the read ones plus those left out with the table.
        readable = included + sum(int(count) for count in excluded.values())
    line = f"Assets: {included} of {readable} read"
    line += f" (left out: {', '.join(parts)})" if parts else ""
    return line + (f"\n{IN_PLACE_HINT}" if excluded.get(IN_PLACE_REASON, 0) > 0 else "")


def _format_query_status(body: Dict[str, Any]) -> str:
    lines = [f"Query {body.get('queryId')}: {body.get('status')}"]
    assets = _assets_line(body)
    if assets:
        lines.append(assets)
    if body.get("dataScannedInBytes") is not None:
        lines.append(f"Data scanned: {body['dataScannedInBytes']} bytes")
    if body.get("code"):
        lines.append(f"Code: {body['code']}")
    if body.get("message"):
        lines.append(f"Message: {body['message']}")
    for warning in body.get("warnings") or []:
        lines.append(f"Warning: {warning}")
        if warning == DATA_CATALOG_BUCKETS_OVER_LIMIT_WARNING:
            lines.append("  The time range holds more buckets than the limit returns, so the last ones are cut. "
                         "Choose a wider --bucket or a shorter range.")
    return "\n".join(lines)


def _format_files(body: Dict[str, Any]) -> str:
    files = body.get("files") or []
    rows = [[_cell_text(f.get("databaseId")), _cell_text(f.get("assetId")), _cell_text(f.get("relativeFileKey")),
             _cell_text(f.get("versionId"))] for f in files]
    lines = [_table_text(["databaseId", "assetId", "relativeFileKey", "versionId"], rows) if files
             else "No files matched.", f"{len(files)} file(s)"]
    if body.get("NextToken"):
        lines.append(f"Next page: --starting-token {body['NextToken']}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Group and commands
# ---------------------------------------------------------------------------


def _api_client(ctx: click.Context) -> APIClient:
    """The APIClient for the profile this invocation resolved."""
    profile_manager = get_profile_manager_from_context(ctx)
    config = profile_manager.load_config()
    return APIClient(config["api_gateway_url"], profile_manager)


def _reports_errors(func):
    """Report an add-on refusal, an API error or a bad option as the command's error, in either output mode."""
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except (DataCatalogAPIError, APIError, click.BadParameter) as e:
            helpful = None
            if isinstance(e, (DataCatalogConcurrencyLimitError, DataCatalogBytesBudgetExceededError)) \
                    and e.retry_after_seconds is not None:
                helpful = f"Retry after {e.retry_after_seconds} seconds."
            elif isinstance(e, DataCatalogRos2ActiveJobLimitError):
                helpful = ("List the asset's jobs with `vamscli job list -d <database> -a <asset>` and wait for "
                           "one to end.")
            output_error(e, bool(kwargs.get("json_output")), helpful_message=helpful)
            raise click.ClickException(str(e))
    return wrapper


def _add_on_command(func):
    """The decorators every leaf command shares, below its own options: `--json-output`, the context,
    the setup and sign-in check, the feature guard and the error report."""
    wrapped = _reports_errors(func)
    wrapped = requires_feature(FEATURE_ASSET_DATA_CATALOG_ADDON, DATA_CATALOG_ADDON_DISABLED_MESSAGE)(wrapped)
    wrapped = requires_setup_and_auth(wrapped)
    wrapped = click.pass_context(wrapped)
    return click.option("--json-output", is_flag=True, help="Output raw JSON response")(wrapped)


# Listed in `vamscli --help` only for a profile whose feature switches carry the add-on's (AddonGroup);
# `vamscli data-catalog ...` still runs everywhere, and each command refuses on its own without the switch.
@click.group(name="data-catalog", cls=AddonGroup, feature_switch=FEATURE_ASSET_DATA_CATALOG_ADDON)
def data_catalog():
    """Asset Data Catalog add-on: catalog status and schemas, reprocessing, queries and results."""
    pass


@data_catalog.command(name="status")
@click.option("-d", "--database-id", required=True, help="Database ID")
@click.option("-a", "--asset-id", required=True, help="Asset ID")
@_add_on_command
def status(ctx: click.Context, database_id: str, asset_id: str, json_output: bool):
    """Show an asset's catalog status, generation, tables and any failure reason."""
    body = _api_client(ctx).get_asset_data_catalog_status(database_id, asset_id)
    output_result(body, json_output, cli_formatter=_format_status)


@data_catalog.command(name="schema")
@click.option("-d", "--database-id", required=True, help="Database ID")
@click.option("-a", "--asset-id", default=None,
              help="Asset ID. Without it, the combined schema of the database's cataloged assets is shown")
@_add_on_command
def schema(ctx: click.Context, database_id: str, asset_id: Optional[str], json_output: bool):
    """Show the tables and columns an asset, or a whole database, can be queried by."""
    api = _api_client(ctx)
    if asset_id:
        body = api.get_asset_data_catalog_schema(database_id, asset_id)
    else:
        body = api.get_database_data_catalog_schema(database_id)
    output_result(body, json_output, cli_formatter=_format_schema)


@data_catalog.command(name="reprocess")
@click.option("-d", "--database-id", required=True, help="Database ID")
@click.option("-a", "--asset-id", required=True, help="Asset ID")
@click.option("--file", "relative_file_key", default=None,
              help="Relative file key (for example /runs/a.csv) to reprocess alone; omitted: the whole asset")
@_add_on_command
def reprocess(ctx: click.Context, database_id: str, asset_id: str, relative_file_key: Optional[str],
              json_output: bool):
    """Queue a catalog rebuild for an asset, or for one of its files."""
    body = _api_client(ctx).reprocess_asset_data_catalog(database_id, asset_id, relative_file_key)

    def formatter(result: Dict[str, Any]) -> str:
        if result.get("status") == "alreadyQueued":
            return f"A reprocess is already queued for this asset (run {result.get('runId')})."
        return (f"Reprocess queued for asset {asset_id} (run {result.get('runId')}, "
                f"execution group {result.get('executionGroupId')}).")

    output_result(body, json_output, cli_formatter=formatter)


@data_catalog.group(name="query")
def query():
    """Start, follow, cancel and page catalog queries."""
    pass


def _finish_query(body: Dict[str, Any], json_output: bool) -> None:
    """Print a query's final body and exit 1 for a query that ended FAILED or CANCELLED."""
    output_result(body, json_output, cli_formatter=_format_query_status)
    if body.get("status") in ("FAILED", "CANCELLED"):
        sys.exit(1)


@query.command(name="start")
@click.option("-d", "--database-id", required=True, help="Database ID")
@click.option("-a", "--asset-id", default=None,
              help="Asset ID. Without it, the query reads the database's cataloged assets")
@click.option("--table", default=None,
              help="Table to query (see `data-catalog schema`). Without --asset-id, a table name other than "
                   "file_index reads that table across every readable asset that holds it")
@click.option("--select", default=None, help="Comma-separated column names, for example t,x")
@click.option("--where", "where", multiple=True,
              help="A filter clause <column> <op> <value>, op one of = != < <= > >=; repeat to combine with AND "
                   '(up to 20). Strings are quoted: --where \'name = "abc"\'')
@click.option("--mode", type=click.Choice(["rows", "aggregate", "files"]), default=None,
              help="Query mode; `files` lists matching asset files for `query resolve`")
@click.option("--limit", type=click.IntRange(1, MAX_QUERY_LIMIT), default=None, help="Most rows to return")
@click.option("--bucket", default=None,
              help="One row per time bucket: <column>:<width> for an integer time column (the width in the "
                   "column's own unit, for example log_time_ns:1000000000 for one second) or <column>:<unit> "
                   "(second, minute, hour or day) for a timestamp column. Needs --agg; --select names the series "
                   "columns")
@click.option("--agg", "aggregates", multiple=True,
              help="With --bucket: <function>:<column>, function one of count, countDistinct, sum, min, max, avg "
                   "(count:* counts rows). Repeat it; each result is named <function>_<column>")
@click.option("--json-input", default=None, help="The query as a JSON string or the path of a JSON file")
@click.option("--wait", is_flag=True, help="Poll until the query ends, then show its final status")
@click.option("--timeout", type=click.IntRange(1), default=DEFAULT_WAIT_TIMEOUT_SECONDS, show_default=True,
              help="Seconds --wait polls before it stops waiting; the query keeps running")
@_add_on_command
def start(ctx: click.Context, database_id: str, asset_id: Optional[str], table: Optional[str],
          select: Optional[str], where: Tuple[str, ...], mode: Optional[str], limit: Optional[int],
          bucket: Optional[str], aggregates: Tuple[str, ...], json_input: Optional[str], wait: bool, timeout: int,
          json_output: bool):
    """Start a catalog query on one asset, or on a database's cataloged assets.

    Give the query as --json-input (the query DSL) or build a simple one with --table, --select
    and --where. No command sends SQL. A query is billed for the data it scans.
    """
    shorthand = (table is not None or select is not None or bool(where) or mode is not None or limit is not None
                 or bucket is not None or bool(aggregates))
    if json_input is not None and shorthand:
        raise click.BadParameter(
            "Use either --json-input or --table with --select, --where, --mode, --limit, --bucket and --agg")
    if aggregates and bucket is None:
        raise click.BadParameter("--agg goes with --bucket; for other summaries use --json-input")
    if bucket is not None and mode not in (None, "aggregate"):
        raise click.BadParameter("--bucket makes an aggregate query; leave out --mode or give --mode aggregate")
    if json_input is not None:
        document = parse_json_input(json_input)
    elif table is not None and bucket is not None:
        document = build_bucket_query(table, bucket, list(aggregates), select, list(where), limit)
    elif table is not None:
        document = build_shorthand_query(table, select, list(where), mode, limit)
    else:
        raise click.BadParameter("Give the query with --json-input or --table")

    api = _api_client(ctx)
    if asset_id:
        started = api.query_asset_data_catalog(database_id, asset_id, document)
    else:
        started = api.query_database_data_catalog(database_id, document)
    if not wait:
        output_result(started, json_output, cli_formatter=_format_query_status)
        output_info(f"Follow it with `vamscli data-catalog query status {started.get('queryId')}`.", json_output)
        return

    final, timed_out = _wait_for_query(api, started["queryId"], timeout)
    warnings = _merge_warnings(started.get("warnings"), final.get("warnings"))
    if warnings:
        final = {**final, "warnings": warnings}
    # A query across assets: the job's reads carry its asset counts; a start answer that has them is kept too.
    for key in ("assetsIncluded", "assetsReadable", "assetsExcluded"):
        if key in started and key not in final:
            final = {**final, key: started[key]}
    if timed_out:
        output_result(final, json_output, cli_formatter=_format_query_status)
        output_info(f"Query {started['queryId']} is still running; check it with "
                    f"`vamscli data-catalog query status {started['queryId']}`.", json_output)
        sys.exit(1)
    _finish_query(final, json_output)


@query.command(name="status")
@click.argument("query_id")
@_add_on_command
def query_status(ctx: click.Context, query_id: str, json_output: bool):
    """Show a query's status. Exits 1 for a FAILED or CANCELLED query."""
    _finish_query(_api_client(ctx).get_data_catalog_query(query_id), json_output)


@query.command(name="cancel")
@click.argument("query_id")
@_add_on_command
def query_cancel(ctx: click.Context, query_id: str, json_output: bool):
    """Cancel a running query."""
    body = _api_client(ctx).cancel_data_catalog_query(query_id)
    output_result(body, json_output,
                  cli_formatter=lambda r: f"Query {r.get('queryId', query_id)}: {r.get('status')}")


@query.command(name="results")
@click.argument("query_id")
@click.option("--starting-token", default=None, help="NextToken of the previous page")
@click.option("--page-size", type=click.IntRange(1, MAX_PAGE_SIZE), default=None, help="Rows per page (1-1000)")
@_add_on_command
def query_results(ctx: click.Context, query_id: str, starting_token: Optional[str], page_size: Optional[int],
                  json_output: bool):
    """Show one page of a succeeded query's rows."""
    body = _api_client(ctx).get_data_catalog_query_results(query_id, starting_token, page_size)
    output_result(body, json_output, cli_formatter=_format_results_table)


@query.command(name="resolve")
@click.argument("query_id")
@click.option("--starting-token", default=None, help="NextToken of the previous page")
@click.option("--page-size", type=click.IntRange(1, MAX_PAGE_SIZE), default=None, help="Files per page (1-1000)")
@_add_on_command
def query_resolve(ctx: click.Context, query_id: str, starting_token: Optional[str], page_size: Optional[int],
                  json_output: bool):
    """List the asset files a `--mode files` query matched, one page at a time."""
    body = _api_client(ctx).resolve_data_catalog_query_files(query_id, starting_token, page_size)
    output_result(body, json_output, cli_formatter=_format_files)


# ---------------------------------------------------------------------------
# ROS 2 jobs
# ---------------------------------------------------------------------------

ROS2_PROMOTE_MAX_CALLS = 10000
# The states of a ROS 2 job report that end in exit 1 (a capped job kept its outputs: exit 0).
ROS2_FAILED_STATES = ("failed", "cancelled")


def _ros2_command(func):
    """`_add_on_command` with the ROS 2 job switch: the routes exist only while a ROS 2 compute sub-switch is on."""
    wrapped = _reports_errors(func)
    wrapped = requires_feature(FEATURE_ASSET_DATA_CATALOG_ROS2_JOBS, DATA_CATALOG_ROS2_JOBS_DISABLED_MESSAGE)(wrapped)
    wrapped = requires_feature(FEATURE_ASSET_DATA_CATALOG_ADDON, DATA_CATALOG_ADDON_DISABLED_MESSAGE)(wrapped)
    wrapped = requires_setup_and_auth(wrapped)
    wrapped = click.pass_context(wrapped)
    return click.option("--json-output", is_flag=True, help="Output raw JSON response")(wrapped)


def _format_job(job: Dict[str, Any]) -> str:
    lines = [f"Job {job.get('jobId')}: {job.get('kind')} on {job.get('relativeFileKey')} "
             f"(version {job.get('versionId')})",
             f"  State: {job.get('state')}" + (f" ({job['reason']})" if job.get("reason") else ""),
             f"  Started by {job.get('createdBy')} at {job.get('createdAt')}; updated {job.get('updatedAt')}"]
    if job.get("outputCount") is not None:
        lines.append(f"  Outputs: {job['outputCount']} file(s), {job.get('outputBytes', 0)} bytes")
    if job.get("stats"):
        lines.append("  Stats: " + json.dumps(job["stats"], sort_keys=True))
    for output in job.get("outputs") or []:
        lines.append(f"    {output.get('key')}  {output.get('bytes')} bytes")
    if job.get("outputsNextStart") is not None:
        lines.append(f"  More outputs: --outputs-start {job['outputsNextStart']}")
    for promotion in job.get("promotions") or []:
        lines.append(f"  Promoted to {promotion.get('destinationFolder')} by {promotion.get('by')}")
    return "\n".join(lines)


def _end_with_job_state(job: Dict[str, Any], json_output: bool) -> None:
    """Show the job report; exit 1 when it ended failed or cancelled (a capped job kept its outputs: exit 0)."""
    output_result(job, json_output, cli_formatter=_format_job)
    if job.get("state") in ROS2_FAILED_STATES:
        sys.exit(1)


@data_catalog.group(name="job")
def catalog_job():
    """Asset Data Catalog actions on a ROS 2 job: its outputs and their promotion into the asset.

    Start, list, read and cancel ROS 2 jobs with `vamscli job` and the kinds addon.assetDataCatalog.ros2.camera,
    .pointCloud and .conversion, for example:

        vamscli job create --kind addon.assetDataCatalog.ros2.camera --param databaseId=my-db \\
            --param assetId=my-asset --param relativeFileKey=/recordings/run_0.mcap

    A job writes only under the asset's .vams-catalog/ros2/<jobId>/ folder; `promote` copies its outputs into the
    asset as ordinary files. Shown while a ROS 2 compute sub-switch is on in the deployment.
    """
    pass


@catalog_job.command(name="outputs")
@click.option("-d", "--database-id", required=True, help="Database ID")
@click.option("-a", "--asset-id", required=True, help="Asset ID")
@click.argument("job_id")
@click.option("--outputs-start", type=click.IntRange(0), default=None, help="First output of the page")
@click.option("--outputs-page-size", type=click.IntRange(1, 1000), default=None, help="Outputs per page (1-1000)")
@_ros2_command
def catalog_job_outputs(ctx: click.Context, database_id: str, asset_id: str, job_id: str,
                        outputs_start: Optional[int], outputs_page_size: Optional[int], json_output: bool):
    """Show a ROS 2 job's report and a page of its outputs. Exits 1 for a failed or cancelled job.

    Only the job's creator, or a user who may update the asset, reads it.
    """
    body = _api_client(ctx).get_data_catalog_job_outputs(database_id, asset_id, job_id, outputs_start,
                                                         outputs_page_size)
    _end_with_job_state(body, json_output)


@catalog_job.command(name="promote")
@click.option("-d", "--database-id", required=True, help="Database ID")
@click.option("-a", "--asset-id", required=True, help="Asset ID")
@click.argument("job_id")
@click.option("--destination-folder", default=None,
              help="A folder of the asset, for example /recordings/run_0-images/ (default: a folder beside the bag)")
@click.option("--key", "keys", multiple=True, help="Promote only this output (as `outputs` lists it; repeatable)")
@_ros2_command
def catalog_job_promote(ctx: click.Context, database_id: str, asset_id: str, job_id: str, destination_folder: Optional[str],
                 keys: Tuple[str, ...], json_output: bool):
    """Copy a succeeded or capped job's outputs into a folder of the asset as ordinary files.

    The API copies up to 200 files a call; this command repeats the call until every output is copied and
    reports the total. Exits 1 when any output was skipped.
    """
    api = _api_client(ctx)
    body: Dict[str, Any] = {}
    if destination_folder:
        body["destinationFolder"] = destination_folder
    if keys:
        body["keys"] = list(keys)
    copied: List[str] = []
    skipped: List[Dict[str, Any]] = []
    start: Optional[int] = None
    answer: Dict[str, Any] = {}
    for _ in range(ROS2_PROMOTE_MAX_CALLS):
        answer = api.promote_data_catalog_job(database_id, asset_id, job_id, body, start)
        copied.extend(answer.get("copied") or [])
        skipped.extend(answer.get("skipped") or [])
        # Later calls continue into the folder the first call chose (the default one included).
        body["destinationFolder"] = answer.get("destinationFolder") or body.get("destinationFolder")
        start = answer.get("nextStart")
        if start is None:
            break
    result = {"jobId": job_id, "destinationFolder": answer.get("destinationFolder"), "copied": copied,
              "skipped": skipped, "total": answer.get("total")}

    def formatter(r: Dict[str, Any]) -> str:
        lines = [f"Copied {len(r['copied'])} of {r.get('total')} output(s) into {r.get('destinationFolder')}."]
        for entry in r["skipped"]:
            lines.append(f"  Skipped {entry.get('key')}: {entry.get('reason')}")
        return "\n".join(lines)

    output_result(result, json_output, cli_formatter=formatter)
    if skipped:
        sys.exit(1)

