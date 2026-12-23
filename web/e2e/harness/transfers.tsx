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
import {
    __installTransfersForTests,
    __setLoadStateForTests,
    useTransferSnapshot,
} from "../../src/transfers";
import { ToastProvider } from "../../src/features/orchestration/components/ToastProvider";
import { buildEngine, fakeServer, fileSource } from "../../src/transfers/testHarness";
import type { TransferItem, TransferState } from "../../src/transfers/types";

type PutMode = "pass" | "hold" | "slow" | "fail";

const server = fakeServer();
const MB = 1024 * 1024;
const control = {
    mode: "pass" as PutMode,
    inFlight: 0,
    maxInFlight: 0,
    gates: [] as (() => void)[],
    failures: 0,
};

const built = buildEngine(server, {
    sleep: (ms: number) => new Promise((resolve) => setTimeout(resolve, Math.min(ms, 50))),
    putPart: async (_url, body, options) => {
        control.inFlight += 1;
        control.maxInFlight = Math.max(control.maxInFlight, control.inFlight);
        try {
            if (control.mode === "fail" && control.failures > 0) {
                control.failures -= 1;
                throw Object.assign(new Error("Part failed"), { status: 500 });
            }
            const steps = control.mode === "slow" || control.mode === "hold" ? 10 : 1;
            for (let step = 1; step <= steps; step++) {
                if (control.mode === "hold") {
                    await new Promise<void>((resolve) => control.gates.push(resolve));
                } else if (control.mode === "slow") {
                    await new Promise((resolve) => setTimeout(resolve, 120));
                }
                if (options.signal?.aborted) throw new DOMException("Aborted", "AbortError");
                options.onProgress?.(Math.floor((body.size * step) / steps));
            }
        } finally {
            control.inFlight -= 1;
        }
    },
});
__installTransfersForTests(built.store, built.engine);

let counter = 0;
const base = (state: TransferState, extra: Partial<TransferItem> = {}): TransferItem => ({
    id: `seed-${++counter}`,
    userId: "user-1",
    sessionId: `sess-${counter}`,
    databaseId: "db-1",
    assetId: `asset-${counter}`,
    assetLabel: `Survey scan ${counter}`,
    completionMode: "autoMove",
    state,
    createdAt: 1_700_000_000_000 + counter,
    files: [
        {
            relativeKey: "/scans/cloud.laz",
            sizeBytes: 200 * MB,
            lastModified: 1,
            state: "uploading",
            partsDone: 0,
            bytesDone: 80 * MB,
        },
        {
            relativeKey: "/scans/readme.txt",
            sizeBytes: 2 * MB,
            lastModified: 1,
            state: "done",
            partsDone: 1,
            bytesDone: 2 * MB,
        },
    ],
    canResume: true,
    canAbort: true,
    ...extra,
});

(window as any).__harness = {
    server,
    control,
    seed(list: { state: TransferState; extra?: Partial<TransferItem> }[]) {
        built.store.clear();
        for (const entry of list) built.store.put(base(entry.state, entry.extra));
    },
    clear: () => built.store.clear(),
    setMode(mode: PutMode, failures = 0) {
        control.mode = mode;
        control.failures = failures;
    },
    release() {
        control.mode = "pass";
        control.gates.splice(0).forEach((open) => open());
    },
    stats: () => ({ inFlight: control.inFlight, maxInFlight: control.maxInFlight }),
    async enqueue(label: string, files: { name: string; sizeMb: number }[]) {
        return built.engine.enqueue({
            databaseId: "db-1",
            assetId: label,
            assetLabel: label,
            files: files.map((file) => fileSource(file.name, file.sizeMb * MB)),
        });
    },
    setOnline: (online: boolean) => built.engine.setOnline(online),
    setLoadState: __setLoadStateForTests,
    states: () => built.store.all().map((item) => ({ id: item.id, state: item.state })),
};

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
    const utility = transferUtility(snapshot, open, () => setOpen((value) => !value));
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
