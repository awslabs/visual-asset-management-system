/*
 * Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useEffect, useRef, useState } from "react";
import { downloadAsset } from "../../../services/APIService";
import { downloadFailureMessage } from "../../core/streamFailure";
import { BabylonJSGaussianSplatViewerProps } from "./types/viewer.types";
import LoadingSpinner from "../../components/LoadingSpinner";
import { BabylonJSGaussianSplatDependencyManager } from "./dependencies";
import BabylonJSPanel from "./BabylonJSPanel";
import { VIEWER_LAYER } from "../../core/viewerLayers";
import { useInfoBoxClearOfPanel } from "../../core/useOverlap";
import { identifySplatFile, readFileHead, unsupportedSplatMessage } from "./splatFileHead";
import { appCache } from "../../../services/appCache";
import { featuresEnabled } from "../../../common/constants/featuresEnabled";

// Declare BABYLON as it will be loaded dynamically
declare const BABYLON: any;

const BabylonJSGaussianSplatViewerComponent: React.FC<BabylonJSGaussianSplatViewerProps> = ({
    assetId,
    databaseId,
    assetKey,
    versionId,
    assetVersionId,
}) => {
    const containerRef = useRef<HTMLDivElement>(null);
    const initializationRef = useRef(false);
    const [isLoading, setIsLoading] = useState(true);
    const [loadingMessage, setLoadingMessage] = useState("Initializing viewer...");
    const [unsupportedMessage, setUnsupportedMessage] = useState<string | null>(null);

    // Viewer instance refs (populated after BabylonJS finishes loading the
    // splat). These power the floating control panel and HUD.
    const viewerInstanceRef = useRef<{
        engine: any;
        scene: any;
        camera: any;
        splatMesh: any;
    } | null>(null);

    // Initial camera framing captured right after auto-fit, used by the
    // panel's "Reset Scene" / "Fit to Scene" actions to restore the view
    // the user first saw.
    const initialCameraStateRef = useRef<{
        target: any;
        radius: number;
        alpha: number;
        beta: number;
    } | null>(null);

    // Tick state forces the panel to re-render once the splat finishes
    // loading and the viewer instance becomes available.
    const [sceneReady, setSceneReady] = useState(false);
    const [showPanel, setShowPanel] = useState(true);
    const { panelRef, infoBoxRef, infoBoxVisibility } = useInfoBoxClearOfPanel();

    useEffect(() => {
        if (!assetKey || initializationRef.current) return;
        initializationRef.current = true;

        // A re-run means a different file: go back to the loading state so the
        // panel and HUD don't stay mounted against the disposed scene.
        setSceneReady(false);
        setIsLoading(true);
        setUnsupportedMessage(null);
        setLoadingMessage("Initializing viewer...");

        // Add CSS to hide any unwanted UI elements (Spectrum color pickers)
        const style = document.createElement("style");
        style.id = "babylonjs-gaussian-splat-viewer-hide-ui";
        style.textContent = `
            .sp-container, .sp-palette-container, .sp-picker-container,
            .sp-input-container, .sp-button-container, .sp-initial,
            .sp-palette, .sp-color, .sp-hue, .sp-alpha, .sp-top,
            .sp-fill, .sp-top-inner, .sp-sat, .sp-val, .sp-dragger,
            .sp-clear, .sp-alpha-inner, .sp-alpha-handle, .sp-input,
            .sp-cancel, .sp-choose, .sp-palette-toggle {
                display: none !important;
                visibility: hidden !important;
                opacity: 0 !important;
                pointer-events: none !important;
                position: absolute !important;
                left: -9999px !important;
                top: -9999px !important;
            }
        `;
        document.head.appendChild(style);

        // Function to remove unwanted DOM elements
        const removeUnwantedElements = () => {
            const unwantedSelectors = [
                ".sp-container",
                ".sp-palette-container",
                ".sp-picker-container",
            ];

            unwantedSelectors.forEach((selector) => {
                const elements = document.querySelectorAll(selector);
                elements.forEach((element) => {
                    if (element && element.parentNode) {
                        element.parentNode.removeChild(element);
                    }
                });
            });
        };

        // Set up periodic cleanup
        const cleanupInterval = setInterval(removeUnwantedElements, 1000);

        // Owned by this effect run and released in its cleanup. Held here (rather
        // than only inside initViewer) so the cleanup can reach them even when it
        // runs while initViewer is still awaiting.
        let cancelled = false;
        let engineRef: any = null;
        let sceneRef: any = null;
        let canvasRef: HTMLCanvasElement | null = null;
        let resizeObserverRef: ResizeObserver | null = null;

        const initViewer = async () => {
            try {
                console.log("BabylonJS Gaussian Splat Viewer: Starting initialization");
                setLoadingMessage("Loading BabylonJS...");

                // Load BabylonJS dependencies
                const BABYLON = await BabylonJSGaussianSplatDependencyManager.loadBabylonJS();
                if (cancelled) return;

                setLoadingMessage("Initializing viewer...");

                // Create canvas directly in DOM
                const canvas = document.createElement("canvas");
                canvasRef = canvas;
                canvas.setAttribute("role", "img");
                canvas.setAttribute(
                    "aria-label",
                    `Gaussian splat 3D view${assetKey ? `: ${assetKey.split("/").pop()}` : ""}`
                );
                canvas.style.width = "100%";
                canvas.style.height = "100%";
                canvas.style.display = "block";
                canvas.style.backgroundColor = "#222";
                canvas.style.touchAction = "none";

                // Prevent context menu and wheel scrolling
                canvas.addEventListener("contextmenu", (e) => e.preventDefault());
                canvas.addEventListener(
                    "wheel",
                    (e) => {
                        e.preventDefault();
                        e.stopPropagation();
                    },
                    { passive: false }
                );

                if (containerRef.current) {
                    containerRef.current.appendChild(canvas);
                    console.log("BabylonJS Gaussian Splat Viewer: Canvas added to DOM");
                }

                // Create engine with inspector disabled
                const engine = new BABYLON.Engine(canvas, true, {
                    preserveDrawingBuffer: true,
                    stencil: true,
                    disableWebGL2Support: false,
                });
                engineRef = engine;
                const scene = new BABYLON.Scene(engine);
                sceneRef = scene;
                scene.clearColor = new BABYLON.Color4(0.1, 0.1, 0.1, 1);

                // Create camera with fine controls
                const camera = new BABYLON.ArcRotateCamera(
                    "camera",
                    0,
                    Math.PI / 6,
                    0.5,
                    BABYLON.Vector3.Zero(),
                    scene
                );
                camera.attachControl(canvas, true);

                // ULTRA AGGRESSIVE camera controls
                camera.wheelPrecision = 500; // Fast zoom but not too aggressive
                camera.pinchPrecision = 20; // Fast pinch zoom
                camera.panningSensibility = 1000; // Slower panning (higher = slower)
                camera.angularSensibilityX = 500; // Faster rotation
                camera.angularSensibilityY = 500; // Faster rotation
                camera.minZ = 0.0001;
                camera.lowerRadiusLimit = 0.0001; // Almost no limit
                camera.upperRadiusLimit = 5000;
                camera.speed = 2; // Increase overall camera speed

                // Use percentage-based zoom for smoother experience at all distances
                camera.wheelDeltaPercentage = 0.01; // 1% of current distance per wheel tick

                console.log("BabylonJS Camera Settings:", {
                    wheelPrecision: camera.wheelPrecision,
                    initialRadius: camera.radius,
                    initialBeta: camera.beta,
                    lowerRadiusLimit: camera.lowerRadiusLimit,
                });

                // Handle window resize to maintain aspect ratio
                const handleResize = () => {
                    if (canvas && containerRef.current) {
                        const rect = containerRef.current.getBoundingClientRect();

                        // Update canvas size while maintaining aspect ratio
                        canvas.width = rect.width;
                        canvas.height = rect.height;

                        // Update BabylonJS engine
                        engine.resize();

                        console.log(
                            "BabylonJS Gaussian Splat Viewer: Resized to",
                            rect.width,
                            "x",
                            rect.height
                        );
                    }
                };

                // Set up resize observer
                const resizeObserver = new ResizeObserver(handleResize);
                resizeObserverRef = resizeObserver;
                if (containerRef.current) {
                    resizeObserver.observe(containerRef.current);
                }

                // Initial resize
                handleResize();

                // Start render loop
                engine.runRenderLoop(() => scene.render());
                console.log("BabylonJS Gaussian Splat Viewer: BabylonJS initialized");

                // Stash refs early so the panel can show partial state if
                // splat loading is slow (it'll just show empty stats).
                viewerInstanceRef.current = {
                    engine,
                    scene,
                    camera,
                    splatMesh: null,
                };

                // Download and load asset
                console.log("BabylonJS Gaussian Splat Viewer: Downloading asset");
                setLoadingMessage("Downloading asset...");
                const response = await downloadAsset({
                    downloadContext: "viewer",
                    assetId,
                    databaseId,
                    key: assetKey,
                    versionId: versionId,
                    assetVersionId: assetVersionId as any,
                    downloadType: "assetFile",
                });
                if (cancelled) return;

                if (response && Array.isArray(response) && response[0] !== false) {
                    console.log(
                        "BabylonJS Gaussian Splat Viewer: Asset URL retrieved, downloading asset..."
                    );
                    // Keep "Downloading asset..." message since the actual download happens in GaussianSplattingMesh

                    // Refuse a file the bundled loader cannot read (SPZ version 4 and later, or not a
                    // splat file at all); handed over, it throws outside the load promise and the
                    // viewer never leaves the loading state. Unreadable first bytes skip the check.
                    const head = await readFileHead(response[1]);
                    if (cancelled) return;
                    if (head) {
                        // SuperSplat reads SPZ version 4 and is offered only where the
                        // deployment config the API returned enables ALLOWUNSAFEEVAL.
                        const features: unknown = appCache.getItem("config")?.featuresEnabled;
                        const refusal = unsupportedSplatMessage(
                            identifySplatFile(head),
                            assetKey.split("/").pop() || assetKey,
                            {
                                superSplatOffered:
                                    Array.isArray(features) &&
                                    features.includes(featuresEnabled.ALLOWUNSAFEEVAL),
                            }
                        );
                        if (refusal) {
                            console.warn(`BabylonJS Gaussian Splat Viewer: ${refusal}`);
                            setUnsupportedMessage(refusal);
                            setIsLoading(false);
                            return;
                        }
                    }

                    try {
                        console.log(
                            "BabylonJS Gaussian Splat Viewer: Loading Gaussian Splat with SceneLoader..."
                        );

                        BABYLON.SceneLoader.ImportMeshAsync(
                            "",
                            "",
                            response[1],
                            scene,
                            null,
                            ".spz"
                        )
                            .then((result: any) => {
                                if (cancelled) return;
                                console.log(
                                    "BabylonJS Gaussian Splat Viewer: File loaded successfully, positioning camera"
                                );

                                if (result.meshes.length > 0) {
                                    const mesh = result.meshes[0];
                                    const boundingInfo = mesh.getBoundingInfo();
                                    const mn = boundingInfo.boundingBox.minimumWorld;
                                    const mx = boundingInfo.boundingBox.maximumWorld;

                                    // SPZ files store coordinates as fractional-fixed-point
                                    // integers; the scene loader hasn't applied that scale yet.
                                    // Detect oversized bounds (rawMaxHalf >> 10) and divide by
                                    // the fractional-bits factor to recover real-world units.
                                    const rawMaxHalf = Math.max(
                                        (mx.x - mn.x) / 2,
                                        (mx.y - mn.y) / 2,
                                        (mx.z - mn.z) / 2
                                    );
                                    const fractionalBits = 12; // SPZ default
                                    const fbScale = rawMaxHalf > 10 ? 1 << fractionalBits : 1;

                                    // Use createDefaultCameraOrLight for all cases
                                    scene.createDefaultCameraOrLight(true, true, true);
                                    const cam = scene.activeCamera;
                                    const scaledRadius = (cam.radius / fbScale) * 3.0;
                                    cam.target =
                                        fbScale > 1 ? cam.target.scale(1 / fbScale) : cam.target;
                                    cam.radius = scaledRadius;
                                    cam.lowerRadiusLimit = scaledRadius * 0.0001;
                                    cam.minZ = scaledRadius * 0.0001;
                                    cam.maxZ = scaledRadius * 200;
                                    cam.attachControl(scene.getEngine().getRenderingCanvas(), true);
                                    cam.wheelDeltaPercentage = 0.01;
                                    cam.panningSensibility = 1000;

                                    console.log("BabylonJS Camera Auto-fit:", {
                                        rawMaxHalf,
                                        fbScale,
                                        scaledRadius,
                                    });

                                    // Capture the resolved camera state for the panel's
                                    // "Reset View" action.
                                    initialCameraStateRef.current = {
                                        target: cam.target.clone
                                            ? cam.target.clone()
                                            : new BABYLON.Vector3(
                                                  cam.target.x,
                                                  cam.target.y,
                                                  cam.target.z
                                              ),
                                        radius: cam.radius,
                                        alpha: cam.alpha,
                                        beta: cam.beta,
                                    };

                                    // Update viewer instance with the active camera and
                                    // splat mesh so the panel can drive both.
                                    if (viewerInstanceRef.current) {
                                        viewerInstanceRef.current.camera = cam;
                                        viewerInstanceRef.current.splatMesh = mesh;
                                    }
                                }

                                setSceneReady(true);
                                setIsLoading(false);
                            })
                            .catch((error: unknown) => {
                                console.error(
                                    "BabylonJS Gaussian Splat Viewer: Error loading file:",
                                    error
                                );
                                setIsLoading(false);
                            });
                    } catch (error) {
                        console.error(
                            "BabylonJS Gaussian Splat Viewer: Error creating GaussianSplattingMesh:",
                            error
                        );
                        setIsLoading(false); // Hide loading on error
                    }
                } else {
                    console.error("BabylonJS Gaussian Splat Viewer: Failed to download asset");
                    setUnsupportedMessage(
                        downloadFailureMessage(response, "Failed to download the splat file.")
                    );
                    setIsLoading(false); // Hide loading on error
                }
            } catch (error) {
                console.error("BabylonJS Gaussian Splat Viewer: Initialization error:", error);
                setIsLoading(false); // Hide loading on error
            }
        };

        initViewer();

        // Cleanup function
        return () => {
            cancelled = true;
            clearInterval(cleanupInterval);

            // Release the WebGL context and stop rendering. Without this the
            // render loop keeps the Engine (and the whole scene) reachable, so
            // neither the context nor the GPU buffers are ever reclaimed.
            //
            // The context is taken BEFORE disposing, because dispose detaches it from the engine and
            // there is then no way back to it.
            const glToRelease: WebGLRenderingContext | WebGL2RenderingContext | null = (() => {
                try {
                    const canvas = engineRef?.getRenderingCanvas?.() ?? canvasRef;
                    return (
                        (canvas?.getContext("webgl2") as WebGL2RenderingContext | null) ??
                        (canvas?.getContext("webgl") as WebGLRenderingContext | null)
                    );
                } catch {
                    return null;
                }
            })();

            try {
                resizeObserverRef?.disconnect();
                engineRef?.stopRenderLoop();
                sceneRef?.dispose();
                engineRef?.dispose();
            } catch (disposeErr) {
                console.warn("BabylonJS Gaussian Splat Viewer: dispose error:", disposeErr);
            }

            // Disposing the engine is not sufficient to give the context back. Measured against a real
            // 18 MB .spz, opening it repeatedly reached the browser's live-context ceiling on the EIGHTH
            // mount — "Too many active WebGL contexts. Oldest context will be lost." — while the JS heap
            // stayed flat, so the JavaScript side was being collected and only the GPU context was not.
            // Losing it explicitly hands it back at unmount instead of waiting for a collection that
            // does not come. The PlayCanvas splat viewer shows no such growth over the same test.
            try {
                glToRelease?.getExtension("WEBGL_lose_context")?.loseContext();
            } catch (loseErr) {
                // A context already lost or detached throws here; that is the desired end state anyway.
                console.warn("BabylonJS Gaussian Splat Viewer: loseContext error:", loseErr);
            }
            resizeObserverRef = null;
            engineRef = null;
            sceneRef = null;
            canvasRef?.remove();
            canvasRef = null;
            viewerInstanceRef.current = null;
            initialCameraStateRef.current = null;
            initializationRef.current = false;

            // Remove the CSS style
            const existingStyle = document.getElementById(
                "babylonjs-gaussian-splat-viewer-hide-ui"
            );
            if (existingStyle) {
                existingStyle.remove();
            }

            // Final cleanup of any remaining unwanted elements
            removeUnwantedElements();
        };
    }, [assetKey, assetId, databaseId, versionId, assetVersionId]);

    // Reset camera back to the framing computed at load time. Wired into
    // the panel's "Reset Scene" action and the F shortcut as a fallback
    // when no splat bounds can be derived live.
    const resetView = () => {
        const cam = viewerInstanceRef.current?.camera;
        const initial = initialCameraStateRef.current;
        if (!cam || !initial) return;
        cam.target = initial.target.clone ? initial.target.clone() : initial.target;
        cam.radius = initial.radius;
        cam.alpha = initial.alpha;
        cam.beta = initial.beta;
        console.log("BabylonJS Splat: View reset to initial framing");
    };

    // Keyboard shortcuts: Esc hides the panel, F resets the view. Mirrors
    // the ThreeJS viewer.
    useEffect(() => {
        const handleKeyPress = (event: KeyboardEvent) => {
            if (
                event.target instanceof HTMLInputElement ||
                event.target instanceof HTMLTextAreaElement
            ) {
                return;
            }
            const key = event.key.toLowerCase();
            if (key === "escape" && showPanel) {
                setShowPanel(false);
            } else if (key === "f") {
                resetView();
            }
        };
        window.addEventListener("keydown", handleKeyPress);
        return () => window.removeEventListener("keydown", handleKeyPress);
    }, [showPanel]);

    // File name shown in the panel header. Strip path segments to display
    // only the leaf filename.
    const fileName = assetKey ? assetKey.split("/").pop() || assetKey : undefined;

    return (
        <div
            ref={containerRef}
            style={{
                width: "100%",
                height: "100%",
                backgroundColor: "#000",
                position: "relative",
            }}
            onWheel={(e) => {
                e.preventDefault();
                e.stopPropagation();
            }}
        >
            {/* Loading overlay */}
            {isLoading && <LoadingSpinner message={loadingMessage} />}

            {/* File the loader cannot open: on a theme panel, readable over the dark scene */}
            {unsupportedMessage && (
                <div
                    role="alert"
                    style={{
                        color: "var(--vams-color-error)",
                        background: "var(--vams-bg-primary)",
                        borderRadius: "8px",
                        fontSize: "1.2em",
                        lineHeight: "1.5",
                        maxWidth: "80%",
                        position: "absolute",
                        top: "50%",
                        left: "50%",
                        transform: "translate(-50%, -50%)",
                        textAlign: "center",
                        padding: "12px 16px",
                        boxSizing: "border-box",
                        zIndex: VIEWER_LAYER.cover,
                    }}
                >
                    {unsupportedMessage}
                </div>
            )}

            {/* Floating control panel — visible after the splat loads */}
            {sceneReady && viewerInstanceRef.current && showPanel && (
                <BabylonJSPanel
                    panelRef={panelRef}
                    scene={viewerInstanceRef.current.scene}
                    camera={viewerInstanceRef.current.camera}
                    engine={viewerInstanceRef.current.engine}
                    splatMesh={viewerInstanceRef.current.splatMesh}
                    fileName={fileName}
                    onClose={() => setShowPanel(false)}
                    onResetView={resetView}
                />
            )}

            {/* Show-panel button — only shown when the panel is hidden */}
            {sceneReady && !showPanel && (
                <button
                    onClick={() => setShowPanel(true)}
                    style={{
                        position: "absolute",
                        top: "20px",
                        left: "10px",
                        backgroundColor: "rgba(0, 0, 0, 0.7)",
                        color: "white",
                        border: "1px solid rgba(255, 255, 255, 0.2)",
                        padding: "8px 12px",
                        borderRadius: "4px",
                        cursor: "pointer",
                        fontSize: "0.8em",
                        zIndex: VIEWER_LAYER.panel,
                    }}
                    title="Show controls panel"
                >
                    ⚙️ Panel
                </button>
            )}

            {/* Compact HUD — viewer name, mouse hint and live splat count */}
            {sceneReady && viewerInstanceRef.current && (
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
                        BabylonJS Gaussian Splat
                    </div>
                    <div style={{ fontSize: "0.9em", opacity: 0.9 }}>
                        Mouse: Rotate | Wheel: Zoom | Right-click: Pan
                    </div>
                    {fileName && (
                        <div
                            style={{
                                fontSize: "0.85em",
                                marginTop: "6px",
                                color: "#4CAF50",
                            }}
                        >
                            📁 {fileName}
                        </div>
                    )}
                </div>
            )}
        </div>
    );
};

export default BabylonJSGaussianSplatViewerComponent;
