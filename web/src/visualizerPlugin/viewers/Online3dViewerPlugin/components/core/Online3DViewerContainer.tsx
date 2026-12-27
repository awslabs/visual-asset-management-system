/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useEffect, useRef, useState } from "react";
import { downloadAsset } from "../../../../../services/APIService";
import { downloadFailureMessage } from "../../../../core/streamFailure";
import { Online3DViewerProps } from "../../types/viewer.types";
import { ViewerProvider, useViewerContext } from "../../context/ViewerContext";
import { ViewerCanvas } from "./ViewerCanvas";
import { Header } from "../layout/Header";
import { Toolbar } from "../layout/Toolbar";
import { ResizableLeftPanel } from "../layout/ResizableLeftPanel";
import { ResizableRightPanel } from "../layout/ResizableRightPanel";
import { LoadingOverlay } from "./LoadingOverlay";
import "./Online3DViewerContainer.css";

// Inner component that uses the context
const Online3DViewerInner: React.FC<Online3DViewerProps> = ({
    assetId,
    databaseId,
    assetKey,
    multiFileKeys,
    multiFiles,
    versionId,
    assetVersionId,
}) => {
    const { state, settings, updateState, loadModel, clearModel } = useViewerContext();

    const [modelUrls, setModelUrls] = useState<string[]>([]);
    const [mainFileName, setMainFileName] = useState<string>("");

    // Load assets following the same pattern as the original component
    useEffect(() => {
        const loadAssets = async () => {
            if (!assetKey && (!multiFileKeys || multiFileKeys.length === 0)) {
                updateState({ isLoading: false });
                return;
            }

            console.log("Online3DViewer loading assets:", {
                assetId,
                databaseId,
                assetKey,
                multiFileKeys,
                versionId,
            });

            try {
                updateState({ error: null, isLoading: true });
                const urls: string[] = [];
                // Why the first refused file of a multi-file selection was refused, for the error state.
                let firstRefusal: string | null = null;
                let fileName = "";

                if (multiFileKeys && multiFileKeys.length > 0) {
                    // Load multiple files
                    console.log("Loading multiple assets:", multiFileKeys);

                    for (let i = 0; i < multiFileKeys.length; i++) {
                        const key = multiFileKeys[i];
                        // Per-file asset context (Decision #3): when a multi-file selection
                        // spans assets, each file downloads from its OWN assetId/databaseId.
                        // Falls back to the shared top-level pair for single-asset callers.
                        const fileAssetId = multiFiles?.[i]?.assetId || assetId;
                        const fileDatabaseId = multiFiles?.[i]?.databaseId || databaseId;
                        try {
                            const response = await downloadAsset({
                                downloadContext: "viewer",
                                assetId: fileAssetId,
                                databaseId: fileDatabaseId,
                                key: key,
                                versionId: versionId,
                                assetVersionId: assetVersionId as any,
                                downloadType: "assetFile",
                            });

                            if (response !== false && Array.isArray(response)) {
                                if (response[0] !== false) {
                                    urls.push(response[1]);
                                    if (!fileName) fileName = key; // Use first file as main name
                                    console.log(`Successfully loaded file: ${key}`);
                                } else {
                                    // Console logging only: a % specifier in the interpolated value
                                    // can at most garble this one log line; nothing is executed,
                                    // stored or returned from it.
                                    // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring
                                    console.error(`Failed to load file: ${key}`, response[1]);
                                    if (!firstRefusal) {
                                        firstRefusal = downloadFailureMessage(
                                            response,
                                            "No files could be loaded successfully"
                                        );
                                    }
                                }
                            }
                        } catch (fileError) {
                            // Console logging only: a % specifier in the interpolated value can at
                            // most garble this one log line; nothing is executed, stored or
                            // returned from it.
                            // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring
                            console.error(`Error loading file ${key}:`, fileError);
                        }
                    }
                } else if (assetKey && assetKey !== "") {
                    // Load single file
                    console.log("Loading single asset:", assetKey);

                    const response = await downloadAsset({
                        downloadContext: "viewer",
                        assetId: assetId,
                        databaseId: databaseId,
                        key: assetKey || "",
                        versionId: versionId,
                        assetVersionId: assetVersionId as any,
                        downloadType: "assetFile",
                    });

                    if (response !== false && Array.isArray(response)) {
                        if (response[0] !== false) {
                            urls.push(response[1]);
                            fileName = assetKey;
                        } else {
                            console.error("Error loading single asset:", response[1]);
                            throw new Error(
                                downloadFailureMessage(response, "Failed to download 3D model file")
                            );
                        }
                    } else {
                        throw new Error("Invalid response format");
                    }
                }

                if (urls.length > 0) {
                    // Presigned URLs — log the count, not the signed URLs.
                    console.log(`Successfully loaded ${urls.length} model URLs`);
                    setModelUrls(urls);
                    setMainFileName(fileName);

                    // Don't set model as loaded here - let the viewer's onModelLoaded callback handle it
                    // Just store the URLs for loading
                } else {
                    throw new Error(firstRefusal || "No files could be loaded successfully");
                }
            } catch (error) {
                console.error("Error loading assets:", error);
                updateState({
                    error: error instanceof Error ? error.message : "Failed to load 3D model files",
                    isLoading: false,
                });
            }
        };

        loadAssets();
    }, [
        assetId,
        assetKey,
        databaseId,
        versionId,
        assetVersionId,
        multiFileKeys,
        multiFiles,
        updateState,
    ]);

    // Load model URLs into viewer when both viewer and URLs are ready
    useEffect(() => {
        if (state.viewerInitialized && state.viewer && modelUrls.length > 0) {
            // Console logging only: a % specifier in the interpolated value can at most garble this
            // one log line; nothing is executed, stored or returned from it.
            // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring
            console.log(`Loading ${modelUrls.length} files into Online3DViewer:`, modelUrls);

            try {
                // Store file information first
                const fileNames =
                    multiFileKeys && multiFileKeys.length > 0 ? multiFileKeys : [assetKey];
                const cleanFileNames = fileNames.filter((name) => name && name !== "");

                // Update the model state with file information
                updateState({
                    model: {
                        loaded: false,
                        files: cleanFileNames,
                        urls: modelUrls,
                        fileNames: cleanFileNames,
                    },
                    isLoading: true,
                });

                // // Clear any existing model first
                // if (state.viewer.embeddedViewer) {
                //     try {
                //         state.viewer.embeddedViewer.Clear();
                //     } catch (error) {
                //         console.warn("Could not clear existing model:", error);
                //     }
                // }

                // Use the EmbeddedViewer's LoadModelFromUrlList method
                if (state.viewer.LoadModelFromUrlList) {
                    // Direct method available
                    state.viewer.LoadModelFromUrlList(modelUrls);
                } else if (state.viewer.embeddedViewer) {
                    // Use embeddedViewer reference
                    state.viewer.embeddedViewer.LoadModelFromUrlList(modelUrls);
                } else {
                    // Fallback - viewer should be the EmbeddedViewer itself
                    state.viewer.LoadModelFromUrlList(modelUrls);
                }

                updateState({
                    isLoading: false,
                });
            } catch (error) {
                console.error("Error loading model into viewer:", error);
                updateState({
                    error: "Failed to load model into viewer",
                    isLoading: false,
                });
            }
        }
    }, [state.viewerInitialized, state.viewer, modelUrls, updateState, multiFileKeys, assetKey]);

    // Cleanup on unmount
    useEffect(() => {
        return () => {
            clearModel();
        };
    }, [clearModel]);

    // Show error state
    if (state.error) {
        return (
            <div className="ov-error-container">
                <div className="ov-error-content">
                    <div>Error: {state.error}</div>
                </div>
            </div>
        );
    }

    return (
        <div
            className="ov-container"
            data-theme={settings.themeId}
            data-has-model={state.model ? "true" : "false"}
        >
            {/* Header */}
            <Header fileName={mainFileName} />

            {/* Toolbar */}
            <Toolbar />

            {/* Main content area with resizable panels */}
            <div className="ov-main">
                <ResizableLeftPanel />
                <div style={{ flex: 1, display: "flex", minWidth: 0 }}>
                    <ViewerCanvas />
                </div>
                <ResizableRightPanel />
            </div>

            {/* Loading overlay */}
            {(state.isLoading || !state.viewerInitialized) && (
                <LoadingOverlay
                    scriptsLoaded={state.scriptsLoaded}
                    viewerInitialized={state.viewerInitialized}
                    assetsLoaded={!state.isLoading}
                />
            )}
        </div>
    );
};

// Main container component with provider
const Online3DViewerContainer: React.FC<Online3DViewerProps> = (props) => {
    return (
        <ViewerProvider>
            <Online3DViewerInner {...props} />
        </ViewerProvider>
    );
};

export default Online3DViewerContainer;
