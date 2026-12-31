/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Harness for the Transfers page (#2931, #1528): the real `TransfersPage` in the app's top navigation
 * shell, over the in-memory session server of `setup.ts` and the API stub of `stubs/apiClient.ts`.
 * A spec sets `window.__harnessConfig` with `page.addInitScript` before the page loads:
 *
 *   { features: ["UPLOADSESSIONS", "ZIPDOWNLOADS"], apiRoutes: ["GET /download/zip"], zipJobs: [] }
 *
 * `features` becomes the deployment's feature list, `apiRoutes` the API's route answer for the
 * caller, `webRoutes` the allowed web routes (all when absent). Not app code.
 */
import React, { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { HashRouter } from "react-router-dom";
import AppLayout from "@cloudscape-design/components/app-layout";
import TopNavigation from "@cloudscape-design/components/top-navigation";
import { applyMode, Mode } from "@cloudscape-design/global-styles";
import "../../src/styles/index.scss";
import "../../src/styles/theme.css";
import "../../src/styles/tailwind.css";
import { ToastProvider } from "../../src/features/orchestration/components/ToastProvider";
import TransfersPage from "../../src/pages/TransfersPage";
import { TransferPanel } from "../../src/transfers/TransferPanel";
import { appCache } from "../../src/services/appCache";
import "./setup";

const config = (window as any).__harnessConfig ?? {
    features: ["UPLOADSESSIONS", "ZIPDOWNLOADS"],
};
appCache.setItem("config", { featuresEnabled: config.features ?? [] });
localStorage.setItem("user", JSON.stringify({ username: "user-1" }));

function Harness() {
    const [dark, setDark] = useState(false);
    // The top-bar panel, opened by a spec (`__harness.setPanelOpen(true)`) to check what it lists.
    const [panelOpen, setPanelOpen] = useState(false);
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
        (window as any).__harness.setPanelOpen = setPanelOpen;
    }, []);
    return (
        <ToastProvider>
            <div id="top-bar" style={{ position: "sticky", top: 0, zIndex: 1002 }}>
                <TopNavigation identity={{ href: "#", title: "VAMS" }} utilities={[]} />
            </div>
            {/* The page sits in AppLayout's content slot as routes.tsx puts it (navigation open: no content
                paddings), so the page surface and the layout's own background behave as in the app. */}
            <HashRouter>
                <AppLayout
                    headerSelector="#top-bar"
                    navigationHide
                    toolsHide
                    disableContentPaddings
                    maxContentWidth={Number.MAX_SAFE_INTEGER}
                    contentType="default"
                    content={<TransfersPage />}
                />
                <TransferPanel open={panelOpen} onClose={() => setPanelOpen(false)} />
            </HashRouter>
        </ToastProvider>
    );
}

createRoot(document.getElementById("root")!).render(<Harness />);
