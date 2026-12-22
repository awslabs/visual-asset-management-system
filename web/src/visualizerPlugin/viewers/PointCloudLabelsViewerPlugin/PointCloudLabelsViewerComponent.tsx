/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { appCache } from "../../../services/appCache";
import LoadingSpinner from "../../components/LoadingSpinner";
import { ViewerPluginProps } from "../../core/types";
import { useInfoBoxClearOfPanel } from "../../core/useOverlap";
import { VIEWER_LAYER, aboveHostFooter } from "../../core/viewerLayers";
import { ThreeJSDependencyManager } from "../ThreeJSViewerPlugin/dependencies";
import {
    Bounds,
    boxesBounds,
    capBoxes,
    defaultMinConfidence,
    filterBoxes,
    labelCounts,
    originForBoxes,
    sortByConfidence,
} from "./boxMath";
import { LabelBox, Sidecar, Vec3, tilesFromAnotherRun } from "./labelsContract";
import { FileRequest, loadSidecar, loadTileIndex, loadTileSet } from "./labelsData";
import {
    NOTHING_TO_SHOW_COPY,
    NOT_LABELED_COPY,
    TileState,
    pointsSummary,
    viewerNotices,
} from "./labelsNotices";
import PointCloudLabelsPanel from "./PointCloudLabelsPanel";
import { PointCloudScene, createPointCloudScene } from "./PointCloudScene";
import {
    ColorMode,
    availableColorModes,
    defaultColorMode,
    startColorMode,
    usableColorModes,
} from "./pointColors";

const DEFAULT_POINT_SIZE = 2;

/** What the viewer is doing with the file before it can draw a scene. */
type Phase =
    | { kind: "loading-boxes" }
    | { kind: "not-labeled" }
    | { kind: "failed"; message: string }
    | { kind: "scene" };

/** Where the scene is centred and how far it reaches, once the tile index is known. */
interface SceneFrame {
    origin: Vec3;
    /** scene coordinates */
    bounds: Bounds;
}

const darkMode = () => document.body.classList.contains("awsui-dark-mode");

const coverBox: React.CSSProperties = {
    position: "relative",
    height: "100%",
    width: "100%",
    display: "flex",
    alignItems: "center",
    justifyContent: "center",
    background: "var(--vams-bg-primary)",
};

const messageBox: React.CSSProperties = {
    maxWidth: "800px",
    maxHeight: "100%",
    overflowY: "auto",
    boxSizing: "border-box",
    textAlign: "center",
    padding: "20px",
    lineHeight: 1.5,
};

const PointCloudLabelsViewerComponent: React.FC<ViewerPluginProps> = ({
    assetId,
    databaseId,
    assetKey,
    versionId,
    assetVersionId,
}) => {
    const containerRef = useRef<HTMLDivElement>(null);
    const sceneRef = useRef<PointCloudScene | null>(null);
    const [config] = useState(appCache.getItem("config"));
    const [phase, setPhase] = useState<Phase>({ kind: "loading-boxes" });
    const [sidecar, setSidecar] = useState<Sidecar | null>(null);
    const [sceneReady, setSceneReady] = useState(false);
    const [frame, setFrame] = useState<SceneFrame | null>(null);
    const [tiles, setTiles] = useState<TileState>({ kind: "loading" });
    const [colorModes, setColorModes] = useState<ColorMode[]>([]);
    const [colorMode, setColorMode] = useState<ColorMode>("height");
    const [pointSize, setPointSize] = useState(DEFAULT_POINT_SIZE);
    const [hiddenLabels, setHiddenLabels] = useState<ReadonlySet<string>>(new Set());
    const [minConfidence, setMinConfidence] = useState(0);
    const [selectedId, setSelectedId] = useState<string | null>(null);
    const [showPanel, setShowPanel] = useState(true);
    const [dismissedNotices, setDismissedNotices] = useState(false);
    const { panelRef, infoBoxRef, infoBoxVisibility } = useInfoBoxClearOfPanel();

    const sidecarRef = useRef<Sidecar | null>(null);
    const selectedIdRef = useRef<string | null>(null);
    selectedIdRef.current = selectedId;

    const selectBox = useCallback((id: string | null) => {
        setSelectedId(id);
        const box = sidecarRef.current?.boxes.find((candidate) => candidate.id === id);
        if (box) sceneRef.current?.focusBox(box);
    }, []);
    const selectBoxRef = useRef(selectBox);
    selectBoxRef.current = selectBox;

    // 1. The boxes: the sidecar beside the file.
    useEffect(() => {
        const abort = new AbortController();
        setPhase({ kind: "loading-boxes" });
        setSidecar(null);
        sidecarRef.current = null;
        setFrame(null);
        setTiles({ kind: "loading" });
        setSceneReady(false);
        setSelectedId(null);
        setHiddenLabels(new Set());
        setDismissedNotices(false);

        if (!assetKey) {
            setPhase({ kind: "failed", message: "No file was given to show." });
            return () => abort.abort();
        }
        loadSidecar({ databaseId, assetId, assetKey, assetVersionId, signal: abort.signal })
            .then((result) => {
                if (abort.signal.aborted) return;
                if (result.kind === "missing") return setPhase({ kind: "not-labeled" });
                if (result.kind !== "ok") {
                    return setPhase({ kind: "failed", message: result.message });
                }
                sidecarRef.current = result.sidecar;
                setSidecar(result.sidecar);
                setMinConfidence(defaultMinConfidence(result.sidecar.runConfidence));
                setPhase({ kind: "scene" });
            })
            .catch((error) => {
                if (abort.signal.aborted) return;
                console.error("Point Cloud Labels viewer: reading the detections failed", error);
                setPhase({ kind: "failed", message: "Unable to load the detections file." });
            });
        return () => abort.abort();
    }, [assetId, databaseId, assetKey, assetVersionId]);

    // 2. The scene and the points. Starts once the boxes are known, so the boxes are never lost to
    //    a failure to draw points.
    useEffect(() => {
        if (phase.kind !== "scene" || !sidecar || !containerRef.current) return;
        const abort = new AbortController();
        const container = containerRef.current;
        let scene: PointCloudScene | null = null;
        let observer: ResizeObserver | null = null;
        let themeObserver: MutationObserver | null = null;

        const run = async () => {
            try {
                await ThreeJSDependencyManager.loadThreeJS();
            } catch (error) {
                if (abort.signal.aborted) return;
                console.error("Point Cloud Labels viewer: loading three.js failed", error);
                setPhase({ kind: "failed", message: "Unable to load the 3D library." });
                return;
            }
            if (abort.signal.aborted) return;
            try {
                const bundle = (window as any).THREEBundle;
                scene = createPointCloudScene(container, bundle, {
                    dark: darkMode(),
                    pointSize: DEFAULT_POINT_SIZE,
                    onPick: (id) => selectBoxRef.current(id),
                });
            } catch (error) {
                console.error("Point Cloud Labels viewer: starting WebGL failed", error);
                setPhase({
                    kind: "failed",
                    message:
                        "This browser could not start 3D graphics (WebGL), so the scene cannot be drawn.",
                });
                return;
            }
            sceneRef.current = scene;
            if (typeof ResizeObserver !== "undefined") {
                observer = new ResizeObserver(() => scene?.resize());
                observer.observe(container);
            }
            themeObserver = new MutationObserver(() => scene?.setTheme(darkMode()));
            themeObserver.observe(document.body, {
                attributes: true,
                attributeFilter: ["class"],
            });

            const request: FileRequest = {
                databaseId,
                assetId,
                assetKey: assetKey as string,
                assetVersionId,
                signal: abort.signal,
            };
            let indexResult;
            try {
                indexResult = await loadTileIndex(request, config?.api ?? "");
            } catch {
                return;
            }
            if (abort.signal.aborted) return;

            if (indexResult.kind !== "ok") {
                // No points: the boxes are drawn alone, framed on their own bounds.
                const origin = originForBoxes(sidecar.boxes);
                const world = boxesBounds(sidecar.boxes);
                const bounds: Bounds = world
                    ? {
                          min: [
                              world.min[0] - origin[0],
                              world.min[1] - origin[1],
                              world.min[2] - origin[2],
                          ],
                          max: [
                              world.max[0] - origin[0],
                              world.max[1] - origin[1],
                              world.max[2] - origin[2],
                          ],
                      }
                    : { min: [-1, -1, -1], max: [1, 1, 1] };
                scene.setViewBounds(bounds, true);
                setFrame({ origin, bounds });
                setColorModes([]);
                setTiles(
                    indexResult.kind === "missing"
                        ? { kind: "none" }
                        : { kind: "unavailable", message: indexResult.message }
                );
                setSceneReady(true);
                return;
            }

            const { index } = indexResult;
            const { origin } = index;
            const bounds: Bounds = {
                min: [
                    index.boundsMin[0] - origin[0],
                    index.boundsMin[1] - origin[1],
                    index.boundsMin[2] - origin[2],
                ],
                max: [
                    index.boundsMax[0] - origin[0],
                    index.boundsMax[1] - origin[1],
                    index.boundsMax[2] - origin[2],
                ],
            };
            const modes = availableColorModes(index.pointFormat);
            let mode = defaultColorMode(index.pointFormat);
            scene.setHeightRange(bounds.min[2], bounds.max[2]);
            scene.setColorMode(mode);
            scene.setViewBounds(bounds, true);
            setColorModes(modes);
            setColorMode(mode);
            setFrame({ origin, bounds });
            setSceneReady(true);

            const progress = await loadTileSet(
                request,
                config?.api ?? "",
                index,
                (tile, points) => {
                    // A colour value of 0 throughout (an 8-bit LAS colour read as 16-bit) draws a black
                    // cloud: start in another mode, and leave Colour selectable.
                    if (tile.level === 0) {
                        // Every LAS point has an intensity field, 0 when the scanner stored none:
                        // an Intensity mode over it would draw a black cloud, so it is not offered.
                        const usable = usableColorModes(index.pointFormat, points);
                        if (usable.length !== modes.length) setColorModes(usable);
                        if (mode === "rgb") {
                            mode = startColorMode(index.pointFormat, points);
                            if (mode !== "rgb") {
                                scene?.setColorMode(mode);
                                setColorMode(mode);
                            }
                        }
                    }
                    scene?.addTile(points);
                }
            );
            if (abort.signal.aborted) return;
            if (progress.loaded === 0) {
                setTiles({
                    kind: "unavailable",
                    message: progress.firstFailure ?? "The point tiles could not be loaded.",
                });
                return;
            }
            setTiles({
                kind: "ready",
                loadedPoints: progress.points,
                totalPoints: index.totalPoints || progress.points,
                thinned: index.thinned,
                failedTiles: progress.failed,
                skippedForBudget: progress.skippedForBudget,
                fromAnotherRun: tilesFromAnotherRun(index, sidecar),
                sourceVersionId: index.sourceVersionId,
            });
        };
        run().catch((error) => {
            if (abort.signal.aborted) return;
            console.error("Point Cloud Labels viewer failed", error);
            setPhase({ kind: "failed", message: "The point cloud labels could not be shown." });
        });

        return () => {
            abort.abort();
            observer?.disconnect();
            themeObserver?.disconnect();
            scene?.dispose();
            if (sceneRef.current === scene) sceneRef.current = null;
        };
        // The scene is built once per loaded sidecar; later changes go through the effects below.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [phase.kind, sidecar]);

    // Boxes in the scene follow the filters.
    const labels = useMemo(() => labelCounts(sidecar?.boxes ?? []), [sidecar]);
    // The boxes that pass the filters, most confident first, cut to the most the scene and the list
    // hold; `hiddenBoxes` is how many passed but were left out.
    const { shown: visibleBoxes, hidden: hiddenBoxes } = useMemo((): {
        shown: LabelBox[];
        hidden: number;
    } => {
        if (!sidecar) return { shown: [], hidden: 0 };
        const shown = new Set(labels.map((entry) => entry.label));
        hiddenLabels.forEach((label) => shown.delete(label));
        return capBoxes(
            sortByConfidence(filterBoxes(sidecar.boxes, { labels: shown, minConfidence }))
        );
    }, [sidecar, labels, hiddenLabels, minConfidence]);

    useEffect(() => {
        if (!sceneReady || !frame) return;
        sceneRef.current?.setBoxes(visibleBoxes, frame.origin, selectedIdRef.current);
    }, [sceneReady, frame, visibleBoxes]);

    useEffect(() => {
        sceneRef.current?.setSelected(selectedId);
    }, [selectedId]);

    useEffect(() => {
        sceneRef.current?.setColorMode(colorMode);
    }, [colorMode]);

    useEffect(() => {
        sceneRef.current?.setPointSize(pointSize);
    }, [pointSize]);

    const toggleLabel = useCallback((label: string) => {
        setHiddenLabels((previous) => {
            const next = new Set(previous);
            if (next.has(label)) next.delete(label);
            else next.add(label);
            return next;
        });
    }, []);

    const notices = useMemo(
        () =>
            sidecar
                ? viewerNotices({
                      sidecar,
                      tiles,
                      hiddenBoxes,
                      openVersionId: versionId,
                      assetVersionId,
                  })
                : [],
        [sidecar, tiles, hiddenBoxes, versionId, assetVersionId]
    );

    if (phase.kind === "not-labeled" || phase.kind === "failed") {
        // Keyed apart from the scene root so React does not reuse the scene container, which holds a
        // canvas appended outside React, for the message.
        const isFailure = phase.kind === "failed";
        return (
            <div key="pcl-viewer-message" style={coverBox} id="pcl-viewer-root">
                <div
                    style={{
                        ...messageBox,
                        color: isFailure ? "var(--vams-color-error)" : "var(--vams-text-primary)",
                    }}
                    role={isFailure ? "alert" : "status"}
                >
                    {isFailure ? (
                        <div style={{ fontSize: "1.2em" }}>{phase.message}</div>
                    ) : (
                        <>
                            <div style={{ fontSize: "1.3em", fontWeight: "bold" }}>
                                {NOT_LABELED_COPY.header}
                            </div>
                            <div style={{ fontSize: "1.1em", marginTop: "8px" }}>
                                {NOT_LABELED_COPY.body}
                            </div>
                        </>
                    )}
                </div>
            </div>
        );
    }

    const nothingToDraw =
        sceneReady &&
        sidecar !== null &&
        sidecar.boxes.length === 0 &&
        (tiles.kind === "none" || tiles.kind === "unavailable");
    const loadingMessage =
        phase.kind === "loading-boxes"
            ? "Loading detections..."
            : !sceneReady
            ? "Preparing the scene..."
            : "";

    return (
        <div
            key="pcl-viewer"
            style={{ position: "relative", height: "100%", width: "100%" }}
            id="pcl-viewer-root"
        >
            <div ref={containerRef} style={{ width: "100%", height: "100%" }} />

            {notices.length > 0 && !dismissedNotices && !nothingToDraw && (
                <div
                    role="status"
                    style={{
                        position: "absolute",
                        top: "10px",
                        left: "50%",
                        transform: "translateX(-50%)",
                        width: "min(560px, calc(100% - 340px))",
                        minWidth: "240px",
                        backgroundColor: "rgba(255, 244, 214, 0.95)",
                        color: "#5f4200",
                        border: "1px solid #c99400",
                        borderRadius: "4px",
                        padding: "8px 28px 8px 12px",
                        fontSize: "0.85em",
                        zIndex: VIEWER_LAYER.notice,
                    }}
                >
                    {notices.map((notice) => (
                        <div key={notice} style={{ margin: "2px 0" }}>
                            {notice}
                        </div>
                    ))}
                    <button
                        onClick={() => setDismissedNotices(true)}
                        aria-label="Dismiss notices"
                        title="Dismiss"
                        style={{
                            position: "absolute",
                            top: "4px",
                            right: "6px",
                            background: "none",
                            border: "none",
                            color: "#5f4200",
                            cursor: "pointer",
                            fontSize: "16px",
                        }}
                    >
                        ×
                    </button>
                </div>
            )}

            {sceneReady && sidecar && (
                <div
                    ref={infoBoxRef}
                    style={{
                        position: "absolute",
                        top: "10px",
                        right: "10px",
                        color: "white",
                        fontSize: "12px",
                        backgroundColor: "rgba(0,0,0,0.7)",
                        padding: "8px",
                        borderRadius: "4px",
                        zIndex: VIEWER_LAYER.info,
                        visibility: infoBoxVisibility,
                    }}
                >
                    <div style={{ fontWeight: "bold", marginBottom: "4px" }}>
                        Point Cloud Labels Viewer
                    </div>
                    <div style={{ fontSize: "0.9em", opacity: 0.9 }}>
                        Mouse: Rotate | Wheel: Zoom | Right-click: Pan | Click a box: Zoom to it
                    </div>
                    <div style={{ fontSize: "0.85em", marginTop: "4px" }}>
                        Boxes: {visibleBoxes.length} of {sidecar.boxes.length}
                    </div>
                    <div style={{ fontSize: "0.85em" }}>{pointsSummary(tiles)}</div>
                </div>
            )}

            {sidecar && showPanel && (
                <PointCloudLabelsPanel
                    panelRef={panelRef}
                    labels={labels}
                    hiddenLabels={hiddenLabels}
                    onToggleLabel={toggleLabel}
                    minConfidence={minConfidence}
                    onMinConfidence={setMinConfidence}
                    boxes={visibleBoxes}
                    totalBoxes={sidecar.boxes.length}
                    selectedId={selectedId}
                    onSelectBox={(id) => selectBox(id)}
                    colorModes={colorModes}
                    colorMode={colorMode}
                    onColorMode={setColorMode}
                    pointSize={pointSize}
                    onPointSize={setPointSize}
                    onResetView={() => sceneRef.current?.resetView()}
                    onHide={() => setShowPanel(false)}
                />
            )}
            {sidecar && !showPanel && (
                <button
                    onClick={() => setShowPanel(true)}
                    title="Show the box list and filters"
                    style={{
                        position: "fixed",
                        top: "20px",
                        left: "10px",
                        background: "rgba(0,0,0,0.75)",
                        color: "white",
                        border: "none",
                        borderRadius: "4px",
                        padding: "8px 12px",
                        cursor: "pointer",
                        fontSize: "0.8em",
                        zIndex: VIEWER_LAYER.panel,
                    }}
                >
                    ⚙ Panel
                </button>
            )}

            {tiles.kind === "loading" && sceneReady && (
                <div
                    style={{
                        position: "absolute",
                        right: "10px",
                        bottom: aboveHostFooter(10),
                        color: "white",
                        backgroundColor: "rgba(0,0,0,0.7)",
                        borderRadius: "4px",
                        padding: "4px 8px",
                        fontSize: "12px",
                        zIndex: VIEWER_LAYER.info,
                    }}
                >
                    Loading points...
                </div>
            )}

            {nothingToDraw && (
                <div
                    style={{
                        ...coverBox,
                        position: "absolute",
                        top: 0,
                        left: 0,
                        zIndex: VIEWER_LAYER.cover,
                    }}
                >
                    <div style={{ ...messageBox, color: "var(--vams-text-primary)" }} role="status">
                        <div style={{ fontSize: "1.3em", fontWeight: "bold" }}>
                            {NOTHING_TO_SHOW_COPY.header}
                        </div>
                        <div style={{ fontSize: "1.1em", marginTop: "8px" }}>
                            {NOTHING_TO_SHOW_COPY.body}
                        </div>
                    </div>
                </div>
            )}

            {loadingMessage && <LoadingSpinner message={loadingMessage} />}
        </div>
    );
};

export default PointCloudLabelsViewerComponent;
