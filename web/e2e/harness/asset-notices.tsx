/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Harness for the notices of the Create Asset hand-off (#2998, part of #1528): the "Upload incomplete"
 * alert of the asset page and the "created without its file" notice of Create Asset. Both are Cloudscape
 * Alerts on Cloudscape pages; this page shows them in the app's top navigation shell over the API stub.
 * A spec sets `window.__harnessConfig` (see transfers-page.tsx) with `sessions`, `apiRoutes`,
 * `deleteFails` and `features`, and `currentVersionAt` for the landed-files rule. Not app code.
 */
import React, { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { HashRouter } from "react-router-dom";
import Box from "@cloudscape-design/components/box";
import TopNavigation from "@cloudscape-design/components/top-navigation";
import { applyMode, Mode } from "@cloudscape-design/global-styles";
import "../../src/styles/index.scss";
import "../../src/styles/theme.css";
import "../../src/styles/tailwind.css";
import UploadIncompleteAlert from "../../src/components/asset/UploadIncompleteAlert";
import OrphanAssetAlert from "../../src/components/single/OrphanAssetAlert";
import { appCache } from "../../src/services/appCache";
import "./setup";

const config = (window as any).__harnessConfig ?? { features: ["UPLOADSESSIONS"] };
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
        <>
            <div id="top-bar" style={{ position: "sticky", top: 0, zIndex: 1002 }}>
                <TopNavigation identity={{ href: "#", title: "VAMS" }} utilities={[]} />
            </div>
            <HashRouter>
                <div data-testid="notices" style={{ padding: "16px 20px" }}>
                    <Box variant="h1">Survey scan</Box>
                    {config.showIncomplete !== false && (
                        <UploadIncompleteAlert
                            databaseId="db-1"
                            assetId="asset-1"
                            currentVersionAt={config.currentVersionAt}
                        />
                    )}
                    {config.showOrphan !== false && (
                        <OrphanAssetAlert
                            databaseId="db-1"
                            assetId="asset-1"
                            assetName="Survey scan"
                            reason="the upload session could not be created."
                        />
                    )}
                </div>
            </HashRouter>
        </>
    );
}

createRoot(document.getElementById("root")!).render(<Harness />);
