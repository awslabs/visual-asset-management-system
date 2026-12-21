/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useState } from "react";
import { useNavigate } from "react-router-dom";
import { useWorkflows, useWorkflowMutations, useDatabases } from "../api/queries";
import { useAllowedRoutesByDatabase } from "../permissions/useAllowedRoutes";
import { SYSTEM_RECORD_REASONS } from "../permissions/systemRecordReasons";
import CategoryGroupedList from "../components/CategoryGroupedList";
import FilterBar, { FilterFacets, type FilterValue } from "../components/FilterBar";
import ContextMenu, { type ContextMenuItem } from "../components/ContextMenu";
import RowActionsButton from "../components/RowActionsButton";
import ArchiveConfirmDialog from "../components/ArchiveConfirmDialog";
import DatabasePickerDialog from "../components/DatabasePickerDialog";
import LoadMoreButton from "../components/LoadMoreButton";
import ExecuteWorkflowModal from "../executions/ExecuteWorkflowModal";
import {
    controlNamed,
    rowActionsFor,
    rowActionsTrigger,
    useRemovedRowRef,
} from "../components/useReturnFocus";
import { btnPrimary, btnSecondary, control } from "../components/controlStyles";
import { useToast, toastErrorMessage } from "../components/ToastProvider";
import type { Workflow } from "../types";

interface WorkflowsPageProps {
    databaseId?: string;
}

/** The accessible name of the list's search box (FilterBar's SearchInput). */
const SEARCH_LABEL = "Search";

const workflowKey = (workflow: Workflow) => `${workflow.databaseId}:${workflow.workflowId}`;

const WorkflowsPage: React.FC<WorkflowsPageProps> = ({ databaseId }) => {
    const navigate = useNavigate();
    const toast = useToast();
    const [includeArchived, setIncludeArchived] = useState(false);
    const [filters, setFilters] = useState<FilterValue>({
        searchText: "",
        facets: {},
    });
    const [archiveConfirmWorkflow, setArchiveConfirmWorkflow] = useState<Workflow | null>(null);
    const [executeWorkflow, setExecuteWorkflow] = useState<Workflow | null>(null);
    const [dbPickerOpen, setDbPickerOpen] = useState(false);
    // The archive and execute dialogs open from a row's menu, so they return focus to that row's
    // actions button, or to the search box once an archive has taken the row off the list.
    const pageRef = React.useRef<HTMLDivElement>(null);
    const archivedKeyRef = useRemovedRowRef<string>(archiveConfirmWorkflow);
    const rowActionsOr = (workflow: Workflow) =>
        rowActionsTrigger(pageRef.current, workflowKey(workflow)) ??
        controlNamed(pageRef.current, SEARCH_LABEL);
    // How the list is grouped/sorted: by category (default) or by database.
    const [groupBy, setGroupBy] = useState<"category" | "database">("category");

    const {
        data,
        isLoading,
        error,
        fetchNextPage,
        hasNextPage,
        isFetchingNextPage,
        refetch,
        isFetching,
    } = useWorkflows(databaseId, includeArchived);
    const workflows = React.useMemo(
        () => data?.pages?.flatMap((page: any) => page.Items) ?? [],
        [data]
    );

    // When a search/facet filter is active, drain the remaining server pages so filtering
    // covers the whole set. Idle browsing stays paginated (Load more).
    const filterActive = !!filters.searchText || Object.values(filters.facets).some((v) => !!v);
    React.useEffect(() => {
        if (filterActive && hasNextPage && !isFetchingNextPage) {
            fetchNextPage();
        }
    }, [filterActive, hasNextPage, isFetchingNextPage, fetchNextPage]);

    const { archiveWorkflow } = useWorkflowMutations();

    // Databases for the "Database" filter facet — global (database-less) page only.
    const { data: databases } = useDatabases(!databaseId);
    const databaseOptions = React.useMemo(() => {
        if (databaseId) return [];
        const ids = new Set<string>();
        (databases || []).forEach((d: any) => d?.databaseId && ids.add(d.databaseId));
        workflows.forEach((w) => w.databaseId && ids.add(w.databaseId));
        return Array.from(ids)
            .sort()
            .map((id) => ({ label: id, value: id }));
    }, [databases, databaseId, workflows]);

    // Filter workflows
    const filteredWorkflows = workflows.filter((w) => {
        // Text search
        if (filters.searchText) {
            const searchLower = filters.searchText.toLowerCase();
            const matchesSearch =
                w.workflowName.toLowerCase().includes(searchLower) ||
                w.workflowId.toLowerCase().includes(searchLower) ||
                (w.description || "").toLowerCase().includes(searchLower);
            if (!matchesSearch) return false;
        }

        // Enabled/archived facet
        if (filters.facets.enabledArchived) {
            if (filters.facets.enabledArchived === "enabled" && !w.enabled) return false;
            if (filters.facets.enabledArchived === "disabled" && w.enabled) return false;
            if (filters.facets.enabledArchived === "archived" && !w.archived) return false;
        }

        // Database facet (global page only).
        if (filters.facets.databaseId && w.databaseId !== filters.facets.databaseId) {
            return false;
        }

        // Trigger facet. Filtered client-side because the counts already ride along on every row of
        // the list response, so no extra request is needed. A row whose counts the backend could not
        // read (undefined) is kept rather than hidden — a best-effort count failure must not look
        // like a workflow that does not match.
        const triggerFacet = filters.facets.triggers;
        if (triggerFacet && w.triggerCount !== undefined && w.triggerCount !== null) {
            const enabled = w.triggersEnabledCount ?? w.triggerCount;
            if (triggerFacet === "enabled" && enabled < 1) return false;
            // "Configured but off" is the diagnostic case: triggers exist, none of them will fire.
            if (triggerFacet === "disabled" && !(w.triggerCount > 0 && enabled === 0)) return false;
            if (triggerFacet === "none" && w.triggerCount !== 0) return false;
        }

        return true;
    });

    // Each row's actions are decided for the row's own database: one scoped listing per distinct
    // database among the rows (at most MAX_SCOPED_DATABASES_PER_VIEW; rows past it keep the unscoped
    // answer). The page opened for one database decides every action, its Create button included,
    // for that database.
    const routeAccess = useAllowedRoutesByDatabase(
        databaseId ? [databaseId] : filteredWorkflows.map((row: any) => row.databaseId)
    );
    const permissionsLoading =
        routeAccess.loading || (!!databaseId && routeAccess.loadingFor(databaseId));
    const can = (method: string, path: string) =>
        databaseId ? routeAccess.canFor(databaseId, method, path) : routeAccess.can(method, path);
    const canForRow = (row: any, method: string, path: string) =>
        routeAccess.canFor(row.databaseId, method, path);

    const handleArchive = async (workflow: Workflow) => {
        try {
            await archiveWorkflow.mutateAsync({
                databaseId: workflow.databaseId,
                workflowId: workflow.workflowId,
            });
            // The list re-reads without archived workflows unless they are included.
            if (!includeArchived) archivedKeyRef.current = workflowKey(workflow);
            setArchiveConfirmWorkflow(null);
            toast.success("Workflow archived", {
                description: workflow.workflowName || workflow.workflowId,
            });
        } catch (err) {
            // Close the confirm — it has no error slot, so leaving it open would repeat the same
            // prompt with no indication of the outcome — and report the failure as a toast.
            setArchiveConfirmWorkflow(null);
            toast.error("Archive failed", {
                description: `${workflow.workflowName || workflow.workflowId}: ${toastErrorMessage(
                    err
                )}`,
            });
        }
    };

    const renderWorkflowCard = (workflow: Workflow) => {
        const pipelineCount = workflow.specifiedPipelines?.length || 0;
        // executionCount comes from the list response (computed server-side per page); omit the
        // label when the backend did not supply it.
        const executionCount = workflow.executionCount;
        // Same for the trigger counts. `triggersEnabledCount` falls back to the total so an older
        // response that carries only the count does not render as "all triggers disabled".
        const triggerCount = workflow.triggerCount;
        const enabledTriggerCount = workflow.triggersEnabledCount ?? triggerCount;

        // A system workflow is read-only except `enabled`: View replaces Edit and opens the builder in
        // read-only mode (WorkflowBuilder), and an action the API refuses stays listed, disabled with
        // its reason. The route check comes first: an action the role may not call stays hidden.
        const isSystem = !!workflow.isSystem;
        const builderRoute = `/databases/${workflow.databaseId}/workflows/${workflow.workflowId}`;
        // A role that may read a workflow but not update it opens it read-only through View, as a
        // system workflow does (#1176); the builder locks its fields from the same route decision.
        const mayUpdate = canForRow(
            workflow,
            "PUT",
            "/database/{databaseId}/workflows/{workflowId}"
        );
        const mayRead = canForRow(workflow, "GET", "/database/{databaseId}/workflows/{workflowId}");

        const contextMenuItems: ContextMenuItem[] = [
            {
                label: "Edit",
                onSelect: () => navigate(builderRoute),
                hidden: !mayUpdate || isSystem,
            },
            {
                label: "View",
                onSelect: () => navigate(builderRoute),
                hidden: !(isSystem || (!mayUpdate && mayRead)),
            },
            {
                label: "Execute",
                onSelect: () => setExecuteWorkflow(workflow),
                // A disabled (or archived) workflow cannot be executed, so gray the action out and
                // block the wizard from opening rather than letting it launch and fail server-side.
                disabled: !workflow.enabled || workflow.archived,
                disabledReason: workflow.archived
                    ? "Archived workflows cannot be executed"
                    : !workflow.enabled
                    ? "Disabled workflows cannot be executed"
                    : undefined,
                hidden: !can("POST", "/workflows/{workflowDatabaseId}/{workflowId}/execute"),
            },
            {
                label: "View Executions",
                onSelect: () =>
                    navigate(
                        `/executions?workflowId=${workflow.workflowId}&workflowDatabaseId=${workflow.databaseId}`
                    ),
                hidden: !can("GET", "/workflows/executions"),
            },
            {
                label: "Archive",
                onSelect: () => setArchiveConfirmWorkflow(workflow),
                danger: true,
                disabled: isSystem,
                disabledReason: isSystem ? SYSTEM_RECORD_REASONS.archiveWorkflow : undefined,
                hidden: !canForRow(
                    workflow,
                    "DELETE",
                    "/database/{databaseId}/workflows/{workflowId}"
                ),
            },
        ];

        return (
            <div className="orch-outline flex items-center justify-between px-3 py-1.5 bg-surface-container border border-border-default rounded hover:bg-surface-hover">
                <div className="flex-1">
                    <div className="flex items-center gap-2">
                        <span className="font-semibold text-text-primary">
                            {workflow.workflowName}
                        </span>
                        {!workflow.enabled && (
                            <span className="px-2 py-1 text-xs bg-gray-200 text-gray-700 dark:bg-gray-700 dark:text-gray-300 rounded">
                                Disabled
                            </span>
                        )}
                        {workflow.archived && (
                            <span className="px-2 py-1 text-xs bg-red-100 text-red-800 dark:bg-red-900 dark:text-red-200 rounded">
                                Archived
                            </span>
                        )}
                        {workflow.isSystem && (
                            <span
                                className="px-2 py-1 text-xs bg-indigo-100 text-indigo-800 dark:bg-indigo-900 dark:text-indigo-200 rounded"
                                title="Shipped with the deployment; read-only except Enabled"
                            >
                                System
                            </span>
                        )}
                    </div>
                    <div className="text-sm text-text-secondary mt-1">{workflow.workflowId}</div>
                    <div className="text-sm text-text-secondary mt-1">
                        <span className="mr-3">Workflow Database: {workflow.databaseId}</span>
                        {workflow.category && (
                            <span className="mr-3">Category: {workflow.category}</span>
                        )}
                        <span className="mr-3">Pipelines: {pipelineCount}</span>
                        {executionCount !== undefined && executionCount !== null && (
                            <span className="mr-3">Executions: {executionCount}</span>
                        )}
                        {triggerCount !== undefined && triggerCount !== null && (
                            <span
                                className="mr-3"
                                // Spelled out on hover: the count alone does not say whether the
                                // triggers will actually fire.
                                title={
                                    triggerCount === 0
                                        ? "This workflow has no triggers and runs only when started manually"
                                        : `${enabledTriggerCount} of ${triggerCount} trigger${
                                              triggerCount === 1 ? "" : "s"
                                          } enabled`
                                }
                            >
                                Triggers: {triggerCount}
                                {/* Only shown when some trigger is switched off: "2 (1 on)" is a
                                    workflow that fires partly, which reads very differently from "2". */}
                                {triggerCount > 0 && enabledTriggerCount !== triggerCount && (
                                    <span className="text-vams-warning">
                                        {" "}
                                        ({enabledTriggerCount} on)
                                    </span>
                                )}
                            </span>
                        )}
                        {workflow.subDashboardUrl && (
                            <a
                                href={workflow.subDashboardUrl}
                                target="_blank"
                                rel="noopener noreferrer"
                                className="text-blue-600 dark:text-blue-400 hover:underline"
                            >
                                Dashboard
                            </a>
                        )}
                    </div>
                </div>
                <ContextMenu
                    items={contextMenuItems}
                    trigger={
                        <RowActionsButton
                            {...rowActionsFor(workflowKey(workflow))}
                            aria-label={`Actions for ${workflow.workflowName}`}
                            className="bg-transparent border-0 px-2 py-1 rounded text-lg leading-none text-text-secondary hover:text-gray-700 hover:bg-gray-100 dark:hover:text-gray-300 dark:hover:bg-gray-700 cursor-pointer"
                        />
                    }
                />
            </div>
        );
    };

    const loading = isLoading || permissionsLoading;
    const canCreateWorkflow = can("POST", "/database/{databaseId}/workflows");

    return (
        <div
            ref={pageRef}
            className="orchestration-root orchestration-page space-y-4 bg-surface min-h-full"
        >
            <div className="flex items-center justify-between">
                <h1 className="text-text-primary">Workflows</h1>
                {canCreateWorkflow && (
                    <button
                        onClick={() => {
                            // From a database-scoped page go straight to create; from the global
                            // page pick a target database first (workflows are database-scoped).
                            if (databaseId) {
                                navigate(`/databases/${databaseId}/workflows/create`);
                            } else {
                                setDbPickerOpen(true);
                            }
                        }}
                        className={btnPrimary}
                    >
                        Create Workflow
                    </button>
                )}
            </div>

            <div className="flex items-start gap-2 flex-wrap justify-between">
                <FilterBar
                    value={filters}
                    onChange={setFilters}
                    searchPlaceholder="Search workflows"
                    onRefresh={() => refetch()}
                    refreshing={isFetching}
                />
                <div className="flex items-center gap-2 flex-wrap justify-end">
                    <FilterFacets
                        value={filters}
                        onChange={setFilters}
                        facets={[
                            {
                                key: "enabledArchived",
                                label: "Status",
                                options: [
                                    { label: "Enabled", value: "enabled" },
                                    { label: "Disabled", value: "disabled" },
                                    { label: "Archived", value: "archived" },
                                ],
                            },
                            {
                                key: "triggers",
                                label: "Triggers",
                                options: [
                                    { label: "Enabled trigger", value: "enabled" },
                                    // The diagnostic case: triggers configured, none of them firing.
                                    { label: "All triggers off", value: "disabled" },
                                    { label: "No triggers", value: "none" },
                                ],
                            },
                            ...(databaseOptions.length > 0
                                ? [
                                      {
                                          key: "databaseId",
                                          label: "Workflow Database",
                                          options: databaseOptions,
                                      },
                                  ]
                                : []),
                        ]}
                    />
                    <label className="flex items-center gap-2 text-sm text-text-primary whitespace-nowrap">
                        Group by
                        <select
                            aria-label="Group by"
                            value={groupBy}
                            onChange={(e) => setGroupBy(e.target.value as "category" | "database")}
                            className={control}
                        >
                            <option value="category">Category</option>
                            <option value="database">Database</option>
                        </select>
                    </label>
                    <label className="flex items-center gap-2 text-sm text-text-primary whitespace-nowrap">
                        <input
                            type="checkbox"
                            checked={includeArchived}
                            onChange={(e) => setIncludeArchived(e.target.checked)}
                            className="rounded"
                        />
                        Include Archived
                    </label>
                </div>
            </div>

            {loading ? (
                <div className="p-8 text-center text-text-secondary">Loading workflows...</div>
            ) : error ? (
                <div className="p-4 text-vams-error">Error loading workflows: {String(error)}</div>
            ) : filteredWorkflows.length === 0 ? (
                <div className="p-8 text-center text-text-secondary">
                    No workflows found matching the current filters.
                </div>
            ) : (
                <CategoryGroupedList
                    items={filteredWorkflows}
                    groupBy={(w) =>
                        groupBy === "database"
                            ? w.databaseId || "Unknown database"
                            : w.category || "Uncategorized"
                    }
                    // Stable identity per card (matching PipelinesPage). Each card owns an
                    // uncontrolled actions menu, so with index keys a refetch that removes or reorders
                    // a workflow inside its category re-points an OPEN menu at whichever workflow
                    // lands on that index.
                    getKey={(w) => `${w.databaseId}:${w.workflowId}`}
                    renderItem={renderWorkflowCard}
                />
            )}

            {!loading && hasNextPage && filterActive && (
                <div className="flex justify-center mt-4 text-sm text-text-secondary">
                    Searching all workflows…
                </div>
            )}

            {!loading && hasNextPage && !filterActive && (
                <div className="flex justify-center mt-4">
                    <LoadMoreButton
                        onClick={() => fetchNextPage()}
                        busy={isFetchingNextPage}
                        className={btnSecondary}
                    />
                </div>
            )}

            {archiveConfirmWorkflow && (
                <ArchiveConfirmDialog
                    entityName={archiveConfirmWorkflow.workflowName}
                    open={!!archiveConfirmWorkflow}
                    busy={archiveWorkflow.isPending}
                    onConfirm={() => handleArchive(archiveConfirmWorkflow)}
                    onCancel={() => setArchiveConfirmWorkflow(null)}
                    returnFocusTo={() =>
                        archivedKeyRef.current === workflowKey(archiveConfirmWorkflow)
                            ? controlNamed(pageRef.current, SEARCH_LABEL)
                            : rowActionsOr(archiveConfirmWorkflow)
                    }
                />
            )}

            {executeWorkflow && (
                <ExecuteWorkflowModal
                    open={!!executeWorkflow}
                    onClose={() => setExecuteWorkflow(null)}
                    returnFocusTo={() => rowActionsOr(executeWorkflow)}
                    presetWorkflow={{
                        databaseId: executeWorkflow.databaseId,
                        workflowId: executeWorkflow.workflowId,
                    }}
                />
            )}

            <DatabasePickerDialog
                open={dbPickerOpen}
                onOpenChange={setDbPickerOpen}
                title="Create workflow in database"
                onSelect={(db) => {
                    setDbPickerOpen(false);
                    navigate(`/databases/${db}/workflows/create`);
                }}
            />
        </div>
    );
};

export default WorkflowsPage;
