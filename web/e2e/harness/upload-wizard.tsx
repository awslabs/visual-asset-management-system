/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Harness for the Create Asset wizard (#1528, owner UAT 2026-12-30). It mounts the real `AssetUploadPage` at
 * `#/upload/db-1` under one HashRouter. API calls go to the stub of `vite.harness.config.ts`; the answers
 * for the database, its tags and tag types and the metadata schema come from `wizardApi` below, over the
 * transfers harness answers. Not app code.
 */
import React, { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { HashRouter, Route, Routes } from "react-router-dom";
import TopNavigation from "@cloudscape-design/components/top-navigation";
import { applyMode, Mode } from "@cloudscape-design/global-styles";
import "../../src/styles/index.scss";
import "../../src/styles/theme.css";
import "../../src/styles/tailwind.css";
import AssetUploadPage from "../../src/pages/AssetUpload/AssetUpload";
import { appCache } from "../../src/services/appCache";
import "./setup";

const config = (window as any).__harnessConfig ?? { features: ["UPLOADSESSIONS"] };
appCache.setItem("config", { featuresEnabled: config.features ?? [] });
localStorage.setItem("user", JSON.stringify({ username: "user-1" }));

const DATABASE = {
    databaseId: "db-1",
    description: "Survey database",
    restrictMetadataOutsideSchemas: false,
    restrictFileUploadsToExtensions: config.restrictExtensions ?? "",
    // The spec's extra fields of the database record (a bound compliance schema, its auto-evaluation).
    ...(config.database ?? {}),
};

const harness = (window as any).__harness;
const baseApi = harness.api;
harness.api = (method: string, path: string, options?: any) => {
    const custom = (window as any).__harnessConfig?.wizardApi;
    if (custom) {
        const answer = custom(method, path, options);
        if (answer !== undefined) return answer;
    }
    if (method === "GET" && path === "compliance/schemas") {
        // `schemas` and `schemaDelayMs` come from the spec: the listing answers after the delay.
        const answer = { schemas: (window as any).__harnessConfig?.schemas ?? [] };
        const delay = (window as any).__harnessConfig?.schemaDelayMs ?? 0;
        return new Promise((resolve) => setTimeout(() => resolve(answer), delay));
    }
    if (method === "GET" && path === "database") return { Items: [DATABASE] };
    if (method === "GET" && path === "database/db-1") return DATABASE;
    if (method === "GET" && /^(tags|tag-types)$/.test(path)) return { message: { Items: [] } };
    return baseApi(method, path, options);
};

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
        <>
            <div
                id="top-bar"
                style={{ position: "fixed", top: 0, left: 0, right: 0, zIndex: 1002 }}
            >
                <TopNavigation identity={{ href: "#", title: "VAMS" }} utilities={[]} />
            </div>
            <div style={{ paddingTop: 56 }}>
                <HashRouter>
                    <Routes>
                        <Route path="/upload/:databaseId" element={<AssetUploadPage />} />
                        <Route path="/upload" element={<AssetUploadPage />} />
                        <Route
                            path="/assets"
                            element={<div data-testid="assets-page">Assets</div>}
                        />
                    </Routes>
                </HashRouter>
            </div>
        </>
    );
}

createRoot(document.getElementById("root")!).render(<Harness />);
