"""MCP tools for the Asset Data Catalog add-on routes (``/addon/data-catalog/*``).

``register`` is one of the modules ``addon_tools.register_addon_tools`` calls, so ``server.py``
registers these tools after its own and before a fork's. The tools are registered only when the
profile's feature-switch snapshot carries ``FEATURE``, so a deployment without the add-on lists none
of them. Each tool still opens with ``client.require_feature``, which answers the CLI's "not enabled"
message after the profile signs in to a deployment that dropped the add-on while the server ran.

``query_asset_data_catalog`` and ``query_database_data_catalog`` change no catalog or asset data, but each
creates a short-lived query record and runs an Amazon Athena query billed for the data it scans, so they
are not read-only (``BILLED_QUERY``) and stay out of ``autoApprove`` as ``search_nlp`` does. ``reprocess_asset_data_catalog`` and ``cancel_data_catalog_query`` are compute
tools under ``config.enable_writes``. The two list-like reads (query results and resolved files) page
through ``VamsClient.paginate`` by the real list field of each response (``rows`` and ``files``).

The ROS 2 job tools (``*_data_catalog_ros2_job*``) are registered with the add-on but pre-flight their own
switch, ``FEATURE_ASSET_DATA_CATALOG_ROS2_JOBS``, which the deployment publishes while a ROS 2 compute
sub-switch is on, so a deployment without the job routes answers the CLI's "not enabled" message before
any request. The two reads list and read jobs; ``start_data_catalog_ros2_job`` and
``cancel_data_catalog_ros2_job`` are compute tools and ``promote_data_catalog_ros2_job`` a write tool
(it copies outputs into the asset as new file versions), all under ``config.enable_writes``. Promotion is
one bounded batch per call: the tool returns the API's ``nextStart`` for the agent to pass back.

The tool descriptions are written for the agent and held to a budget (Mandatory Rules 11 and 12 of
``tools/VamsMCP/CLAUDE.md``); the add-on's guide is
``documentation/docusaurus-site/docs/developer/addon/asset-data-catalog/``.
"""

from typing import Any, Callable, Dict, List, Optional

from vamscli.addon_constants import (
    DATA_CATALOG_ADDON_DISABLED_MESSAGE,
    DATA_CATALOG_ROS2_JOBS_DISABLED_MESSAGE,
    FEATURE_ASSET_DATA_CATALOG_ADDON,
    FEATURE_ASSET_DATA_CATALOG_ROS2_JOBS,
)

from ..annotations import BILLED_QUERY, COMPUTE, READ, WRITE

# The switch whose presence in the profile's snapshot registers these tools.
FEATURE = FEATURE_ASSET_DATA_CATALOG_ADDON

# The read tool that shows whether a non-read call of these tools took effect, by the first fragment
# of the tool name that matches (addon_tools.addon_outcome_checks).
OUTCOME_CHECKS = (
    # A query tool is not read-only (it creates a query record): the read tool that shows the query it started.
    ("query_asset_data_catalog", "get_data_catalog_query"),
    ("query_database_data_catalog", "get_data_catalog_query"),
    ("data_catalog_query", "get_data_catalog_query"),
    ("asset_data_catalog", "get_asset_data_catalog_status"),
    # A ROS 2 job start, cancel or promote: the job read shows its state, outputs and promotions.
    ("data_catalog_ros2_job", "get_data_catalog_ros2_job"),
)


def register(
    mcp: Any,
    client: Any,
    config: Any,
    tool_result: Callable[[Callable[..., Any]], Callable[..., Any]],
) -> None:
    """Register the Asset Data Catalog tools on ``mcp``: the reads always, the compute tools under
    ``config.enable_writes``."""

    # --- Read tools (always registered) -----------------------------------

    @mcp.tool(title="Get an asset's data catalog status", annotations=READ)
    @tool_result
    def get_asset_data_catalog_status(database_id: str, asset_id: str) -> Dict[str, Any]:
        """Use to see whether an asset's data catalog is built and current. Returns `catalogStatus`
        (notEnabled, building, ready, deregistered, failed), `failureReason` and, when the pipeline recorded one, `failureDetail` (plain text naming the cause; for a
        folder conflict how many objects in the asset's .vams-catalog/ folder are not catalog files, never their names), the last build's
        `lastCatalogCompletedAt` and the asset's `tables`. When the catalog is ready but only `file_index` exists,
        `noTableReason` says why: `dataFilesAtAssetRoot` (with `rootDataFileCount`; a root file never forms a
        table, so move the files to a folder under the asset), `dataFilesSkipped` (with `folderDataFileCount`; the
        last run skipped them, and its catalog report says why) or `noLiveFiles` (no live file outside .vams-catalog/,
        for example every file archived). Read it before querying the asset and after
        reprocess_asset_data_catalog to see whether the rebuild finished."""
        client.require_feature(FEATURE_ASSET_DATA_CATALOG_ADDON, DATA_CATALOG_ADDON_DISABLED_MESSAGE)
        return client.api.get_asset_data_catalog_status(database_id, asset_id)

    @mcp.tool(title="Get an asset's data catalog schema", annotations=READ)
    @tool_result
    def get_asset_data_catalog_schema(database_id: str, asset_id: str) -> Dict[str, Any]:
        """Use before query_asset_data_catalog to read the tables and columns (name, type) of one asset's
        data catalog. `table` and each column name in a query must come from this answer."""
        client.require_feature(FEATURE_ASSET_DATA_CATALOG_ADDON, DATA_CATALOG_ADDON_DISABLED_MESSAGE)
        return client.api.get_asset_data_catalog_schema(database_id, asset_id)

    @mcp.tool(title="Get a database's data catalog schema", annotations=READ)
    @tool_result
    def get_database_data_catalog_schema(database_id: str) -> Dict[str, Any]:
        """Use before query_database_data_catalog to read the combined schema of the cataloged assets of one
        database: the tables and columns a database-wide query may name, and `catalogedAssetCount`, the number of
        cataloged assets the caller may read. When `catalogedAssetCountTruncated` is true the count stopped at a
        limit, so it is a lower bound ("at least")."""
        client.require_feature(FEATURE_ASSET_DATA_CATALOG_ADDON, DATA_CATALOG_ADDON_DISABLED_MESSAGE)
        return client.api.get_database_data_catalog_schema(database_id)

    @mcp.tool(title="Get a data catalog query", annotations=READ)
    @tool_result
    def get_data_catalog_query(query_id: str) -> Dict[str, Any]:
        """Use to read the state of a data catalog query started by query_asset_data_catalog or
        query_database_data_catalog: its `status` (QUEUED, RUNNING, SUCCEEDED, FAILED, CANCELLED), `scope`,
        `mode` and, on a failure, `code` and `message`. Poll it until it succeeds, then read the rows with
        get_data_catalog_query_results. Only the user who started a query can read it; any other id is not
        found."""
        client.require_feature(FEATURE_ASSET_DATA_CATALOG_ADDON, DATA_CATALOG_ADDON_DISABLED_MESSAGE)
        return client.api.get_data_catalog_query(query_id)

    @mcp.tool(title="Query an asset's data catalog tables", annotations=BILLED_QUERY)
    @tool_result
    def query_asset_data_catalog(database_id: str, asset_id: str, query: Dict[str, Any]) -> Dict[str, Any]:
        """Use to start a query on one asset's data catalog tables. It creates a short-lived query record and is
        billed for the data it scans, so it is not read-only and not auto-approved. `query` is the JSON DSL, never SQL (a `sql` key is
        ignored): `{table, select: [{kind: "column", ref: {column}} | {kind: "aggregate", fn, ref, as}], where,
        groupBy, orderBy, limit, mode: "rows"|"aggregate"|"files"}`; `where` nests `and`/`or`/`not`/`cmp`/`in`/
        `between`/`null`/`text`/`timeRange` nodes. Name tables and columns from get_asset_data_catalog_schema.
        Returns `queryId`, `status` and `warnings`: poll get_data_catalog_query, then read get_data_catalog_query_results
        (or resolve_data_catalog_query_files for `files` mode). A warning on the answer describes what the scope
        left out and withholds no row the tool returns. Errors: DATA_CATALOG_CONCURRENCY_LIMIT means retry
        after `retryAfterSeconds`; DATA_CATALOG_BYTES_BUDGET_EXCEEDED means wait for the next hour."""
        client.require_feature(FEATURE_ASSET_DATA_CATALOG_ADDON, DATA_CATALOG_ADDON_DISABLED_MESSAGE)
        return client.api.query_asset_data_catalog(database_id, asset_id, query)

    @mcp.tool(title="Query a database's data catalog tables", annotations=BILLED_QUERY)
    @tool_result
    def query_database_data_catalog(database_id: str, query: Dict[str, Any]) -> Dict[str, Any]:
        """Use to start a query across the cataloged assets of one database. It creates a short-lived query record
        and is billed for the data it scans, so it is not read-only and not auto-approved. `query` is the JSON DSL, never SQL (a `sql`
        key is ignored): `{table, select, where, groupBy, orderBy, limit, mode: "rows"|"aggregate"|"files"}`
        with the nodes of query_asset_data_catalog. Name tables and columns from
        get_database_data_catalog_schema. Returns `queryId`, `status` and `warnings`: poll get_data_catalog_query, then read
        get_data_catalog_query_results (or resolve_data_catalog_query_files for `files` mode). A warning on the
        answer describes what the scope left out and withholds no row the tool returns. Errors:
        DATA_CATALOG_CONCURRENCY_LIMIT means retry after `retryAfterSeconds`;
        DATA_CATALOG_BYTES_BUDGET_EXCEEDED means wait for the next hour; DATA_CATALOG_SCOPE_TOO_LARGE means
        narrow the query."""
        client.require_feature(FEATURE_ASSET_DATA_CATALOG_ADDON, DATA_CATALOG_ADDON_DISABLED_MESSAGE)
        return client.api.query_database_data_catalog(database_id, query)

    @mcp.tool(title="Get data catalog query results", annotations=READ)
    @tool_result
    def get_data_catalog_query_results(
        query_id: str, max_items: Optional[int] = None, starting_token: Optional[str] = None
    ) -> Dict[str, Any]:
        """Use to read the rows of a succeeded data catalog query. Returns `columns` (name, type), `Items` (rows,
        each a list in column order; integers above 2^53 are strings), `count`, `pages`, `warnings` and
        `resultTruncated`. `resultTruncated: true` means the row limit cut the result, or the API could not confirm it
        did not, so the rows may not be the full answer even when the walk completed. Each `warnings` entry says
        what the rows leave out: `truncated:assets` (a database-wide query read only the first assets of a
        scope over the asset cap; the other assets are left out), `truncated:cells` (values cut at 2,048
        characters), `truncated:rows` (rows of archived, no longer live, uncataloged or unreadable assets were
        dropped), `excluded:quarantined` (quarantined assets left out), `order:perChunk` (rows ordered within
        a chunk only). A warning withholds no row the tool returns. The walk stops at `max_items` or `max_pages`,
        whichever comes first, then sets `truncated` and a `note` and returns `NextToken`: pass it back as
        `starting_token` to read on; rows past the bound are not part of the answer."""
        client.require_feature(FEATURE_ASSET_DATA_CATALOG_ADDON, DATA_CATALOG_ADDON_DISABLED_MESSAGE)
        columns: List[Any] = []
        warnings: List[Any] = []
        state = {"resultTruncated": False}

        def fetch(params: Dict[str, Any]) -> Dict[str, Any]:
            page = client.api.get_data_catalog_query_results(
                query_id, starting_token=params.get("startingToken"), page_size=params.get("pageSize")
            )
            if not columns:
                columns.extend(page.get("columns") or [])
            for warning in page.get("warnings") or []:
                if warning not in warnings:
                    warnings.append(warning)
            if page.get("truncated"):
                state["resultTruncated"] = True
            return page

        walked = client.paginate(fetch, max_items=max_items, items_key="rows", starting_token=starting_token)
        return {"columns": columns, "warnings": warnings, "resultTruncated": state["resultTruncated"], **walked}

    @mcp.tool(title="Resolve a data catalog query's files", annotations=READ)
    @tool_result
    def resolve_data_catalog_query_files(
        query_id: str, max_items: Optional[int] = None, starting_token: Optional[str] = None
    ) -> Dict[str, Any]:
        """Use to list the asset files a succeeded `files`-mode data catalog query matched. Returns `Items` (the
        files: `databaseId`, `assetId`, `relativeFileKey`, `versionId`), `count` and
        `pages`. The walk stops at `max_items` or `max_pages`, whichever comes first, then sets `truncated` and
        a `note` and returns `NextToken`: pass it back as `starting_token` to read on; files past the bound are
        not part of the answer. Another query mode answers a refusal."""
        client.require_feature(FEATURE_ASSET_DATA_CATALOG_ADDON, DATA_CATALOG_ADDON_DISABLED_MESSAGE)

        def fetch(params: Dict[str, Any]) -> Dict[str, Any]:
            return client.api.resolve_data_catalog_query_files(
                query_id, starting_token=params.get("startingToken"), page_size=params.get("pageSize")
            )

        return client.paginate(fetch, max_items=max_items, items_key="files", starting_token=starting_token)

    @mcp.tool(title="List an asset's ROS 2 jobs", annotations=READ)
    @tool_result
    def list_data_catalog_ros2_jobs(database_id: str, asset_id: str) -> Dict[str, Any]:
        """Use to list an asset's ROS 2 jobs, newest first. Each job has `jobId`, `kind` (camera, pointCloud,
        conversion), `state` (submitted, running, succeeded, capped, failed, cancelled), `relativeFileKey` of
        the bag, `reason` on a failure, `outputCount` and `outputBytes`. `truncated: true` means older jobs were
        left out. Read one job with get_data_catalog_ros2_job."""
        client.require_feature(FEATURE_ASSET_DATA_CATALOG_ROS2_JOBS, DATA_CATALOG_ROS2_JOBS_DISABLED_MESSAGE)
        return client.api.list_data_catalog_ros2_jobs(database_id, asset_id)

    @mcp.tool(title="Get a ROS 2 job", annotations=READ)
    @tool_result
    def get_data_catalog_ros2_job(
        database_id: str, asset_id: str, job_id: str, outputs_start: Optional[int] = None
    ) -> Dict[str, Any]:
        """Use to read one ROS 2 job: its `state`, `reason`, `stats` (the job's report), `promotions` and one
        page of `outputs` (`key` under the job's output folder, `bytes`). When `outputsNextStart` is present,
        pass it back as `outputs_start` for the next page. Poll it after start_data_catalog_ros2_job until the
        state is succeeded, capped, failed or cancelled; only a succeeded or capped job can be promoted."""
        client.require_feature(FEATURE_ASSET_DATA_CATALOG_ROS2_JOBS, DATA_CATALOG_ROS2_JOBS_DISABLED_MESSAGE)
        return client.api.get_data_catalog_ros2_job(database_id, asset_id, job_id, outputs_start=outputs_start)

    # --- Compute tools (require VAMS_ENABLE_WRITES) -----------------------

    if config.enable_writes:

        @mcp.tool(title="Reprocess an asset's data catalog", annotations=COMPUTE)
        @tool_result
        def reprocess_asset_data_catalog(
            database_id: str, asset_id: str, relative_file_key: Optional[str] = None
        ) -> Dict[str, Any]:
            """Use to queue a rebuild of an asset's data catalog, or of one file of it
            (`relative_file_key`). It starts a catalog pipeline run, which is billed compute, so it is not
            auto-approved. Returns `runId` and `status`: `queued`, or `alreadyQueued`, which returns the pending
            run and queues nothing. Read the outcome with get_asset_data_catalog_status."""
            client.require_feature(FEATURE_ASSET_DATA_CATALOG_ADDON, DATA_CATALOG_ADDON_DISABLED_MESSAGE)
            return client.api.reprocess_asset_data_catalog(database_id, asset_id, relative_file_key)

        @mcp.tool(title="Cancel a data catalog query", annotations=COMPUTE)
        @tool_result
        def cancel_data_catalog_query(query_id: str) -> Dict[str, Any]:
            """Use to cancel a data catalog query you started and free its query slot. Only the user
            who started a query can cancel it. Read the outcome with get_data_catalog_query."""
            client.require_feature(FEATURE_ASSET_DATA_CATALOG_ADDON, DATA_CATALOG_ADDON_DISABLED_MESSAGE)
            return client.api.cancel_data_catalog_query(query_id)

        @mcp.tool(title="Start a ROS 2 job", annotations=COMPUTE)
        @tool_result
        def start_data_catalog_ros2_job(
            database_id: str,
            asset_id: str,
            kind: str,
            relative_file_key: str,
            version_id: Optional[str] = None,
            params: Optional[Dict[str, Any]] = None,
            caps: Optional[Dict[str, int]] = None,
        ) -> Dict[str, Any]:
            """Use to start a ROS 2 job on one bag (.mcap, .db3, .db3.zstd) of an asset: `kind` camera (images
            from camera topics), pointCloud (LAS from PointCloud2 topics) or conversion (`params.operation`
            convert, split or merge, to MCAP). It runs billed batch compute, so it is not auto-approved, and
            writes only under the asset's `.vams-catalog/ros2/<jobId>/` folder. `params` holds the kind's options
            (`topics`; for a split `startNs`, `endNs`, `segmentSeconds`; for a merge `mergeWith`); `caps` may
            only lower the deployment's caps. Returns the job (`jobId`, `state` submitted): poll
            get_data_catalog_ros2_job. Errors: ROS2_KIND_NOT_ENABLED means the deployment does not run that
            kind; ROS2_ACTIVE_JOB_LIMIT means wait for one of the asset's jobs to end."""
            client.require_feature(FEATURE_ASSET_DATA_CATALOG_ROS2_JOBS, DATA_CATALOG_ROS2_JOBS_DISABLED_MESSAGE)
            body: Dict[str, Any] = {"kind": kind, "relativeFileKey": relative_file_key}
            if version_id is not None:
                body["versionId"] = version_id
            if params is not None:
                body["params"] = params
            if caps is not None:
                body["caps"] = caps
            return client.api.start_data_catalog_ros2_job(database_id, asset_id, body)

        @mcp.tool(title="Cancel a ROS 2 job", annotations=COMPUTE)
        @tool_result
        def cancel_data_catalog_ros2_job(database_id: str, asset_id: str, job_id: str) -> Dict[str, Any]:
            """Use to cancel a submitted or running ROS 2 job and stop its compute. A job that has ended
            answers a refusal. Only the user who started the job, or a caller who may also update the asset,
            can cancel it; for anyone else the job is not found. Outputs the job already wrote stay in its
            folder until the job record expires. Read the outcome with get_data_catalog_ros2_job."""
            client.require_feature(FEATURE_ASSET_DATA_CATALOG_ROS2_JOBS, DATA_CATALOG_ROS2_JOBS_DISABLED_MESSAGE)
            return client.api.cancel_data_catalog_ros2_job(database_id, asset_id, job_id)

        @mcp.tool(title="Promote a ROS 2 job's outputs", annotations=WRITE)
        @tool_result
        def promote_data_catalog_ros2_job(
            database_id: str,
            asset_id: str,
            job_id: str,
            destination_folder: Optional[str] = None,
            keys: Optional[List[str]] = None,
            start: Optional[int] = None,
        ) -> Dict[str, Any]:
            """Use to copy a succeeded or capped ROS 2 job's outputs into a folder of the asset as new file
            versions, so versioning, quarantine and distribution apply. `destination_folder` defaults to a
            folder beside the bag and may not be under `.vams-catalog/`; `keys` limits it to some outputs. One call
            copies one batch: when the answer has `nextStart`, call again with it as `start` and the same
            folder. It never overwrites: a first call into a folder that holds files is refused. Only the user
            who started the job, or a caller who may also update the asset, can promote it (else not found).
            Returns `copied` (the list of output keys this call copied, not a count), `skipped` (each with a
            `reason`) and `total` (the outputs of the whole promotion)."""
            client.require_feature(FEATURE_ASSET_DATA_CATALOG_ROS2_JOBS, DATA_CATALOG_ROS2_JOBS_DISABLED_MESSAGE)
            body: Dict[str, Any] = {}
            if destination_folder is not None:
                body["destinationFolder"] = destination_folder
            if keys is not None:
                body["keys"] = keys
            return client.api.promote_data_catalog_ros2_job(database_id, asset_id, job_id, body, start=start)
