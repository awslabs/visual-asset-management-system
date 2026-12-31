# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Asset Data Catalog add-on commands for VamsCLI.

``vamscli data-catalog`` shows an asset's catalog status and schemas, reprocesses an asset, and starts,
follows, cancels and pages queries and resolves their files. A query is a JSON document (the query DSL):
no command sends SQL. ``--where`` is a shorthand that compiles to that DSL here.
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
    DATA_CATALOG_ADDON_DISABLED_MESSAGE, DATA_CATALOG_IDENT_PATTERN, DATA_CATALOG_MAX_PAGE_SIZE,
    DATA_CATALOG_MAX_QUERY_LIMIT, DATA_CATALOG_MAX_SELECT_COLUMNS, DATA_CATALOG_MAX_WHERE_ARGS,
    DATA_CATALOG_TABLE_PATTERN, FEATURE_ASSET_DATA_CATALOG_ADDON,
    DATA_CATALOG_ROS2_JOBS_DISABLED_MESSAGE, DATA_CATALOG_ROS2_JOB_KINDS, DATA_CATALOG_ROS2_TERMINAL_STATES,
    FEATURE_ASSET_DATA_CATALOG_ROS2_JOBS,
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
        rows = [[column.get("name", ""), column.get("type", "")] for column in table.get("columns") or []]
        blocks.append(f"{header}\n{_table_text(['column', 'type'], rows)}")
    if body.get("catalogedAssetCount") is not None:
        at_least = "at least " if body.get("catalogedAssetCountTruncated") else ""
        blocks.append(f"Cataloged assets: {at_least}{body['catalogedAssetCount']}")
    return "\n\n".join(blocks)


def _format_query_status(body: Dict[str, Any]) -> str:
    lines = [f"Query {body.get('queryId')}: {body.get('status')}"]
    if body.get("dataScannedInBytes") is not None:
        lines.append(f"Data scanned: {body['dataScannedInBytes']} bytes")
    if body.get("code"):
        lines.append(f"Code: {body['code']}")
    if body.get("message"):
        lines.append(f"Message: {body['message']}")
    for warning in body.get("warnings") or []:
        lines.append(f"Warning: {warning}")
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
                helpful = "List the asset's jobs with `vamscli data-catalog ros2 list` and wait for one to end."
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
@click.option("--table", default=None, help="Table to query (see `data-catalog schema`)")
@click.option("--select", default=None, help="Comma-separated column names, for example t,x")
@click.option("--where", "where", multiple=True,
              help="A filter clause <column> <op> <value>, op one of = != < <= > >=; repeat to combine with AND "
                   '(up to 20). Strings are quoted: --where \'name = "abc"\'')
@click.option("--mode", type=click.Choice(["rows", "aggregate", "files"]), default=None,
              help="Query mode; `files` lists matching asset files for `query resolve`")
@click.option("--limit", type=click.IntRange(1, MAX_QUERY_LIMIT), default=None, help="Most rows to return")
@click.option("--json-input", default=None, help="The query as a JSON string or the path of a JSON file")
@click.option("--wait", is_flag=True, help="Poll until the query ends, then show its final status")
@click.option("--timeout", type=click.IntRange(1), default=DEFAULT_WAIT_TIMEOUT_SECONDS, show_default=True,
              help="Seconds --wait polls before it stops waiting; the query keeps running")
@_add_on_command
def start(ctx: click.Context, database_id: str, asset_id: Optional[str], table: Optional[str],
          select: Optional[str], where: Tuple[str, ...], mode: Optional[str], limit: Optional[int],
          json_input: Optional[str], wait: bool, timeout: int, json_output: bool):
    """Start a catalog query on one asset, or on a database's cataloged assets.

    Give the query as --json-input (the query DSL) or build a simple one with --table, --select
    and --where. No command sends SQL. A query is billed for the data it scans.
    """
    shorthand = table is not None or select is not None or bool(where) or mode is not None or limit is not None
    if json_input is not None and shorthand:
        raise click.BadParameter("Use either --json-input or --table with --select, --where, --mode and --limit")
    if json_input is not None:
        document = parse_json_input(json_input)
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

ROS2_DEFAULT_WAIT_TIMEOUT_SECONDS = 3600
ROS2_POLL_MAX_DELAY_SECONDS = 30
ROS2_PROMOTE_MAX_CALLS = 10000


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


def _format_jobs(body: Dict[str, Any]) -> str:
    jobs = body.get("jobs") or []
    if not jobs:
        return "No ROS 2 jobs for this asset."
    rows = [[j.get("jobId", ""), j.get("kind", ""), j.get("state", ""), j.get("reason") or "",
             j.get("relativeFileKey", ""), j.get("createdAt", "")] for j in jobs]
    text = _table_text(["Job", "Kind", "State", "Reason", "Bag", "Started"], rows)
    if body.get("truncated"):
        text += "\nOnly the newest jobs are listed."
    return text


def _ros2_poll_delays() -> Iterator[int]:
    delay = 2
    while True:
        yield delay
        delay = min(delay * 2, ROS2_POLL_MAX_DELAY_SECONDS)


def _wait_for_job(api: Any, database_id: str, asset_id: str, job_id: str, timeout_seconds: int,
                  sleep: Optional[Callable[[float], None]] = None,
                  clock: Optional[Callable[[], float]] = None) -> Tuple[Dict[str, Any], bool]:
    """Poll a job until it ends or `timeout_seconds` pass: `(last body, timed_out)`."""
    sleep = sleep or time.sleep
    clock = clock or time.monotonic
    deadline = clock() + timeout_seconds
    delays = _ros2_poll_delays()
    while True:
        body = api.get_data_catalog_ros2_job(database_id, asset_id, job_id)
        if body.get("state") in DATA_CATALOG_ROS2_TERMINAL_STATES:
            return body, False
        remaining = deadline - clock()
        if remaining <= 0:
            return body, True
        sleep(min(next(delays), remaining))


def _parse_caps(values: Tuple[str, ...]) -> Dict[str, int]:
    caps: Dict[str, int] = {}
    for value in values:
        name, sep, number = value.partition("=")
        if not sep or not name.strip() or not number.strip().isdigit() or int(number) < 1:
            raise click.BadParameter(f"--cap must be NAME=WHOLE_NUMBER (at least 1), got {value!r}", param_hint="--cap")
        caps[name.strip()] = int(number)
    return caps


def _end_with_job_state(job: Dict[str, Any], json_output: bool) -> None:
    """Show the job; exit 1 when it ended failed or cancelled (a capped job kept its outputs: exit 0)."""
    output_result(job, json_output, cli_formatter=_format_job)
    if job.get("state") in ("failed", "cancelled"):
        sys.exit(1)


@data_catalog.group(name="ros2")
def ros2():
    """ROS 2 jobs on an asset's bags: camera topics to images, point clouds, conversion, split and merge.

    A job runs on the add-on's isolated batch compute and writes only under the asset's .vams-catalog/ros2/<jobId>/
    folder; `promote` copies its outputs into the asset as ordinary files. Shown while a ROS 2 compute
    sub-switch is on in the deployment.
    """
    pass


@ros2.command(name="start")
@click.option("-d", "--database-id", required=True, help="Database ID")
@click.option("-a", "--asset-id", required=True, help="Asset ID")
@click.option("--kind", type=click.Choice(list(DATA_CATALOG_ROS2_JOB_KINDS)), default=None,
              help="camera (camera topics to images), pointCloud (PointCloud2 to LAS) or conversion")
@click.option("--file", "relative_file_key", default=None,
              help="The bag's path in the asset, for example /recordings/run_0.mcap (.mcap, .db3, .db3.zstd)")
@click.option("--version-id", default=None, help="The bag's S3 version (default: its current version)")
@click.option("--topic", "topics", multiple=True, help="A topic to process (repeatable; default every topic)")
@click.option("--operation", type=click.Choice(["convert", "split", "merge"]), default=None,
              help="conversion only: convert to MCAP, split a selection, or merge bags")
@click.option("--merge-with", "merge_with", multiple=True,
              help="conversion merge only: another bag of the same asset (repeatable, 1 to 15)")
@click.option("--start-ns", type=click.IntRange(0), default=None, help="split only: first log time (ns)")
@click.option("--end-ns", type=click.IntRange(0), default=None, help="split only: end log time (ns, exclusive)")
@click.option("--segment-seconds", type=click.IntRange(1, 86400), default=None,
              help="split only: one file per window of this many seconds")
@click.option("--interval-seconds", type=click.IntRange(0, 3600), default=None,
              help="pointCloud only: one cloud per interval (0: one per message)")
@click.option("--cap", "caps", multiple=True,
              help="Lower one of the deployment's caps for this job, NAME=NUMBER (for example maxFramesPerRun=500)")
@click.option("--json-input", default=None, help="The whole request as a JSON string or the path of a JSON file")
@click.option("--wait", is_flag=True, help="Poll until the job ends, then show it")
@click.option("--timeout", type=click.IntRange(1), default=ROS2_DEFAULT_WAIT_TIMEOUT_SECONDS, show_default=True,
              help="Seconds --wait polls before it gives up (the job keeps running)")
@_ros2_command
def ros2_start(ctx: click.Context, database_id: str, asset_id: str, kind: Optional[str],
               relative_file_key: Optional[str], version_id: Optional[str], topics: Tuple[str, ...],
               operation: Optional[str], merge_with: Tuple[str, ...], start_ns: Optional[int], end_ns: Optional[int],
               segment_seconds: Optional[int], interval_seconds: Optional[int], caps: Tuple[str, ...],
               json_input: Optional[str], wait: bool, timeout: int, json_output: bool):
    """Start a ROS 2 job on one bag of an asset. The job is billed for the compute it uses."""
    if json_input is not None:
        if kind or relative_file_key or topics or operation or merge_with or caps or version_id \
                or start_ns is not None or end_ns is not None or segment_seconds is not None \
                or interval_seconds is not None:
            raise click.BadParameter("--json-input cannot be combined with the other request options",
                                     param_hint="--json-input")
        body = parse_json_input(json_input)
    else:
        if not kind or not relative_file_key:
            raise click.BadParameter("--kind and --file are required (or give the request with --json-input)",
                                     param_hint="--kind")
        body = {"kind": kind, "relativeFileKey": relative_file_key}
        if version_id:
            body["versionId"] = version_id
        if caps:
            body["caps"] = _parse_caps(caps)
        params: Dict[str, Any] = {}
        if topics:
            params["topics"] = list(topics)
        if kind == "pointCloud" and interval_seconds is not None:
            params["intervalSeconds"] = interval_seconds
        if kind == "conversion":
            if not operation:
                raise click.BadParameter("a conversion needs --operation", param_hint="--operation")
            params["operation"] = operation
            if start_ns is not None:
                params["startNs"] = start_ns
            if end_ns is not None:
                params["endNs"] = end_ns
            if segment_seconds is not None:
                params["segmentSeconds"] = segment_seconds
            if merge_with:
                params["mergeWith"] = [{"relativeFileKey": path} for path in merge_with]
        elif operation or merge_with or start_ns is not None or end_ns is not None or segment_seconds is not None:
            raise click.BadParameter("--operation, --merge-with, --start-ns, --end-ns and --segment-seconds are for "
                                     "--kind conversion", param_hint="--operation")
        if kind != "pointCloud" and interval_seconds is not None:
            raise click.BadParameter("--interval-seconds is for --kind pointCloud", param_hint="--interval-seconds")
        if params:
            body["params"] = params
    api = _api_client(ctx)
    job = api.start_data_catalog_ros2_job(database_id, asset_id, body)
    if not wait:
        output_result(job, json_output, cli_formatter=_format_job)
        return
    final, timed_out = _wait_for_job(api, database_id, asset_id, job["jobId"], timeout)
    if timed_out:
        output_result(final, json_output, cli_formatter=_format_job)
        output_info(f"Job {job['jobId']} is still {final.get('state')}; check it with "
                    f"`vamscli data-catalog ros2 status -d {database_id} -a {asset_id} {job['jobId']}`.", json_output)
        sys.exit(1)
    _end_with_job_state(final, json_output)


@ros2.command(name="list")
@click.option("-d", "--database-id", required=True, help="Database ID")
@click.option("-a", "--asset-id", required=True, help="Asset ID")
@_ros2_command
def ros2_list(ctx: click.Context, database_id: str, asset_id: str, json_output: bool):
    """List an asset's ROS 2 jobs, newest first."""
    output_result(_api_client(ctx).list_data_catalog_ros2_jobs(database_id, asset_id), json_output,
                  cli_formatter=_format_jobs)


@ros2.command(name="status")
@click.option("-d", "--database-id", required=True, help="Database ID")
@click.option("-a", "--asset-id", required=True, help="Asset ID")
@click.argument("job_id")
@click.option("--outputs-start", type=click.IntRange(0), default=None, help="First output of the page")
@click.option("--outputs-page-size", type=click.IntRange(1, 1000), default=None, help="Outputs per page (1-1000)")
@click.option("--wait", is_flag=True, help="Poll until the job ends")
@click.option("--timeout", type=click.IntRange(1), default=ROS2_DEFAULT_WAIT_TIMEOUT_SECONDS, show_default=True,
              help="Seconds --wait polls before it gives up")
@_ros2_command
def ros2_status(ctx: click.Context, database_id: str, asset_id: str, job_id: str, outputs_start: Optional[int],
                outputs_page_size: Optional[int], wait: bool, timeout: int, json_output: bool):
    """Show a ROS 2 job, its report and a page of its outputs. Exits 1 for a failed or cancelled job."""
    api = _api_client(ctx)
    if wait:
        final, timed_out = _wait_for_job(api, database_id, asset_id, job_id, timeout)
        if timed_out:
            output_result(final, json_output, cli_formatter=_format_job)
            output_info(f"Job {job_id} is still {final.get('state')}.", json_output)
            sys.exit(1)
    body = api.get_data_catalog_ros2_job(database_id, asset_id, job_id, outputs_start, outputs_page_size)
    _end_with_job_state(body, json_output)


@ros2.command(name="cancel")
@click.option("-d", "--database-id", required=True, help="Database ID")
@click.option("-a", "--asset-id", required=True, help="Asset ID")
@click.argument("job_id")
@_ros2_command
def ros2_cancel(ctx: click.Context, database_id: str, asset_id: str, job_id: str, json_output: bool):
    """Cancel an active ROS 2 job. What it wrote stays in its output folder and cannot be promoted."""
    body = _api_client(ctx).cancel_data_catalog_ros2_job(database_id, asset_id, job_id)
    output_result(body, json_output, cli_formatter=lambda r: f"Job {r.get('jobId', job_id)}: {r.get('state')}")


@ros2.command(name="promote")
@click.option("-d", "--database-id", required=True, help="Database ID")
@click.option("-a", "--asset-id", required=True, help="Asset ID")
@click.argument("job_id")
@click.option("--destination-folder", default=None,
              help="A folder of the asset, for example /recordings/run_0-images/ (default: a folder beside the bag)")
@click.option("--key", "keys", multiple=True, help="Promote only this output (as `status` lists it; repeatable)")
@_ros2_command
def ros2_promote(ctx: click.Context, database_id: str, asset_id: str, job_id: str, destination_folder: Optional[str],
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
        answer = api.promote_data_catalog_ros2_job(database_id, asset_id, job_id, body, start)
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

