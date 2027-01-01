/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useEffect, useRef, useState } from "react";
import { appCache } from "../../../services/appCache";
import { ViewerPluginProps } from "../../core/types";
import { ThreeJSDependencyManager } from "./dependencies";
import { MouseControls } from "./MouseControls";
import ThreeJSPanel from "./ThreeJSPanel";
import LoadingSpinner from "../../components/LoadingSpinner";
import { useKeptSceneTreeHeight } from "../../components/useKeptSceneTreeHeight";
import { VIEWER_LAYER, clearOfHostFooter } from "../../core/viewerLayers";
import { useInfoBoxClearOfPanel } from "../../core/useOverlap";
import { MaterialLibraryItem } from "./ThreeJSMaterialLibrary";
import Alert from "@cloudscape-design/components/alert";
import { isCadSupportError } from "./utils/fileLoaders";
import { isOcctNoGeometryError } from "./utils/occtLoader";
import { AssetDependencyResolver } from "./utils/assetDependencyResolver";
import { loadWithDependencies, USD_NO_GEOMETRY_MESSAGE } from "./utils/dependencyLoading";
import { applySceneEnvironment, applySceneLighting, SceneEnvironment } from "./utils/sceneLighting";
import { ApiRefusalError, isApiRefusalError } from "../../core/streamFailure";
import { fetchPresignedFile } from "../../core/presignedFetch";
import { readAssetLocationKey } from "../../../common/assetPaths";
import TrajectoryOverlayControl from "../../overlays/TrajectoryOverlayControl";
import { attachTrajectoryOverlay } from "../../overlays/trajectoryScene";
import {
    applySelectionHighlight,
    createHighlightMaterial,
    supportsWireframe,
    syncSelectionHighlight,
} from "./utils/selectionHighlight";

/** Referenced files listed by name in the notice before the rest are counted. */
const NOTICE_LISTED_FILES = 10;

/**
 * Lays the loaded files out in a row, or returns them to their authored placement.
 *
 * Only the viewer-owned wrapper Group of each file is moved; the geometry inside keeps the exact
 * coordinates it was authored with, which is why this is safe to toggle. Files that share a
 * coordinate space are meant to overlap, so this is off by default — it exists for the case where
 * several models were each authored about the origin and would otherwise sit inside one another.
 */
function layOutFileGroups(THREE: any, groups: any[], spread: boolean): void {
    // Authored placement is the wrapper's identity transform, so clearing the offset restores it.
    groups.forEach((group) => group.position.set(0, 0, 0));
    if (!spread || groups.length < 2) {
        return;
    }

    let cursor = 0;
    groups.forEach((group) => {
        const box = new THREE.Box3().setFromObject(group);
        if (box.isEmpty()) {
            return;
        }
        const size = box.getSize(new THREE.Vector3());
        // Shift so this file's left edge starts at the cursor, then leave a gap proportional to the
        // model so the row reads correctly at any scale.
        group.position.x = cursor - box.min.x;
        cursor += size.x + Math.max(size.x, size.y, size.z) * 0.15;
    });
}

/** Frames the camera on the combined bounds of the given groups. */
function frameCameraToGroups(THREE: any, camera: any, controls: any, groups: any[]): void {
    const box = new THREE.Box3();
    groups.forEach((group: any) => box.union(new THREE.Box3().setFromObject(group)));
    if (box.isEmpty()) {
        return;
    }

    const size = box.getSize(new THREE.Vector3());
    const center = box.getCenter(new THREE.Vector3());
    const maxSize = Math.max(size.x, size.y, size.z);
    const fitHeightDistance = maxSize / (2 * Math.tan((Math.PI * camera.fov) / 360));
    const distance = 1.5 * Math.max(fitHeightDistance, fitHeightDistance / camera.aspect);

    camera.position.set(
        center.x + distance * 0.5,
        center.y + distance * 0.5,
        center.z + distance * 0.5
    );
    camera.lookAt(center);
    camera.near = distance / 100;
    camera.far = distance * 100;
    camera.updateProjectionMatrix();
    controls?.setTarget(center.x, center.y, center.z);
}

const ThreeJSViewerComponent: React.FC<ViewerPluginProps> = ({
    assetId,
    databaseId,
    assetKey,
    multiFileKeys,
    multiFiles,
    versionId,
    assetVersionId,
}) => {
    const containerRef = useRef<HTMLDivElement>(null);
    const [config] = useState(appCache.getItem("config"));
    const [threeReady, setThreeReady] = useState(false);
    const [isLoading, setIsLoading] = useState(true);
    const [loadingMessage, setLoadingMessage] = useState("Initializing viewer...");
    const [error, setError] = useState<string | null>(null);
    // Whether `error` is the API's refusal of the file with its own reason (D170): shown alone.
    const [errorIsRefusal, setErrorIsRefusal] = useState(false);
    const [fileErrors, setFileErrors] = useState<Array<{ file: string; error: string }>>([]);
    // Referenced files (textures, material libraries, USD layers) that were not loaded.
    const [unloadedReferences, setUnloadedReferences] = useState<string[]>([]);
    const viewerInstanceRef = useRef<any>(null);
    const [showPanel, setShowPanel] = useState(true);
    const { panelRef, infoBoxRef, infoBoxVisibility } = useInfoBoxClearOfPanel();
    const [sceneReady, setSceneReady] = useState(false);
    const [selectedObjects, setSelectedObjects] = useState<any[]>([]);
    const [loadedFileGroups, setLoadedFileGroups] = useState<any[]>([]);
    const [spreadModels, setSpreadModels] = useState(false);
    const [filesOverlap, setFilesOverlap] = useState(false);
    const raycasterRef = useRef<any>(null);
    const mouseRef = useRef<any>(null);
    const originalTransformsRef = useRef<Map<string, any>>(new Map());

    // Identifies what this viewer is asked to display. multiFileKeys/multiFiles arrive as fresh array
    // identities on every parent render, so depending on them directly re-ran the load effect for
    // unchanged input; the effect keys off this string instead.
    const loadTargetKey = JSON.stringify({
        assetKey,
        multiFileKeys,
        multiFiles,
        assetId,
        databaseId,
        versionId,
        assetVersionId,
    });
    // Scene tree height the user picked. Held here, as the panel unmounts the scene tree when it
    // switches tabs or is hidden; cleared when the viewer is given other files
    const keptTreeHeight = useKeptSceneTreeHeight(loadTargetKey);
    // Render loop handle, stopped on unmount.
    const animationFrameRef = useRef<number | null>(null);
    const sceneEnvironmentRef = useRef<SceneEnvironment | null>(null);

    // 3D selection toggle
    const [enable3DSelection, setEnable3DSelection] = useState(true);
    const enable3DSelectionRef = useRef(true);

    // Animation state
    const [animations, setAnimations] = useState<any[]>([]);
    const [animationPaused, setAnimationPaused] = useState(true);
    const animationMixerRef = useRef<any>(null);
    const animationClockRef = useRef<any>(null);
    const animationPausedRef = useRef(true);

    // Keep refs in sync with state
    useEffect(() => {
        enable3DSelectionRef.current = enable3DSelection;
    }, [enable3DSelection]);

    useEffect(() => {
        animationPausedRef.current = animationPaused;
    }, [animationPaused]);

    // Material Library State
    const [materialLibrary, setMaterialLibrary] = useState<Map<string, MaterialLibraryItem>>(
        new Map()
    );
    const [selectedMaterialId, setSelectedMaterialId] = useState<string | null>(null);
    const materialCounterRef = useRef(1);

    // Build material library when scene is ready
    useEffect(() => {
        if (!sceneReady || !viewerInstanceRef.current?.scene) return;

        const THREE = (window as any).THREE;
        if (!THREE) return;

        const scene = viewerInstanceRef.current.scene;
        const discoveredMaterials = new Map<any, Set<string>>();

        // Scan scene for unique materials
        scene.traverse((obj: any) => {
            if (obj.material && !obj.userData?.vamsOverlay) {
                if (!discoveredMaterials.has(obj.material)) {
                    discoveredMaterials.set(obj.material, new Set());
                }
                discoveredMaterials.get(obj.material)!.add(obj.uuid);
            }
        });

        // Build material library
        const library = new Map<string, MaterialLibraryItem>();
        let counter = 1;

        Array.from(discoveredMaterials.entries()).forEach(([material, usedBy]) => {
            const materialId = material.uuid || `material_${Date.now()}_${counter}`;
            const materialName = material.name || `Material_${String(counter).padStart(3, "0")}`;

            // Clone material for original reference
            const originalMat = material.clone ? material.clone() : material;

            library.set(materialId, {
                id: materialId,
                name: materialName,
                material: material,
                usedBy: usedBy,
                isCustom: false,
                originalMaterial: originalMat,
            });

            counter++;
        });

        setMaterialLibrary(library);
        materialCounterRef.current = counter;

        console.log(`Material library initialized with ${library.size} materials`);
    }, [sceneReady]);

    // The trajectory overlay (a recorded path published by the Data Catalog add-on) draws into the
    // scene while one is published and does nothing otherwise. Declared after the material library
    // above so its nodes are never offered as materials.
    useEffect(() => {
        if (!sceneReady || !viewerInstanceRef.current?.scene) return;
        const THREE = (window as any).THREE;
        if (!THREE) return;
        const overlay = attachTrajectoryOverlay(THREE, viewerInstanceRef.current.scene);
        return () => overlay.dispose();
    }, [sceneReady]);

    // Handle highlighting at parent level to persist across tab switches. Highlight clones are
    // tracked by identity in utils/selectionHighlight.ts, so point clouds (no emissive) are
    // highlighted and restored as meshes are (#1275).
    useEffect(() => {
        if (!viewerInstanceRef.current?.scene) return;

        const THREE = (window as any).THREE;
        if (!THREE) return;

        syncSelectionHighlight(
            THREE,
            viewerInstanceRef.current.scene,
            selectedObjects,
            materialLibrary.values()
        );
    }, [selectedObjects, materialLibrary]);

    // Re-lays out the loaded files whenever the toggle changes, and re-frames the camera so the row
    // is in view. Runs on load too, which is a no-op in the default (authored) placement.
    useEffect(() => {
        const instance = viewerInstanceRef.current;
        const THREE = (window as any).THREE;
        if (!instance || !THREE || loadedFileGroups.length === 0) {
            return;
        }

        layOutFileGroups(THREE, loadedFileGroups, spreadModels);
        frameCameraToGroups(THREE, instance.camera, instance.controls, loadedFileGroups);

        // Where each file ended up, which is the first thing worth knowing when a file is listed in
        // the panel but cannot be picked out in the 3D view.
        const boxes = loadedFileGroups.map((group: any) => new THREE.Box3().setFromObject(group));
        console.log(
            "ThreeJS: loaded file placement",
            loadedFileGroups.map((group: any, index: number) => {
                const box = boxes[index];
                const size = box.getSize(new THREE.Vector3());
                const center = box.getCenter(new THREE.Vector3());
                return {
                    file: group.name,
                    objects: group.children.length,
                    center: [center.x, center.y, center.z].map((n) => Number(n.toFixed(2))),
                    size: [size.x, size.y, size.z].map((n) => Number(n.toFixed(2))),
                };
            })
        );

        // Files authored about the same origin land on top of one another, which reads as though only
        // one of them loaded. Detected so the UI can say so, because the alternative — laying them out
        // by default — would break files whose shared coordinates are meaningful.
        const overlapping = boxes.some((box: any, i: number) =>
            boxes.some((other: any, j: number) => j > i && box.intersectsBox(other))
        );
        setFilesOverlap(overlapping);
    }, [spreadModels, loadedFileGroups]);

    useEffect(() => {
        const initializeThreeJS = async () => {
            try {
                setLoadingMessage("Loading ThreeJS dependencies...");
                await ThreeJSDependencyManager.loadThreeJS();
                setThreeReady(true);
            } catch (error) {
                console.error("Failed to initialize ThreeJS:", error);
                setError("Failed to load ThreeJS dependencies");
                setErrorIsRefusal(false);
                setIsLoading(false);
            }
        };

        if (!threeReady) {
            initializeThreeJS();
        }
    }, [threeReady]);

    useEffect(() => {
        const hasFiles = assetKey || (multiFileKeys && multiFileKeys.length > 0);
        if (!hasFiles || !threeReady || !config || !containerRef.current) {
            return;
        }

        // Every run builds the scene. A one-shot ref used to guard this, which could never be
        // satisfied again once cleanup had disposed the renderer: in development StrictMode remounts
        // immediately, so the second mount skipped initialization and left an empty canvas even though
        // the file list had been populated by the first. Re-running is safe because loadTargetKey
        // keeps the effect from firing for unchanged input.

        // Cancellation is per run rather than a shared ref. Cleanup tears the scene down, and in
        // development React StrictMode mounts, unmounts and remounts immediately — a shared flag left
        // set by the first mount would cancel the second mount's load, while clearing it would let
        // the abandoned first load carry on writing into the live scene. The closure gives each run
        // its own flag, so the abandoned one stops and the live one proceeds.
        let cancelled = false;
        // This run's downloads, aborted by its cleanup so closing the viewer or giving it other
        // files mid-download stops the transfer instead of letting it run to completion for a
        // scene nobody is looking at. Per run, like `cancelled`, so a run never reads another run's
        // signal. An abort from this controller is the run's own cancellation, not a failure: it is
        // not logged or listed, and the rest of the load stops (#1643).
        const runAbort = new AbortController();
        // The renderer is created before any file loads, while viewerInstanceRef is set only once
        // the scene is ready, so this run's renderer is held here: cleanup releases it after a
        // load that failed or was cancelled too.
        let runRenderer: any = null;
        // One resolver per file. Held per run, like the renderer, so cleanup revokes the blob URLs
        // they created whether the load succeeded, failed or was cancelled.
        const runResolvers: AssetDependencyResolver[] = [];

        const loadAssets = async () => {
            try {
                // Re-checked here rather than relying on threeReady, which stays true for the life of
                // the component. Cleanup deletes window.THREE and window.THREEBundle, so a rebuild —
                // a StrictMode remount, or switching files — would otherwise read a global that had
                // just been removed. The loader returns immediately when the bundle is still present
                // and re-injects it when it is not.
                await ThreeJSDependencyManager.loadThreeJS();
                if (cancelled) return;

                setUnloadedReferences([]);
                setLoadingMessage("Initializing 3D scene...");
                const THREE = (window as any).THREE;

                if (!THREE) {
                    throw new Error("ThreeJS dependencies not loaded");
                }

                const scene = new THREE.Scene();
                scene.background = new THREE.Color(0x333333);
                const camera = new THREE.PerspectiveCamera(
                    60,
                    containerRef.current!.clientWidth / containerRef.current!.clientHeight,
                    0.1,
                    1000
                );
                camera.position.set(5, 5, 5);
                const renderer = new THREE.WebGLRenderer({ antialias: true });
                runRenderer = renderer;
                renderer.setSize(
                    containerRef.current!.clientWidth,
                    containerRef.current!.clientHeight
                );
                renderer.setPixelRatio(window.devicePixelRatio);
                containerRef.current!.appendChild(renderer.domElement);

                applySceneLighting(THREE, scene);
                // Assigned before anything loads: a material samples `scene.environment` at render
                // time, so a model added later still picks it up.
                sceneEnvironmentRef.current = applySceneEnvironment(THREE, scene, renderer);

                const filesToLoad =
                    multiFileKeys && multiFileKeys.length > 0
                        ? multiFileKeys
                        : assetKey
                        ? [assetKey]
                        : [];
                if (filesToLoad.length === 0) throw new Error("No files specified");

                const loadedGroups: any[] = [];
                // `refusal`: the API refused the file with its own reason (an ApiRefusalError).
                const errors: Array<{ file: string; error: string; refusal?: boolean }> = [];
                const allAnimations: any[] = [];
                const unloaded: string[] = [];
                // Each asset's stored location, read once per asset in this run: referenced files
                // resolve within the asset's own folder (#2087).
                const assetLocations = new Map<string, Promise<string | null>>();
                const assetLocationOf = (fileDatabaseId: string, fileAssetId: string) => {
                    const id = `${fileDatabaseId}/${fileAssetId}`;
                    let location = assetLocations.get(id);
                    if (!location) {
                        location = readAssetLocationKey(fileDatabaseId, fileAssetId);
                        assetLocations.set(id, location);
                    }
                    return location;
                };

                for (let i = 0; i < filesToLoad.length; i++) {
                    if (cancelled) {
                        console.log("Loading cancelled by component unmount");
                        return;
                    }

                    const fileKey = filesToLoad[i];
                    const fileName = fileKey.split("/").pop() || `model_${i}`;
                    const fileExtension = fileName.split(".").pop()?.toLowerCase() || "";

                    // Per-file asset context (Decision #3): when a multi-file selection spans
                    // assets, each file streams from its OWN assetId/databaseId. Falls back to
                    // the shared top-level pair for single-asset / legacy callers.
                    const fileAssetId = multiFiles?.[i]?.assetId || assetId;
                    const fileDatabaseId = multiFiles?.[i]?.databaseId || databaseId;

                    console.log(
                        `\n=== Loading file ${i + 1}/${filesToLoad.length}: ${fileKey} ===`
                    );
                    setLoadingMessage(
                        `Loading file ${i + 1}/${filesToLoad.length}: ${fileName}...`
                    );

                    try {
                        if (cancelled) {
                            console.log("Loading cancelled");
                            return;
                        }

                        // Read the file straight from S3 through a presigned URL from the
                        // authorized download route. The streaming route's 307 makes the browser
                        // send `Origin: null` to S3, which an external bucket's single-origin CORS
                        // rule rejects (#1623). Nothing is sent to S3 but the signed URL.
                        // assetVersionId takes precedence (used for all files including deps)
                        // versionId is S3 file version, only for the primary file (isMainFile)
                        const response = await fetchPresignedFile(
                            {
                                databaseId: fileDatabaseId,
                                assetId: fileAssetId,
                                key: fileKey,
                                assetVersionId: assetVersionId || undefined,
                                versionId:
                                    !assetVersionId && versionId && fileKey === assetKey
                                        ? versionId
                                        : undefined,
                                signal: runAbort.signal,
                            },
                            `Failed to load: ${fileName}`
                        );

                        const arrayBuffer = await response.arrayBuffer();
                        console.log(`Downloaded: ${fileName} (${arrayBuffer.byteLength} bytes)`);

                        // Referenced files come from the same asset version as this file, so the
                        // resolver passes assetVersionId but never the file's own S3 versionId.
                        const resolver = new AssetDependencyResolver({
                            assetId: fileAssetId,
                            databaseId: fileDatabaseId,
                            assetLocationKey: await assetLocationOf(fileDatabaseId, fileAssetId),
                            assetVersionId: assetVersionId,
                            signal: runAbort.signal,
                        });
                        runResolvers.push(resolver);

                        setLoadingMessage(`Processing ${fileName}...`);
                        const result = await loadWithDependencies({
                            arrayBuffer,
                            extension: fileExtension,
                            fileKey,
                            fileName,
                            resolver,
                            onProgress: setLoadingMessage,
                        });
                        if (cancelled) return;

                        if (!result.object) {
                            throw new Error("Failed to parse file");
                        }

                        if (result.warnings && result.warnings.length > 0) {
                            unloaded.push(...result.warnings);
                        }

                        // Store animations if present
                        if (result.animations && result.animations.length > 0) {
                            console.log(
                                `Found ${result.animations.length} animations in ${fileName}`
                            );
                            allAnimations.push(...result.animations);
                        }

                        // Create file group
                        const fileGroup = new THREE.Group();
                        fileGroup.name = fileName;
                        fileGroup.userData.sourceFile = fileKey;

                        if (result.dependencyCount > 0) {
                            fileGroup.userData.dependencyCount = result.dependencyCount;
                            console.log(
                                `Loaded ${result.dependencyCount} referenced files for ${fileName}`
                            );
                        }

                        fileGroup.add(result.object);
                        scene.add(fileGroup);

                        loadedGroups.push(fileGroup);

                        console.log(`Successfully loaded ${fileName}`);
                    } catch (fileError: any) {
                        // This run's cleanup stopped the load: a cancellation, so nothing is logged or
                        // listed and the rest of this load stops. Cleanup sets `cancelled` before it
                        // aborts the download, so the one flag covers both ways a stopped load fails: the
                        // download's AbortError, and a parse that was still running and refuses with
                        // "ThreeJS bundle not loaded" once cleanup has deleted window.THREEBundle (#1643,
                        // #2233). A run that was not cancelled still reports every error, an AbortError
                        // from a stopped download included.
                        if (cancelled) return;
                        // Console logging only: a % specifier in the interpolated value can at most
                        // garble this one log line; nothing is executed, stored or returned from
                        // it.
                        // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring
                        console.error(`Error loading ${fileKey}:`, fileError);
                        if (Array.isArray(fileError?.warnings)) {
                            unloaded.push(...fileError.warnings);
                        }
                        errors.push({
                            file: fileKey,
                            error: fileError?.message || "Unknown error",
                            refusal: isApiRefusalError(fileError),
                        });
                    }
                }

                // Store animations and create mixer if animations found
                if (allAnimations.length > 0) {
                    setAnimations(allAnimations);
                    const mixer = new THREE.AnimationMixer(scene);
                    // THREE.Clock is deprecated; Timer advances only when update() is called.
                    const clock = new THREE.Timer();

                    // Play first animation by default (but paused)
                    const action = mixer.clipAction(allAnimations[0]);
                    action.play();

                    animationMixerRef.current = mixer;
                    animationClockRef.current = clock;

                    console.log(
                        `Animation system initialized with ${allAnimations.length} animations`
                    );
                }

                console.log(`\n=== Total files loaded: ${loadedGroups.length} ===`);

                if (cancelled) return;
                if (errors.length > 0) setFileErrors(errors);
                setUnloadedReferences(Array.from(new Set(unloaded)));

                // If no files loaded, show the actual error message
                if (loadedGroups.length === 0) {
                    // Check if any error is CAD/WASM-related (SharedArrayBuffer, OCCT, etc.)
                    const cadError = errors.find((err) => isCadSupportError(err.error));

                    if (cadError) {
                        // Show CAD/WASM error prominently
                        throw new Error(cadError.error);
                    } else if (errors.length > 0) {
                        // Show the first error if available; the API's refusal stays one, so no
                        // format hint is added under its reason (D170).
                        throw errors[0].refusal
                            ? new ApiRefusalError(errors[0].error)
                            : new Error(errors[0].error);
                    } else {
                        throw new Error("No files loaded successfully");
                    }
                }

                // Multi-file viewing loads every model at its OWN native coordinates — we do
                // NOT scale, recenter, or offset any geometry. Model coordinates are meaningful
                // (scene construction now; diff mode later), so the viewer must preserve them
                // exactly as authored. Files that share a coordinate space will overlap/align as
                // intended; the camera is framed to the combined bounds below, and the object-tree
                // panel lets the user isolate individual files. (An earlier build normalized and
                // spread models into a row for visibility — removed because it mutated geometry.)
                setLoadedFileGroups(loadedGroups);
                setLoadingMessage("Positioning camera...");

                const combinedBox = new THREE.Box3();
                loadedGroups.forEach((g) => combinedBox.union(new THREE.Box3().setFromObject(g)));
                const size = combinedBox.getSize(new THREE.Vector3());
                const center = combinedBox.getCenter(new THREE.Vector3());
                const maxSize = Math.max(size.x, size.y, size.z);
                const distance =
                    1.5 *
                    Math.max(
                        maxSize / (2 * Math.tan((Math.PI * camera.fov) / 360)),
                        maxSize / (2 * Math.tan((Math.PI * camera.fov) / 360)) / camera.aspect
                    );

                camera.position.set(distance, distance, distance);
                camera.lookAt(center);
                camera.near = distance / 100;
                camera.far = distance * 100;
                camera.updateProjectionMatrix();

                const mouseControls = new MouseControls(camera, renderer.domElement, THREE);
                mouseControls.setTarget(center.x, center.y, center.z);

                raycasterRef.current = new THREE.Raycaster();
                mouseRef.current = new THREE.Vector2();

                // Store original transforms
                console.log("Storing original transforms for all objects...");
                loadedGroups.forEach((group: any) => {
                    const topLevelUuids = new Set(group.children.map((child: any) => child.uuid));

                    group.traverse((obj: any) => {
                        if (
                            obj.position &&
                            obj.rotation &&
                            obj.scale &&
                            !originalTransformsRef.current.has(obj.uuid)
                        ) {
                            const isTopLevel = topLevelUuids.has(obj.uuid);

                            const worldPos = new THREE.Vector3();
                            obj.getWorldPosition(worldPos);

                            const worldQuat = new THREE.Quaternion();
                            obj.getWorldQuaternion(worldQuat);
                            const worldEuler = new THREE.Euler().setFromQuaternion(worldQuat);

                            const worldScale = new THREE.Vector3();
                            obj.getWorldScale(worldScale);

                            originalTransformsRef.current.set(obj.uuid, {
                                position: {
                                    x: obj.position.x,
                                    y: obj.position.y,
                                    z: obj.position.z,
                                },
                                rotation: {
                                    x: obj.rotation.x,
                                    y: obj.rotation.y,
                                    z: obj.rotation.z,
                                },
                                scale: { x: obj.scale.x, y: obj.scale.y, z: obj.scale.z },
                                worldPosition: { x: worldPos.x, y: worldPos.y, z: worldPos.z },
                                worldRotation: {
                                    x: worldEuler.x,
                                    y: worldEuler.y,
                                    z: worldEuler.z,
                                },
                                worldScale: {
                                    x: worldScale.x,
                                    y: worldScale.y,
                                    z: worldScale.z,
                                },
                                isTopLevel: isTopLevel,
                            });
                        }
                    });
                });
                console.log(
                    `Stored original transforms for ${originalTransformsRef.current.size} objects`
                );

                const handleCanvasClick = (event: MouseEvent) => {
                    if (!enable3DSelectionRef.current) {
                        console.log("3D View: Selection disabled");
                        return;
                    }

                    if (mouseControls.hasMoved) {
                        console.log("3D View: Ignoring click - camera was moved");
                        return;
                    }

                    const rect = renderer.domElement.getBoundingClientRect();
                    mouseRef.current.x = ((event.clientX - rect.left) / rect.width) * 2 - 1;
                    mouseRef.current.y = -((event.clientY - rect.top) / rect.height) * 2 + 1;
                    raycasterRef.current.setFromCamera(mouseRef.current, camera);
                    const allChildren: any[] = [];
                    loadedGroups.forEach((g) => allChildren.push(...g.children));
                    const intersects = raycasterRef.current.intersectObjects(allChildren, true);

                    if (intersects.length > 0) {
                        const clickedObject = intersects[0].object;
                        console.log(
                            "3D View: Object clicked",
                            clickedObject.name,
                            "Ctrl:",
                            event.ctrlKey
                        );

                        if (event.ctrlKey) {
                            setSelectedObjects((prev) => {
                                const exists = prev.find((obj) => obj.uuid === clickedObject.uuid);
                                return exists
                                    ? prev.filter((obj) => obj.uuid !== clickedObject.uuid)
                                    : [...prev, clickedObject];
                            });
                        } else {
                            setSelectedObjects((prev) => {
                                const isAlreadySelected =
                                    prev.length === 1 && prev[0].uuid === clickedObject.uuid;
                                return isAlreadySelected ? [] : [clickedObject];
                            });
                        }
                    } else {
                        console.log("3D View: Clicked empty space - keeping current selection");
                    }
                };

                renderer.domElement.addEventListener("click", handleCanvasClick);

                viewerInstanceRef.current = {
                    scene,
                    camera,
                    renderer,
                    fileGroups: loadedGroups,
                    controls: mouseControls,
                    clickHandler: handleCanvasClick,
                };

                const animate = () => {
                    // The handle is kept so the loop can be stopped on unmount. Re-requesting
                    // unconditionally left it running for the lifetime of the page, rendering a
                    // scene whose renderer had already been disposed.
                    animationFrameRef.current = requestAnimationFrame(animate);

                    // Update animation mixer if animations are playing
                    if (animationMixerRef.current && animationClockRef.current) {
                        // Advanced every frame, so resuming does not replay the paused interval.
                        animationClockRef.current.update();
                        if (!animationPausedRef.current) {
                            animationMixerRef.current.update(animationClockRef.current.getDelta());
                        }
                    }

                    renderer.render(scene, camera);
                };
                animate();

                setSceneReady(true);

                // Held on the instance so cleanup can detach it; an inline listener could never be
                // removed and kept the camera, renderer and container alive after unmount.
                const handleResize = () => {
                    const container = containerRef.current;
                    if (!container) return;
                    const width = container.clientWidth;
                    const height = container.clientHeight;
                    // A hidden container measures 0; a 0 height would make the aspect NaN.
                    if (width <= 0 || height <= 0) return;
                    camera.aspect = width / height;
                    camera.updateProjectionMatrix();
                    renderer.setSize(width, height);
                };
                viewerInstanceRef.current.resizeHandler = handleResize;
                window.addEventListener("resize", handleResize);

                // The host's wide and fullscreen modes change the container's size without
                // necessarily resizing the window, so the container itself is observed (#2343).
                // The observer also reports the size on observe(), which picks up a mode change
                // made while the files were loading.
                if (typeof ResizeObserver !== "undefined" && containerRef.current) {
                    const resizeObserver = new ResizeObserver(handleResize);
                    resizeObserver.observe(containerRef.current);
                    viewerInstanceRef.current.resizeObserver = resizeObserver;
                }

                setIsLoading(false);
            } catch (error) {
                console.error("Error loading ThreeJS assets:", error);
                setError(error instanceof Error ? error.message : "Failed to load 3D files");
                setErrorIsRefusal(isApiRefusalError(error));
                setIsLoading(false);
            }
        };

        loadAssets();

        return () => {
            console.log("ThreeJS Viewer: Cleanup initiated");
            cancelled = true;

            // Stop the render loop and any download still in flight before disposing what they use.
            if (animationFrameRef.current !== null) {
                cancelAnimationFrame(animationFrameRef.current);
                animationFrameRef.current = null;
            }
            runAbort.abort();

            if (viewerInstanceRef.current) {
                const { renderer, controls, clickHandler } = viewerInstanceRef.current;

                if (clickHandler && renderer?.domElement) {
                    renderer.domElement.removeEventListener("click", clickHandler);
                }

                if (viewerInstanceRef.current.resizeHandler) {
                    window.removeEventListener("resize", viewerInstanceRef.current.resizeHandler);
                }
                viewerInstanceRef.current.resizeObserver?.disconnect();

                controls?.dispose();
            }
            viewerInstanceRef.current = null;

            // Blob URLs for referenced files, revoked whatever the load outcome.
            runResolvers.forEach((resolver) => resolver.revokeAll());
            runResolvers.length = 0;

            if (runRenderer?.domElement?.parentNode) {
                runRenderer.domElement.parentNode.removeChild(runRenderer.domElement);
            }

            // Before the renderer: the environment is a render target that belongs to this
            // renderer's context, so releasing it afterwards releases nothing.
            sceneEnvironmentRef.current?.dispose();
            sceneEnvironmentRef.current = null;

            runRenderer?.dispose();
            // dispose() frees the renderer's GPU resources but keeps the WebGL context until the
            // canvas is garbage collected, and the browser caps live contexts per page. Called after
            // dispose(), which has already removed the renderer's own context-lost listener.
            runRenderer?.forceContextLoss?.();
            runRenderer = null;

            // Clear global THREE.js reference to prevent contamination
            delete (window as any).THREE;
            delete (window as any).THREEBundle;
            console.log("ThreeJS Viewer: Cleared global THREE.js references");

            ThreeJSDependencyManager.cleanup();
            console.log("ThreeJS Viewer: Cleanup complete");
        };
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [threeReady, loadTargetKey, config]);

    useEffect(() => {
        const handleKeyPress = (event: KeyboardEvent) => {
            if (
                event.target instanceof HTMLInputElement ||
                event.target instanceof HTMLTextAreaElement
            )
                return;

            const key = event.key.toLowerCase();

            if (key === "escape" && showPanel) {
                setShowPanel(false);
            } else if (key === "f" && viewerInstanceRef.current) {
                const { camera, controls, fileGroups } = viewerInstanceRef.current;
                const THREE = (window as any).THREE;

                if (camera && controls && fileGroups && THREE) {
                    const fileGroupsArray = Array.isArray(fileGroups) ? fileGroups : [fileGroups];
                    frameCameraToGroups(THREE, camera, controls, fileGroupsArray);
                    console.log("Fit to scene (F key)");
                }
            }
        };
        window.addEventListener("keydown", handleKeyPress);
        return () => window.removeEventListener("keydown", handleKeyPress);
    }, [showPanel]);

    // Material Library Operations
    const handleCreateMaterial = () => {
        const THREE = (window as any).THREE;
        if (!THREE) return;

        const newMaterial = new THREE.MeshStandardMaterial({
            color: 0xffffff,
            metalness: 0.5,
            roughness: 0.5,
            opacity: 1.0,
            transparent: false,
        });

        const materialId = `custom_material_${Date.now()}`;
        const materialName = `Material_${String(materialCounterRef.current).padStart(3, "0")}`;
        materialCounterRef.current++;

        const newItem: MaterialLibraryItem = {
            id: materialId,
            name: materialName,
            material: newMaterial,
            usedBy: new Set(),
            isCustom: true,
            originalMaterial: newMaterial.clone(),
        };

        setMaterialLibrary((prev) => new Map(prev).set(materialId, newItem));
        setSelectedMaterialId(materialId);

        console.log(`Created new material: ${materialName}`);
    };

    const handleRenameMaterial = (materialId: string, newName: string) => {
        setMaterialLibrary((prev) => {
            const newLib = new Map(prev);
            const item = newLib.get(materialId);
            if (item) {
                item.name = newName;
                item.material.name = newName;
                newLib.set(materialId, { ...item });
            }
            return newLib;
        });
        console.log(`Renamed material to: ${newName}`);
    };

    const handleMaterialChange = (materialId: string, materialState: any) => {
        const THREE = (window as any).THREE;
        if (!THREE) return;

        const item = materialLibrary.get(materialId);
        if (!item) return;

        const mat = item.material;

        if (materialState.color) {
            mat.color = new THREE.Color(materialState.color);
        }
        if (materialState.emissive) {
            mat.emissive = new THREE.Color(materialState.emissive);
        }
        if (mat.metalness !== undefined) {
            mat.metalness = materialState.metalness;
        }
        if (mat.roughness !== undefined) {
            mat.roughness = materialState.roughness;
        }
        mat.opacity = materialState.opacity;
        mat.transparent = materialState.transparent;
        if (supportsWireframe(mat)) mat.wireframe = materialState.wireframe;
        mat.needsUpdate = true;

        if (viewerInstanceRef.current?.scene) {
            viewerInstanceRef.current.scene.traverse((obj: any) => {
                if (item.usedBy.has(obj.uuid)) {
                    const isSelected = selectedObjects.some((sel) => sel.uuid === obj.uuid);

                    if (isSelected) {
                        if (materialState.color)
                            obj.material.color = new THREE.Color(materialState.color);
                        if (obj.material.metalness !== undefined)
                            obj.material.metalness = materialState.metalness;
                        if (obj.material.roughness !== undefined)
                            obj.material.roughness = materialState.roughness;
                        obj.material.opacity = materialState.opacity;
                        obj.material.transparent = materialState.transparent;
                        if (supportsWireframe(obj.material))
                            obj.material.wireframe = materialState.wireframe;
                        applySelectionHighlight(THREE, obj.material);
                    }
                }
            });
        }

        console.log(`Material ${item.name} updated`);
    };

    const handleResetMaterial = (materialId: string) => {
        const THREE = (window as any).THREE;
        if (!THREE) return;

        const item = materialLibrary.get(materialId);
        if (!item || !item.originalMaterial) return;

        const original = item.originalMaterial;
        const mat = item.material;

        if (original.color) mat.color = original.color.clone();
        if (original.emissive) mat.emissive = original.emissive.clone();
        if (original.metalness !== undefined) mat.metalness = original.metalness;
        if (original.roughness !== undefined) mat.roughness = original.roughness;
        mat.opacity = original.opacity;
        mat.transparent = original.transparent;
        if (supportsWireframe(mat)) mat.wireframe = original.wireframe;
        mat.needsUpdate = true;

        if (viewerInstanceRef.current?.scene) {
            viewerInstanceRef.current.scene.traverse((obj: any) => {
                if (item.usedBy.has(obj.uuid)) {
                    const isSelected = selectedObjects.some((sel) => sel.uuid === obj.uuid);
                    if (isSelected && obj.material) {
                        if (original.color) obj.material.color = original.color.clone();
                        if (original.metalness !== undefined)
                            obj.material.metalness = original.metalness;
                        if (original.roughness !== undefined)
                            obj.material.roughness = original.roughness;
                        obj.material.opacity = original.opacity;
                        obj.material.transparent = original.transparent;
                        if (supportsWireframe(obj.material))
                            obj.material.wireframe = original.wireframe;
                        applySelectionHighlight(THREE, obj.material);
                    }
                }
            });
        }

        console.log(`Material ${item.name} reset to original`);
    };

    const handleDuplicateMaterial = (materialId: string) => {
        const THREE = (window as any).THREE;
        if (!THREE) return;

        const item = materialLibrary.get(materialId);
        if (!item) return;

        const duplicatedMaterial = item.material.clone();
        const newMaterialId = `duplicated_${Date.now()}`;
        const newMaterialName = `${item.name}_Copy`;

        const newItem: MaterialLibraryItem = {
            id: newMaterialId,
            name: newMaterialName,
            material: duplicatedMaterial,
            usedBy: new Set(),
            isCustom: true,
            originalMaterial: duplicatedMaterial.clone(),
        };

        setMaterialLibrary((prev) => new Map(prev).set(newMaterialId, newItem));
        setSelectedMaterialId(newMaterialId);

        console.log(`Duplicated material: ${item.name} -> ${newMaterialName}`);
    };

    const handleDeleteMaterial = (materialId: string) => {
        const item = materialLibrary.get(materialId);
        if (!item) return;

        if (item.usedBy.size > 0) {
            console.warn(`Cannot delete material ${item.name} - still in use`);
            return;
        }

        setMaterialLibrary((prev) => {
            const newLib = new Map(prev);
            newLib.delete(materialId);
            return newLib;
        });

        if (selectedMaterialId === materialId) {
            setSelectedMaterialId(null);
        }

        console.log(`Deleted material: ${item.name}`);
    };

    const handleAssignMaterial = (objectUuid: string, materialId: string) => {
        const THREE = (window as any).THREE;
        if (!THREE || !viewerInstanceRef.current?.scene) return;

        const item = materialLibrary.get(materialId);
        if (!item) return;

        const scene = viewerInstanceRef.current.scene;
        const object = scene.getObjectByProperty("uuid", objectUuid);
        if (!object) return;

        Array.from(materialLibrary.values()).forEach((libItem) => {
            if (libItem.usedBy.has(objectUuid)) {
                libItem.usedBy.delete(objectUuid);
            }
        });

        item.usedBy.add(objectUuid);

        const isSelected = selectedObjects.some((sel) => sel.uuid === objectUuid);
        if (isSelected) {
            object.material = createHighlightMaterial(THREE, item.material);
        } else {
            object.material = item.material;
        }

        setMaterialLibrary(new Map(materialLibrary));

        console.log(`Assigned material ${item.name} to object ${object.name}`);
    };

    const handleMakeUnique = (objectUuid: string) => {
        const THREE = (window as any).THREE;
        if (!THREE || !viewerInstanceRef.current?.scene) return;

        const scene = viewerInstanceRef.current.scene;
        const object = scene.getObjectByProperty("uuid", objectUuid);
        if (!object || !object.material) return;

        const currentItem = Array.from(materialLibrary.values()).find((item) =>
            item.usedBy.has(objectUuid)
        );

        if (!currentItem) return;

        currentItem.usedBy.delete(objectUuid);

        const uniqueMaterial = currentItem.material.clone();
        const newMaterialId = `unique_${Date.now()}`;
        const newMaterialName = `${currentItem.name}_Unique`;

        const newItem: MaterialLibraryItem = {
            id: newMaterialId,
            name: newMaterialName,
            material: uniqueMaterial,
            usedBy: new Set([objectUuid]),
            isCustom: true,
            originalMaterial: uniqueMaterial.clone(),
        };

        setMaterialLibrary((prev) => new Map(prev).set(newMaterialId, newItem));

        const isSelected = selectedObjects.some((sel) => sel.uuid === objectUuid);
        if (isSelected) {
            object.material = createHighlightMaterial(THREE, uniqueMaterial);
        } else {
            object.material = uniqueMaterial;
        }

        console.log(`Made material unique for object ${object.name}`);
    };

    const handleCreateAndAssign = (objectUuid: string) => {
        const THREE = (window as any).THREE;
        if (!THREE || !viewerInstanceRef.current?.scene) return;

        const newMaterial = new THREE.MeshStandardMaterial({
            color: 0xffffff,
            metalness: 0.5,
            roughness: 0.5,
            opacity: 1.0,
            transparent: false,
        });

        const materialId = `custom_material_${Date.now()}`;
        const materialName = `Material_${String(materialCounterRef.current).padStart(3, "0")}`;
        materialCounterRef.current++;

        const newItem: MaterialLibraryItem = {
            id: materialId,
            name: materialName,
            material: newMaterial,
            usedBy: new Set([objectUuid]),
            isCustom: true,
            originalMaterial: newMaterial.clone(),
        };

        Array.from(materialLibrary.values()).forEach((libItem) => {
            if (libItem.usedBy.has(objectUuid)) {
                libItem.usedBy.delete(objectUuid);
            }
        });

        setMaterialLibrary((prev) => new Map(prev).set(materialId, newItem));

        const scene = viewerInstanceRef.current.scene;
        const object = scene.getObjectByProperty("uuid", objectUuid);
        if (object) {
            const isSelected = selectedObjects.some((sel) => sel.uuid === objectUuid);
            if (isSelected) {
                object.material = createHighlightMaterial(THREE, newMaterial);
            } else {
                object.material = newMaterial;
            }
        }

        console.log(`Created and assigned material ${materialName} to object`);
    };

    const handleResetAllTransforms = () => {
        if (!originalTransformsRef.current || !viewerInstanceRef.current?.fileGroups) return;

        const THREE = (window as any).THREE;
        if (!THREE) return;

        const fileGroups = Array.isArray(viewerInstanceRef.current.fileGroups)
            ? viewerInstanceRef.current.fileGroups
            : [viewerInstanceRef.current.fileGroups];

        fileGroups.forEach((group: any) => {
            group.traverse((obj: any) => {
                const original = originalTransformsRef.current.get(obj.uuid);
                if (original) {
                    if (
                        original.isTopLevel &&
                        original.worldPosition &&
                        original.worldRotation &&
                        original.worldScale
                    ) {
                        const parent = obj.parent;
                        if (parent) {
                            const parentWorldMatrix = new THREE.Matrix4();
                            parent.updateMatrixWorld(true);
                            parentWorldMatrix.copy(parent.matrixWorld);
                            const parentInverse = new THREE.Matrix4()
                                .copy(parentWorldMatrix)
                                .invert();

                            const targetWorldPos = new THREE.Vector3(
                                original.worldPosition.x,
                                original.worldPosition.y,
                                original.worldPosition.z
                            );
                            const targetWorldRot = new THREE.Euler(
                                original.worldRotation.x,
                                original.worldRotation.y,
                                original.worldRotation.z
                            );
                            const targetWorldScale = new THREE.Vector3(
                                original.worldScale.x,
                                original.worldScale.y,
                                original.worldScale.z
                            );

                            const worldMatrix = new THREE.Matrix4();
                            worldMatrix.compose(
                                targetWorldPos,
                                new THREE.Quaternion().setFromEuler(targetWorldRot),
                                targetWorldScale
                            );

                            const localMatrix = new THREE.Matrix4();
                            localMatrix.multiplyMatrices(parentInverse, worldMatrix);

                            const localPos = new THREE.Vector3();
                            const localQuat = new THREE.Quaternion();
                            const localScale = new THREE.Vector3();
                            localMatrix.decompose(localPos, localQuat, localScale);
                            const localRot = new THREE.Euler().setFromQuaternion(localQuat);

                            obj.position.copy(localPos);
                            obj.rotation.copy(localRot);
                            obj.scale.copy(localScale);
                        } else {
                            obj.position.set(
                                original.worldPosition.x,
                                original.worldPosition.y,
                                original.worldPosition.z
                            );
                            obj.rotation.set(
                                original.worldRotation.x,
                                original.worldRotation.y,
                                original.worldRotation.z
                            );
                            obj.scale.set(
                                original.worldScale.x,
                                original.worldScale.y,
                                original.worldScale.z
                            );
                        }
                    } else {
                        obj.position.set(
                            original.position.x,
                            original.position.y,
                            original.position.z
                        );
                        obj.rotation.set(
                            original.rotation.x,
                            original.rotation.y,
                            original.rotation.z
                        );
                        obj.scale.set(original.scale.x, original.scale.y, original.scale.z);
                    }
                    obj.updateMatrix();
                    obj.updateMatrixWorld(true);
                }
            });
        });
        console.log("All object transforms reset to original");
    };

    const handleEditMaterial = (materialId: string) => {
        setSelectedMaterialId(materialId);
        console.log(`Edit material requested: ${materialId}`);
    };

    const handleResetAllMaterials = () => {
        const THREE = (window as any).THREE;
        if (!THREE || !viewerInstanceRef.current?.scene) return;

        Array.from(materialLibrary.values()).forEach((item) => {
            if (item.originalMaterial) {
                const original = item.originalMaterial;
                const mat = item.material;

                if (original.color) mat.color = original.color.clone();
                if (original.emissive) mat.emissive = original.emissive.clone();
                if (original.metalness !== undefined) mat.metalness = original.metalness;
                if (original.roughness !== undefined) mat.roughness = original.roughness;
                mat.opacity = original.opacity;
                mat.transparent = original.transparent;
                if (supportsWireframe(mat)) mat.wireframe = original.wireframe;
                mat.needsUpdate = true;
            }
        });

        const scene = viewerInstanceRef.current.scene;
        scene.traverse((obj: any) => {
            if (obj.material) {
                Array.from(materialLibrary.values()).forEach((item) => {
                    if (item.usedBy.has(obj.uuid)) {
                        obj.material = item.material;
                    }
                });
            }
        });

        console.log("All materials reset to original");
    };

    // Referenced files that were not loaded: shown over the scene, and over the error screen when
    // nothing could be drawn.
    const referencesNotice =
        unloadedReferences.length > 0 && !isLoading ? (
            <div
                style={{
                    position: "absolute",
                    bottom: "8px",
                    left: "8px",
                    // Clear of the host's wide and fullscreen buttons in the bottom-right corner (#2476).
                    maxWidth: clearOfHostFooter(560, 8),
                    zIndex: VIEWER_LAYER.notice,
                }}
                data-testid="threejs-unloaded-references"
            >
                <Alert
                    type="info"
                    dismissible
                    dismissAriaLabel="Dismiss referenced files notice"
                    onDismiss={() => setUnloadedReferences([])}
                    header={`${unloadedReferences.length} referenced file${
                        unloadedReferences.length === 1 ? " was" : "s were"
                    } not loaded`}
                >
                    {/* Focusable so keyboard users can reach and scroll the list. */}
                    <div
                        tabIndex={0}
                        role="region"
                        aria-label="Referenced files that were not loaded"
                        style={{ maxHeight: "120px", overflowY: "auto" }}
                    >
                        <ul style={{ margin: 0, paddingLeft: "18px" }}>
                            {unloadedReferences.slice(0, NOTICE_LISTED_FILES).map((line) => (
                                <li key={line}>{line}</li>
                            ))}
                        </ul>
                        {unloadedReferences.length > NOTICE_LISTED_FILES && (
                            <div>and {unloadedReferences.length - NOTICE_LISTED_FILES} more</div>
                        )}
                    </div>
                </Alert>
            </div>
        ) : null;

    if (error) {
        // Keyed apart from the viewer root below so React does not reuse the scene container for
        // this panel: the renderer's canvas is appended to that container outside React, and a
        // reused node would keep it above the message.
        return (
            <div
                key="threejs-viewer-error"
                style={{
                    position: "relative",
                    height: "100%",
                    backgroundColor: "#f5f5f5",
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "center",
                }}
                id="threejs-viewer-root"
            >
                <div
                    style={{
                        color: "#d13212",
                        fontSize: "1.4em",
                        lineHeight: "1.5",
                        maxWidth: "800px",
                        maxHeight: "100%",
                        overflowY: "auto",
                        boxSizing: "border-box",
                        textAlign: "center",
                        whiteSpace: "pre-line",
                        padding: "20px",
                    }}
                >
                    {error}
                    {/* A CAD setup message is about the deployment or browser, not the file, a
                        USD scene or a CAD file with nothing to draw is a supported format whose
                        message names what to do, and the API's refusal names its own reason
                        (D170). */}
                    {!errorIsRefusal &&
                        !isCadSupportError(error) &&
                        error !== USD_NO_GEOMETRY_MESSAGE &&
                        !isOcctNoGeometryError(error) && (
                            <>
                                <br />
                                <br />
                                <span style={{ fontSize: ".9em", color: "#d13212" }}>
                                    Please ensure the file is a supported 3D format
                                </span>
                            </>
                        )}
                </div>
                {referencesNotice}
            </div>
        );
    }

    return (
        <div
            key="threejs-viewer"
            style={{ position: "relative", height: "100%", width: "100%" }}
            id="threejs-viewer-root"
        >
            <div
                ref={containerRef}
                style={{ width: "100%", height: "100%" }}
                id="threejs-viewer-container"
            />

            {fileErrors.length > 0 && !isLoading && (
                <div
                    style={{
                        position: "absolute",
                        top: "0",
                        left: "0",
                        right: "0",
                        backgroundColor: "#fff3cd",
                        border: "1px solid #ffc107",
                        borderRadius: "4px",
                        padding: "12px 16px",
                        margin: "8px",
                        zIndex: VIEWER_LAYER.notice,
                        fontSize: "0.85em",
                        maxHeight: "150px",
                        overflowY: "auto",
                    }}
                >
                    <div style={{ color: "#856404", fontWeight: "bold", marginBottom: "8px" }}>
                        ⚠️{" "}
                        {loadedFileGroups.length === 0
                            ? "All files failed to load"
                            : "Some files failed to load"}{" "}
                        ({fileErrors.length}/{multiFileKeys?.length || 1})
                    </div>
                    {fileErrors.map((err, idx) => (
                        <div
                            key={idx}
                            style={{
                                color: "#666",
                                marginBottom: "4px",
                                paddingLeft: "8px",
                                borderLeft: "2px solid #ffc107",
                            }}
                        >
                            <strong>{err.file.split("/").pop()}</strong>: {err.error}
                        </div>
                    ))}
                    <button
                        onClick={() => setFileErrors([])}
                        style={{
                            position: "absolute",
                            top: "8px",
                            right: "8px",
                            background: "none",
                            border: "none",
                            color: "#856404",
                            cursor: "pointer",
                            fontSize: "16px",
                            padding: "0",
                            width: "20px",
                            height: "20px",
                        }}
                        title="Dismiss warnings"
                    >
                        ×
                    </button>
                </div>
            )}

            {referencesNotice}

            {isLoading && <LoadingSpinner message={loadingMessage} />}

            {sceneReady && viewerInstanceRef.current && showPanel && (
                <ThreeJSPanel
                    panelRef={panelRef}
                    scene={viewerInstanceRef.current.scene}
                    camera={viewerInstanceRef.current.camera}
                    renderer={viewerInstanceRef.current.renderer}
                    threeRoot={viewerInstanceRef.current.fileGroups}
                    controls={viewerInstanceRef.current.controls}
                    selectedObjects={selectedObjects}
                    onSelectObjects={setSelectedObjects}
                    onClose={() => setShowPanel(false)}
                    originalTransforms={originalTransformsRef.current}
                    materialLibrary={materialLibrary}
                    selectedMaterialId={selectedMaterialId}
                    onSelectMaterial={setSelectedMaterialId}
                    onCreateMaterial={handleCreateMaterial}
                    onRenameMaterial={handleRenameMaterial}
                    onMaterialChange={handleMaterialChange}
                    onResetMaterial={handleResetMaterial}
                    onDuplicateMaterial={handleDuplicateMaterial}
                    onDeleteMaterial={handleDeleteMaterial}
                    onAssignMaterial={handleAssignMaterial}
                    onMakeUnique={handleMakeUnique}
                    onCreateAndAssign={handleCreateAndAssign}
                    onEditMaterial={handleEditMaterial}
                    onResetAllTransforms={handleResetAllTransforms}
                    onResetAllMaterials={handleResetAllMaterials}
                    onClearSelection={() => setSelectedObjects([])}
                    canSpreadModels={loadedFileGroups.length > 1}
                    spreadModels={spreadModels}
                    onToggleSpreadModels={setSpreadModels}
                    enable3DSelection={enable3DSelection}
                    onToggle3DSelection={setEnable3DSelection}
                    animations={animations}
                    animationPaused={animationPaused}
                    onToggleAnimation={setAnimationPaused}
                    keptTreeHeight={keptTreeHeight}
                />
            )}

            {sceneReady && !showPanel && (
                <button
                    onClick={() => setShowPanel(true)}
                    style={{
                        position: "absolute",
                        top: fileErrors.length > 0 ? "170px" : "20px",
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

            {sceneReady && viewerInstanceRef.current && <TrajectoryOverlayControl />}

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
                    <div style={{ fontWeight: "bold", marginBottom: "4px" }}>ThreeJS Viewer</div>
                    <div style={{ fontSize: "0.9em", opacity: 0.9 }}>
                        Mouse: Rotate | Wheel: Zoom | Right-click: Pan
                    </div>
                    {(() => {
                        const scene = viewerInstanceRef.current.scene;
                        let totalObjects = 0;
                        let totalVertices = 0;

                        scene.traverse((obj: any) => {
                            if (obj.userData?.vamsOverlay) return;
                            if (
                                obj.type !== "Scene" &&
                                !obj.type.includes("Camera") &&
                                !obj.type.includes("Light")
                            ) {
                                totalObjects++;
                            }
                            if (obj.geometry?.attributes?.position) {
                                totalVertices += obj.geometry.attributes.position.count;
                            }
                        });

                        return (
                            <>
                                {loadedFileGroups.length > 0 && (
                                    <div
                                        style={{
                                            fontSize: "0.85em",
                                            marginTop: "6px",
                                            color: "#4CAF50",
                                        }}
                                    >
                                        📁 {loadedFileGroups.length} file
                                        {loadedFileGroups.length !== 1 ? "s" : ""}
                                    </div>
                                )}
                                {loadedFileGroups.length > 1 && filesOverlap && !spreadModels && (
                                    <div
                                        style={{
                                            fontSize: "0.8em",
                                            marginTop: "6px",
                                            color: "#FFC107",
                                            maxWidth: "220px",
                                            lineHeight: 1.35,
                                        }}
                                    >
                                        ⚠️ These files occupy the same space, so they overlap in the
                                        view. Turn on <strong>Spread Models</strong> in the Controls
                                        tab to separate them.
                                    </div>
                                )}
                                {totalObjects > 0 && (
                                    <div
                                        style={{
                                            fontSize: "0.85em",
                                            marginTop: "4px",
                                            color: "#2196F3",
                                        }}
                                    >
                                        📦 {totalObjects.toLocaleString()} object
                                        {totalObjects !== 1 ? "s" : ""}
                                    </div>
                                )}
                                {materialLibrary.size > 0 && (
                                    <div
                                        style={{
                                            fontSize: "0.85em",
                                            marginTop: "4px",
                                            color: "#9C27B0",
                                        }}
                                    >
                                        🎨 {materialLibrary.size} material
                                        {materialLibrary.size !== 1 ? "s" : ""}
                                    </div>
                                )}
                                {totalVertices > 0 && (
                                    <div
                                        style={{
                                            fontSize: "0.85em",
                                            marginTop: "4px",
                                            color: "#FF9800",
                                        }}
                                    >
                                        ▲ {totalVertices.toLocaleString()} vertices
                                    </div>
                                )}
                                {fileErrors.length > 0 && (
                                    <div
                                        style={{
                                            fontSize: "0.85em",
                                            marginTop: "6px",
                                            color: "#ffc107",
                                        }}
                                    >
                                        ⚠️ {fileErrors.length} file(s) failed
                                    </div>
                                )}
                            </>
                        );
                    })()}
                </div>
            )}
        </div>
    );
};

export default ThreeJSViewerComponent;
