/*
 * Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useEffect, useId, useRef, useState } from "react";
import { downloadAsset } from "../../../services/APIService";
import { downloadFailureMessage } from "../../core/streamFailure";
import { PlayCanvasGaussianSplatDependencyManager } from "./dependencies";
import { PlayCanvasGaussianSplatViewerProps } from "./types/viewer.types";
import LoadingSpinner from "../../components/LoadingSpinner";
import PlayCanvasPanel from "./PlayCanvasPanel";
import { VIEWER_LAYER } from "../../core/viewerLayers";
import { useInfoBoxClearOfPanel } from "../../core/useOverlap";
import { PLY_SPACE_EULER_DEGREES } from "./splatOrientation";
import { WALK_MAX_FRAME_SECONDS, isWalkKey, walkDirection, walkSpeed } from "./walkControls";

// The 3D view's accessible description (aria-describedby), so a keyboard or screen reader user who
// moves to it learns what it does
export const WALK_KEYS_DESCRIPTION =
    "While the 3D view has the focus, W, A, S, D or the arrow keys walk, Q and E move down and up, " +
    "and Shift walks faster. Drag to rotate, use the wheel to zoom and the right mouse button to pan.";

// The focus ring of the 3D view: a white edge with a blue band inside it, drawn inside the view over
// its canvas. The canvas is #1a1a1a in the light and the dark theme alike, and white on it is 17:1,
// blue on it 3.6:1 and white on blue 4.8:1, so the ring shows against the background and against a
// bright splat in both themes.
const VIEW_FOCUS_RING = "inset 0 0 0 2px #ffffff, inset 0 0 0 4px #0972d3";

// Kept in the accessibility tree, out of sight
const VISUALLY_HIDDEN: React.CSSProperties = {
    position: "absolute",
    width: "1px",
    height: "1px",
    padding: 0,
    margin: "-1px",
    overflow: "hidden",
    clip: "rect(0 0 0 0)",
    whiteSpace: "nowrap",
    border: 0,
};

// Simplified camera controls using direct mouse/touch handling and keys to walk
// Accepts an optional initial distance; if not provided, defaults to 10
const createCameraControls = (app: any, camera: any, pc: any, initialDistance = 10) => {
    let isMouseDown = false;
    let isPanning = false;
    let lastMouseX = 0;
    let lastMouseY = 0;
    let cameraDistance = initialDistance;
    let openingDistance = initialDistance;
    let cameraYaw = 0;
    let cameraPitch = 0.3;
    const target = new pc.Vec3(0, 0, 0);
    const canvas = app.graphicsDevice.canvas;

    const updateCameraPosition = () => {
        const x = target.x + cameraDistance * Math.sin(cameraYaw) * Math.cos(cameraPitch);
        const y = target.y + cameraDistance * Math.sin(cameraPitch);
        const z = target.z + cameraDistance * Math.cos(cameraYaw) * Math.cos(cameraPitch);

        camera.setPosition(x, y, z);
        camera.lookAt(target.x, target.y, target.z);
    };

    // Keyboard controls: walk while a key is held
    const pressed = new Set<string>();
    let fast = false;
    let walkFrame: number | null = null;
    let lastStep = 0;

    const stopWalking = () => {
        pressed.clear();
        if (walkFrame !== null) cancelAnimationFrame(walkFrame);
        walkFrame = null;
    };

    const walk = (now: number) => {
        const direction = walkDirection(pressed, cameraYaw);
        if (direction) {
            const seconds = Math.min(Math.max(now - lastStep, 0) / 1000, WALK_MAX_FRAME_SECONDS);
            const length = walkSpeed(cameraDistance, openingDistance, fast) * seconds;
            target.set(
                target.x + direction[0] * length,
                target.y + direction[1] * length,
                target.z + direction[2] * length
            );
            updateCameraPosition();
        }
        lastStep = now;
        walkFrame = pressed.size > 0 ? requestAnimationFrame(walk) : null;
    };

    const onKeyDown = (e: KeyboardEvent) => {
        fast = e.shiftKey;
        // macOS sends no keyup for a key released while Cmd is held, so a Cmd press ends the walk
        if (e.key === "Meta") stopWalking();
        if (!isWalkKey(e.code) || e.ctrlKey || e.metaKey || e.altKey) return;
        // The keys act only while the 3D view has the focus (WCAG 2.1.4, Character Key Shortcuts): a
        // click into it or Tab to it first. Otherwise they are the page's, and the arrow keys scroll it.
        if (document.activeElement !== canvas) return;
        e.preventDefault();
        pressed.add(e.code);
        if (walkFrame === null) {
            lastStep = performance.now();
            walkFrame = requestAnimationFrame(walk);
        }
    };

    const onKeyUp = (e: KeyboardEvent) => {
        fast = e.shiftKey;
        pressed.delete(e.code);
    };

    // Mouse controls
    const onMouseDown = (e: MouseEvent) => {
        canvas.focus({ preventScroll: true });
        isMouseDown = true;
        isPanning = e.button === 2; // Right mouse button for panning
        lastMouseX = e.clientX;
        lastMouseY = e.clientY;
        e.preventDefault();
    };

    const onMouseMove = (e: MouseEvent) => {
        if (!isMouseDown) return;

        const deltaX = e.clientX - lastMouseX;
        const deltaY = e.clientY - lastMouseY;

        if (isPanning) {
            // Pan the target
            const panSpeed = cameraDistance * 0.001;
            const right = new pc.Vec3();
            const up = new pc.Vec3();

            // Calculate right and up vectors from camera
            const cameraTransform = camera.getWorldTransform();
            cameraTransform.getX(right);
            cameraTransform.getY(up);

            right.mulScalar(-deltaX * panSpeed);
            up.mulScalar(deltaY * panSpeed);

            target.add(right).add(up);
        } else {
            // Rotate around target
            const rotateSpeed = 0.005;
            cameraYaw -= deltaX * rotateSpeed; // Reversed rotation direction
            cameraPitch = Math.max(
                -Math.PI / 2 + 0.1,
                Math.min(Math.PI / 2 - 0.1, cameraPitch + deltaY * rotateSpeed)
            );
        }

        updateCameraPosition();

        lastMouseX = e.clientX;
        lastMouseY = e.clientY;
        e.preventDefault();
    };

    const onMouseUp = () => {
        isMouseDown = false;
        isPanning = false;
    };

    // Fixed zoom with correct direction
    const onWheel = (e: WheelEvent) => {
        const zoomSpeed = 0.001;
        const zoomDelta = e.deltaY * zoomSpeed * cameraDistance;
        cameraDistance = Math.max(0.1, Math.min(100, cameraDistance + zoomDelta)); // Closer zoom: 0.1 instead of 0.5
        updateCameraPosition();
        e.preventDefault();
        e.stopPropagation();
    };

    // Touch controls for mobile
    let lastTouchDistance = 0;
    let lastTouchX = 0;
    let lastTouchY = 0;

    const onTouchStart = (e: TouchEvent) => {
        if (e.touches.length === 1) {
            lastTouchX = e.touches[0].clientX;
            lastTouchY = e.touches[0].clientY;
        } else if (e.touches.length === 2) {
            const dx = e.touches[0].clientX - e.touches[1].clientX;
            const dy = e.touches[0].clientY - e.touches[1].clientY;
            lastTouchDistance = Math.sqrt(dx * dx + dy * dy);
        }
        e.preventDefault();
    };

    const onTouchMove = (e: TouchEvent) => {
        if (e.touches.length === 1) {
            // Single finger - rotate
            const deltaX = e.touches[0].clientX - lastTouchX;
            const deltaY = e.touches[0].clientY - lastTouchY;

            const rotateSpeed = 0.005;
            cameraYaw -= deltaX * rotateSpeed; // Reversed rotation direction
            cameraPitch = Math.max(
                -Math.PI / 2 + 0.1,
                Math.min(Math.PI / 2 - 0.1, cameraPitch + deltaY * rotateSpeed)
            );

            updateCameraPosition();

            lastTouchX = e.touches[0].clientX;
            lastTouchY = e.touches[0].clientY;
        } else if (e.touches.length === 2) {
            // Two fingers - zoom
            const dx = e.touches[0].clientX - e.touches[1].clientX;
            const dy = e.touches[0].clientY - e.touches[1].clientY;
            const distance = Math.sqrt(dx * dx + dy * dy);

            if (lastTouchDistance > 0) {
                const zoomSpeed = 0.01;
                const deltaDistance = distance - lastTouchDistance;
                cameraDistance = Math.max(
                    0.5,
                    Math.min(100, cameraDistance - deltaDistance * zoomSpeed)
                );
                updateCameraPosition();
            }

            lastTouchDistance = distance;
        }
        e.preventDefault();
    };

    // Attach event listeners
    canvas.addEventListener("mousedown", onMouseDown);
    canvas.addEventListener("mousemove", onMouseMove);
    canvas.addEventListener("mouseup", onMouseUp);
    canvas.addEventListener("wheel", onWheel, { passive: false });
    canvas.addEventListener("touchstart", onTouchStart, { passive: false });
    canvas.addEventListener("touchmove", onTouchMove, { passive: false });
    window.addEventListener("keydown", onKeyDown);
    window.addEventListener("keyup", onKeyUp);
    window.addEventListener("blur", stopWalking);
    // A key held while the focus leaves the view gets no keyup there
    canvas.addEventListener("blur", stopWalking);

    // Initialize camera position
    updateCameraPosition();

    return {
        destroy: () => {
            canvas.removeEventListener("mousedown", onMouseDown);
            canvas.removeEventListener("mousemove", onMouseMove);
            canvas.removeEventListener("mouseup", onMouseUp);
            canvas.removeEventListener("wheel", onWheel);
            canvas.removeEventListener("touchstart", onTouchStart);
            canvas.removeEventListener("touchmove", onTouchMove);
            window.removeEventListener("keydown", onKeyDown);
            window.removeEventListener("keyup", onKeyUp);
            window.removeEventListener("blur", stopWalking);
            canvas.removeEventListener("blur", stopWalking);
            stopWalking();
        },
        setOpeningDistance: (distance: number) => {
            openingDistance = distance;
        },
        setTarget: (x: number, y: number, z: number, distance: number) => {
            target.set(x, y, z);
            cameraDistance = distance;
            updateCameraPosition();
        },
    };
};

const PlayCanvasGaussianSplatViewerComponent: React.FC<PlayCanvasGaussianSplatViewerProps> = ({
    assetId,
    databaseId,
    assetKey,
    versionId,
    assetVersionId,
}) => {
    const containerRef = useRef<HTMLDivElement>(null);
    const initializationRef = useRef(false);
    // The walking keys act while the 3D view has the focus, which its focus ring shows
    const [viewFocused, setViewFocused] = useState(false);
    const walkKeysDescriptionId = useId();
    const cameraControlsRef = useRef<{
        destroy: () => void;
        setOpeningDistance: (distance: number) => void;
        setTarget: (x: number, y: number, z: number, distance: number) => void;
    } | null>(null);
    const [isLoading, setIsLoading] = useState(true);
    const [loadingMessage, setLoadingMessage] = useState("Initializing viewer...");
    const [downloadError, setDownloadError] = useState<string | null>(null);

    // Viewer instance refs (populated as the PlayCanvas application and
    // splat entity become available). These power the floating control
    // panel and live HUD.
    const viewerInstanceRef = useRef<{
        app: any;
        camera: any;
        splatEntity: any;
    } | null>(null);

    // Initial camera framing captured right after auto-fit, used by the
    // panel's "Reset View" / "Reset Scene" actions to restore the view
    // the user first saw.
    const initialCameraStateRef = useRef<{
        target: { x: number; y: number; z: number };
        distance: number;
    } | null>(null);

    // sceneReady flips true once the splat entity has rendered and the
    // panel has a complete view of the world.
    const [sceneReady, setSceneReady] = useState(false);
    const [showPanel, setShowPanel] = useState(true);
    const { panelRef, infoBoxRef, infoBoxVisibility } = useInfoBoxClearOfPanel();

    useEffect(() => {
        if (!assetKey || initializationRef.current) return;
        initializationRef.current = true;

        // A re-run means a different file: go back to the loading state so the
        // panel and HUD don't stay mounted against the destroyed application.
        setSceneReady(false);
        setIsLoading(true);
        setLoadingMessage("Initializing viewer...");

        // Owned by this effect run and released in its cleanup. Held here (rather
        // than only inside initViewer) so the cleanup can reach them even when it
        // runs while initViewer is still awaiting.
        let cancelled = false;
        let appRef: any = null;
        let canvasRef: HTMLCanvasElement | null = null;
        let resizeObserverRef: ResizeObserver | null = null;

        const initViewer = async () => {
            try {
                console.log("PlayCanvas Gaussian Splat Viewer: Starting initialization");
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
                canvas.style.backgroundColor = "#1a1a1a";
                canvas.style.touchAction = "none";
                canvas.tabIndex = 0; // takes the focus, so the walking keys reach it
                canvas.setAttribute("aria-describedby", walkKeysDescriptionId);
                canvas.addEventListener("focus", () => {
                    if (!cancelled) setViewFocused(true);
                });
                canvas.addEventListener("blur", () => {
                    if (!cancelled) setViewFocused(false);
                });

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
                    console.log("PlayCanvas Gaussian Splat Viewer: Canvas added to DOM");
                }

                // Load PlayCanvas engine
                setLoadingMessage("Loading PlayCanvas engine...");
                const pc = await PlayCanvasGaussianSplatDependencyManager.loadPlayCanvas();
                if (cancelled) return;
                console.log("PlayCanvas Gaussian Splat Viewer: PlayCanvas engine loaded");

                // Create PlayCanvas application with high resolution settings
                const app = new pc.Application(canvas, {
                    mouse: new pc.Mouse(canvas),
                    touch: new pc.TouchDevice(canvas),
                    keyboard: new pc.Keyboard(window),
                    graphicsDeviceOptions: {
                        antialias: true,
                        alpha: false,
                        preserveDrawingBuffer: false,
                        preferWebGl2: true,
                        powerPreference: "high-performance",
                    },
                });
                appRef = app;

                // Configure application settings for high quality
                app.scene.clusteredLightingEnabled = false;
                app.autoRender = true;

                // Set high resolution
                const pixelRatio = window.devicePixelRatio || 1;
                app.graphicsDevice.maxPixelRatio = pixelRatio;
                app.setCanvasFillMode(pc.FILLMODE_FILL_WINDOW);
                app.setCanvasResolution(pc.RESOLUTION_AUTO);

                // Create camera
                const camera = new pc.Entity("Camera");
                camera.addComponent("camera", {
                    clearColor: new pc.Color(0.1, 0.1, 0.1, 1.0),
                    fov: 75,
                    nearClip: 0.1,
                    farClip: 1000,
                });
                camera.setPosition(0, 2, 5);
                app.root.addChild(camera);

                // Add PlayCanvas native camera controls
                const cameraControls = createCameraControls(app, camera, pc);
                cameraControlsRef.current = cameraControls;

                // Create light
                const light = new pc.Entity("DirectionalLight");
                light.addComponent("light", {
                    type: "directional",
                    color: new pc.Color(1, 1, 1),
                    intensity: 1,
                    castShadows: false,
                });
                light.setEulerAngles(45, 30, 0);
                app.root.addChild(light);

                // Handle window resize
                const handleResize = () => {
                    if (canvas && containerRef.current) {
                        const rect = containerRef.current.getBoundingClientRect();
                        const pixelRatio = window.devicePixelRatio || 1;

                        // Update canvas size
                        canvas.width = rect.width * pixelRatio;
                        canvas.height = rect.height * pixelRatio;
                        canvas.style.width = rect.width + "px";
                        canvas.style.height = rect.height + "px";

                        // Update PlayCanvas graphics device
                        app.graphicsDevice.setResolution(canvas.width, canvas.height);

                        console.log(
                            "PlayCanvas Gaussian Splat Viewer: Resized to",
                            canvas.width,
                            "x",
                            canvas.height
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

                // Start the application
                app.start();
                console.log("PlayCanvas Gaussian Splat Viewer: Application started");

                // Stash refs early so the panel can show partial state if
                // splat loading is slow (it'll just show empty stats).
                viewerInstanceRef.current = {
                    app,
                    camera,
                    splatEntity: null,
                };

                // Download and load asset
                console.log("PlayCanvas Gaussian Splat Viewer: Downloading asset");
                setLoadingMessage("Downloading asset...");
                const response = await downloadAsset({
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
                        "PlayCanvas Gaussian Splat Viewer: Asset URL retrieved, downloading asset..."
                    );
                    // Keep "Downloading asset..." message since the actual download happens in pc.Asset

                    try {
                        const assetUrl = response[1]; // URL from downloadAsset
                        const filename = assetKey || assetId;

                        // Create PlayCanvas asset
                        const asset = new pc.Asset(filename, "gsplat", {
                            url: assetUrl,
                            filename: filename,
                        });

                        // Load the asset
                        asset.ready(() => {
                            if (cancelled) return;
                            try {
                                console.log(
                                    "PlayCanvas Gaussian Splat Viewer: Asset ready, creating entity"
                                );

                                // Create entity with Gaussian Splat component
                                const entity = new pc.Entity("GaussianSplat");

                                // Add GSplat component.
                                // unified:false is required for PlayCanvas >= 2.19.0. As of
                                // 2.19.0 GSplatComponent#unified defaults to true, which renders
                                // the splat via an internal _placement and leaves
                                // entity.gsplat.instance (and .material) null. This viewer's
                                // control panels (splat scale, splat count/bounds) read
                                // entity.gsplat.instance.*, so the legacy non-unified path is
                                // needed to keep them working. NOTE: unified=false is deprecated
                                // upstream and slated for removal; when it goes, migrate the
                                // panels to the unified API (_placement / asset.resource) instead.
                                entity.addComponent("gsplat", {
                                    asset: asset,
                                    unified: false,
                                });
                                // PLY-space data (+Y down) is displayed rotated 180 degrees about Z.
                                entity.setLocalEulerAngles(...PLY_SPACE_EULER_DEGREES);

                                // Add to scene
                                app.root.addChild(entity);

                                // Set up automatic sorting updates
                                if (
                                    entity.gsplat &&
                                    entity.gsplat.instance &&
                                    entity.gsplat.instance.sorter
                                ) {
                                    entity.gsplat.instance.sorter.on("updated", () => {});
                                }

                                // Make the entity available to the panel.
                                if (viewerInstanceRef.current) {
                                    viewerInstanceRef.current.splatEntity = entity;
                                }

                                // Auto-fit camera to the actual splat bounding box.
                                // We wait one frame so the gsplat AABB is populated.
                                app.once("update", () => {
                                    // The AABB lives on the GSplatInstance's meshInstance, not
                                    // on the gsplat component itself (the component has no
                                    // meshInstance getter in any PlayCanvas version).
                                    const aabb = entity.gsplat?.instance?.meshInstance?.aabb;
                                    if (aabb) {
                                        const center = aabb.center;
                                        const radius = aabb.halfExtents.length();
                                        const fitDistance = Math.max(radius * 1.5, 0.5);
                                        console.log(
                                            "PlayCanvas Gaussian Splat Viewer: Auto-fit camera",
                                            { center, radius, fitDistance }
                                        );
                                        if (cameraControlsRef.current) {
                                            cameraControlsRef.current.setOpeningDistance(
                                                fitDistance
                                            );
                                            cameraControlsRef.current.setTarget(
                                                center.x,
                                                center.y,
                                                center.z,
                                                fitDistance
                                            );
                                        }
                                        // Adjust far clip to scene scale
                                        camera.camera.farClip = Math.max(radius * 20, 1000);
                                        camera.camera.nearClip = Math.min(radius * 0.001, 0.01);

                                        // Capture the resolved framing for the panel's
                                        // "Reset View" action.
                                        initialCameraStateRef.current = {
                                            target: {
                                                x: center.x,
                                                y: center.y,
                                                z: center.z,
                                            },
                                            distance: fitDistance,
                                        };
                                    } else {
                                        // Fallback: position at a reasonable default
                                        camera.setPosition(0, 0, 5);
                                        camera.lookAt(0, 0, 0);
                                        initialCameraStateRef.current = {
                                            target: { x: 0, y: 0, z: 0 },
                                            distance: 5,
                                        };
                                    }
                                    setSceneReady(true);
                                    setIsLoading(false);
                                });
                            } catch (error) {
                                console.error(
                                    "PlayCanvas Gaussian Splat Viewer: Error creating GSplat entity:",
                                    error
                                );
                                setIsLoading(false);
                            }
                        });

                        asset.on("error", (err: string) => {
                            console.error(
                                "PlayCanvas Gaussian Splat Viewer: Asset loading error:",
                                err
                            );
                            setIsLoading(false); // Hide loading on error
                        });

                        app.assets.add(asset);
                        app.assets.load(asset);
                    } catch (error) {
                        console.error(
                            "PlayCanvas Gaussian Splat Viewer: Error processing asset:",
                            error
                        );
                        setIsLoading(false); // Hide loading on error
                    }
                } else {
                    console.error("PlayCanvas Gaussian Splat Viewer: Failed to download asset");
                    setDownloadError(
                        downloadFailureMessage(response, "Failed to download the splat file.")
                    );
                    setIsLoading(false); // Hide loading on error
                }
            } catch (error) {
                console.error("PlayCanvas Gaussian Splat Viewer: Initialization error:", error);
                setIsLoading(false); // Hide loading on error
            }
        };

        initViewer();

        // Cleanup function
        return () => {
            console.log("PlayCanvas Gaussian Splat Viewer: Cleaning up");
            cancelled = true;

            // Clean up camera controls event listeners
            if (cameraControlsRef.current && cameraControlsRef.current.destroy) {
                cameraControlsRef.current.destroy();
            }
            cameraControlsRef.current = null;

            // Destroy the application. Its update loop otherwise keeps running
            // against a detached canvas, holding the WebGL context and every
            // splat buffer it uploaded.
            try {
                resizeObserverRef?.disconnect();
                appRef?.destroy();
            } catch (destroyErr) {
                console.warn("PlayCanvas Gaussian Splat Viewer: destroy error:", destroyErr);
            }
            resizeObserverRef = null;
            appRef = null;
            canvasRef?.remove();
            canvasRef = null;
            setViewFocused(false);
            viewerInstanceRef.current = null;
            initialCameraStateRef.current = null;
            initializationRef.current = false;
        };
    }, [assetKey, assetId, databaseId, versionId, assetVersionId, walkKeysDescriptionId]);

    // Reset camera back to the framing computed at load time. Wired into
    // the panel's "Reset Scene" action and the F shortcut.
    const resetView = () => {
        const initial = initialCameraStateRef.current;
        if (!initial || !cameraControlsRef.current) return;
        cameraControlsRef.current.setTarget(
            initial.target.x,
            initial.target.y,
            initial.target.z,
            initial.distance
        );
        console.log("PlayCanvas Splat: View reset to initial framing");
    };

    // Keyboard shortcuts: Esc hides the panel, F resets the view. Mirrors
    // the ThreeJS / BabylonJS viewers.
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
                backgroundColor: "#1a1a1a",
                position: "relative",
            }}
            onWheel={(e) => {
                e.preventDefault();
                e.stopPropagation();
            }}
        >
            {/* The 3D view's description, which its canvas names (aria-describedby) */}
            <span id={walkKeysDescriptionId} style={VISUALLY_HIDDEN}>
                {WALK_KEYS_DESCRIPTION}
            </span>

            {/* Focus ring of the 3D view, over the canvas and under the panel and the info box */}
            {viewFocused && (
                <div
                    data-testid="splat-view-focus-ring"
                    aria-hidden="true"
                    style={{
                        position: "absolute",
                        inset: 0,
                        pointerEvents: "none",
                        boxShadow: VIEW_FOCUS_RING,
                    }}
                />
            )}

            {/* Loading overlay */}
            {isLoading && <LoadingSpinner message={loadingMessage} />}

            {/* Download the API refused or that failed: on a theme panel, readable over the dark scene */}
            {downloadError && (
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
                    {downloadError}
                </div>
            )}

            {/* Floating control panel — visible after the splat loads */}
            {sceneReady && viewerInstanceRef.current && showPanel && (
                <PlayCanvasPanel
                    panelRef={panelRef}
                    app={viewerInstanceRef.current.app}
                    camera={viewerInstanceRef.current.camera}
                    splatEntity={viewerInstanceRef.current.splatEntity}
                    cameraControls={cameraControlsRef.current}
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

            {/* Compact HUD — viewer name, mouse hint and active filename */}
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
                        PlayCanvas Gaussian Splat
                    </div>
                    <div style={{ fontSize: "0.9em", opacity: 0.9 }}>
                        Mouse: Rotate | Wheel: Zoom | Right-click: Pan
                    </div>
                    <div style={{ fontSize: "0.9em", opacity: 0.9 }}>
                        WASD / Arrows: Walk | Q, E: Down, Up | Shift: Faster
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

export default PlayCanvasGaussianSplatViewerComponent;
