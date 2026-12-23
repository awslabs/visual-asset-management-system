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
import TopNavigation from "@cloudscape-design/components/top-navigation";
import { applyMode, Mode } from "@cloudscape-design/global-styles";
import "../../src/styles/index.scss";
import "../../src/styles/theme.css";
import "../../src/styles/tailwind.css";
import { ToastProvider } from "../../src/features/orchestration/components/ToastProvider";
import TransfersPage from "../../src/pages/TransfersPage";
import { appCache } from "../../src/services/appCache";
import "./setup";

const config = (window as any).__harnessConfig ?? {
    features: ["UPLOADSESSIONS", "ZIPDOWNLOADS"],
};
appCache.setItem("config", { featuresEnabled: config.features ?? [] });
localStorage.setItem("user", JSON.stringify({ username: "user-1" }));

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
        (window as any).__harness.setDark = setDark;
    }, []);
    return (
        <ToastProvider>
            <div id="top-bar" style={{ position: "sticky", top: 0, zIndex: 1002 }}>
                <TopNavigation identity={{ href: "#", title: "VAMS" }} utilities={[]} />
            </div>
            <HashRouter>
                <TransfersPage />
            </HashRouter>
        </ToastProvider>
    );
}

createRoot(document.getElementById("root")!).render(<Harness />);
