/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Harness for the workflow trigger editor (#2936, part of #1528): the real `TriggersEditor` over a
 * stubbed API (`stubs/apiClient.ts`) that keeps the workflow's triggers in memory, so a spec needs no
 * deployment. A spec sets `window.__harnessConfig` with `page.addInitScript` before the page loads:
 *
 *   { features: ["UPLOADSESSIONS"], apiRoutes: ["PUT /database/{databaseId}/workflows/...", ...],
 *     triggers: [{ triggerType, enabled, triggerConfig }], saveStatus: 400, saveMessage: "..." }
 *
 * `apiRoutes` defaults to the trigger PUT and DELETE routes. `window.__harness.saved` lists every PUT
 * body the page sent, as `{ key, body }`. The stub answers a save the way the API does: it replaces the
 * stored trigger and adds the overlap `warnings` entry when an enabled trigger of the other kind exists.
 * Not app code.
 */
import React, { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { applyMode, Mode } from "@cloudscape-design/global-styles";
import "../../src/styles/index.scss";
import "../../src/styles/theme.css";
import "../../src/styles/tailwind.css";
import { ToastProvider } from "../../src/features/orchestration/components/ToastProvider";
import TriggersEditor from "../../src/features/orchestration/workflows/TriggersEditor";
import { appCache } from "../../src/services/appCache";

const TRIGGER_ROUTE = "/database/{databaseId}/workflows/{workflowId}/triggers/{triggerType}";

interface Config {
    features?: string[];
    apiRoutes?: string[];
    triggers?: any[];
    systemLocked?: boolean;
    saveStatus?: number;
    saveMessage?: string;
}

const config: Config = (window as any).__harnessConfig ?? { features: ["UPLOADSESSIONS"] };
appCache.setItem("config", { featuresEnabled: config.features ?? [] });
localStorage.setItem("user", JSON.stringify({ username: "user-1" }));

const harness = ((window as any).__harness = (window as any).__harness ?? {});
harness.saved = [];
const stored: any[] = (config.triggers ?? []).map((t) => ({ ...t }));
const baseOf = (key: string) => key.split("#")[0];

harness.api = (method: string, path: string, options?: any) => {
    if (method === "GET" && path === "auth/routes/api/allowed") {
        const entries = config.apiRoutes ?? [`PUT ${TRIGGER_ROUTE}`, `DELETE ${TRIGGER_ROUTE}`];
        return {
            userId: "user-1",
            routes: entries.map((entry) => {
                const [m, p] = entry.split(" ");
                return { path: p, methods: [m], category: "test" };
            }),
        };
    }
    if (method === "GET" && path.endsWith("/triggers")) {
        return { message: { Items: stored.map((t) => ({ ...t })) } };
    }
    if (method === "GET" && path.includes("/templates")) {
        return { message: { Items: [{ templateId: "t1", templateName: "Template One" }] } };
    }
    const put = path.match(/\/triggers\/(.+)$/);
    if (method === "PUT" && put) {
        const key = decodeURIComponent(put[1]);
        const body = options?.body ?? {};
        harness.saved.push({ key, body });
        if (config.saveStatus && config.saveStatus >= 400) {
            throw new harness.ApiError(config.saveMessage ?? "Rejected", config.saveStatus, {
                message: config.saveMessage ?? "Rejected",
            });
        }
        const { triggerType: _t, enabled, ...settings } = body;
        const row = { triggerType: key, enabled, triggerConfig: settings };
        const at = stored.findIndex((t) => t.triggerType === key);
        if (at >= 0) stored[at] = row;
        else stored.push(row);
        const other = baseOf(key) === "uploadSession" ? "fileUpload" : "uploadSession";
        const overlap =
            enabled && stored.some((t) => baseOf(t.triggerType) === other && t.enabled !== false);
        return {
            message: {
                ...row,
                ...(overlap
                    ? {
                          warnings: [
                              "This workflow also has an enabled trigger of the other upload kind.",
                          ],
                      }
                    : {}),
            },
        };
    }
    if (method === "DELETE" && put) {
        const key = decodeURIComponent(put[1]);
        const at = stored.findIndex((t) => t.triggerType === key);
        if (at >= 0) stored.splice(at, 1);
        return { message: "Trigger deleted" };
    }
    return {};
};

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
const pipelineRefs = [{ pipelineId: "p1", pipelineDatabaseId: "db1" }];

function Harness() {
    const [dark, setDark] = useState(false);
    useEffect(() => {
        applyMode(dark ? Mode.Dark : Mode.Light);
        for (const el of [document.documentElement, document.body]) {
            el.classList.toggle("awsui-dark-mode", dark);
            el.style.backgroundColor = dark ? "#0f1b2a" : "";
            el.style.colorScheme = dark ? "dark" : "";
        }
    }, [dark]);
    useEffect(() => {
        harness.setDark = setDark;
    }, []);
    return (
        <QueryClientProvider client={queryClient}>
            <ToastProvider>
                <main data-testid="triggers-page" className="p-4">
                    <TriggersEditor
                        databaseId="db1"
                        workflowId="wf1"
                        pipelineRefs={pipelineRefs}
                        systemLocked={!!config.systemLocked}
                    />
                </main>
            </ToastProvider>
        </QueryClientProvider>
    );
}

createRoot(document.getElementById("root")!).render(<Harness />);
