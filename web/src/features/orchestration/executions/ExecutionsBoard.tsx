/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useState, useMemo } from "react";
import { executionDuration } from "./executionDuration";
import { useNavigate, useSearchParams } from "react-router-dom";
import { type ColumnDef } from "@tanstack/react-table";
import DataTable from "../components/DataTable";
import StatusBadge from "../components/StatusBadge";
import Dialog from "../components/Dialog";
import ExecutionRowActions from "./ExecutionRowActions";
import ExecutionQuickView from "./ExecutionQuickView";
import ExecutionOutputTypeBadges from "./ExecutionOutputTypeBadges";
import ExecuteWorkflowButton from "./ExecuteWorkflowButton";
import { control, btnSecondary } from "../components/controlStyles";
import { BusyButton, BusyInput } from "../components/BusyControls";
import LoadMoreButton from "../components/LoadMoreButton";
import RefreshButton from "../components/RefreshButton";
import SearchInput from "../components/SearchInput";
import Breadcrumb from "../components/Breadcrumb";
import { controlNamed, rowActionsTrigger, useRemovedRowRef } from "../components/useReturnFocus";
import {
    useExecutions,
    useExecutionActions,
    useAllWorkflows,
    useDatabases,
    useWorkflow,
    type ExecutionScope,
} from "../api/queries";
import { useAllowedRoutes } from "../permissions/useAllowedRoutes";
import ExecutionQueuePanel from "./ExecutionQueuePanel";
import { useToast, toastErrorMessage } from "../components/ToastProvider";
import { appCache } from "../../../services/appCache";
import { isZipDownloadsEnabled } from "../../../components/zipDownloads/zipDownloads";
import {
    featuresEnabled,
    normalizeFeaturesEnabled,
} from "../../../common/constants/featuresEnabled";
import type { Execution, NotAbortableSubExecution } from "../types";
import { resourceTypeLabel } from "./resourceTypeLabels";

interface ExecutionsBoardProps {
    scope: ExecutionScope;
    /** Offer "Execute workflow" (default true); the asset tab turns it off for an archived asset. */
    allowExecute?: boolean;
}

// Lower bound for a custom range whose "from" side is left empty, meaning "everything up to the
// chosen end date".
const OPEN_ENDED_RANGE_START = "1970-01-01T00:00:00Z";

/** The accessible name of the board's search box (SearchInput's default). */
const SEARCH_LABEL = "Search";

/**
 * URL query parameter (inside the HashRouter location) holding the "Show system runs" choice, and the
 * list query parameter it is sent as. Absent means "the server's default": system workflow runs are
 * hidden, except on a list scoped to one system workflow, a system trigger value (System-<Identifier>)
 * or an execution group, where the server shows them and says so in the response's `includeSystem`.
 */
export const INCLUDE_SYSTEM_PARAM = "includeSystem";

/**
 * Status-filter choice that keeps every status but SKIPPED. Sent as the list API's
 * `excludeStatus=SKIPPED`, which drops those rows before the page is cut, so pages stay full.
 */
export const EXCLUDE_SKIPPED_FILTER = "__ALL_EXCEPT_SKIPPED__";

/**
 * The Status cell. A SKIPPED record also shows how many trigger launches it counts and, on hover and
 * for screen readers, the reason the API gave.
 */
export const ExecutionStatusCell: React.FC<{ execution: Execution }> = ({ execution }) => {
    if (execution.executionStatus !== "SKIPPED") {
        return <StatusBadge status={execution.executionStatus} />;
    }
    const count = execution.skippedLaunchCount ?? 0;
    const launches = count === 1 ? "1 launch" : `${count} launches`;
    return (
        <span
            className="inline-flex flex-col gap-0.5"
            title={execution.skipReason || undefined}
            data-testid="skipped-status"
        >
            <StatusBadge status="SKIPPED" />
            <span className="text-xs text-text-secondary">
                {launches} skipped
                {execution.skipReason && <span className="sr-only">: {execution.skipReason}</span>}
            </span>
        </span>
    );
};

/**
 * One line naming the registered sub-processes an abort left running because VAMS cannot stop their
 * type: "2 sub-processes were left running because VAMS cannot stop their type: Mock Slurm job
 * (slurmJob, in MockTrain); ...". A group abort's entries carry the member `executionId`, which
 * prefixes the entry the way the group's warnings are prefixed: "<executionId>: Mock Slurm job
 * (slurmJob, in MockTrain)". Rendered ahead of the server's free-text warnings.
 */
export const notAbortableSummary = (entries: NotAbortableSubExecution[]): string => {
    const named = entries.map((e) => {
        const member = e.executionId ? `${e.executionId}: ` : "";
        const name = e.label || e.locator || e.resourceType;
        const type = resourceTypeLabel(e.resourceType);
        const stage = e.stageName ? `, in ${e.stageName}` : "";
        return `${member}${name} (${type}${stage})`;
    });
    const count =
        entries.length === 1 ? "1 sub-process was" : `${entries.length} sub-processes were`;
    return `${count} left running because VAMS cannot stop their type: ${named.join("; ")}.`;
};

const ExecutionsBoard: React.FC<ExecutionsBoardProps> = ({ scope, allowExecute = true }) => {
    const toast = useToast();
    const navigate = useNavigate();
    const [quickViewExecutionId, setQuickViewExecutionId] = useState<string | null>(null);
    // The group id is captured with the row so a list refetch (poll / mutation invalidation) while
    // the dialog is open cannot downgrade a group abort to a single-execution abort.
    const [abortConfirm, setAbortConfirm] = useState<{
        executionId: string;
        isGroup: boolean;
        executionGroupId?: string;
    } | null>(null);
    const [deleteConfirm, setDeleteConfirm] = useState<string | null>(null);
    const [deleteTypedValue, setDeleteTypedValue] = useState("");
    // The abort and delete confirmations open from a row's menu, so they return focus to that row's
    // actions button, or to the search box once the action has taken the row off the list. The
    // quick view returns focus to the row that opened it, or to the row's actions button when its
    // menu opened it.
    const boardRef = React.useRef<HTMLDivElement>(null);
    const abortedRowRef = useRemovedRowRef<string>(abortConfirm);
    const deletedRowRef = useRemovedRowRef<string>(deleteConfirm);
    const rowActionsOr = (executionId: string) =>
        rowActionsTrigger(boardRef.current, executionId) ??
        controlNamed(boardRef.current, SEARCH_LABEL);
    const returnFocusAfter =
        (removedRef: React.MutableRefObject<string | null>, executionId: string) => () =>
            removedRef.current === executionId
                ? controlNamed(boardRef.current, SEARCH_LABEL)
                : rowActionsOr(executionId);
    // Failure message from the last abort / rerun / permanent-delete attempt. Shown inside the
    // confirmation dialog that triggered it (the dialog stays open so the action can be retried or
    // cancelled), and in a page-level banner for rerun, which has no dialog.
    const [actionError, setActionError] = useState<string | null>(null);
    // Notices from a successful action's own response. An abort that could not stop a registered
    // sub-process leaves a Batch or Deadline Cloud job running after the execution reads ABORTED, so
    // the record has to outlive the toast that announced it.
    const [actionWarnings, setActionWarnings] = useState<string[]>([]);
    const [searchText, setSearchText] = useState("");
    const [statusFilter, setStatusFilter] = useState("");
    const [triggerFilter, setTriggerFilter] = useState("");
    // A System-Reindex run is started only by the vector-search reindexer and a System-ZipDownload run
    // only by Download as Zip, so the trigger filter offers each value only on a deployment with that
    // feature on.
    const [vectorSearchEnabled] = useState(() =>
        normalizeFeaturesEnabled(appCache.getItem("config")?.featuresEnabled).includes(
            featuresEnabled.VECTORSEARCH
        )
    );
    const [zipDownloadsEnabled] = useState(() => isZipDownloadsEnabled());
    const [uploadSessionsEnabled] = useState(() =>
        normalizeFeaturesEnabled(appCache.getItem("config")?.featuresEnabled).includes(
            featuresEnabled.UPLOADSESSIONS
        )
    );
    // Workflow-database / workflow filters. Only meaningful in the global scope: a WORKFLOW-scoped
    // board already has these pinned by the scope (see useExecutions), so the controls are hidden
    // there rather than offering a choice that would be overridden.
    const [workflowDatabaseFilter, setWorkflowDatabaseFilter] = useState("");
    const [workflowFilter, setWorkflowFilter] = useState("");
    // The asset tab's workflow filter, held as the composite "databaseId:workflowId" so ONE
    // dropdown carries both halves and the value splits back into the two request filters below.
    // Kept separate from the two global controls because the asset tab has no workflow-database
    // dropdown to pair with. A workflow id is unique across every database, so the database half
    // narrows rather than disambiguates; it is read off the row so it is the workflow's own, since
    // any other value silently empties the result.
    const [assetWorkflowFilter, setAssetWorkflowFilter] = useState("");
    // Time-window filter (executions started within the window). A preset ("90"/"120"/"180" days)
    // resolves to a filterStartDate N days before now; "custom" reveals an explicit from/to date
    // range. Default is the last 90 days (matching the backend default).
    const [dateWindow, setDateWindow] = useState<"90" | "120" | "180" | "custom">("90");
    const [startDateFilter, setStartDateFilter] = useState("");
    const [endDateFilter, setEndDateFilter] = useState("");
    // "Show system runs" lives in the URL so a shared or reloaded link keeps it. Only an explicit
    // "true" / "false" is sent; anything else leaves the server's default in force.
    const [searchParams, setSearchParams] = useSearchParams();
    const includeSystemParam = searchParams.get(INCLUDE_SYSTEM_PARAM);
    const includeSystemExplicit =
        includeSystemParam === "true" ? true : includeSystemParam === "false" ? false : undefined;

    // Server-side filters (the global-list handler AND-s these; empty values are omitted).
    // The backend already defaults to 90 days, so the "90" preset sends no explicit start date.
    const filters = useMemo(() => {
        const f: Record<string, string> = {};
        if (statusFilter === EXCLUDE_SKIPPED_FILTER) f.excludeStatus = "SKIPPED";
        else if (statusFilter) f.status = statusFilter;
        if (triggerFilter) f.triggerType = triggerFilter;
        if (workflowDatabaseFilter) f.workflowDatabaseId = workflowDatabaseFilter;
        // The global workflow filter holds the composite "databaseId:workflowId" of the chosen
        // option, so it sends the workflow's own database even when "All workflow databases" is
        // selected. The server treats a list as scoped to one workflow (and shows a system
        // workflow's runs by default) only when both halves arrive.
        if (workflowFilter) {
            const separator = workflowFilter.indexOf(":");
            f.workflowDatabaseId = workflowFilter.slice(0, separator);
            f.workflowId = workflowFilter.slice(separator + 1);
        }
        // The asset tab sends both halves of the composite together. The backend matches these two
        // per field rather than as a joined key, so sending only one would not narrow to a single
        // workflow when two databases happen to share a workflow id.
        if (assetWorkflowFilter) {
            const separator = assetWorkflowFilter.indexOf(":");
            f.workflowDatabaseId = assetWorkflowFilter.slice(0, separator);
            f.workflowId = assetWorkflowFilter.slice(separator + 1);
        }
        if (dateWindow === "custom") {
            // The lower bound is always sent. The server applies its own 90-day floor when none
            // arrives, so an end-only range ("everything before X") would otherwise come back
            // silently clipped to the last 90 days — and inverted against an older end date, which
            // the key-range BETWEEN rejects.
            f.filterStartDate = startDateFilter
                ? `${startDateFilter}T00:00:00Z`
                : OPEN_ENDED_RANGE_START;
            if (endDateFilter) f.filterEndDate = `${endDateFilter}T23:59:59Z`;
        } else if (dateWindow !== "90") {
            // 120 / 180 day presets: N days before now (the 90-day default needs no override).
            const cutoff = new Date(Date.now() - Number(dateWindow) * 24 * 60 * 60 * 1000);
            f.filterStartDate = cutoff.toISOString().replace(/\.\d{3}Z$/, "Z");
        }
        if (includeSystemExplicit !== undefined) {
            f[INCLUDE_SYSTEM_PARAM] = includeSystemExplicit ? "true" : "false";
        }
        return f;
    }, [
        includeSystemExplicit,
        statusFilter,
        triggerFilter,
        workflowDatabaseFilter,
        workflowFilter,
        assetWorkflowFilter,
        dateWindow,
        startDateFilter,
        endDateFilter,
    ]);

    // Only the global board offers workflow/database filters: useExecutions pins both from the scope
    // for asset- and workflow-scoped boards, so a control there would be silently overridden.
    const isGlobalScope = scope.kind === "global";
    // The asset tab gets a workflow filter too, built from the workflows that actually ran on this
    // asset (see assetWorkflowOptions). A workflow-scoped board is excluded: it is already pinned to
    // one workflow, so a picker there could only re-select what is already in force.
    const isAssetScope = scope.kind === "asset";
    // Only fetched for the workflow-scoped board, to label its breadcrumb.
    const { data: scopedWorkflow } = useWorkflow(
        scope.kind === "workflow" ? scope.databaseId : "",
        scope.kind === "workflow" ? scope.workflowId : ""
    );
    const scopedWorkflowName =
        scope.kind === "workflow" ? (scopedWorkflow as any)?.workflowName || scope.workflowId : "";
    const { data: allDatabases } = useDatabases(isGlobalScope);
    // Global scope narrows the workflow list to the chosen database. The asset tab passes no database
    // (its executions can come from workflows in any of them) and uses this only to put NAMES on the
    // ids its rows carry — an execution row has workflowId but no workflowName.
    const { data: allWorkflows } = useAllWorkflows(
        isGlobalScope ? workflowDatabaseFilter || undefined : undefined,
        undefined,
        isGlobalScope || isAssetScope
    );

    // Database ids for the filter: the databases the caller can see, unioned with any id already
    // present on a loaded row (mirrors WorkflowsPage) so a row's database is always selectable.
    const databaseOptions = React.useMemo(() => {
        if (!isGlobalScope) return [] as string[];
        const ids = new Set<string>();
        (allDatabases || []).forEach((d: any) => d?.databaseId && ids.add(d.databaseId));
        return Array.from(ids).sort();
    }, [allDatabases, isGlobalScope]);

    // Workflows for the filter, narrowed to the selected database when one is chosen.
    const workflowOptions = React.useMemo(() => {
        if (!isGlobalScope) return [] as any[];
        return [...(allWorkflows || [])].sort((a: any, b: any) =>
            (a.workflowName || a.workflowId).localeCompare(b.workflowName || b.workflowId)
        );
    }, [allWorkflows, isGlobalScope]);

    // Composite key -> display name for every workflow the caller can see, so the asset tab can
    // label a row's ids. Rows carry ids only.
    const workflowNamesByKey = React.useMemo(() => {
        const map = new Map<string, string>();
        (allWorkflows || []).forEach((w: any) => {
            if (w?.workflowId) {
                map.set(`${w.databaseId}:${w.workflowId}`, w.workflowName || w.workflowId);
            }
        });
        return map;
    }, [allWorkflows]);

    // The asset tab's workflow choices, ACCUMULATED across loads rather than recomputed from the
    // rows currently on screen.
    //
    // This has to accumulate. The filter is applied server-side, so the moment a workflow is chosen
    // the response contains only that workflow's executions — recomputing options from those rows
    // would collapse the dropdown to the single selected entry, stranding the user with no way back
    // to another workflow without first clearing the filter. Growing a set instead keeps every
    // workflow seen in this asset's history selectable. Paging in more rows with "Load more" adds to
    // it for the same reason.
    const [seenAssetWorkflows, setSeenAssetWorkflows] = useState<Map<string, string>>(new Map());

    const {
        data,
        isLoading,
        error: loadError,
        fetchNextPage,
        hasNextPage,
        isFetchingNextPage,
        refetch,
        isFetching,
    } = useExecutions(scope, filters, {});
    const { abortExecution, rerunExecution, permanentDeleteExecution } = useExecutionActions();
    const { can } = useAllowedRoutes();
    // `can` is a fresh closure on each render, and it feeds the column definitions. Reading it
    // through a ref keeps the definitions stable across a poll, which is what keeps an open row
    // action menu from being unmounted mid-click.
    const canRef = React.useRef(can);
    canRef.current = can;
    const canStable = React.useCallback(
        (method: string, pathTemplate: string) => canRef.current(method, pathTemplate),
        []
    );

    const executions = React.useMemo(
        // A page without an Items array contributes no rows rather than an undefined row.
        () =>
            data?.pages?.flatMap((page: any) => (Array.isArray(page?.Items) ? page.Items : [])) ??
            [],
        [data]
    );

    // Page-level notices from the list endpoint. A page that hit the per-page asset-resolution bound
    // withholds rows it could not evaluate and says so here; without it a short page is
    // indistinguishable from a window in which almost nothing ran.
    const listWarnings = React.useMemo(() => {
        const seen: string[] = [];
        (data?.pages || []).forEach((page: any) => {
            (Array.isArray(page?.warnings) ? page.warnings : []).forEach((w: string) => {
                if (w && !seen.includes(w)) seen.push(w);
            });
        });
        return seen;
    }, [data]);

    // Whether the loaded list includes system workflow runs: the user's explicit choice, else what
    // the server reports it applied (it shows them by default on a list scoped to one system
    // workflow). The board never works the default out itself.
    const firstPage = data?.pages?.[0] as { includeSystem?: boolean } | undefined;
    const serverIncludeSystem = firstPage?.includeSystem === true;
    const showSystemRuns = includeSystemExplicit ?? serverIncludeSystem;
    const setShowSystemRuns = (show: boolean) => {
        setSearchParams(
            (previous) => {
                const next = new URLSearchParams(previous);
                // Unticking only needs an explicit "false" when the server's default would show
                // them; otherwise the parameter is dropped and the default (hidden) applies.
                if (show) next.set(INCLUDE_SYSTEM_PARAM, "true");
                else if (serverIncludeSystem) next.set(INCLUDE_SYSTEM_PARAM, "false");
                else next.delete(INCLUDE_SYSTEM_PARAM);
                return next;
            },
            { replace: true }
        );
    };

    // Fold whatever workflows the loaded rows reveal into the accumulated option set (asset tab
    // only). Rows carry ids, so the label comes from the workflow list when it is available and falls
    // back to the id — a workflow that has since been archived or that the caller cannot read still
    // gets a selectable entry rather than vanishing from its own history.
    React.useEffect(() => {
        if (!isAssetScope) return;
        setSeenAssetWorkflows((previous) => {
            let added = false;
            const next = new Map(previous);
            executions.forEach((e: any) => {
                if (!e?.workflowId) return;
                const key = `${e.workflowDatabaseId || ""}:${e.workflowId}`;
                const label = workflowNamesByKey.get(key) || e.workflowId;
                if (next.get(key) !== label) {
                    next.set(key, label);
                    added = true;
                }
            });
            // Returning the same reference when nothing changed keeps this from re-rendering on
            // every 5s poll of an unchanged list.
            return added ? next : previous;
        });
    }, [executions, isAssetScope, workflowNamesByKey]);

    // Sorted by label, with the id-only fallbacks ordering alongside names.
    const assetWorkflowOptions = React.useMemo(
        () => Array.from(seenAssetWorkflows.entries()).sort((a, b) => a[1].localeCompare(b[1])),
        [seenAssetWorkflows]
    );

    // Sort: non-terminal first, then by start date descending
    const sortedExecutions = useMemo(() => {
        const terminal = ["SUCCEEDED", "FAILED", "ABORTED", "TIMED_OUT", "COMPLETE"];
        const nonTerminal = ["NEW", "QUEUED", "RUNNING"];

        return [...executions].sort((a, b) => {
            const aIsNonTerminal = nonTerminal.includes(a.executionStatus);
            const bIsNonTerminal = nonTerminal.includes(b.executionStatus);

            // Non-terminal rows first
            if (aIsNonTerminal && !bIsNonTerminal) return -1;
            if (!aIsNonTerminal && bIsNonTerminal) return 1;

            // Within same terminal status, sort by start date desc
            const aDate = new Date(a.executionStartDate || 0).getTime();
            const bDate = new Date(b.executionStartDate || 0).getTime();
            return bDate - aDate;
        });
    }, [executions]);

    // Client-side text search over the loaded rows (id / workflow / database / group). Server-side
    // filters (status, trigger, date window) are applied via the query; this narrows what's already
    // loaded.
    const visibleExecutions = useMemo(() => {
        const q = searchText.trim().toLowerCase();
        if (!q) return sortedExecutions;
        return sortedExecutions.filter((e) =>
            [e.workflowExecutionId, e.workflowId, e.workflowDatabaseId, e.executionGroupId].some(
                (v) => (v || "").toLowerCase().includes(q)
            )
        );
    }, [sortedExecutions, searchText]);

    // Abort and permanent-delete are raised from a confirm dialog, so their failure also stays inline
    // in that dialog (the message sits next to the action that caused it). The toast is what carries
    // the outcome once the dialog closes, and is the only feedback for actions with no dialog.
    // Surface a load failure once per occurrence; the inline message above stays for reference.
    React.useEffect(() => {
        if (loadError) {
            toast.error("Load failed", {
                description: `Executions: ${toastErrorMessage(loadError)}`,
            });
        }
    }, [loadError, toast]);

    const handleAbort = async (executionId: string, groupId?: string) => {
        setActionError(null);
        try {
            const result: any = await abortExecution.mutateAsync({ executionId, groupId });
            // An aborted execution leaves the status it was filtered on as the list re-reads.
            if (statusFilter) abortedRowRef.current = executionId;
            setAbortConfirm(null);
            // The abort response carries `warnings` when a registered sub-process could not be
            // stopped, and `notAbortable` for the sub-processes of a type VAMS cannot stop at all. The
            // execution still reads ABORTED, so without surfacing these the compute left running is
            // invisible — which is the opposite of what the operator asked for. The structured list
            // is summarised into one leading line; the free-text warnings follow it.
            const notAbortable: NotAbortableSubExecution[] = Array.isArray(result?.notAbortable)
                ? result.notAbortable
                : [];
            const warnings: string[] = [
                ...(notAbortable.length ? [notAbortableSummary(notAbortable)] : []),
                ...(Array.isArray(result?.warnings) ? result.warnings : []),
            ];
            setActionWarnings(warnings);
            // A large group is aborted in bounded passes: the API answers `moreRemaining` when active
            // members are left, and says so here instead of claiming the whole group was stopped.
            const moreRemaining = Boolean(groupId && result?.message?.moreRemaining === true);
            const what = groupId
                ? moreRemaining
                    ? `Part of group ${groupId} was signalled to stop. More active executions remain: abort the group again to continue.`
                    : `Every active execution in group ${groupId} was signalled to stop.`
                : `Execution ${executionId.slice(0, 12)}… was signalled to stop.`;
            if (moreRemaining && !warnings.length) {
                toast.warning("Aborting execution group (more remain)", { description: what });
            } else if (warnings.length) {
                toast.warning(
                    groupId ? "Aborting execution group with warnings" : "Aborting with warnings",
                    { description: `${what} ${warnings.join(" ")}` }
                );
            } else {
                toast.success(groupId ? "Aborting execution group" : "Aborting execution", {
                    description: what,
                });
            }
        } catch (err) {
            const message = toastErrorMessage(err, "Failed to abort execution");
            setActionError(message);
            toast.error("Abort failed", { description: message });
        }
    };

    const handleRerun = React.useCallback(
        async (executionId: string, groupId?: string) => {
            setActionError(null);
            try {
                const result: any = await rerunExecution.mutateAsync({
                    executionId,
                    executionGroupId: groupId,
                });
                // The re-run response passes the execute handler's body through, so it carries the NEW
                // execution's id and any non-fatal warnings. Naming the new id matters because the row
                // the user acted on is the OLD execution — without it there is no way to tell which run
                // to watch. Warnings are surfaced rather than dropped: a run that launched with caveats
                // (skipped inputs, say) is not the same as a clean one.
                const newId: string | undefined =
                    result?.executionId || result?.workflowExecutionId;
                const warnings: string[] = Array.isArray(result?.warnings) ? result.warnings : [];
                const parts = [
                    newId ? `New execution ${newId}.` : "A new execution was launched.",
                    // One row, one re-run: the group id is carried onto the new execution as a label
                    // so it files alongside its siblings, and says nothing about them being replayed.
                    groupId
                        ? `Filed under group ${groupId}; the other executions in that group were not re-run.`
                        : "",
                    warnings.length ? `Warnings: ${warnings.join("; ")}` : "",
                ].filter(Boolean);
                if (warnings.length) {
                    // Not a plain success: it started, but with something the operator should read.
                    toast.warning("Re-run started with warnings", { description: parts.join(" ") });
                } else {
                    toast.success("Re-run started", { description: parts.join(" ") });
                }
            } catch (err) {
                const message = toastErrorMessage(err, "Failed to rerun execution");
                setActionError(message);
                toast.error("Re-run failed", { description: message });
            }
        },
        // The mutation object is a new reference on every render while mutateAsync is stable, so the
        // dependency is the function rather than its wrapper.
        [rerunExecution.mutateAsync, toast]
    );

    const handlePermanentDelete = async (executionId: string) => {
        setActionError(null);
        try {
            await permanentDeleteExecution.mutateAsync(executionId);
            deletedRowRef.current = executionId;
            setDeleteConfirm(null);
            setDeleteTypedValue("");
            toast.success("Execution deleted", {
                description: `${executionId.slice(0, 12)}… was permanently removed.`,
            });
        } catch (err) {
            const message = toastErrorMessage(err, "Failed to delete execution");
            setActionError(message);
            toast.error("Delete failed", { description: message });
        }
    };

    const formatDate = (dateStr?: string) => {
        if (!dateStr) return "—";
        try {
            return new Date(dateStr).toLocaleString();
        } catch {
            return dateStr;
        }
    };

    // The generic is on useMemo, not just the variable: with only the variable annotated TS infers
    // the array literal's own union type first and then reports it unassignable, because some
    // members carry `sortingFn` and others do not. Supplying it here gives the literal a
    // contextual type so each member is checked against ColumnDef directly.
    const columns = useMemo<ColumnDef<Execution>[]>(
        () => [
            {
                accessorKey: "executionStatus",
                header: "Status",
                cell: ({ row }) => <ExecutionStatusCell execution={row.original} />,
            },
            {
                accessorKey: "workflowExecutionId",
                header: "Execution ID",
                // Sort as opaque TEXT. The table's default is react-table's `auto`, which picks its
                // `alphanumeric` function for strings — that splits a value into text and number chunks
                // and compares the number chunks numerically, which is what makes "item2" precede
                // "item10". Applied to a 32-hex-character id it is meaningless: the header showed
                // "sorted ascending" while the rows came out in an order matching no column at all.
                sortingFn: "text",
                cell: ({ row }) => (
                    <span className="font-mono text-sm">{row.original.workflowExecutionId}</span>
                ),
            },
            {
                accessorKey: "workflowId",
                header: "Workflow",
                cell: ({ row }) => (
                    <span className="text-sm inline-flex items-center gap-2">
                        {row.original.workflowId}
                        {/* Same badge the Workflows and Pipelines pages give a system record. */}
                        {row.original.isSystem === true && (
                            <span
                                className="px-2 py-0.5 text-xs bg-indigo-100 text-indigo-800 dark:bg-indigo-900 dark:text-indigo-200 rounded"
                                title="A run of a system workflow shipped with the deployment"
                            >
                                System
                            </span>
                        )}
                    </span>
                ),
            },
            {
                accessorKey: "workflowDatabaseId",
                // "Workflow Database" rather than "Database": the row also carries an OUTPUT database,
                // so an unqualified label was ambiguous once that column existed.
                header: "Workflow Database",
                cell: ({ row }) => (
                    <span className="text-sm">{row.original.workflowDatabaseId || "—"}</span>
                ),
            },
            {
                accessorKey: "triggerType",
                header: "Trigger",
                cell: ({ row }) => (
                    <div className="text-sm">
                        <div>{row.original.triggerType || "—"}</div>
                        {row.original.triggeredByUserId && (
                            <div className="text-sm text-text-secondary">
                                {row.original.triggeredByUserId}
                            </div>
                        )}
                    </div>
                ),
            },
            {
                // Output Types on BOTH scopes: the backend threads outputTypes onto the global list
                // (free, from the config row it already reads) AND the per-asset list (via a
                // per-request config-row memo), so unlike the output-target columns below this one is
                // not gated to the global scope. File/Metadata render as static badges; Result opens
                // the lazy full-result surface.
                id: "outputTypes",
                header: "Output Types",
                cell: ({ row }) => (
                    <ExecutionOutputTypeBadges
                        executionId={row.original.workflowExecutionId}
                        outputTypes={row.original.outputTypes}
                    />
                ),
            },
            // Output-target columns, global scope only. The per-asset list is built by joining the
            // execution-inputs rows with the main rows and never reads the configuration row the
            // output target lives on, so on the asset tab these would be permanently blank. Adding
            // them there would cost one extra read per row, which is the N+1 the global list is
            // deliberately shaped to avoid.
            // The inner array carries its own annotation: members of a conditional spread get no
            // contextual type from the outer literal, so `accessorKey` and `sortingFn` widen to
            // `string` and stop satisfying ColumnDef.
            ...(isGlobalScope
                ? ([
                      {
                          accessorKey: "outputLocationType",
                          header: "Output Type",
                          cell: ({ row }: { row: { original: Execution } }) => (
                              <span className="text-sm">
                                  {row.original.outputLocationType || "—"}
                              </span>
                          ),
                      },
                      {
                          accessorKey: "outputDatabaseId",
                          header: "Output Database",
                          cell: ({ row }: { row: { original: Execution } }) => (
                              <span className="text-sm">
                                  {row.original.outputDatabaseId || "—"}
                              </span>
                          ),
                      },
                      {
                          accessorKey: "outputAssetId",
                          header: "Output Asset ID",
                          // Opaque id, so text ordering for the same reason as Execution ID above.
                          sortingFn: "text",
                          cell: ({ row }: { row: { original: Execution } }) => (
                              <span className="font-mono text-xs">
                                  {row.original.outputAssetId || "—"}
                              </span>
                          ),
                      },
                  ] as ColumnDef<Execution>[])
                : []),
            {
                accessorKey: "executionStartDate",
                header: "Started",
                cell: ({ row }) => (
                    <span className="text-sm">{formatDate(row.original.executionStartDate)}</span>
                ),
            },
            {
                accessorKey: "executionStopDate",
                header: "Stopped",
                cell: ({ row }) => (
                    <span className="text-sm">{formatDate(row.original.executionStopDate)}</span>
                ),
            },
            {
                header: "Duration",
                cell: ({ row }) => (
                    <span className="text-sm">{executionDuration(row.original)}</span>
                ),
            },
            {
                header: "Actions",
                cell: ({ row }) => (
                    // Stop propagation so opening the actions menu doesn't also trigger the
                    // row-click quick-view.
                    <div onClick={(e) => e.stopPropagation()}>
                        <ExecutionRowActions
                            execution={row.original}
                            can={canStable}
                            onView={() => setQuickViewExecutionId(row.original.workflowExecutionId)}
                            onAbort={() => {
                                setActionError(null);
                                setAbortConfirm({
                                    executionId: row.original.workflowExecutionId,
                                    isGroup: false,
                                });
                            }}
                            onAbortGroup={
                                row.original.executionGroupId
                                    ? () => {
                                          setActionError(null);
                                          setAbortConfirm({
                                              executionId: row.original.workflowExecutionId,
                                              isGroup: true,
                                              executionGroupId: row.original.executionGroupId,
                                          });
                                      }
                                    : undefined
                            }
                            onRerun={() =>
                                handleRerun(
                                    row.original.workflowExecutionId,
                                    row.original.executionGroupId
                                )
                            }
                            onLogs={() => {
                                navigate(
                                    `/executions/${row.original.workflowExecutionId}?tab=logs`
                                );
                            }}
                            onPermanentDelete={() => {
                                setActionError(null);
                                setDeleteConfirm(row.original.workflowExecutionId);
                            }}
                            onOpenDetails={() =>
                                navigate(`/executions/${row.original.workflowExecutionId}`)
                            }
                        />
                    </div>
                ),
            },
        ],
        [
            canStable,
            navigate,
            handleRerun,
            setQuickViewExecutionId,
            setAbortConfirm,
            setDeleteConfirm,
            isGlobalScope,
        ]
    );

    return (
        <div ref={boardRef} className="orchestration-root orchestration-page space-y-4 bg-surface">
            {/* Workflow-scoped board (navigated from a workflow): trail back to the Workflows list and
                that workflow, so the filtered view says what it is filtered to. */}
            {scope.kind === "workflow" && (
                <Breadcrumb
                    items={[
                        { label: "Workflows", to: "/workflows" },
                        {
                            label: scopedWorkflowName,
                            to: `/databases/${scope.databaseId}/workflows/${scope.workflowId}`,
                        },
                        { label: "Executions" },
                    ]}
                />
            )}
            <div className="flex items-center justify-between">
                <h1 className="text-text-primary">Executions</h1>
                {/* Execute sits in the header row (matching Pipelines/Workflows) and is available
                    wherever the board is shown (global page + asset tab). */}
                {allowExecute && <ExecuteWorkflowButton scope={scope} />}
            </div>
            {/* The workflow execution queue's figures: the global board only, and only when the API
                grants the queue status route. */}
            {scope.kind === "global" && <ExecutionQueuePanel />}

            {/* One aligned filter row (matching Pipelines/Workflows): search + refresh on the left,
                all filter dropdowns + clear on the right. */}
            <div className="flex items-center gap-2 flex-wrap justify-between">
                <div className="flex items-center gap-2 flex-wrap">
                    <SearchInput
                        value={searchText}
                        onChange={(e) => setSearchText(e.target.value)}
                        placeholder="Search executions"
                    />
                    <RefreshButton onClick={() => refetch()} busy={isFetching} />
                </div>
                <div className="flex items-center gap-2 flex-wrap justify-end">
                    <select
                        aria-label="Filter by status"
                        value={statusFilter}
                        onChange={(e) => setStatusFilter(e.target.value)}
                        className={control}
                    >
                        <option value="">All statuses</option>
                        <option value={EXCLUDE_SKIPPED_FILTER}>All except skipped</option>
                        <option value="QUEUED">Queued</option>
                        <option value="RUNNING">Running</option>
                        <option value="SUCCEEDED">Succeeded</option>
                        <option value="FAILED">Failed</option>
                        <option value="ABORTED">Aborted</option>
                        <option value="TIMED_OUT">Timed out</option>
                        <option value="SKIPPED">Skipped</option>
                    </select>
                    <select
                        aria-label="Filter by trigger"
                        value={triggerFilter}
                        onChange={(e) => setTriggerFilter(e.target.value)}
                        className={control}
                    >
                        {/* Values are the stored trigger vocabulary ("Manual"/"File-Upload") and the
                            system trigger values of the vector-search reindex runs ("System-Reindex")
                            and the Download as Zip runs ("System-ZipDownload"), which this board
                            offers (the server keys on the System- format and names no value); that is
                            what the server-side triggerType filter compares against. */}
                        <option value="">All triggers</option>
                        <option value="Manual">Manual</option>
                        <option value="File-Upload">File upload</option>
                        {uploadSessionsEnabled && (
                            <option value="Upload-Session">Upload session</option>
                        )}
                        {vectorSearchEnabled && (
                            <option value="System-Reindex">System reindex</option>
                        )}
                        {zipDownloadsEnabled && (
                            <option value="System-ZipDownload">Zip download</option>
                        )}
                    </select>
                    {isGlobalScope && (
                        <select
                            aria-label="Filter by workflow database"
                            value={workflowDatabaseFilter}
                            onChange={(e) => {
                                setWorkflowDatabaseFilter(e.target.value);
                                // The workflow list is scoped to the chosen database, so a stale
                                // selection from another database would filter to nothing.
                                setWorkflowFilter("");
                            }}
                            className={control}
                        >
                            <option value="">All workflow databases</option>
                            {databaseOptions.map((id) => (
                                <option key={id} value={id}>
                                    {id}
                                </option>
                            ))}
                        </select>
                    )}
                    {isGlobalScope && (
                        <select
                            aria-label="Filter by workflow"
                            value={workflowFilter}
                            onChange={(e) => setWorkflowFilter(e.target.value)}
                            className={control}
                        >
                            <option value="">All workflows</option>
                            {workflowOptions.map((w) => (
                                <option
                                    key={`${w.databaseId}:${w.workflowId}`}
                                    value={`${w.databaseId}:${w.workflowId}`}
                                >
                                    {w.workflowName || w.workflowId}
                                </option>
                            ))}
                        </select>
                    )}
                    {/* Asset tab: one dropdown selecting the whole composite key, listing only the
                        workflows this asset has actually run. Rendered when there is more than one
                        to choose between — with a single workflow in an asset's history the control
                        can only reproduce the list already shown. It stays rendered once a filter is
                        active, so narrowing to one workflow cannot remove the control that undoes
                        it. */}
                    {isAssetScope && (assetWorkflowOptions.length > 1 || !!assetWorkflowFilter) && (
                        <select
                            aria-label="Filter by workflow"
                            value={assetWorkflowFilter}
                            onChange={(e) => setAssetWorkflowFilter(e.target.value)}
                            className={control}
                        >
                            <option value="">All workflows</option>
                            {assetWorkflowOptions.map(([key, label]) => (
                                <option key={key} value={key}>
                                    {label}
                                </option>
                            ))}
                        </select>
                    )}
                    {/* Time window: preset day-counts (default 90) or a custom from/to range. */}
                    <select
                        aria-label="Time window"
                        value={dateWindow}
                        onChange={(e) => setDateWindow(e.target.value as typeof dateWindow)}
                        className={control}
                    >
                        <option value="90">Last 90 days</option>
                        <option value="120">Last 120 days</option>
                        <option value="180">Last 180 days</option>
                        <option value="custom">Custom range…</option>
                    </select>
                    {dateWindow === "custom" && (
                        <>
                            <input
                                type="date"
                                aria-label="Started on or after"
                                title="Started on or after"
                                value={startDateFilter}
                                max={endDateFilter || undefined}
                                onChange={(e) => setStartDateFilter(e.target.value)}
                                className={control}
                            />
                            <span className="text-sm text-text-secondary">to</span>
                            <input
                                type="date"
                                aria-label="Started on or before"
                                title="Started on or before"
                                value={endDateFilter}
                                min={startDateFilter || undefined}
                                onChange={(e) => setEndDateFilter(e.target.value)}
                                className={control}
                            />
                        </>
                    )}
                    {/* System workflow runs are hidden by default (the server applies it); the box
                        shows what the loaded list actually includes. */}
                    <label className="flex items-center gap-1 text-sm text-text-primary">
                        <input
                            type="checkbox"
                            checked={showSystemRuns}
                            onChange={(e) => setShowSystemRuns(e.target.checked)}
                        />
                        Show system runs
                    </label>
                    {(statusFilter ||
                        triggerFilter ||
                        workflowDatabaseFilter ||
                        workflowFilter ||
                        assetWorkflowFilter ||
                        dateWindow !== "90" ||
                        startDateFilter ||
                        endDateFilter ||
                        includeSystemExplicit !== undefined) && (
                        <button
                            onClick={() => {
                                setStatusFilter("");
                                setTriggerFilter("");
                                setWorkflowDatabaseFilter("");
                                setWorkflowFilter("");
                                setAssetWorkflowFilter("");
                                setDateWindow("90");
                                setStartDateFilter("");
                                setEndDateFilter("");
                                // Back to the server's default for system runs.
                                setSearchParams(
                                    (previous) => {
                                        const next = new URLSearchParams(previous);
                                        next.delete(INCLUDE_SYSTEM_PARAM);
                                        return next;
                                    },
                                    { replace: true }
                                );
                            }}
                            className="px-2 py-1 text-sm text-blue-600 dark:text-blue-400 hover:underline"
                        >
                            Clear
                        </button>
                    )}
                </div>
            </div>

            {/* Rerun has no confirmation dialog, so its failures surface here. Abort / permanent
                delete render the same message inside their own dialog. */}
            {actionError && !abortConfirm && !deleteConfirm && (
                <div
                    role="alert"
                    className="p-3 rounded bg-red-100 dark:bg-red-900/20 text-red-700 dark:text-red-400"
                >
                    {actionError}
                </div>
            )}

            {/* Notices from the list response itself and from the last action that succeeded with
                caveats, above the rows they qualify — the count on screen is not the whole answer
                when one of these is present, and an abort that left compute running is not visible
                anywhere else on the board. */}
            {[...listWarnings, ...actionWarnings].length > 0 && (
                <div
                    role="status"
                    className="p-3 rounded bg-yellow-100 dark:bg-yellow-900/20 text-yellow-800 dark:text-yellow-300"
                >
                    {[...listWarnings, ...actionWarnings].map((warning) => (
                        <div key={warning}>{warning}</div>
                    ))}
                </div>
            )}

            {isLoading && <div className="text-text-secondary">Loading executions...</div>}

            {/* A failed fetch is reported explicitly: falling through to the empty state below made a
                load failure indistinguishable from a genuinely empty board. */}
            {!isLoading && loadError && (
                <div role="alert" className="p-4 text-vams-error">
                    Error loading executions: {toastErrorMessage(loadError)}
                </div>
            )}

            {/* The search runs over the loaded pages only, so an unqualified "not found" would report
                absence for an execution that exists on a page nobody has fetched. The message says
                what was actually searched, and the "Load more" control below stays reachable. */}
            {/* Likewise a server page can come back empty while more remain (the server dropped every
                row it inspected, e.g. hidden system runs on a system-dense asset), so an empty board
                with a NextToken says the search continues rather than "No executions found." */}
            {!isLoading && !loadError && visibleExecutions.length === 0 && (
                <div className="text-text-secondary">
                    {!searchText.trim()
                        ? hasNextPage
                            ? "No executions to show on the pages loaded so far — load more to keep looking."
                            : "No executions found."
                        : hasNextPage
                        ? `No matches among the ${executions.length} execution${
                              executions.length === 1 ? "" : "s"
                          } loaded — load more to search further.`
                        : `No executions match "${searchText.trim()}".`}
                </div>
            )}
            {/* An empty list without system runs is not an empty history: say they are hidden. Shown
                with "load more" too, since hidden system runs are the usual reason a page is empty. */}
            {!isLoading &&
                !loadError &&
                visibleExecutions.length === 0 &&
                !searchText.trim() &&
                !showSystemRuns && (
                    <div className="text-sm text-text-secondary">
                        System workflow runs are hidden. Select Show system runs to include them.
                    </div>
                )}

            {!isLoading && visibleExecutions.length > 0 && (
                <DataTable
                    columns={columns}
                    rows={visibleExecutions}
                    ariaLabel="Executions"
                    paginate={false}
                    // The board owns the search box (in the filter row); the table's own search
                    // is disabled so it doesn't render a second, redundant search bar.
                    filtering={false}
                    // Stable identity per row. The list re-sorts non-terminal-first on every 5s poll,
                    // so without it react-table keys rows by position and React hands a row's open
                    // action menu — and the closures behind Abort / Permanent delete — to whichever
                    // execution lands on that index next.
                    getRowId={(row) => row.workflowExecutionId}
                    // A sort only reaches the pages already fetched, against a server order fixed
                    // newest-first, so it is qualified while more remain.
                    sortScopeNote={
                        hasNextPage
                            ? `Sorted within the ${executions.length} execution${
                                  executions.length === 1 ? "" : "s"
                              } loaded so far. Load more to sort over the rest.`
                            : undefined
                    }
                    onRowClick={(row) => setQuickViewExecutionId(row.workflowExecutionId)}
                />
            )}

            {/* Pagination sits outside the rows branch: a server page can drop every row it returned
                (server-side filters, per-object visibility) or the client search can match nothing on
                the loaded pages while more pages remain, so the control must stay reachable. */}
            {!isLoading && hasNextPage && (
                <div className="flex justify-center mt-4">
                    <LoadMoreButton
                        onClick={() => fetchNextPage()}
                        busy={isFetchingNextPage}
                        className={btnSecondary}
                    />
                </div>
            )}

            {/* Quick view drawer */}
            {quickViewExecutionId && (
                <ExecutionQuickView
                    open={!!quickViewExecutionId}
                    onClose={() => setQuickViewExecutionId(null)}
                    executionId={quickViewExecutionId}
                    returnFocusTo={(opener) => opener ?? rowActionsOr(quickViewExecutionId)}
                />
            )}

            {/* Abort confirmation */}
            {abortConfirm && (
                <Dialog
                    open={!!abortConfirm}
                    onOpenChange={(open) => {
                        if (!open) {
                            setAbortConfirm(null);
                            setActionError(null);
                        }
                    }}
                    title={abortConfirm.isGroup ? "Abort Execution Group" : "Abort Execution"}
                    busy={abortExecution.isPending}
                    returnFocusTo={returnFocusAfter(abortedRowRef, abortConfirm.executionId)}
                    footer={
                        <>
                            <BusyButton
                                busy={abortExecution.isPending}
                                onClick={() => {
                                    setAbortConfirm(null);
                                    setActionError(null);
                                }}
                                className={btnSecondary}
                            >
                                Cancel
                            </BusyButton>
                            <BusyButton
                                busy={abortExecution.isPending}
                                busyLabel="Aborting..."
                                onClick={() =>
                                    handleAbort(
                                        abortConfirm.executionId,
                                        abortConfirm.isGroup
                                            ? abortConfirm.executionGroupId
                                            : undefined
                                    )
                                }
                                className="px-4 py-2 bg-red-600 text-white rounded"
                            >
                                Abort
                            </BusyButton>
                        </>
                    }
                >
                    <p>
                        Are you sure you want to abort{" "}
                        {abortConfirm.isGroup ? "this execution group" : "this execution"}?
                    </p>
                    {actionError && (
                        <div
                            role="alert"
                            className="mt-4 p-3 rounded bg-red-100 dark:bg-red-900/20 text-red-700 dark:text-red-400"
                        >
                            {actionError}
                        </div>
                    )}
                </Dialog>
            )}

            {/* Permanent delete confirmation */}
            {deleteConfirm && (
                <Dialog
                    open={!!deleteConfirm}
                    onOpenChange={(open) => {
                        if (!open) {
                            setDeleteConfirm(null);
                            setDeleteTypedValue("");
                            setActionError(null);
                        }
                    }}
                    title="Permanent Delete"
                    busy={permanentDeleteExecution.isPending}
                    returnFocusTo={returnFocusAfter(deletedRowRef, deleteConfirm)}
                    footer={
                        <>
                            <BusyButton
                                busy={permanentDeleteExecution.isPending}
                                onClick={() => {
                                    setDeleteConfirm(null);
                                    setDeleteTypedValue("");
                                    setActionError(null);
                                }}
                                className={btnSecondary}
                            >
                                Cancel
                            </BusyButton>
                            <BusyButton
                                busy={permanentDeleteExecution.isPending}
                                busyLabel="Deleting..."
                                onClick={() => handlePermanentDelete(deleteConfirm)}
                                disabled={deleteTypedValue !== "CONFIRM"}
                                className="px-4 py-2 bg-red-600 text-white rounded disabled:opacity-50 disabled:cursor-not-allowed"
                            >
                                Permanent Delete
                            </BusyButton>
                        </>
                    }
                >
                    <p className="mb-4">
                        This will permanently delete the execution record. This action cannot be
                        undone.
                    </p>
                    <p className="font-semibold mt-2">
                        Type <code className="bg-surface-secondary px-1">CONFIRM</code> to proceed:
                    </p>
                    <BusyInput
                        busy={permanentDeleteExecution.isPending}
                        type="text"
                        placeholder="CONFIRM"
                        value={deleteTypedValue}
                        onChange={(e) => setDeleteTypedValue(e.target.value)}
                        className="mt-2 w-full px-3 py-2 border border-border-input rounded bg-surface-input text-text-primary"
                        onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => {
                            if (
                                e.key === "Enter" &&
                                deleteTypedValue === "CONFIRM" &&
                                !permanentDeleteExecution.isPending
                            ) {
                                handlePermanentDelete(deleteConfirm);
                            }
                        }}
                    />
                    {actionError && (
                        <div
                            role="alert"
                            className="mt-4 p-3 rounded bg-red-100 dark:bg-red-900/20 text-red-700 dark:text-red-400"
                        >
                            {actionError}
                        </div>
                    )}
                </Dialog>
            )}
        </div>
    );
};

export default ExecutionsBoard;
