/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 *
 * Box drawing after viewer/annotation/AnnotationBox3D.tsx and AnnotationLayer.tsx of
 * aws-samples/sample-point-cloud-object-detection-on-aws (MIT-0), written against the plain
 * three.js and OrbitControls of the Three.js viewer's bundle instead of react-three-fiber.
 */

import { classColorHex } from "./classColors";
import { BOX_EDGES, Bounds, boxCorners, fitToBounds, fitToBox, localCenter } from "./boxMath";
import { LabelBox, Vec3 } from "./labelsContract";
import { ColorMode, colorsForMode } from "./pointColors";
import { TilePoints } from "./tileParsing";

/** The parts of the Three.js viewer's bundle (`window.THREEBundle`) this scene uses. */
export interface ThreeBundle {
    THREE: any;
    OrbitControls: any;
}

const FOV_DEGREES = 60;
const SELECTED_COLOR = "#ffb000";
const DARK_BACKGROUND = 0x1b232d;
const LIGHT_BACKGROUND = 0xeff1f3;
/** A pointer that moves farther than this between press and release was a drag, not a click. */
const CLICK_SLOP_PX = 4;

export interface SceneOptions {
    dark: boolean;
    pointSize: number;
    onPick: (boxId: string | null) => void;
}

export interface PointCloudScene {
    addTile(points: TilePoints): void;
    setColorMode(mode: ColorMode): void;
    setPointSize(size: number): void;
    setTheme(dark: boolean): void;
    /** Replaces the boxes drawn; `origin` is subtracted from their world coordinates. */
    setBoxes(boxes: LabelBox[], origin: Vec3, selectedId: string | null): void;
    setSelected(id: string | null): void;
    /** The region reset view returns to, in scene coordinates; also called once to frame it. */
    setViewBounds(bounds: Bounds, frame: boolean): void;
    setHeightRange(zMin: number, zMax: number): void;
    focusBox(box: LabelBox): void;
    resetView(): void;
    resize(): void;
    dispose(): void;
}

export function createPointCloudScene(
    container: HTMLElement,
    bundle: ThreeBundle,
    options: SceneOptions
): PointCloudScene {
    const { THREE, OrbitControls } = bundle;
    const scene = new THREE.Scene();
    scene.background = new THREE.Color(options.dark ? DARK_BACKGROUND : LIGHT_BACKGROUND);

    const width = () => Math.max(1, container.clientWidth);
    const height = () => Math.max(1, container.clientHeight);

    const camera = new THREE.PerspectiveCamera(FOV_DEGREES, width() / height(), 0.1, 10000);
    // The data is z-up; the orbit turns about that axis only if the camera is told before the
    // controls are made.
    camera.up.set(0, 0, 1);
    camera.position.set(10, -10, 10);

    const renderer = new THREE.WebGLRenderer({ antialias: true });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.setSize(width(), height());
    container.appendChild(renderer.domElement);

    const controls = new OrbitControls(camera, renderer.domElement);
    controls.enableDamping = false;

    const material = new THREE.PointsMaterial({
        size: options.pointSize,
        sizeAttenuation: false,
        vertexColors: true,
    });
    const pointsGroup = new THREE.Group();
    const boxGroup = new THREE.Group();
    scene.add(pointsGroup);
    scene.add(boxGroup);

    interface DrawnTile {
        data: TilePoints;
        geometry: any;
    }
    const tiles: DrawnTile[] = [];
    let colorMode: ColorMode = "height";
    let zMin = 0;
    let zMax = 1;
    let viewBounds: Bounds | null = null;
    let drawnBoxes: Array<{ id: string; mesh: any; edges: any; color: string }> = [];
    let selectedId: string | null = null;
    let origin: Vec3 = [0, 0, 0];
    let disposed = false;
    let frameRequest = 0;

    const render = () => {
        frameRequest = 0;
        if (disposed) return;
        renderer.render(scene, camera);
    };
    const requestRender = () => {
        if (disposed || frameRequest) return;
        frameRequest = window.requestAnimationFrame(render);
    };
    controls.addEventListener("change", requestRender);

    const applyColors = (tile: DrawnTile) => {
        const colors = colorsForMode(tile.data, colorMode, zMin, zMax);
        tile.geometry.setAttribute("color", new THREE.BufferAttribute(colors, 3));
    };

    const place = (fit: { target: Vec3; distance: number }, keepDirection: boolean) => {
        const target = new THREE.Vector3(fit.target[0], fit.target[1], fit.target[2]);
        const direction = keepDirection
            ? camera.position.clone().sub(controls.target)
            : new THREE.Vector3(1, -1, 0.8);
        if (direction.lengthSq() === 0) direction.set(1, -1, 0.8);
        direction.normalize();
        camera.position.copy(target).addScaledVector(direction, fit.distance);
        controls.target.copy(target);
        camera.near = Math.max(fit.distance / 1000, 0.001);
        camera.far = Math.max(fit.distance * 200, 100);
        camera.updateProjectionMatrix();
        controls.update();
        requestRender();
    };

    const colorOf = (id: string, color: string) => (id === selectedId ? SELECTED_COLOR : color);

    const restyleBoxes = () => {
        drawnBoxes.forEach((drawn) => {
            const selected = drawn.id === selectedId;
            const color = colorOf(drawn.id, drawn.color);
            drawn.mesh.material.color.set(color);
            drawn.mesh.material.opacity = selected ? 0.28 : 0.1;
            drawn.edges.material.color.set(color);
        });
        requestRender();
    };

    const releaseBox = (drawn: { mesh: any; edges: any }) => {
        boxGroup.remove(drawn.mesh);
        boxGroup.remove(drawn.edges);
        drawn.mesh.geometry.dispose();
        drawn.mesh.material.dispose();
        drawn.edges.geometry.dispose();
        drawn.edges.material.dispose();
    };

    const clearBoxes = () => {
        drawnBoxes.forEach(releaseBox);
        drawnBoxes = [];
    };

    const raycaster = new THREE.Raycaster();
    let pressX = 0;
    let pressY = 0;
    const onPointerDown = (event: PointerEvent) => {
        pressX = event.clientX;
        pressY = event.clientY;
    };
    const onPointerUp = (event: PointerEvent) => {
        if (Math.hypot(event.clientX - pressX, event.clientY - pressY) > CLICK_SLOP_PX) return;
        const rect = renderer.domElement.getBoundingClientRect();
        if (!rect.width || !rect.height) return;
        const ndc = new THREE.Vector2(
            ((event.clientX - rect.left) / rect.width) * 2 - 1,
            -((event.clientY - rect.top) / rect.height) * 2 + 1
        );
        raycaster.setFromCamera(ndc, camera);
        const hits = raycaster.intersectObjects(
            drawnBoxes.map((drawn) => drawn.mesh),
            false
        );
        options.onPick(hits.length > 0 ? hits[0].object.userData.boxId : null);
    };
    renderer.domElement.addEventListener("pointerdown", onPointerDown);
    renderer.domElement.addEventListener("pointerup", onPointerUp);

    return {
        addTile(data) {
            const geometry = new THREE.BufferGeometry();
            geometry.setAttribute("position", new THREE.BufferAttribute(data.positions, 3));
            const tile = { data, geometry };
            applyColors(tile);
            tiles.push(tile);
            pointsGroup.add(new THREE.Points(geometry, material));
            requestRender();
        },
        setColorMode(mode) {
            colorMode = mode;
            tiles.forEach((tile) => {
                applyColors(tile);
            });
            requestRender();
        },
        setPointSize(size) {
            material.size = size;
            requestRender();
        },
        setTheme(dark) {
            scene.background = new THREE.Color(dark ? DARK_BACKGROUND : LIGHT_BACKGROUND);
            requestRender();
        },
        setBoxes(boxes, newOrigin, newSelectedId) {
            // A filter change sends a list that differs from the last by a few boxes, so only those
            // are released and made; a new origin moves every box and rebuilds them all.
            if (newOrigin.some((value, axis) => value !== origin[axis])) clearBoxes();
            origin = newOrigin;
            selectedId = newSelectedId;
            const wanted = new Set(boxes.map((box) => box.id));
            drawnBoxes = drawnBoxes.filter((drawn) => {
                if (wanted.has(drawn.id)) return true;
                releaseBox(drawn);
                return false;
            });
            const present = new Set(drawnBoxes.map((drawn) => drawn.id));
            for (const box of boxes) {
                if (present.has(box.id)) continue;
                const color = classColorHex(box.label);
                const fill = new THREE.Mesh(
                    new THREE.BoxGeometry(box.size[0], box.size[1], box.size[2]),
                    new THREE.MeshBasicMaterial({
                        color,
                        transparent: true,
                        opacity: 0.1,
                        depthWrite: false,
                    })
                );
                const center = localCenter(box, origin);
                fill.position.set(center[0], center[1], center[2]);
                // The heading turns the box about the up (z) axis.
                fill.rotation.z = box.heading;
                fill.userData.boxId = box.id;

                // The edges come from the same corner math the tests check, as one line list.
                const corners = boxCorners(box, origin);
                const positions = new Float32Array(BOX_EDGES.length * 6);
                BOX_EDGES.forEach(([from, to], edge) => {
                    positions.set(corners[from], edge * 6);
                    positions.set(corners[to], edge * 6 + 3);
                });
                const edgeGeometry = new THREE.BufferGeometry();
                edgeGeometry.setAttribute("position", new THREE.BufferAttribute(positions, 3));
                const edges = new THREE.LineSegments(
                    edgeGeometry,
                    new THREE.LineBasicMaterial({ color })
                );
                boxGroup.add(fill);
                boxGroup.add(edges);
                drawnBoxes.push({ id: box.id, mesh: fill, edges, color });
            }
            restyleBoxes();
        },
        setSelected(id) {
            selectedId = id;
            restyleBoxes();
        },
        setViewBounds(bounds, frame) {
            viewBounds = bounds;
            if (frame) place(fitToBounds(bounds, FOV_DEGREES), false);
        },
        setHeightRange(min, max) {
            zMin = min;
            zMax = max;
            tiles.forEach((tile) => {
                applyColors(tile);
            });
            requestRender();
        },
        focusBox(box) {
            place(fitToBox(box, origin, FOV_DEGREES), true);
        },
        resetView() {
            if (viewBounds) place(fitToBounds(viewBounds, FOV_DEGREES), false);
        },
        resize() {
            if (disposed) return;
            camera.aspect = width() / height();
            camera.updateProjectionMatrix();
            renderer.setSize(width(), height());
            requestRender();
        },
        dispose() {
            if (disposed) return;
            disposed = true;
            if (frameRequest) window.cancelAnimationFrame(frameRequest);
            renderer.domElement.removeEventListener("pointerdown", onPointerDown);
            renderer.domElement.removeEventListener("pointerup", onPointerUp);
            controls.removeEventListener?.("change", requestRender);
            controls.dispose?.();
            clearBoxes();
            tiles.forEach((tile) => tile.geometry.dispose());
            tiles.length = 0;
            material.dispose();
            renderer.dispose();
            renderer.forceContextLoss?.();
            renderer.domElement.remove();
        },
    };
}
