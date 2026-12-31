/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Look-and-feel and functional harness for the Transfers panel (#2930, #1528). It is served by the Vite
 * dev server only (it is not an input of `vite build`) and is what `e2e/transfers.lookandfeel.spec.ts`
 * drives. It mounts the app's real top navigation, the real `TransferPanel` and the real transfer
 * engine, wired to the in-memory session server of `src/transfers/testHarness.ts`, so no sign-in or
 * deployment is needed. An orchestration reference block sits beside it for the uniformity check.
 *
 * Not app code: nothing under `src/` imports this file.
 */
import React, { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import TopNavigation from "@cloudscape-design/components/top-navigation";
import { applyMode, Mode } from "@cloudscape-design/global-styles";
import "../../src/styles/index.scss";
import "../../src/styles/theme.css";
import "../../src/styles/tailwind.css";
import Callout from "../../src/features/orchestration/components/Callout";
import DataTable from "../../src/features/orchestration/components/DataTable";
import StatusBadge from "../../src/features/orchestration/components/StatusBadge";
import {
    btnPrimary,
    btnSecondary,
} from "../../src/features/orchestration/components/controlStyles";
import { TransferPanel, transferUtility } from "../../src/transfers/TransferPanel";
import { useTransferSnapshot } from "../../src/transfers";
import { useDownloadSnapshot } from "../../src/transfers/downloads";
import { ToastProvider } from "../../src/features/orchestration/components/ToastProvider";
import "./setup";

const EXECUTIONS = [
    { id: "exec-0142", workflow: "Generate preview", status: "SUCCEEDED", started: "10:42" },
    { id: "exec-0141", workflow: "Extract metadata", status: "RUNNING", started: "10:40" },
    { id: "exec-0140", workflow: "Convert to USD", status: "FAILED", started: "10:31" },
    { id: "exec-0139", workflow: "Generate preview", status: "NEW", started: "10:28" },
    { id: "exec-0138", workflow: "Point cloud tiles", status: "SUCCEEDED", started: "10:12" },
    { id: "exec-0137", workflow: "Extract metadata", status: "ABORTED", started: "09:58" },
];
const COLUMNS: any[] = [
    { accessorKey: "id", header: "Execution" },
    { accessorKey: "workflow", header: "Workflow" },
    {
        accessorKey: "status",
        header: "Status",
        cell: (info: any) => <StatusBadge status={info.getValue()} />,
    },
    { accessorKey: "started", header: "Started" },
];

function Harness() {
    const [open, setOpen] = useState(false);
    const [dark, setDark] = useState(false);
    const snapshot = useTransferSnapshot();
    const downloadSnapshot = useDownloadSnapshot();
    const utility = transferUtility(
        snapshot,
        open,
        () => setOpen((value) => !value),
        downloadSnapshot
    );
    useEffect(() => {
        applyMode(dark ? Mode.Dark : Mode.Light);
        for (const el of [document.documentElement, document.body]) {
            el.classList.toggle("awsui-dark-mode", dark);
            el.style.backgroundColor = dark ? "#0f1b2a" : "";
            el.style.colorScheme = dark ? "dark" : "";
        }
    }, [dark]);
    useEffect(() => {
        (window as any).__harness.setDark = setDark;
        (window as any).__harness.setOpen = setOpen;
    }, []);
    return (
        <ToastProvider>
            <div id="top-bar" style={{ position: "sticky", top: 0, zIndex: 1002 }}>
                <TopNavigation
                    identity={{ href: "#", title: "VAMS" }}
                    utilities={utility ? [utility] : []}
                />
            </div>
            <TransferPanel open={open} onClose={() => setOpen(false)} />
            <div className="orchestration-root orchestration-page" data-testid="reference">
                <h1>Executions</h1>
                <p data-testid="ref-body">Reference text in the orchestration pages.</p>
                <div style={{ display: "flex", gap: 8, margin: "12px 0" }}>
                    <button type="button" className={btnPrimary} data-testid="ref-primary">
                        Launch
                    </button>
                    <button type="button" className={btnSecondary} data-testid="ref-secondary">
                        Cancel
                    </button>
                    <span data-testid="ref-badge">
                        <StatusBadge status="RUNNING" />
                    </span>
                </div>
                <div style={{ margin: "12px 0" }}>
                    <DataTable
                        ariaLabel="Executions"
                        columns={COLUMNS}
                        rows={EXECUTIONS}
                        filtering={false}
                        paginate={false}
                    />
                </div>
                <div data-testid="ref-callout">
                    <Callout tone="info" title="A notice">
                        Body text of a callout.
                    </Callout>
                </div>
            </div>
        </ToastProvider>
    );
}

createRoot(document.getElementById("root")!).render(<Harness />);
