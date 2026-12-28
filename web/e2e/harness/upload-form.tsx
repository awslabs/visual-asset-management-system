/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Harness for the Add Files form and the File Manager's drop-to-upload (#1528, owner UAT). It mounts the real
 * `ModifyAssetsUploadsPage` at `#/databases/db-1/assets/asset-1/uploads` and the real File Manager tree
 * (`DirectoryTree`) at `#/files` over a fixed tree of folders, under one HashRouter, so a drop on the tree
 * opens the real form. API calls go to the stub of `vite.harness.config.ts` (`__harnessConfig.apiRoutes`
 * decides whether uploads are allowed). Not app code.
 */
import React, { useEffect, useReducer, useState } from "react";
import { createRoot } from "react-dom/client";
import { HashRouter, Route, Routes } from "react-router-dom";
import TopNavigation from "@cloudscape-design/components/top-navigation";
import { applyMode, Mode } from "@cloudscape-design/global-styles";
import "../../src/styles/index.scss";
import "../../src/styles/theme.css";
import "../../src/styles/tailwind.css";
import ModifyAssetsUploadsPage from "../../src/pages/AssetUpload/ModifyAssetsUploads";
import {
    DirectoryTree,
    FileManagerContext,
} from "../../src/components/filemanager/components/FileTreeView";
import { appCache } from "../../src/services/appCache";
import "./setup";

const config = (window as any).__harnessConfig ?? { features: ["UPLOADSESSIONS"] };
appCache.setItem("config", { featuresEnabled: config.features ?? [] });
localStorage.setItem("user", JSON.stringify({ username: "user-1" }));

function node(
    name: string,
    relativePath: string,
    level: number,
    isFolder: boolean,
    subTree: any[] = []
) {
    return {
        name,
        displayName: name,
        relativePath,
        keyPrefix: relativePath,
        level,
        expanded: true,
        isFolder,
        subTree,
    };
}

const TREE = node("Survey scan", "/", 0, true, [
    node("scans", "/scans/", 1, true, [node("cloud.laz", "/scans/cloud.laz", 2, false)]),
    node("docs", "/docs/", 1, true, []),
    node("readme.txt", "/readme.txt", 1, false),
]);

function FileTreeHarness() {
    const [state, dispatch] = useReducer(
        (s: any, action: any) => {
            if (action.type === "SELECT_ITEM") return { ...s, selectedItem: action.payload.item };
            return s;
        },
        {
            fileTree: TREE,
            unfilteredFileTree: TREE,
            selectedItem: TREE,
            selectedItems: [],
            multiSelectMode: false,
            databaseId: "db-1",
            assetId: "asset-1",
            loading: false,
            loadingPhase: "complete",
            loadingProgress: { current: 0, total: null },
            searchTerm: "",
            searchResults: [],
            isSearching: false,
            showArchived: false,
            showNonIncluded: false,
            readOnly: false,
            expandedFolders: new Set<string>(),
        }
    );
    return (
        <div style={{ padding: 16, width: 420 }} data-testid="file-tree-harness">
            <FileManagerContext.Provider value={{ state, dispatch } as any}>
                <DirectoryTree />
            </FileManagerContext.Provider>
        </div>
    );
}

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
                        <Route path="/files" element={<FileTreeHarness />} />
                        <Route
                            path="/databases/:databaseId/assets/:assetId/uploads"
                            element={<ModifyAssetsUploadsPage />}
                        />
                    </Routes>
                </HashRouter>
            </div>
        </>
    );
}

createRoot(document.getElementById("root")!).render(<Harness />);
