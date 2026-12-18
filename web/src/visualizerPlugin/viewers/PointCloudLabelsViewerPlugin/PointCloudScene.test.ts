/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The scene's own bookkeeping, over a stand-in three.js: what each box draws, what a click picks,
 * what is released on dispose. The corner math is tested in boxMath.test.ts.
 */
import { createPointCloudScene } from "./PointCloudScene";
import { LabelBox } from "./labelsContract";
import { parseTile } from "./tileParsing";
import { makeTileBytes } from "./labelsFixtures.testdata";

class Vector3 {
    constructor(public x = 0, public y = 0, public z = 0) {}
    set(x: number, y: number, z: number) {
        this.x = x;
        this.y = y;
        this.z = z;
        return this;
    }
    copy(v: Vector3) {
        return this.set(v.x, v.y, v.z);
    }
    clone() {
        return new Vector3(this.x, this.y, this.z);
    }
    sub(v: Vector3) {
        return this.set(this.x - v.x, this.y - v.y, this.z - v.z);
    }
    lengthSq() {
        return this.x ** 2 + this.y ** 2 + this.z ** 2;
    }
    normalize() {
        const length = Math.sqrt(this.lengthSq()) || 1;
        return this.set(this.x / length, this.y / length, this.z / length);
    }
    addScaledVector(v: Vector3, scale: number) {
        return this.set(this.x + v.x * scale, this.y + v.y * scale, this.z + v.z * scale);
    }
}

const disposed: string[] = [];

class Geometry {
    attributes: Record<string, any> = {};
    constructor(public kind = "geometry") {}
    setAttribute(name: string, value: any) {
        this.attributes[name] = value;
    }
    dispose() {
        disposed.push(this.kind);
    }
}

class Material {
    color = {
        value: "",
        set(v: string) {
            this.value = v;
        },
    };
    opacity = 1;
    size = 0;
    constructor(public params: any = {}) {
        this.size = params.size ?? 0;
        this.opacity = params.opacity ?? 1;
        this.color.set(params.color ?? "");
    }
    dispose() {
        disposed.push("material");
    }
}

class Object3D {
    position = new Vector3();
    rotation = { z: 0 };
    userData: Record<string, any> = {};
    children: any[] = [];
    add(child: any) {
        this.children.push(child);
    }
    remove(child: any) {
        this.children = this.children.filter((c) => c !== child);
    }
}

const raycast = { hit: null as any };

const captured: { renderer: any; controls: any; camera: any } = {
    renderer: null,
    controls: null,
    camera: null,
};

const THREE = {
    Scene: class extends Object3D {
        background: any;
    },
    Group: Object3D,
    Color: class {
        constructor(public value: any) {}
    },
    PerspectiveCamera: class extends Object3D {
        up = new Vector3();
        near = 0;
        far = 0;
        aspect = 1;
        position = new Vector3();
        updateProjectionMatrix = jest.fn();
        constructor() {
            super();
            captured.camera = this;
        }
    },
    WebGLRenderer: class {
        domElement = document.createElement("canvas");
        setPixelRatio = jest.fn();
        setSize = jest.fn();
        render = jest.fn();
        dispose = jest.fn();
        forceContextLoss = jest.fn();
        constructor() {
            captured.renderer = this;
        }
    },
    Vector3,
    Vector2: class {
        constructor(public x: number, public y: number) {}
    },
    BufferGeometry: Geometry,
    BoxGeometry: class extends Geometry {
        constructor(public w: number, public h: number, public d: number) {
            super("box");
        }
    },
    BufferAttribute: class {
        constructor(public array: Float32Array, public itemSize: number) {}
    },
    PointsMaterial: Material,
    MeshBasicMaterial: Material,
    LineBasicMaterial: Material,
    Mesh: class extends Object3D {
        constructor(public geometry: any, public material: any) {
            super();
        }
    },
    LineSegments: class extends Object3D {
        constructor(public geometry: any, public material: any) {
            super();
        }
    },
    Points: class extends Object3D {
        constructor(public geometry: any, public material: any) {
            super();
        }
    },
    Raycaster: class {
        setFromCamera = jest.fn();
        intersectObjects = jest.fn((objects: any[]) =>
            raycast.hit && objects.includes(raycast.hit) ? [{ object: raycast.hit }] : []
        );
    },
};

class OrbitControls {
    target = new Vector3();
    enableDamping = true;
    listeners: Record<string, Array<() => void>> = {};
    update = jest.fn();
    dispose = jest.fn();
    constructor(public camera: any, public element: any) {
        captured.controls = this;
    }
    addEventListener(name: string, fn: () => void) {
        (this.listeners[name] ||= []).push(fn);
    }
    removeEventListener(name: string, fn: () => void) {
        this.listeners[name] = (this.listeners[name] || []).filter((f) => f !== fn);
    }
}

const box = (id: string, overrides: Partial<LabelBox> = {}): LabelBox => ({
    id,
    label: "chair",
    labelIndex: 1,
    confidence: 0.9,
    center: [500010, 4100010, 1],
    size: [2, 4, 2],
    heading: 0.5,
    status: "proposed",
    ...overrides,
});

const make = (onPick = jest.fn()) => {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const scene = createPointCloudScene(
        container,
        { THREE, OrbitControls },
        {
            dark: false,
            pointSize: 2,
            onPick,
        }
    );
    return { container, scene, onPick };
};

beforeEach(() => {
    disposed.length = 0;
    raycast.hit = null;
    jest.spyOn(window, "requestAnimationFrame").mockImplementation((cb) => {
        cb(0);
        return 1;
    });
    jest.spyOn(window, "cancelAnimationFrame").mockImplementation(() => undefined);
});

afterEach(() => {
    jest.restoreAllMocks();
    document.body.innerHTML = "";
});

describe("createPointCloudScene", () => {
    it("puts the canvas in the container and turns the camera about the z axis", () => {
        const { container } = make();
        expect(container.querySelector("canvas")).toBe(captured.renderer.domElement);
        expect(captured.camera.up).toMatchObject({ x: 0, y: 0, z: 1 });
        expect(captured.controls.enableDamping).toBe(false);
    });

    it("draws each box as a translucent fill and its 12 edges, at the scene position", () => {
        const { scene } = make();
        scene.setBoxes([box("a"), box("b")], [500000, 4100000, 0], null);
        // scene root → box group is the second child
        const group = (captured.renderer.render.mock.calls.at(-1)?.[0] ?? { children: [] })
            .children[1];
        const fills = group.children.filter((c: any) => c.userData.boxId);
        const edges = group.children.filter((c: any) => !c.userData.boxId);
        expect(fills.map((f: any) => f.userData.boxId)).toEqual(["a", "b"]);
        expect(fills[0].position).toMatchObject({ x: 10, y: 10, z: 1 });
        expect(fills[0].rotation.z).toBe(0.5);
        expect(edges).toHaveLength(2);
        expect(edges[0].geometry.attributes.position.array).toHaveLength(12 * 2 * 3);
    });

    it("styles the selected box apart and puts it back", () => {
        const { scene } = make();
        scene.setBoxes([box("a"), box("b")], [0, 0, 0], "a");
        const group = captured.renderer.render.mock.calls.at(-1)[0].children[1];
        const fillA = group.children[0];
        const fillB = group.children[2];
        expect(fillA.material.opacity).toBe(0.28);
        expect(fillB.material.opacity).toBe(0.1);
        const selectedColor = fillA.material.color.value;
        expect(selectedColor).not.toBe(fillB.material.color.value);
        scene.setSelected("b");
        expect(fillA.material.opacity).toBe(0.1);
        expect(fillB.material.opacity).toBe(0.28);
        expect(fillB.material.color.value).toBe(selectedColor);
        expect(fillA.material.color.value).not.toBe(selectedColor);
    });

    it("releases the previous boxes when the boxes change", () => {
        const { scene } = make();
        scene.setBoxes([box("a")], [0, 0, 0], null);
        disposed.length = 0;
        scene.setBoxes([], [0, 0, 0], null);
        expect(disposed.filter((kind) => kind === "box")).toHaveLength(1);
        expect(disposed.filter((kind) => kind === "material")).toHaveLength(2);
    });

    it("picks the box under a click and nothing for empty space", () => {
        const { scene, onPick } = make();
        scene.setBoxes([box("a")], [0, 0, 0], null);
        const canvas: HTMLCanvasElement = captured.renderer.domElement;
        canvas.getBoundingClientRect = () =>
            ({ left: 0, top: 0, width: 100, height: 100 } as DOMRect);
        const group = captured.renderer.render.mock.calls.at(-1)[0].children[1];
        raycast.hit = group.children[0];
        canvas.dispatchEvent(new MouseEvent("pointerdown", { clientX: 10, clientY: 10 }));
        canvas.dispatchEvent(new MouseEvent("pointerup", { clientX: 11, clientY: 10 }));
        expect(onPick).toHaveBeenLastCalledWith("a");
        raycast.hit = null;
        canvas.dispatchEvent(new MouseEvent("pointerdown", { clientX: 10, clientY: 10 }));
        canvas.dispatchEvent(new MouseEvent("pointerup", { clientX: 10, clientY: 10 }));
        expect(onPick).toHaveBeenLastCalledWith(null);
    });

    it("does not pick after a drag", () => {
        const { scene, onPick } = make();
        scene.setBoxes([box("a")], [0, 0, 0], null);
        const canvas: HTMLCanvasElement = captured.renderer.domElement;
        canvas.getBoundingClientRect = () =>
            ({ left: 0, top: 0, width: 100, height: 100 } as DOMRect);
        canvas.dispatchEvent(new MouseEvent("pointerdown", { clientX: 10, clientY: 10 }));
        canvas.dispatchEvent(new MouseEvent("pointerup", { clientX: 40, clientY: 10 }));
        expect(onPick).not.toHaveBeenCalled();
    });

    it("frames the view bounds and returns to them on reset", () => {
        const { scene } = make();
        scene.setViewBounds({ min: [0, 0, 0], max: [10, 10, 10] }, true);
        expect(captured.controls.target).toMatchObject({ x: 5, y: 5, z: 5 });
        captured.controls.target.set(1, 1, 1);
        scene.resetView();
        expect(captured.controls.target).toMatchObject({ x: 5, y: 5, z: 5 });
    });

    it("moves the camera to a box and keeps the viewing direction", () => {
        const { scene } = make();
        scene.setBoxes([box("a")], [500000, 4100000, 0], null);
        scene.focusBox(box("a"));
        expect(captured.controls.target.x).toBeCloseTo(10, 6);
        expect(captured.controls.target.y).toBeCloseTo(10, 6);
    });

    it("draws a tile and recolours it for a new mode", () => {
        const { scene } = make();
        const tile = parseTile(makeTileBytes("xyzrgb", [[0, 0, 0, 1, 0, 0]]), "xyzrgb");
        scene.setColorMode("rgb");
        scene.addTile(tile);
        const points = captured.renderer.render.mock.calls.at(-1)[0].children[0].children[0];
        expect(points.geometry.attributes.color.array).toBe(tile.colors);
        scene.setColorMode("height");
        expect(points.geometry.attributes.color.array).not.toBe(tile.colors);
        scene.setPointSize(5);
        expect(points.material.size).toBe(5);
    });

    it("releases everything and leaves nothing behind on dispose, and only once", () => {
        const { container, scene } = make();
        scene.addTile(parseTile(makeTileBytes("xyz", [[0, 0, 0]]), "xyz"));
        scene.setBoxes([box("a")], [0, 0, 0], null);
        scene.dispose();
        expect(captured.renderer.dispose).toHaveBeenCalledTimes(1);
        expect(captured.renderer.forceContextLoss).toHaveBeenCalledTimes(1);
        expect(captured.controls.dispose).toHaveBeenCalled();
        expect(container.querySelector("canvas")).toBeNull();
        scene.dispose();
        expect(captured.renderer.dispose).toHaveBeenCalledTimes(1);
        // A late call after dispose draws nothing.
        const renders = captured.renderer.render.mock.calls.length;
        scene.setPointSize(3);
        expect(captured.renderer.render.mock.calls.length).toBe(renders);
    });
});

describe("changing the boxes", () => {
    it("makes and releases only the boxes that differ, and removes a box's edges with it", () => {
        const { scene } = make();
        const origin: [number, number, number] = [0, 0, 0];
        scene.setBoxes([box("a"), box("b"), box("c")], origin, null);
        const group = captured.renderer.render.mock.calls.at(-1)[0].children[1];
        expect(group.children).toHaveLength(6);
        const fillA = group.children[0];
        disposed.length = 0;
        scene.setBoxes([box("a"), box("c"), box("d")], origin, null);
        // b was released with its edges (2 geometries, 2 materials); d was made; a stayed as it was
        expect(disposed.filter((kind) => kind === "box")).toHaveLength(1);
        expect(group.children).toHaveLength(6);
        expect(group.children).toContain(fillA);
        expect(
            group.children.filter((c: any) => c.userData.boxId).map((c: any) => c.userData.boxId)
        ).toEqual(["a", "c", "d"]);
    });

    it("rebuilds every box when the origin changes", () => {
        const { scene } = make();
        scene.setBoxes([box("a")], [0, 0, 0], null);
        const group = captured.renderer.render.mock.calls.at(-1)[0].children[1];
        const before = group.children[0];
        scene.setBoxes([box("a")], [1, 0, 0], null);
        expect(group.children[0]).not.toBe(before);
        expect(group.children[0].position.x).toBe(500009);
    });
});
