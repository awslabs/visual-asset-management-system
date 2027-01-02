/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import TrajectoryOverlayControl from "./TrajectoryOverlayControl";
import {
    resetTrajectory,
    setTrajectory,
    setTrajectoryVisible,
    type TrajectoryPath,
} from "./trajectoryOverlay";
import {
    followsSharedPlayhead,
    getCursorNs,
    resetPlayhead,
    setLocalCursorNs,
    setSharedPlayhead,
} from "./trajectoryPlayhead";
import { attachTrajectoryOverlay, markerRadius, segmentRanges } from "./trajectoryScene";

const ns = (n: number) => BigInt(n) * BigInt(1_000_000_000);

/** The few three.js classes the overlay uses, recording what it builds and disposes. */
class Node3 {
    children: Node3[] = [];
    userData: Record<string, unknown> = {};
    name = "";
    visible = true;
    position = {
        x: 0,
        y: 0,
        z: 0,
        set(x: number, y: number, z: number) {
            this.x = x;
            this.y = y;
            this.z = z;
        },
        copy(other: { x: number; y: number; z: number }) {
            this.x = other.x;
            this.y = other.y;
            this.z = other.z;
        },
    };
    geometry: { dispose: jest.Mock; positions?: Float32Array } | undefined;
    material: { dispose: jest.Mock } | undefined;
    add(child: Node3) {
        this.children.push(child);
    }
    traverse(visit: (node: Node3) => void) {
        visit(this);
        this.children.forEach((child) => child.traverse(visit));
    }
}
const geometries: { dispose: jest.Mock }[] = [];
const THREE = {
    Group: class extends Node3 {},
    BufferGeometry: class {
        dispose = jest.fn();
        positions?: Float32Array;
        constructor() {
            geometries.push(this);
        }
        setAttribute(_name: string, attribute: { array: Float32Array }) {
            this.positions = attribute.array;
        }
    },
    BufferAttribute: class {
        constructor(public array: Float32Array) {}
    },
    LineBasicMaterial: class {
        dispose = jest.fn();
    },
    MeshBasicMaterial: class {
        dispose = jest.fn();
    },
    SphereGeometry: class {
        dispose = jest.fn();
        constructor() {
            geometries.push(this);
        }
    },
    Line: class extends Node3 {
        constructor(geometry: Node3["geometry"], material: Node3["material"]) {
            super();
            this.geometry = geometry;
            this.material = material;
        }
    },
    Mesh: class extends Node3 {
        constructor(geometry: Node3["geometry"], material: Node3["material"]) {
            super();
            this.geometry = geometry;
            this.material = material;
        }
    },
    Vector3: class {
        constructor(public x = 0, public y = 0, public z = 0) {}
        normalize() {
            return this;
        }
    },
    ArrowHelper: class extends Node3 {
        direction: { x: number; y: number; z: number } | undefined;
        setDirection(direction: { x: number; y: number; z: number }) {
            this.direction = direction;
        }
    },
};

class FakeScene extends Node3 {
    remove(child: Node3) {
        this.children = this.children.filter((c) => c !== child);
    }
}

function path(extra: Partial<TrajectoryPath> = {}): TrajectoryPath {
    return {
        id: "p",
        label: "odom",
        frameId: "odom",
        upAxis: "z",
        // x forward 0..30 m, a gap after the third point
        xyz: new Float64Array([1000, 2000, 0, 1010, 2000, 0, 1020, 2000, 0, 1030, 2000, 0]),
        timesNs: BigInt64Array.from([ns(10), ns(20), ns(30), ns(100)]),
        breaks: [3],
        ...extra,
    };
}

beforeEach(() => {
    resetTrajectory();
    resetPlayhead();
    geometries.length = 0;
});

describe("segmentRanges and markerRadius", () => {
    it("splits at the breaks", () => {
        expect(segmentRanges(path())).toEqual([
            [0, 3],
            [3, 4],
        ]);
        expect(segmentRanges(path({ breaks: [] }))).toEqual([[0, 4]]);
    });

    it("sizes the marker from the extent with a floor", () => {
        expect(markerRadius(path())).toBeCloseTo(0.3, 9);
        const still = path({ xyz: new Float64Array(12) });
        expect(markerRadius(still)).toBe(0.001);
    });
});

describe("attachTrajectoryOverlay", () => {
    it("draws nothing without a path and leaves the scene untouched", () => {
        const scene = new FakeScene();
        const handle = attachTrajectoryOverlay(THREE, scene);
        expect(scene.children).toHaveLength(0);
        handle.dispose();
        expect(scene.children).toHaveLength(0);
    });

    it("draws one line per segment, relative to the first point, marked as overlay", () => {
        setTrajectory(path());
        const scene = new FakeScene();
        attachTrajectoryOverlay(THREE, scene);
        const group = scene.children[0];
        // Z-up (1000, 2000, 0) is (1000, 0, -2000) in a Y-up scene.
        expect([group.position.x, group.position.y, group.position.z]).toEqual([1000, 0, -2000]);
        const lines = group.children.filter((c) => c.geometry && (c.geometry as any).positions);
        expect(lines).toHaveLength(1); // the one-point segment draws no line
        expect(Array.from((lines[0].geometry as any).positions)).toEqual([
            0, 0, 0, 10, 0, 0, 20, 0, 0,
        ]);
        group.traverse((node) => expect(node.userData.vamsOverlay).toBe(true));
    });

    it("follows the cursor: hidden before the first point, then at or before the time", () => {
        setTrajectory(path());
        const scene = new FakeScene();
        attachTrajectoryOverlay(THREE, scene);
        const marker = scene.children[0].children.find(
            (c) => c.geometry && !(c.geometry as any).positions
        )!;
        expect(marker.visible).toBe(false); // no cursor yet
        setLocalCursorNs(ns(5));
        expect(marker.visible).toBe(false); // before the first point
        setLocalCursorNs(ns(25));
        expect(marker.visible).toBe(true);
        expect(marker.position.x).toBe(10); // the point at 20 s
        setLocalCursorNs(ns(500));
        expect(marker.position.x).toBe(30); // after the end: the last point
    });

    it("lets a shared playhead win over the local cursor", () => {
        setTrajectory(path());
        const scene = new FakeScene();
        attachTrajectoryOverlay(THREE, scene);
        const marker = scene.children[0].children.find(
            (c) => c.geometry && !(c.geometry as any).positions
        )!;
        setLocalCursorNs(ns(10));
        let shared: bigint | string | null = ns(30).toString();
        const listeners = new Set<() => void>();
        setSharedPlayhead({
            getTimeNs: () => shared,
            subscribe: (listener) => {
                listeners.add(listener);
                return () => listeners.delete(listener);
            },
        });
        expect(followsSharedPlayhead()).toBe(true);
        expect(marker.position.x).toBe(20);
        shared = ns(20);
        listeners.forEach((listener) => listener());
        expect(marker.position.x).toBe(10);
        shared = "not a number";
        expect(getCursorNs()).toBe(ns(10)); // falls back to the local cursor
        setSharedPlayhead(null);
        expect(listeners.size).toBe(0);
    });

    it("draws a heading arrow only when the path has orientations, skipping NaN ones", () => {
        const half = Math.SQRT1_2;
        const quat = new Float64Array([0, 0, 0, 1, 0, 0, half, half, NaN, 0, 0, 1, 0, 0, 0, 1]);
        setTrajectory(path({ quat }));
        const scene = new FakeScene();
        attachTrajectoryOverlay(THREE, scene);
        const arrow = scene.children[0].children.find((c) => c instanceof THREE.ArrowHelper) as any;
        setLocalCursorNs(ns(20));
        expect(arrow.visible).toBe(true);
        expect(arrow.direction.x).toBeCloseTo(0, 9); // a quarter turn about z faces +y: Y-up z = -y
        expect(arrow.direction.z).toBeCloseTo(-1, 9);
        setLocalCursorNs(ns(30));
        expect(arrow.visible).toBe(false); // NaN quaternion: no heading, no error
    });

    it("hides and shows with the visible switch, and disposes everything it made", () => {
        setTrajectory(path());
        const scene = new FakeScene();
        const handle = attachTrajectoryOverlay(THREE, scene);
        expect(scene.children).toHaveLength(1);
        setTrajectoryVisible(false);
        expect(scene.children).toHaveLength(0);
        expect(geometries.every((g) => g.dispose.mock.calls.length === 1)).toBe(true);
        setTrajectoryVisible(true);
        expect(scene.children).toHaveLength(1);
        handle.dispose();
        expect(scene.children).toHaveLength(0);
        setTrajectory(path({ id: "later" }));
        expect(scene.children).toHaveLength(0); // no longer subscribed
    });

    it("replaces the drawn path when another is published", () => {
        setTrajectory(path());
        const scene = new FakeScene();
        attachTrajectoryOverlay(THREE, scene);
        const first = scene.children[0];
        setTrajectory(path({ id: "second" }));
        expect(scene.children).toHaveLength(1);
        expect(scene.children[0]).not.toBe(first);
    });
});

describe("TrajectoryOverlayControl", () => {
    it("renders nothing while no path is published", () => {
        const { container } = render(<TrajectoryOverlayControl />);
        expect(container).toBeEmptyDOMElement();
    });

    it("shows the text summary, a keyboard toggle and a cursor slider", () => {
        setTrajectory(path());
        render(<TrajectoryOverlayControl />);
        expect(screen.getByTestId("trajectory-overlay-summary")).toHaveTextContent(
            "odom: 4 points in frame odom"
        );
        const toggle = screen.getByLabelText("Show path");
        fireEvent.click(toggle);
        expect(toggle).not.toBeChecked();
        expect(screen.getByLabelText("Trajectory time cursor")).toBeDisabled();
        fireEvent.click(toggle);
        const slider = screen.getByLabelText("Trajectory time cursor");
        fireEvent.change(slider, { target: { value: "500" } });
        // half of 10 s .. 100 s
        expect(getCursorNs()).toBe(ns(55));
    });

    it("is inert while a shared playhead drives the cursor, and says so", () => {
        setTrajectory(path());
        act(() => {
            setSharedPlayhead({ getTimeNs: () => ns(20), subscribe: () => () => undefined });
        });
        render(<TrajectoryOverlayControl />);
        expect(screen.getByLabelText("Trajectory time cursor")).toBeDisabled();
        expect(screen.getByText(/follows the playhead/)).toBeInTheDocument();
    });
});
