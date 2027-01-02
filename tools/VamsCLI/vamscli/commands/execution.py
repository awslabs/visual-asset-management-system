"""Workflow execution operations for VamsCLI.

Execution-keyed operations that span the whole workflow-execution lifecycle (executions may span
files across multiple assets, so these are keyed on the executionId, not an asset):

    execution list          global, permission-filtered list with filters + pagination
    execution details       full detail / traceability view (no subcommand)
    execution details metadata   one metadata collection of the detail view, a page at a time
    execution details files      one file collection (input / output) of the detail view, a page at a time
    execution details results    the concatenated result text of the run, a page at a time
    execution logs          truncated stored log, or full live CloudWatch search
    execution abort         abort one execution, or an entire group via --group-id
    execution rerun         reconstruct + relaunch from stored records
    execution permanent-delete   remove the execution's DynamoDB rows only (admin, guarded)
"""

import sys
from typing import Dict, Any, Optional

import click

from ..constants import (
    EXECUTION_DETAIL_METADATA_COLLECTIONS, EXECUTION_DETAIL_FILE_COLLECTIONS,
    EXECUTION_LIST_INCLUDE_SYSTEM_PARAM, MAX_EXECUTION_AUTO_PAGINATE_PAGES,
    MAX_EXECUTION_DETAIL_METADATA_PAGE_SIZE, MAX_GLOBAL_EXECUTION_PAGE_SIZE,
)
from ..utils.decorators import requires_setup_and_auth, get_profile_manager_from_context
from ..utils.api_client import APIClient
from ..utils.asset_paths import AssetPathResolver
from ..utils.json_output import output_status, output_result, output_error, output_warning
from ..utils.system_records import system_runs_hidden_hint
from ..utils.exceptions import (
    BusinessLogicError, ExecutionNotFoundError, ExecutionInProgressError, InvalidExecutionDataError,
)


def _resumable(error: BusinessLogicError, token: Optional[str], **fields: Any) -> BusinessLogicError:
    """``error`` carrying, in its own ``json_fields``, the token that re-reads the page that failed
    (``startingToken``, absent when it was the first page) and ``fields`` describing what was kept."""
    existing = getattr(error, 'json_fields', None)
    error.json_fields = {**(existing if isinstance(existing, dict) else {}), **fields,
                         **({'startingToken': token} if token else {})}
    return error


def _api(ctx: click.Context) -> APIClient:
    profile_manager = get_profile_manager_from_context(ctx)
    config = profile_manager.load_config()
    return APIClient(config['api_gateway_url'], profile_manager)


def _message(result: Dict[str, Any]) -> Any:
    return result.get('message', result) if isinstance(result, dict) else result


def _warnings(result: Dict[str, Any]) -> Any:
    """The top-level `warnings` array a save/abort returns as a sibling of `message`."""
    return result.get('warnings') if isinstance(result, dict) else None


def _not_abortable(result: Dict[str, Any]) -> Any:
    """The top-level `notAbortable` array an abort returns as a sibling of `message`: the registered
    sub-processes of a type VAMS cannot stop, each {resourceType, label, stageName, locator}."""
    return result.get('notAbortable') if isinstance(result, dict) else None


def _message_siblings(result: Dict[str, Any]) -> Dict[str, Any]:
    """Every non-empty top-level key a handler returns BESIDE `message` (`warnings`, `notAbortable`,
    ...). The envelope is the handler's only copy of these, so unwrapping must carry them all; a
    field added upstream reaches `--json-output` without a CLI change."""
    if not isinstance(result, dict):
        return {}
    return {key: value for key, value in result.items()
            if key != 'message' and value not in (None, "", [], {})}


def _payload_with_warnings(result: Dict[str, Any]) -> Any:
    """Unwrap the `message` envelope, carrying every top-level sibling of `message` (`warnings`,
    `notAbortable`, and any later addition) into the payload. Siblings override a same-named key
    inside `message`, since the envelope is the handler's authoritative copy."""
    message = _message(result)
    siblings = _message_siblings(result)
    if not siblings:
        return message
    if isinstance(message, dict):
        payload = dict(message)
    else:
        payload = {'message': message}
    payload.update(siblings)
    return payload


def _left_running_line(not_abortable: Any) -> str:
    """One human-readable line naming what an abort left running because VAMS cannot stop its type:
    'Left running (VAMS cannot stop these sub-process types): Mock Slurm job (slurmJob, in MockTrain); ...'.
    A group abort's entries carry the member `executionId`, which prefixes each name the way the
    group's warnings are prefixed: 'e1: Mock Slurm job (slurmJob, in MockTrain)'."""
    named = []
    for entry in not_abortable or []:
        entry = entry if isinstance(entry, dict) else {}
        name = entry.get('label') or entry.get('locator') or entry.get('resourceType') or '?'
        stage = f", in {entry['stageName']}" if entry.get('stageName') else ""
        member = f"{entry['executionId']}: " if entry.get('executionId') else ""
        named.append(f"{member}{name} ({entry.get('resourceType', '?')}{stage})")
    return "Left running (VAMS cannot stop these sub-process types): " + "; ".join(named)


@click.group()
def execution():
    """Workflow execution operations (list, details, logs, abort, rerun, delete)."""
    pass


class DetailsGroup(click.Group):
    """The `execution details` group: `details <id>` runs the whole-view callback (unchanged), while
    `details metadata|files|results <id>` dispatches a subcommand.

    The group carries NO positional argument, because a group positional shadows the subcommand name
    (Click binds the first token to the positional, then looks for a subcommand named like the id). So
    when the first bare token is NOT a known subcommand it is the whole-view EXECUTION_ID: it is pulled
    out here, the rest is parsed as the group's options, and `invoke_without_command=True` runs the
    callback with the id stashed on the context. Execution ids are GUIDs, so one can never collide with
    the literal subcommand names metadata/files/results."""

    def parse_args(self, ctx, args):
        first = next((a for a in args if not a.startswith('-')), None)
        if first is not None and first not in self.commands:
            remaining = list(args)
            remaining.remove(first)
            ctx._details_execution_id = first
            return super().parse_args(ctx, remaining)
        ctx._details_execution_id = None
        return super().parse_args(ctx, args)

    def collect_usage_pieces(self, ctx):
        # The id is pulled out in parse_args rather than declared, so Click cannot list it itself.
        return ['[OPTIONS]', 'EXECUTION_ID | COMMAND EXECUTION_ID [ARGS]...']


@execution.command('list')
@click.option('-w', '--workflow-id', help='Filter by workflow ID')
@click.option('--workflow-database-id', help='Filter by workflow database ID')
@click.option('--status', help='Filter by execution status (e.g. QUEUED, RUNNING, SUCCEEDED, FAILED, SKIPPED)')
@click.option('--exclude-status',
              help='Exclude executions of these statuses, one or comma-separated (e.g. SKIPPED); applied by '
                   'the service before the page is cut')
@click.option('--trigger-type',
              help='Filter by trigger type (Manual / File-Upload / System-Reindex); a system trigger value '
                   'such as System-Reindex shows its system runs')
@click.option('--group-id', help='Filter by executionGroupId')
@click.option('--triggered-by', help='Filter by the user ID that triggered the execution')
@click.option('--include-system/--no-include-system', 'include_system', default=None,
              help='Include runs of system workflows, which are hidden by default. Filtering to one '
                   'system workflow (-w and --workflow-database-id) shows its runs unless '
                   '--no-include-system is given.')
@click.option('--filter-start-date',
              help='Only executions started on/after this UTC date-time, as '
                   'YYYY-MM-DDTHH:MM:SSZ (default: 90 days ago). The list shows recent '
                   'executions by default.')
@click.option('--filter-end-date',
              help='Only executions started on/before this UTC date-time, as '
                   'YYYY-MM-DDTHH:MM:SSZ (optional upper bound).')
@click.option('--page-size', type=int,
              help=f'Number of items per page (max {MAX_GLOBAL_EXECUTION_PAGE_SIZE})')
@click.option('--max-items', type=int, help='Maximum total items to fetch (only with --auto-paginate)')
@click.option('--starting-token', help='Token for pagination (manual pagination)')
@click.option('--auto-paginate', is_flag=True, help='Automatically fetch all items')
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
def list_executions(ctx: click.Context, workflow_id: Optional[str], workflow_database_id: Optional[str],
                    status: Optional[str], exclude_status: Optional[str], trigger_type: Optional[str],
                    group_id: Optional[str], triggered_by: Optional[str], include_system: Optional[bool],
                    filter_start_date: Optional[str],
                    filter_end_date: Optional[str], page_size: Optional[int], max_items: Optional[int],
                    starting_token: Optional[str], auto_paginate: bool, json_output: bool):
    """List workflow executions globally (permission-filtered), with optional filters.

    Only executions whose workflow you can read are listed, and then only when you can read every
    asset the run read and the asset it wrote to. By default only recent executions (started within
    the last 90 days) are listed; use --filter-start-date / --filter-end-date to query an explicit
    date range. Runs of system workflows are hidden unless --include-system is given (or the list
    is filtered to one system workflow).

    A page shorter than --page-size is a stated bound rather than an absence of matches: the reason
    is reported under Warnings, and a NextToken continues from where the page stopped.

    Examples:
        vamscli execution list
        vamscli execution list -w my-workflow --status RUNNING
        vamscli execution list --exclude-status SKIPPED
        vamscli execution list --filter-start-date 2026-01-01T00:00:00Z --filter-end-date 2026-02-01T00:00:00Z
        vamscli execution list --group-id grp-123 --auto-paginate
        vamscli execution list --include-system
    """
    # Setup/auth already validated by decorator
    api_client = _api(ctx)

    if auto_paginate and starting_token:
        raise click.ClickException(
            "Cannot use --auto-paginate with --starting-token.")
    if max_items and not auto_paginate:
        output_warning("--max-items only applies with --auto-paginate. Ignoring.", json_output)
        max_items = None
    if page_size and page_size > MAX_GLOBAL_EXECUTION_PAGE_SIZE:
        output_warning(
            f"--page-size above {MAX_GLOBAL_EXECUTION_PAGE_SIZE} is clamped by the service. "
            f"Using {MAX_GLOBAL_EXECUTION_PAGE_SIZE}.", json_output)
        page_size = MAX_GLOBAL_EXECUTION_PAGE_SIZE

    def _base_params() -> Dict[str, Any]:
        params: Dict[str, Any] = {}
        if workflow_id:
            params['workflowId'] = workflow_id
        if workflow_database_id:
            params['workflowDatabaseId'] = workflow_database_id
        if status:
            params['status'] = status
        if exclude_status:
            params['excludeStatus'] = exclude_status
        if trigger_type:
            params['triggerType'] = trigger_type
        if group_id:
            params['groupId'] = group_id
        if triggered_by:
            params['triggeredByUserId'] = triggered_by
        # Sent only when given, so the service's default (hidden, or shown for one system
        # workflow) applies otherwise.
        if include_system is not None:
            params[EXECUTION_LIST_INCLUDE_SYSTEM_PARAM] = 'true' if include_system else 'false'
        if filter_start_date:
            params['filterStartDate'] = filter_start_date
        if filter_end_date:
            params['filterEndDate'] = filter_end_date
        if page_size:
            params['pageSize'] = page_size
        return params

    def _fmt(data: Dict[str, Any]) -> str:
        def _rendered(lines) -> str:
            # The date window the service actually applied — the caller's --filter-start-date, or
            # the 90-day default it substitutes. Shown in text mode too, since an execution older
            # than the window is absent by design and a listing that never names the bound reads
            # as the complete history.
            start = data.get('filterStartDate')
            if start:
                end = data.get('filterEndDate')
                lines.append(f"\nStart date filter applied: {start}"
                             + (f" (through {end})" if end else ""))
            # System runs are hidden by default; saying so keeps a list without them from reading
            # as the complete history.
            if data.get('includeSystem') is False:
                lines.append(system_runs_hidden_hint(workflow_id, workflow_database_id))
            # Every reason a page can be shorter than --page-size: the cap on distinct assets it
            # resolves for permission checks, and its per-request work budget. Rendered on the empty
            # page too, because that is the case a bare "No executions found." misreports as an
            # absence of matches rather than a stated bound.
            warnings = data.get('warnings')
            if warnings:
                lines.append(f"\nWarnings ({len(warnings)}):")
                lines.extend(f"  - {w}" for w in warnings)
            return '\n'.join(lines)

        items = data.get('Items', [])
        if not items:
            # The service fills a page by walking its query, so an empty page means either that no
            # visible execution matched or that a bound stopped the walk first — `warnings` names the
            # bound when one fired. A NextToken continues either way.
            if not data.get('autoPaginated') and data.get('NextToken'):
                return _rendered(["No executions on this page; more pages available.",
                                  f"\nNext token: {data['NextToken']}"])
            if data.get('note'):
                return _rendered(["No executions found.", f"\n{data['note']}"])
            return _rendered(["No executions found."])
        out = []
        if data.get('autoPaginated'):
            out.append(f"Auto-paginated: {data.get('totalItems', 0)} item(s) in "
                       f"{data.get('pageCount', 0)} page(s)")
        out.append(f"Found {len(items)} execution(s):")
        out.append("-" * 80)
        for ex in items:
            out.append(f"Execution ID: {ex.get('workflowExecutionId', 'N/A')}")
            out.append(f"  Workflow: {ex.get('workflowDatabaseId', 'N/A')}:{ex.get('workflowId', 'N/A')}")
            out.append(f"  Status: {ex.get('executionStatus', 'N/A')}")
            out.append(f"  Started: {ex.get('executionStartDate', 'N/A')}")
            # A run that waited in the workflow execution queue: executionStartDate is when it was queued.
            if ex.get('runStartDate'):
                out.append(f"  Ran from: {ex['runStartDate']}")
            if ex.get('isSystem') is True:
                out.append("  System run: yes")
            # A SKIPPED record counts the file-upload trigger launches a concurrency restriction refused.
            if ex.get('executionStatus') == 'SKIPPED':
                out.append(f"  Skipped launches: {ex.get('skippedLaunchCount', 0)}")
                if ex.get('skipReason'):
                    out.append(f"  Skip reason: {ex['skipReason']}")
            if ex.get('executionGroupId'):
                out.append(f"  Group: {ex['executionGroupId']}")
            # The output kinds the run produced (File / Metadata / Result subset). Omitted when the
            # run produced none, or for a legacy run whose config row predates the attribute ([]).
            if ex.get('outputTypes'):
                out.append(f"  Output Types: {', '.join(ex['outputTypes'])}")
            # Output target of the run. Omitted for a results-only execution, which writes no files
            # and therefore has no destination asset.
            if ex.get('outputLocationType'):
                out.append(f"  Output Type: {ex['outputLocationType']}")
            if ex.get('outputAssetId') or ex.get('outputDatabaseId'):
                out.append(f"  Output Asset: {ex.get('outputDatabaseId', 'N/A')}:"
                           f"{ex.get('outputAssetId', 'N/A')}")
            out.append("-" * 80)
        if not data.get('autoPaginated') and data.get('NextToken'):
            out.append(f"\nNext token: {data['NextToken']}")
        if data.get('note'):
            out.append(f"\n{data['note']}")
        return _rendered(out)

    try:
        if auto_paginate:
            max_total = max_items or 10000
            output_status(f"Listing executions (auto-paginating up to {max_total})...", json_output)
            all_items = []
            # Each page reports the bounds that shortened it in its own `warnings`; the aggregate is
            # rebuilt from the accumulated items alone, so they are collected here (deduplicated, in
            # order) or a walk of 200 pages loses every bound that fired along the way and reads as a
            # complete listing.
            all_warnings = []
            # Every page echoes the date window the service applied, and the aggregate below is
            # rebuilt from the accumulated items — so the echo is carried across or the one mode
            # whose purpose is a complete listing is the one that never states its own bounds.
            applied_window: Dict[str, Any] = {}
            next_token = None
            page_count = 0
            while True:
                page_count += 1
                params = _base_params()
                if next_token:
                    params['startingToken'] = next_token
                page = _message(api_client.list_executions(params=params))
                items = page.get('Items', [])
                all_items.extend(items)
                for warning in page.get('warnings') or []:
                    if warning not in all_warnings:
                        all_warnings.append(warning)
                for key in ('filterStartDate', 'filterEndDate'):
                    if key not in applied_window and page.get(key):
                        applied_window[key] = page[key]
                # Whether the service included system runs: a boolean, so False is carried too.
                if 'includeSystem' not in applied_window and 'includeSystem' in page:
                    applied_window['includeSystem'] = page['includeSystem']
                if not json_output:
                    output_status(f"Fetched {len(all_items)} executions (page {page_count})...", False)
                next_token = page.get('NextToken')
                if (not next_token or len(all_items) >= max_total
                        or page_count >= MAX_EXECUTION_AUTO_PAGINATE_PAGES):
                    break
            result = {'Items': all_items, 'totalItems': len(all_items),
                      'autoPaginated': True, 'pageCount': page_count}
            result.update(applied_window)
            if all_warnings:
                result['warnings'] = all_warnings
            # Both stop conditions carry the outstanding token: it is the only way to continue, and
            # without it a caller chunking a large deployment has to re-walk every page already paid
            # for (each of which re-pays the per-page authorization fan-out).
            if next_token and len(all_items) >= max_total:
                result['NextToken'] = next_token
                result['note'] = (
                    f"Reached maximum of {max_total} items. More may be available — resume with "
                    f"--starting-token {next_token}")
            elif next_token and page_count >= MAX_EXECUTION_AUTO_PAGINATE_PAGES:
                result['NextToken'] = next_token
                result['note'] = (
                    f"Stopped after {page_count} pages. More may be available — narrow the filters, "
                    f"or resume with --starting-token {next_token}")
            output_result(_message(result), json_output, cli_formatter=_fmt)
            return result

        output_status("Listing executions...", json_output)
        params = _base_params()
        if starting_token:
            params['startingToken'] = starting_token
        result = _message(api_client.list_executions(params=params))
        output_result(_message(result), json_output, cli_formatter=_fmt)
        return result
    except InvalidExecutionDataError as e:
        output_error(e, json_output, error_type="Invalid Filter")
        raise click.ClickException(str(e))


@execution.group('details', cls=DetailsGroup, invoke_without_command=True)
@click.option('--include-sub-executions', is_flag=True,
              help="Also report each step's registered sub-processes with per-stage status "
                   "(reads the sub-process execution history)")
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
def details(ctx: click.Context, include_sub_executions: bool, json_output: bool):
    """Execution detail reads. With NO subcommand: the full detail / traceability view (unchanged).

    Usage: `vamscli execution details <execution-id>` for the whole view, or a subcommand to page one
    part of it in full:

    \b
      metadata  one metadata collection (input / inputDatabase / output), a page at a time
      files     one file collection (input / output), a page at a time
      results   the concatenated result text, a page at a time (--auto-paginate for all of it)

    Workflow version is the published workflow state machine version the run started on: latest while
    the workflow still runs that version, superseded once its state machine has been redeployed
    (every workflow builder save redeploys it, as do an update that supplies the step list and a
    pipeline change to a setting the state machine encodes), a bare number when the workflow no
    longer records a current version, and not recorded for a run started before versions were
    recorded. Workflow settings and pipeline names are read live and can change without a redeploy,
    so they may differ from what the run used whatever the version shows.

    Asset/file metadata (inputMetadata) and database metadata (inputDatabaseMetadata) are separate
    collections, and each is reported as a row count here — use 'vamscli execution details metadata'
    (or --json-output) for the rows themselves. The metadata sources the run read from are listed
    alongside them.

    Every pipeline step lists the log sources known for it (Logs available) with the logId that
    'vamscli execution logs --log-id' reads. With --include-sub-executions a step that runs its own
    nested state machine or container job also reports each registered sub-process and every stage
    of it with its status; a failure the sub-process caught and reported is marked (caught).

    Large collections are bounded server-side. Any section that came back partial is named in
    truncatedCollections and marked in the output; a pipeline whose configuration body was truncated
    reports the Amazon S3 location of the full body. A truncated metadata collection can be read in
    full with 'vamscli execution details metadata', a truncated file collection with
    'vamscli execution details files', and the full result text with 'vamscli execution details
    results'.

    \b
    Examples:
        vamscli execution details my-execution-id
        vamscli execution details my-execution-id --include-sub-executions
        vamscli execution details metadata my-execution-id --collection output
        vamscli execution details files my-execution-id --collection output
        vamscli execution details results my-execution-id
    """
    # A subcommand (metadata / files / results) handles its own call; the whole-view behavior runs
    # ONLY when no subcommand was given, so `execution details <id>` is unchanged.
    if ctx.invoked_subcommand is not None:
        return
    execution_id = getattr(ctx, '_details_execution_id', None)
    if not execution_id:
        raise click.UsageError("Missing argument 'EXECUTION_ID'.")
    api_client = _api(ctx)
    paths = AssetPathResolver(api_client.get_asset)
    output_status(f"Retrieving details for execution '{execution_id}'...", json_output)
    try:
        params = {'includeSubExecutions': 'true'} if include_sub_executions else None
        result = api_client.get_execution_details(execution_id, params=params)
        message = _message(result)

        def _fmt(_r):
            # Collections the server reports as partial. A section rendered below carries the marker in
            # its own header so a shortened list is never read as the complete set.
            truncated = set(message.get('truncatedCollections') or [])

            def _mark(collection_name):
                return " [PARTIAL - more rows exist]" if collection_name in truncated else ""

            def _span(entry):
                start, stop = entry.get('startDate') or '', entry.get('stopDate') or ''
                return f" {start} → {stop}" if (start or stop) else ""

            def _error(entry):
                return f"  {entry['error']}" if entry.get('error') else ""

            def _sub_label(sub):
                label = sub.get('label') or sub.get('resourceType', '?')
                name = sub.get('resourceName')
                return f"{label} ({name})" if name else label

            out = [
                f"Execution ID: {message.get('workflowExecutionId', 'N/A')}",
                f"Workflow: {message.get('workflowDatabaseId', 'N/A')}:{message.get('workflowId', 'N/A')}",
            ]
            # The published state machine version the run started on. Null for a run started before
            # versions were recorded; the key is absent only from a service that does not report it.
            if 'workflowVersion' in message:
                version = message.get('workflowVersion')
                state = {True: 'latest', False: 'superseded'}.get(message.get('workflowVersionCurrent'))
                if version is None:
                    out.append("Workflow version: not recorded")
                else:
                    out.append(f"Workflow version: {version}" + (f" ({state})" if state else ""))
            out += [
                f"Status: {message.get('executionStatus', 'N/A')}",
                f"Started: {message.get('executionStartDate', 'N/A')}",
            ]
            # A run that waited in the workflow execution queue (QUEUED until a slot freed).
            if message.get('queuedAt'):
                out.append(f"Queued: {message['queuedAt']}")
            if message.get('runStartDate'):
                out.append(f"Ran from: {message['runStartDate']}")
            if message.get('executionStatus') == 'QUEUED':
                out.append("Waiting for a slot in the workflow execution queue.")
            out += [
                f"Stopped: {message.get('executionStopDate', 'N/A')}",
                f"Trigger: {message.get('triggerType', 'N/A')} (by {message.get('triggeredByUserId', 'N/A')})",
            ]
            if message.get('executionError'):
                out.append(f"Error: {message['executionError']}")
            # A SKIPPED record: the file-upload trigger launches a concurrency restriction refused. The
            # blocking run is listed only when the API returned it (the caller may read that run).
            skip = message.get('skip')
            if isinstance(skip, dict):
                out.append(f"\nSkipped launches: {skip.get('count', 0)} ({skip.get('scope') or 'N/A'})")
                if skip.get('reason'):
                    out.append(f"  Reason: {skip['reason']}")
                out.append(f"  First skipped: {skip.get('firstSkippedDate') or 'N/A'}")
                out.append(f"  Last skipped: {skip.get('lastSkippedDate') or 'N/A'}")
                if skip.get('blockingExecutionId'):
                    out.append(f"  Blocked by: {skip['blockingExecutionId']}")
                skip_files = skip.get('files') or []
                if skip_files:
                    more = " [more files exist; see 'execution details files']" \
                        if skip.get('filesTruncated') else ""
                    out.append(f"  Files ({len(skip_files)}){more}:")
                    for f in skip_files:
                        version = f.get('versionId', '')
                        out.append(f"    {f.get('databaseId', '?')}:{f.get('assetId', '?')}"
                                   f"{paths.describe(f.get('databaseId'), f.get('assetId'), f.get('inputAssetFileKey'))}"
                                   + (f"  (v {version})" if version else ""))
            pipelines = message.get('pipelines', [])
            if pipelines:
                out.append(f"\nPipelines ({len(pipelines)}):")
                for p in pipelines:
                    out.append(f"  {p.get('name', p.get('pipelineId', '?'))}"
                               f" [{p.get('executionStatus', 'N/A')}]")
                    # The inline body is pre-system-tag; the S3 object is the FULLY substituted body
                    # the pipeline read, and is present whether or not the inline copy was trimmed.
                    location = p.get('renderedConfigLocation') or {}
                    if p.get('renderedConfigTruncated'):
                        out.append("    Config body: truncated in this response")
                    if location.get('key'):
                        out.append(f"    Full config body: s3://{location.get('bucket', '?')}/"
                                   f"{location['key']}")
                        # The run bucket's registration; absent for a run recorded before it was.
                        if location.get('bucketId'):
                            out.append(f"    Run bucket ID: {location['bucketId']}")
                    # Registered sub-processes (a nested state machine, a container job) with the
                    # stage status derived from their own execution history; present only with
                    # --include-sub-executions.
                    subs = p.get('subExecutions') or []
                    if subs:
                        out.append(f"    Sub-processes ({len(subs)}):")
                        for sub in subs:
                            out.append(f"      {_sub_label(sub)} [{sub.get('status', 'UNKNOWN')}]"
                                       f"{_span(sub)}{_error(sub)}")
                            for stage in sub.get('stages') or []:
                                status = stage.get('status', 'UNKNOWN')
                                if stage.get('caught'):
                                    status += ' (caught)'
                                out.append(f"        {stage.get('stageName', '?')} [{status}]"
                                           f"{_span(stage)}{_error(stage)}")
                            if sub.get('stagesTruncated'):
                                out.append("        (stages truncated in this response)")
                            if sub.get('historyTruncated'):
                                out.append("        (history truncated: later stages may be missing)")
                    if p.get('subExecutionsTruncated'):
                        out.append("    (Sub-processes truncated in this response)")
                    for warning in p.get('subExecutionWarnings') or []:
                        out.append(f"    Sub-process warning: {warning}")
                    # Every log source known for the step, keyed by the logId that
                    # 'execution logs --log-id' accepts.
                    logs_available = p.get('availableLogs') or []
                    if logs_available:
                        out.append(f"    Logs available ({len(logs_available)}):")
                        for log in logs_available:
                            out.append(f"      {log.get('logId', '?')}  {log.get('kind', '')}  "
                                       f"{log.get('sourceType', '')}  {log.get('stageName') or '-'}  "
                                       f"{log.get('logGroupName', '')}")
            inputs = message.get('inputFiles', [])
            if inputs:
                out.append(f"\nInput files ({len(inputs)}){_mark('inputFiles')}:")
                for f in inputs:
                    # versionId is the concrete S3 version read (resolved at launch); shown when present.
                    version = f.get('versionId', '')
                    version_suffix = f"  (v {version})" if version else ""
                    out.append(f"  {f.get('databaseId', '?')}:{f.get('assetId', '?')}"
                               f"{paths.describe(f.get('databaseId'), f.get('assetId'), f.get('inputAssetFileKey'))}"
                               f"{version_suffix}")
            # Metadata sources: the entities the run read stored metadata from. The named database is
            # the caller's own selection, which only a run with no input files has; the databases list
            # is every database actually captured, derived from the input files' assets otherwise.
            # Source assets are not input files and appear in neither the list above nor arity.
            source_databases = message.get('metadataSourceDatabases') or []
            source_assets = message.get('metadataSourceAssets') or []
            named_database = message.get('metadataSourceDatabaseId')
            if named_database or source_databases or source_assets:
                out.append("\nMetadata sources:")
                if named_database:
                    out.append(f"  Named database: {named_database}")
                if source_databases:
                    out.append(f"  Databases captured: {', '.join(source_databases)}")
                for s in source_assets:
                    out.append(f"  Asset: {s.get('databaseId', '?')}:{s.get('assetId', '?')}")
            # Counts only for the metadata collections (the rows themselves are in --json-output), so a
            # partial metadata section is still visible here rather than silently absent.
            for label, field in (("Input metadata", "inputMetadata"),
                                 ("Input database metadata", "inputDatabaseMetadata")):
                rows = message.get(field) or []
                if rows or field in truncated:
                    out.append(f"\n{label}: {len(rows)} row(s){_mark(field)}")
            outputs = message.get('outputs', {})
            files = outputs.get('files', []) if isinstance(outputs, dict) else []
            if files:
                out.append(f"\nOutput files ({len(files)}){_mark('outputs.files')}:")
                for f in files:
                    out.append(f"  {f.get('relativeFilePath', '?')}")
            if truncated:
                out.append(f"\n(Truncated collections: {', '.join(sorted(truncated))})")
            return '\n'.join(out)

        output_result(_message(result), json_output, cli_formatter=_fmt)
        return result
    except ExecutionNotFoundError as e:
        output_error(e, json_output, error_type="Execution Not Found",
                     helpful_message="Use 'vamscli execution list' to see available executions.")
        raise click.ClickException(str(e))


@details.command('metadata')
@click.argument('execution_id')
@click.option('--collection', type=click.Choice(list(EXECUTION_DETAIL_METADATA_COLLECTIONS)),
              default='input',
              help='Which metadata collection to page: input (asset/file), inputDatabase, or output')
@click.option('--pipeline-id', help="Only rows produced by this pipeline (one workflow step)")
@click.option('--page-size', type=click.IntRange(min=1),
              help=f'Rows per page (max {MAX_EXECUTION_DETAIL_METADATA_PAGE_SIZE})')
@click.option('--max-items', type=click.IntRange(min=1),
              help='Maximum total rows to fetch (only with --auto-paginate)')
@click.option('--starting-token', help='Token for pagination (manual pagination)')
@click.option('--auto-paginate', is_flag=True, help='Automatically fetch all rows')
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
def details_metadata(ctx: click.Context, execution_id: str, collection: str,
                     pipeline_id: Optional[str], page_size: Optional[int], max_items: Optional[int],
                     starting_token: Optional[str], auto_paginate: bool, json_output: bool):
    """Page one metadata collection of an execution's detail view.

    'execution details' bounds its metadata collections and names any that came back partial in
    truncatedCollections; this command reads a named collection in full, a page at a time. Rows carry
    the same shape the details view returns plus the pipelineId that produced them. A row marked
    (expanded) is a file record a whole-asset or folder expansion (metadataInputs.assetFileMetadata)
    added as context for the step; that file is not one of the step's input files.

    A pagination token is only valid alongside the --collection and --pipeline-id it was issued with,
    so pass the same ones when resuming with --starting-token.

    Examples:
        vamscli execution details metadata my-execution-id
        vamscli execution details metadata my-execution-id --collection output --auto-paginate
        vamscli execution details metadata my-execution-id --pipeline-id my-pipeline --page-size 500
    """
    # Setup/auth already validated by decorator
    api_client = _api(ctx)

    if auto_paginate and starting_token:
        raise click.ClickException("Cannot use --auto-paginate with --starting-token.")
    if max_items and not auto_paginate:
        output_warning("--max-items only applies with --auto-paginate. Ignoring.", json_output)
        max_items = None
    if page_size and page_size > MAX_EXECUTION_DETAIL_METADATA_PAGE_SIZE:
        output_warning(
            f"--page-size above {MAX_EXECUTION_DETAIL_METADATA_PAGE_SIZE} is clamped by the service. "
            f"Using {MAX_EXECUTION_DETAIL_METADATA_PAGE_SIZE}.", json_output)
        page_size = MAX_EXECUTION_DETAIL_METADATA_PAGE_SIZE

    def _base_params() -> Dict[str, Any]:
        params: Dict[str, Any] = {'collection': collection}
        if pipeline_id:
            params['pipelineId'] = pipeline_id
        if page_size:
            params['pageSize'] = page_size
        return params

    def _row(row: Dict[str, Any]) -> str:
        pipeline = row.get('pipelineId', '')
        pipeline_suffix = f"  [{pipeline}]" if pipeline else ""
        if collection == 'output':
            # One key can be written to a file as both file metadata and a file attribute; the type
            # is what tells those two rows apart.
            return (f"  {row.get('targetFilePath', '?')}  type={row.get('metadataType') or '-'}  "
                    f"{row.get('metadataKey', '?')}={row.get('metadataValue', '')}{pipeline_suffix}")
        # The input collections key on the entity the metadata was read from; a database-scope row
        # carries no asset, so the scope is named rather than inferred from the blank fields.
        entries = row.get('metadata') or {}
        # File attributes are a separate grant (fileAttributes vs fileMetadata), so they are counted
        # separately — a row carrying only attributes would otherwise read as "0 entries".
        attributes = row.get('attributes') or {}
        counts = f"{len(entries)} entr{'y' if len(entries) == 1 else 'ies'}"
        if attributes:
            counts += f", {len(attributes)} attribute{'' if len(attributes) == 1 else 's'}"
        # A file record a whole-asset or folder expansion added is context the step was handed, not
        # one of its input files; a row without the flag (or from an older service) is not expanded.
        expanded = "  (expanded)" if row.get('expanded') is True else ""
        return (f"  {row.get('databaseId', '?')}:{row.get('assetId', '') or '-'}"
                f"{row.get('filePath', '')}  scope={row.get('scope', '?')}  "
                f"{counts}{expanded}{pipeline_suffix}")

    def _fmt(data: Dict[str, Any]) -> str:
        items = data.get('Items', [])
        if not items:
            return f"No {collection} metadata rows found."
        out = []
        if data.get('autoPaginated'):
            out.append(f"Auto-paginated: {data.get('totalItems', 0)} row(s) in "
                       f"{data.get('pageCount', 0)} page(s)")
        out.append(f"Collection: {data.get('collection', collection)}")
        out.append(f"Found {len(items)} row(s):")
        out.extend(_row(row) for row in items)
        if data.get('NextToken'):
            out.append(f"\nNext token: {data['NextToken']}")
        if data.get('note'):
            out.append(f"\n{data['note']}")
        return '\n'.join(out)

    try:
        if auto_paginate:
            max_total = max_items or 10000
            output_status(
                f"Retrieving {collection} metadata for execution '{execution_id}' "
                f"(auto-paginating up to {max_total})...", json_output)
            all_items = []
            next_token = None
            page_count = 0
            while True:
                page_count += 1
                params = _base_params()
                if next_token:
                    params['startingToken'] = next_token
                page = _message(api_client.get_execution_details_metadata(
                    execution_id, params=params))
                all_items.extend(page.get('Items', []))
                if not json_output:
                    output_status(f"Fetched {len(all_items)} row(s) (page {page_count})...", False)
                # Absent on the last page, so its presence is the only signal there is more.
                next_token = page.get('NextToken')
                if (not next_token or len(all_items) >= max_total
                        or page_count >= MAX_EXECUTION_AUTO_PAGINATE_PAGES):
                    break
            result = {'Items': all_items, 'collection': collection, 'totalItems': len(all_items),
                      'autoPaginated': True, 'pageCount': page_count}
            # The token is emitted on both stop conditions: a token is only valid alongside the
            # --collection and --pipeline-id it was issued with, and dropping it leaves the caller
            # re-walking the collection from row one.
            if next_token and len(all_items) >= max_total:
                result['NextToken'] = next_token
                result['note'] = (
                    f"Reached maximum of {max_total} rows. More may be available — resume with "
                    f"--starting-token {next_token}")
            elif next_token and page_count >= MAX_EXECUTION_AUTO_PAGINATE_PAGES:
                result['NextToken'] = next_token
                result['note'] = (
                    f"Stopped after {page_count} pages. More may be available — resume with "
                    f"--starting-token {next_token}")
            output_result(result, json_output, cli_formatter=_fmt)
            return result

        output_status(f"Retrieving {collection} metadata for execution '{execution_id}'...",
                      json_output)
        params = _base_params()
        if starting_token:
            params['startingToken'] = starting_token
        result = _message(api_client.get_execution_details_metadata(execution_id, params=params))
        output_result(result, json_output, cli_formatter=_fmt)
        return result
    except ExecutionNotFoundError as e:
        output_error(e, json_output, error_type="Execution Not Found",
                     helpful_message="Use 'vamscli execution list' to see available executions.")
        raise click.ClickException(str(e))
    except InvalidExecutionDataError as e:
        # The route also answers 400 for an invalid --pipeline-id or --page-size, so the token hint
        # is given only when a token was sent.
        output_error(e, json_output, error_type="Invalid Metadata Page Request",
                     helpful_message=("A pagination token is only valid with the --collection and "
                                      "--pipeline-id it was issued for." if starting_token else None))
        raise click.ClickException(str(e))


@details.command('files')
@click.argument('execution_id')
@click.option('--collection', type=click.Choice(list(EXECUTION_DETAIL_FILE_COLLECTIONS)),
              default='input',
              help='Which file collection to page: input (workflow-level input files) or output '
                   '(per-pipeline output files)')
@click.option('--pipeline-id', help="Only output rows produced by this pipeline (one workflow step)")
@click.option('--page-size', type=click.IntRange(min=1),
              help=f'Rows per page (max {MAX_EXECUTION_DETAIL_METADATA_PAGE_SIZE})')
@click.option('--max-items', type=click.IntRange(min=1),
              help='Maximum total rows to fetch (only with --auto-paginate)')
@click.option('--starting-token', help='Token for pagination (manual pagination)')
@click.option('--auto-paginate', is_flag=True, help='Automatically fetch all rows')
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
def details_files(ctx: click.Context, execution_id: str, collection: str,
                  pipeline_id: Optional[str], page_size: Optional[int], max_items: Optional[int],
                  starting_token: Optional[str], auto_paginate: bool, json_output: bool):
    """Page one FILE collection of an execution's detail view.

    'execution details' bounds its file lists and names any that came back partial in
    truncatedCollections; this reads a named collection (input or output) in full, a page at a time.
    Rows carry the same scrubbed shape the details view returns; output rows also carry the producing
    pipelineId. --pipeline-id applies to the output collection only (input files are workflow-level).

    A pagination token is only valid alongside the --collection and --pipeline-id it was issued with,
    so pass the same ones when resuming with --starting-token.

    Examples:
        vamscli execution details files my-execution-id --collection input
        vamscli execution details files my-execution-id --collection output --auto-paginate
        vamscli execution details files my-execution-id --collection output --pipeline-id my-pipeline
    """
    api_client = _api(ctx)
    paths = AssetPathResolver(api_client.get_asset)

    if auto_paginate and starting_token:
        raise click.ClickException("Cannot use --auto-paginate with --starting-token.")
    if max_items and not auto_paginate:
        output_warning("--max-items only applies with --auto-paginate. Ignoring.", json_output)
        max_items = None
    if page_size and page_size > MAX_EXECUTION_DETAIL_METADATA_PAGE_SIZE:
        output_warning(
            f"--page-size above {MAX_EXECUTION_DETAIL_METADATA_PAGE_SIZE} is clamped by the service. "
            f"Using {MAX_EXECUTION_DETAIL_METADATA_PAGE_SIZE}.", json_output)
        page_size = MAX_EXECUTION_DETAIL_METADATA_PAGE_SIZE

    def _base_params() -> Dict[str, Any]:
        params: Dict[str, Any] = {'collection': collection}
        if pipeline_id:
            params['pipelineId'] = pipeline_id
        if page_size:
            params['pageSize'] = page_size
        return params

    def _row(row: Dict[str, Any]) -> str:
        pipeline = row.get('pipelineId', '')
        pipeline_suffix = f"  [{pipeline}]" if pipeline else ""
        if collection == 'output':
            file_type = row.get('fileType', '')
            type_prefix = f"{file_type}: " if file_type else ""
            size = row.get('fileSize')
            size_suffix = f"  ({size} bytes)" if size not in (None, "") else ""
            return (f"  {type_prefix}{row.get('relativeFilePath', '?')}"
                    f"{size_suffix}{pipeline_suffix}")
        # Input files are keyed on the asset/file they came from; versionId is the concrete S3
        # version read at launch (empty for folder/whole-asset selections).
        version = row.get('versionId', '')
        version_suffix = f"  (v {version})" if version else ""
        return (f"  {row.get('databaseId', '?')}:{row.get('assetId', '?')}"
                f"{paths.describe(row.get('databaseId'), row.get('assetId'), row.get('inputAssetFileKey'))}"
                f"{version_suffix}")

    def _fmt(data: Dict[str, Any]) -> str:
        items = data.get('Items', [])
        if not items:
            return f"No {collection} files found."
        out = []
        if data.get('autoPaginated'):
            out.append(f"Auto-paginated: {data.get('totalItems', 0)} row(s) in "
                       f"{data.get('pageCount', 0)} page(s)")
        out.append(f"Collection: {data.get('collection', collection)}")
        out.append(f"Found {len(items)} file(s):")
        out.extend(_row(row) for row in items)
        if data.get('NextToken'):
            out.append(f"\nNext token: {data['NextToken']}")
        if data.get('note'):
            out.append(f"\n{data['note']}")
        return '\n'.join(out)

    try:
        if auto_paginate:
            max_total = max_items or 10000
            output_status(
                f"Retrieving {collection} files for execution '{execution_id}' "
                f"(auto-paginating up to {max_total})...", json_output)
            all_items = []
            next_token = None
            page_count = 0
            while True:
                page_count += 1
                params = _base_params()
                if next_token:
                    params['startingToken'] = next_token
                try:
                    page = _message(api_client.get_execution_details_files(execution_id, params=params))
                except BusinessLogicError as e:
                    if page_count == 1:
                        raise
                    raise _resumable(e, next_token, rowsRead=len(all_items))
                all_items.extend(page.get('Items', []))
                if not json_output:
                    output_status(f"Fetched {len(all_items)} file(s) (page {page_count})...", False)
                next_token = page.get('NextToken')
                if (not next_token or len(all_items) >= max_total
                        or page_count >= MAX_EXECUTION_AUTO_PAGINATE_PAGES):
                    break
            result = {'Items': all_items, 'collection': collection, 'totalItems': len(all_items),
                      'autoPaginated': True, 'pageCount': page_count}
            if next_token and len(all_items) >= max_total:
                result['NextToken'] = next_token
                result['note'] = (
                    f"Reached maximum of {max_total} rows. More may be available — resume with "
                    f"--starting-token {next_token}")
            elif next_token and page_count >= MAX_EXECUTION_AUTO_PAGINATE_PAGES:
                result['NextToken'] = next_token
                result['note'] = (
                    f"Stopped after {page_count} pages. More may be available — resume with "
                    f"--starting-token {next_token}")
            output_result(result, json_output, cli_formatter=_fmt)
            return result

        output_status(f"Retrieving {collection} files for execution '{execution_id}'...",
                      json_output)
        params = _base_params()
        if starting_token:
            params['startingToken'] = starting_token
        result = _message(api_client.get_execution_details_files(execution_id, params=params))
        output_result(result, json_output, cli_formatter=_fmt)
        return result
    except ExecutionNotFoundError as e:
        output_error(e, json_output, error_type="Execution Not Found",
                     helpful_message="Use 'vamscli execution list' to see available executions.")
        raise click.ClickException(str(e))
    except InvalidExecutionDataError as e:
        # The route also answers 400 for an invalid --pipeline-id or --page-size, so the token hint
        # is given only when a token was sent.
        output_error(e, json_output, error_type="Invalid File Page Request",
                     helpful_message=("A pagination token is only valid with the --collection and "
                                      "--pipeline-id it was issued for." if starting_token else None))
        raise click.ClickException(str(e))
    except BusinessLogicError as e:
        fields = getattr(e, 'json_fields', None) or {}
        if 'startingToken' not in fields:
            raise
        output_error(e, json_output, error_type="File Page Failed",
                     helpful_message=f"{fields.get('rowsRead', 0)} row(s) were read before it. Resume with "
                                     f"--starting-token {fields['startingToken']} and the same "
                                     "--collection and --pipeline-id.")
        raise click.ClickException(str(e))


@details.command('results')
@click.argument('execution_id')
@click.option('--output', '-o', 'output_file',
              help='Write the result text to this file instead of stdout (for large results); '
                   'auto-paginates unless --no-auto-paginate is given')
@click.option('--starting-token', help='Token for pagination (resume at the next page)')
@click.option('--auto-paginate/--no-auto-paginate', default=None,
              help='Follow NextToken and concatenate every page (default: on with --output, '
                   'off otherwise)')
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
def details_results(ctx: click.Context, execution_id: str, output_file: Optional[str],
                    starting_token: Optional[str], auto_paginate: Optional[bool],
                    json_output: bool):
    """Read an execution's concatenated result text, a page at a time.

    The service returns as many result rows (in step order, concatenated) as fit its 5 MiB response
    budget and a NextToken while more remain. --auto-paginate follows NextToken and concatenates
    every page into one result; it is the default with --output/-o, which writes the text to a file
    instead of the terminal. Without it one page is returned and its NextToken is printed (and carried
    in --json-output) for --starting-token. --starting-token with --auto-paginate continues from that
    page to the end.

    resultContentTruncated is true when a result row was stored cut at write time or a single row
    exceeded the response budget and was cut; the cut text is not retrievable here. An empty/legacy
    run prints nothing and reports zero rows.

    Examples:
        vamscli execution details results my-execution-id
        vamscli execution details results my-execution-id -o result.txt
        vamscli execution details results my-execution-id --auto-paginate --json-output
        vamscli execution details results my-execution-id --starting-token <token>
    """
    api_client = _api(ctx)
    if auto_paginate is None:
        auto_paginate = bool(output_file) and not starting_token

    def _page(token: Optional[str]) -> Dict[str, Any]:
        params = {'startingToken': token} if token else {}
        page = _message(api_client.get_execution_results(execution_id, params=params))
        return page if isinstance(page, dict) else {}

    def _open_output() -> Any:
        try:
            return open(output_file, 'w', encoding='utf-8')
        except OSError as e:
            output_error(e, json_output, error_type="Results File Write Failed",
                         helpful_message="Check that the --output path is writable.")
            raise click.ClickException(f"Could not write results to {output_file}: {e}")

    output_status(f"Retrieving results for execution '{execution_id}'"
                  f"{' (auto-paginating)' if auto_paginate else ''}...", json_output)
    streamed = False
    try:
        if auto_paginate:
            # With --output each page is written as it arrives, so a page that fails keeps what was
            # read; the text is held in memory only when stdout must carry it. The file is opened once
            # the first page has arrived, so a first page that fails leaves an existing file as it was.
            out = None
            streamed = bool(output_file)
            parts = [] if (json_output or not output_file) else None
            truncated = False
            row_count = byte_len = page_count = 0
            next_token = starting_token
            try:
                while True:
                    page_count += 1
                    try:
                        page = _page(next_token)
                    except BusinessLogicError as e:
                        if page_count == 1:
                            raise
                        kept = {'rowsWritten': row_count, 'outputFile': output_file} if out else {}
                        raise _resumable(e, next_token, pagesRead=page_count - 1, **kept)
                    piece = page.get('resultContent', '') or ''
                    if output_file and out is None:
                        out = _open_output()
                    if out is not None:
                        try:
                            out.write(piece)
                            out.flush()
                        except OSError as e:
                            output_error(e, json_output, error_type="Results File Write Failed",
                                         helpful_message="Check that the --output path is writable.")
                            raise click.ClickException(f"Could not write results to {output_file}: {e}")
                    if parts is not None:
                        parts.append(piece)
                    truncated = truncated or bool(page.get('resultContentTruncated'))
                    row_count += page.get('resultRowCount', 0) or 0
                    byte_len += page.get('resultContentBytes', 0) or 0
                    next_token = page.get('NextToken')
                    if not json_output and next_token:
                        output_status(f"Fetched {row_count} row(s) (page {page_count})...", False)
                    if not next_token or page_count >= MAX_EXECUTION_AUTO_PAGINATE_PAGES:
                        break
            finally:
                if out is not None:
                    out.close()
            result = {'resultContentTruncated': truncated,
                      'resultRowCount': row_count, 'resultContentBytes': byte_len,
                      'autoPaginated': True, 'pageCount': page_count}
            if parts is not None:
                result = {'resultContent': ''.join(parts), **result}
            if next_token:
                result['NextToken'] = next_token
                result['note'] = (
                    f"Stopped after {page_count} pages. More may be available — resume with "
                    f"--starting-token {next_token}")
        else:
            result = _page(starting_token)

        content = result.get('resultContent', '') or ''
        truncated = bool(result.get('resultContentTruncated'))
        row_count = result.get('resultRowCount', 0) or 0
        byte_len = result.get('resultContentBytes', 0) or 0
        next_token = result.get('NextToken')

        if output_file and not streamed:
            # Write the returned text to disk in BOTH output modes; stdout still carries the caption
            # (CLI mode) or the JSON result (--json-output), so the file never replaces it.
            with _open_output() as fh:
                fh.write(content)

        def _fmt(_r):
            out = []
            if output_file:
                out.append(f"Wrote {byte_len} byte(s) to {output_file}")
            else:
                out.append(content if content else "(no result content)")
            caption = f"\nResult: {row_count} row(s), {byte_len} byte(s)"
            if result.get('autoPaginated'):
                caption += f" in {result.get('pageCount', 0)} page(s)"
            if truncated:
                caption += (" — TRUNCATED: a result row was stored cut or exceeded the 5 MiB response "
                            "budget; the cut text is not retrievable")
            out.append(caption)
            if result.get('note'):
                out.append(result['note'])
            elif next_token:
                out.append(f"More results remain. Next token: {next_token} (use --starting-token, "
                           f"or --auto-paginate to read them all)")
            return '\n'.join(out)

        output_result(result, json_output, cli_formatter=_fmt)
        return result
    except ExecutionNotFoundError as e:
        output_error(e, json_output, error_type="Execution Not Found",
                     helpful_message="Use 'vamscli execution list' to see available executions.")
        raise click.ClickException(str(e))
    except InvalidExecutionDataError as e:
        output_error(e, json_output, error_type="Invalid Results Request",
                     helpful_message="A pagination token is only valid for the results of the "
                                     "execution it was issued for.")
        raise click.ClickException(str(e))
    except BusinessLogicError as e:
        fields = getattr(e, 'json_fields', None) or {}
        if 'startingToken' not in fields:
            raise
        kept = (f"The first {fields.get('pagesRead', 0)} page(s) were written to {output_file}. "
                if fields.get('outputFile') else "")
        output_error(e, json_output, error_type="Results Page Failed",
                     helpful_message=f"{kept}Resume with --starting-token {fields['startingToken']}"
                                     + (" (into another --output file)" if fields.get('outputFile') else "")
                                     + ".")
        raise click.ClickException(str(e))



@execution.command('queue-status')
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
def queue_status(ctx: click.Context, json_output: bool):
    """Show the workflow execution queue: runs in flight and waiting per lane, and the caps.

    The figures name no execution. With the queue off the deployment answers that it is not enabled.

    Examples:
        vamscli execution queue-status
        vamscli execution queue-status --json-output
    """
    output_status("Reading the workflow execution queue...", json_output)
    result = _api(ctx).get_execution_queue_status()

    def _fmt(message):
        if not (message or {}).get('enabled'):
            return "The workflow execution queue is not enabled on this deployment."
        out = [f"Fairness: {message.get('fairness', 'N/A')}",
               f"Longest wait: {message.get('maxQueueWaitHours', 'N/A')} hours"]
        for lane in message.get('lanes') or []:
            cap = lane.get('maxInFlight') or 'unlimited'
            out.append(f"Lane {lane.get('lane', '?')}: {lane.get('inFlight', 0)} in flight (cap {cap}), "
                       f"{lane.get('queued', 0)} waiting (max {lane.get('maxQueued', 'N/A')}), "
                       f"oldest waiting {lane.get('oldestQueuedAgeSeconds', 0)} s")
        return '\n'.join(out)

    output_result(_message(result), json_output, cli_formatter=_fmt)
    return result


@execution.command('logs')
@click.argument('execution_id')
@click.option('--mode', type=click.Choice(['truncated', 'full']), default='truncated',
              help='truncated = stored log text; full = live CloudWatch search')
@click.option('--pipeline-execution-id', help='Scope logs to a single pipeline execution')
@click.option('--filter-pattern', help='(full mode) additional CloudWatch filter pattern')
@click.option('--limit', type=int, help='(full mode) max events to return (capped at 1000)')
@click.option('--start-time', type=int, help='(full mode) start time, epoch milliseconds')
@click.option('--end-time', type=int, help='(full mode) end time, epoch milliseconds')
@click.option('--next-token', help='(full mode) CloudWatch pagination token')
@click.option('--log-id', help='(full mode, with --pipeline-execution-id) read one log source by the '
                               'logId "execution details" lists under Logs available')
@click.option('--stage-name', help='(full mode, with --pipeline-execution-id) only the log sources and '
                                   'sub-execution history of one sub-state-machine stage')
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
def logs(ctx: click.Context, execution_id: str, mode: str, pipeline_execution_id: Optional[str],
         filter_pattern: Optional[str], limit: Optional[int], start_time: Optional[int],
         end_time: Optional[int], next_token: Optional[str], log_id: Optional[str],
         stage_name: Optional[str], json_output: bool):
    """Retrieve an execution's logs (truncated stored text or full live CloudWatch search).

    --filter-pattern, --limit, --start-time, --end-time, --next-token, --log-id and --stage-name act
    on the live CloudWatch search only, so they require --mode full; supplying one without it is
    rejected rather than ignored. --log-id and --stage-name read a single step's sources, so they
    also require --pipeline-execution-id. With a step scoped, full mode lists every log source the
    step has (Log sources) and whether each could be read; each Sub-Process Logs line ends with the
    logId of its source.

    Examples:
        vamscli execution logs my-execution-id
        vamscli execution logs my-execution-id --mode full --limit 200
        vamscli execution logs my-execution-id --mode full --pipeline-execution-id my-pipeline-exec
        vamscli execution logs my-execution-id --mode full --pipeline-execution-id my-pipeline-exec --log-id 3f9a0c1d2e4b5a67
    """
    api_client = _api(ctx)
    params: Dict[str, Any] = {'mode': mode}
    if pipeline_execution_id:
        params['pipelineExecutionId'] = pipeline_execution_id
    # Truncated mode returns one joined blob of stored text with no continuation token, so the
    # CloudWatch search parameters have nothing to act on there. Rejected rather than warned:
    # output_warning is suppressed under --json-output, which is exactly where a silently
    # unfiltered log reads as "no matching events".
    full_mode_only = [
        name for name, value in (('--filter-pattern', filter_pattern), ('--limit', limit),
                                 ('--start-time', start_time), ('--end-time', end_time),
                                 ('--next-token', next_token), ('--log-id', log_id),
                                 ('--stage-name', stage_name))
        if value is not None
    ]
    if mode != 'full':
        if full_mode_only:
            raise click.ClickException(
                f"{', '.join(full_mode_only)} only appl{'ies' if len(full_mode_only) == 1 else 'y'} "
                f"with --mode full.")
    else:
        if filter_pattern:
            params['filterPattern'] = filter_pattern
        if limit is not None:
            if limit < 1:
                raise click.ClickException("--limit must be 1 or greater.")
            params['limit'] = limit
        if start_time is not None:
            params['startTime'] = start_time
        if end_time is not None:
            params['endTime'] = end_time
        if next_token:
            params['nextToken'] = next_token
        # Both read one step's sources, so neither has a meaning without the step; the server
        # answers 400, and the CLI names the missing option before the call.
        source_scoped = [name for name, value in (('--log-id', log_id), ('--stage-name', stage_name))
                         if value is not None]
        if source_scoped and not pipeline_execution_id:
            raise click.ClickException(
                f"{', '.join(source_scoped)} require{'s' if len(source_scoped) == 1 else ''} "
                f"--pipeline-execution-id.")
        if log_id:
            params['logId'] = log_id
        if stage_name:
            params['stageName'] = stage_name

    output_status(f"Retrieving {mode} logs for execution '{execution_id}'...", json_output)
    try:
        result = api_client.get_execution_logs(execution_id, params=params)
        message = _message(result)

        def _fmt(_r):
            out = [f"Mode: {message.get('mode', mode)}"]
            # In truncated mode the backend serves the stored log text or a live CloudWatch read,
            # whichever is more complete; logsSource reports which.
            if message.get('logsSource'):
                out.append(f"Source: {message['logsSource']}")
            if message.get('pipelineExecutionId'):
                out.append(f"Pipeline Execution: {message['pipelineExecutionId']}")
            for key, label in (('executionLog', 'Execution Log'), ('executionError', 'Execution Error'),
                               ('resultLog', 'Result Log'), ('errorLog', 'Error Log')):
                if message.get(key):
                    out.append(f"\n== {label} ==\n{message[key]}")
            def _events(key, label):
                evs = message.get(key)
                if not evs:
                    return
                out.append(f"\n== {label} ({len(evs)}) ==")
                for ev in evs:
                    line = f"  [{ev.get('timestamp', '')}] {ev.get('message', '')}".rstrip()
                    # subProcessEvents mix several log groups; name the source so a step's own
                    # invocation log is distinguishable from the pipeline's registered logs.
                    if ev.get('logGroupName'):
                        line += f"  ({ev['logGroupName']})"
                    if ev.get('logId'):
                        line += f"  [{ev['logId']}]"
                    out.append(line)

            _events('events', 'Events')
            if message.get('nextToken'):
                out.append(f"\nNext token: {message['nextToken']}")
            # The state-transition timeline and the per-step logs (step invocation log, the
            # pipeline's registered logs, any sub-execution history) were reachable only via
            # --json-output before; they are the logs that explain a failed launch.
            _events('sfnHistoryEvents', 'State Machine History')
            # Every log source known for the step and whether it could be read. The logId column is
            # what --log-id takes and what each Sub-Process Logs line ends with.
            sources = message.get('logSources')
            if sources:
                out.append(f"\n== Log sources ({len(sources)}) ==")
                for s in sources:
                    status = s.get('status', '')
                    if status == 'read' and s.get('eventCount') is not None:
                        status = f"read {s['eventCount']}"
                    out.append(f"  {s.get('logId', '?')}  {s.get('kind', '')}  {s.get('sourceType', '')}  "
                               f"{s.get('stageName') or '-'}  {s.get('logGroupName', '')}  [{status}]")
            _events('subProcessEvents', 'Sub-Process Logs')
            warnings = message.get('warnings')
            if warnings:
                # A log VAMS could not read (missing permission, or past the per-request cap). Shown
                # rather than swallowed: the alternative is output that looks complete but is not.
                out.append(f"\n== Warnings ({len(warnings)}) ==")
                out.extend(f"  {w}" for w in warnings)
            return '\n'.join(out) if len(out) > 1 else "No log content."

        output_result(_message(result), json_output, cli_formatter=_fmt)
        return result
    except ExecutionNotFoundError as e:
        output_error(e, json_output, error_type="Execution Not Found")
        raise click.ClickException(str(e))
    except InvalidExecutionDataError as e:
        output_error(e, json_output, error_type="Invalid Log Request")
        raise click.ClickException(str(e))


@execution.command('abort')
@click.argument('execution_id', required=False)
@click.option('--group-id', help='Abort every active execution in this execution group')
@click.option('--yes', is_flag=True, help='Skip the interactive confirmation prompt for --group-id')
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
def abort(ctx: click.Context, execution_id: Optional[str], group_id: Optional[str], yes: bool,
          json_output: bool):
    """Abort a running execution, or an entire execution group with --group-id.

    Provide either an EXECUTION_ID (abort one) or --group-id (abort the group). When aborting a
    group, pass any member execution id as EXECUTION_ID (the id in the path is ignored for grouping).
    A group abort terminates every active execution the caller can reach in the group, so it is
    confirmed interactively unless `--yes` is passed; `--yes` is required in JSON mode.

    Examples:
        vamscli execution abort my-execution-id
        vamscli execution abort my-execution-id --group-id grp-123 --yes
    """
    api_client = _api(ctx)
    if not execution_id and not group_id:
        raise click.ClickException("Provide an EXECUTION_ID or --group-id to abort.")
    # The abort-by-group route is still keyed on an executionId path param; require one.
    if group_id and not execution_id:
        raise click.ClickException(
            "Provide a member EXECUTION_ID along with --group-id (the group abort route is keyed on "
            "an execution id).")
    if group_id and not yes:
        if json_output:
            output_result({"error": "Confirmation required",
                           "message": "Aborting an execution group requires the --yes flag",
                           "groupId": group_id}, json_output=True)
            sys.exit(1)
        click.confirm(
            f"Abort every active execution in group '{group_id}'? This cannot be undone.",
            abort=True)

    target = f"group '{group_id}'" if group_id else f"execution '{execution_id}'"
    output_status(f"Aborting {target}...", json_output)
    try:
        result = api_client.abort_execution(execution_id, group_id=group_id)
        message = _message(result)

        def _fmt(_r):
            if group_id and isinstance(message, dict):
                results = message.get('results', [])
                out = [f"Group: {message.get('groupId', group_id)}",
                       f"Processed {len(results)} member(s):"]
                for r in results:
                    reason = f" - {r['message']}" if r.get('message') else ""
                    out.append(f"  {r.get('executionId', '?')}: {r.get('status', '?')}{reason}")
                # The API lists only the members this call acted on and counts the finished ones; an older
                # API omits the counts and lists finished members as skipped-terminal instead.
                if message.get('alreadyTerminalCount'):
                    out.append(f"Already finished: {message['alreadyTerminalCount']}")
                if message.get('skippedInaccessibleCount'):
                    out.append(f"Skipped (inaccessible): {message['skippedInaccessibleCount']}")
                if message.get('moreRemaining'):
                    remaining = message.get('remainingCount')
                    left = f" ({remaining} not reached by this call)" if isinstance(remaining, int) else ""
                    out.append(f"More executions remain{left}; run again to continue aborting the group.")
            else:
                out = [str(message)]
            warnings = _warnings(result)
            if warnings:
                out.append("Warnings:")
                out.extend(f"  - {w}" for w in warnings)
            not_abortable = _not_abortable(result)
            if not_abortable:
                out.append(_left_running_line(not_abortable))
            return '\n'.join(out)

        output_result(_payload_with_warnings(result), json_output,
                      success_message="✓ Abort request submitted.", cli_formatter=_fmt)
        return result
    except ExecutionNotFoundError as e:
        output_error(e, json_output, error_type="Execution Not Found")
        raise click.ClickException(str(e))


@execution.command('rerun')
@click.argument('execution_id')
@click.option('--execution-group-id', help='Reuse or assign an executionGroupId for the re-run')
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
def rerun(ctx: click.Context, execution_id: str, execution_group_id: Optional[str], json_output: bool):
    """Re-run an execution (reconstructed from its stored records; launches a new execution).

    Examples:
        vamscli execution rerun my-execution-id
        vamscli execution rerun my-execution-id --execution-group-id grp-123
    """
    api_client = _api(ctx)
    output_status(f"Re-running execution '{execution_id}'...", json_output)
    try:
        result = api_client.rerun_execution(execution_id, execution_group_id=execution_group_id)
        message = _message(result)

        def _fmt(_r):
            new_id = message.get('executionId', 'N/A') if isinstance(message, dict) else message
            out = [f"New Execution ID: {new_id}"]
            if isinstance(message, dict):
                if message.get('executionGroupId'):
                    out.append(f"Group: {message['executionGroupId']}")
                # The re-run is launched by the execute handler, so it returns that handler's
                # non-fatal warnings (e.g. a metadata capture bounded by the per-entity cap, or a
                # source database that could not be read). Shown rather than dropped: the run
                # succeeded but its inputs are not what the caller named.
                if message.get('warnings'):
                    out.append("Warnings:")
                    out.extend(f"  - {w}" for w in message['warnings'])
            out.append("Use 'vamscli execution details <id>' to check status.")
            return '\n'.join(out)

        output_result(_message(result), json_output, success_message="✓ Re-run started successfully!",
                      cli_formatter=_fmt)
        return result
    except ExecutionNotFoundError as e:
        output_error(e, json_output, error_type="Execution Not Found")
        raise click.ClickException(str(e))
    except InvalidExecutionDataError as e:
        output_error(e, json_output, error_type="Re-run Unavailable")
        raise click.ClickException(str(e))


@execution.command('permanent-delete')
@click.argument('execution_id')
@click.option('--yes', is_flag=True, help='Skip the interactive confirmation prompt')
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
def permanent_delete(ctx: click.Context, execution_id: str, yes: bool, json_output: bool):
    """Permanently delete an execution's DynamoDB records (admin; does not touch Step Functions history).

    The execution must not be in progress. This is irreversible. `--yes` is required in JSON mode,
    where no interactive prompt is possible.

    Examples:
        vamscli execution permanent-delete my-execution-id --yes
    """
    api_client = _api(ctx)
    if not yes:
        if json_output:
            output_result({"error": "Confirmation required",
                           "message": "Permanently deleting an execution requires the --yes flag",
                           "executionId": execution_id}, json_output=True)
            sys.exit(1)
        click.confirm(
            f"Permanently delete all DynamoDB records for execution '{execution_id}'? "
            "This is irreversible.", abort=True)

    output_status(f"Permanently deleting execution '{execution_id}'...", json_output)
    try:
        result = api_client.permanent_delete_execution(execution_id)
        output_result(_message(result), json_output, success_message="✓ Execution records permanently deleted.")
        return result
    except ExecutionNotFoundError as e:
        output_error(e, json_output, error_type="Execution Not Found")
        raise click.ClickException(str(e))
    except ExecutionInProgressError as e:
        output_error(e, json_output, error_type="Execution In Progress",
                     helpful_message="Abort the execution first, then permanent-delete it.")
        raise click.ClickException(str(e))
    except InvalidExecutionDataError as e:
        output_error(e, json_output, error_type="Invalid Request")
        raise click.ClickException(str(e))
