/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useState, Suspense } from "react";
import ButtonDropdown from "@cloudscape-design/components/button-dropdown";
import ErrorBoundary from "../../common/ErrorBoundary";
import { lazyWithRetry } from "../../../utils/chunkLoadRecovery";
import type { ExecuteInputFile } from "../../../features/orchestration/types";
import { useAllowedRoutes } from "../../../features/orchestration/permissions/useAllowedRoutes";
import { routeDisabledReason } from "../../../features/orchestration/permissions/routeDisabledReason";

const EXECUTE_WORKFLOW_API_ROUTE = "/workflows/{workflowDatabaseId}/{workflowId}/execute";

// The execute modal belongs to the orchestration module (Tailwind + Radix). It is lazy-loaded so the
// Cloudscape file-manager bundle does not pull in that module — and its React tree, which mounts under
// `.orchestration-root`, keeps Tailwind's utilities scoped away from the surrounding Cloudscape page.
// It loads the way a route page does (lazyWithRetry), with one difference: a chunk that fails to
// download is retried once, and a failure that survives the retry is caught by the boundary below
// instead of reloading the page. A reload is right for a route page, which is the whole screen;
// here it would replace the asset page, with whatever the user had open in the file manager,
// without a word. No storage is passed, which is how `lazyWithRetry` is told not to reload: the
// boundary's Reload button leaves the choice to the user (#2207).
const ExecuteWorkflowModal = lazyWithRetry(
    () => import("../../../features/orchestration/executions/ExecuteWorkflowModal"),
    { storage: null }
);

export interface AutomationActionsProps {
    databaseId: string;
    assetId: string;
    /**
     * The files this launch should run on, asset-relative with a leading '/'. A whole-asset selection
     * is the single entry '/'; a folder selection is the folder key with its trailing '/'.
     */
    inputFiles: ExecuteInputFile[];
    /** Disables the group with an explanation (e.g. an archived selection). */
    disabledReason?: string;
}

/**
 * "Automation" toolbar group for the asset file manager. Sits between Export and the
 * File/Asset/Folder operations group.
 *
 * Its one action launches the execute-workflow modal pre-filled with the current selection, so the
 * workflow picker can validate against the real files immediately rather than after the user
 * re-selects them inside the wizard.
 */
const AutomationActions: React.FC<AutomationActionsProps> = ({
    databaseId,
    assetId,
    inputFiles,
    disabledReason,
}) => {
    const [modalOpen, setModalOpen] = useState(false);
    // Running a workflow needs the execute route in the role's allowed routes (the API still
    // authorizes the launch). The caller's own reason (an archived selection) is shown first.
    const { loading, failed, can } = useAllowedRoutes({ databaseId, assetId });
    const routeReason = routeDisabledReason(
        loading,
        failed,
        can("POST", EXECUTE_WORKFLOW_API_ROUTE),
        "Your role does not allow running workflows."
    );
    const effectiveReason = disabledReason || routeReason;

    return (
        <>
            <ButtonDropdown
                items={[
                    {
                        id: "execute-workflow",
                        text: "Execute Workflow",
                        iconName: "play",
                        disabled: !!effectiveReason,
                        disabledReason: effectiveReason,
                    },
                ]}
                onItemClick={({ detail }) => {
                    if (detail.id === "execute-workflow" && !effectiveReason) setModalOpen(true);
                }}
            >
                Automation
            </ButtonDropdown>

            {/* Mounted only once opened: until then the orchestration chunk is never fetched. */}
            {modalOpen && (
                <div className="automation-load-status">
                    <ErrorBoundary componentName="Execute Workflow">
                        <Suspense fallback={null}>
                            <ExecuteWorkflowModal
                                open={modalOpen}
                                onClose={() => setModalOpen(false)}
                                databaseId={databaseId}
                                assetId={assetId}
                                presetInputFiles={inputFiles}
                            />
                        </Suspense>
                    </ErrorBoundary>
                </div>
            )}
        </>
    );
};

export default AutomationActions;
