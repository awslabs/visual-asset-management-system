/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import {
    forwardFromQuaternion,
    getTrajectory,
    getTrajectoryVersion,
    indexAtOrBefore,
    isTrajectoryVisible,
    MAX_TRAJECTORY_POINTS,
    pathLengthMetres,
    resetTrajectory,
    setTrajectory,
    setTrajectoryVisible,
    subscribeTrajectory,
    toYUp,
    trajectorySummary,
    validateTrajectory,
    type TrajectoryPath,
} from "./trajectoryOverlay";

const ns = (n: number) => BigInt(n) * BigInt(1_000_000_000);
type P3 = [number, number, number];

function makePath(points: P3[], extra: Partial<TrajectoryPath> = {}): TrajectoryPath {
    return {
        id: "db/asset/odom",
        label: "odom",
        frameId: "odom",
        upAxis: "z",
        xyz: new Float64Array(points.flat()),
        timesNs: new BigInt64Array(points.map((_, i) => ns(1000 + i))),
        breaks: [],
        ...extra,
    };
}

const line = (n: number): P3[] => Array.from({ length: n }, (_, i) => [i, 0, 0] as P3);

beforeEach(() => resetTrajectory());

describe("validateTrajectory", () => {
    it("accepts a plain path", () => {
        expect(validateTrajectory(makePath(line(2)))).toEqual({ ok: true });
    });

    it("refuses no path, an empty path and a path above the point limit", () => {
        expect(validateTrajectory(null).ok).toBe(false);
        expect(validateTrajectory(makePath([])).ok).toBe(false);
        const refused = validateTrajectory(makePath(line(MAX_TRAJECTORY_POINTS + 1)));
        expect(refused.ok).toBe(false);
        expect(refused.ok === false && refused.reason).toContain("5000");
    });

    it("accepts exactly the point limit", () => {
        expect(validateTrajectory(makePath(line(MAX_TRAJECTORY_POINTS))).ok).toBe(true);
    });

    it.each([NaN, Infinity, -Infinity])("refuses a coordinate that is %s", (bad) => {
        expect(
            validateTrajectory(
                makePath([
                    [0, 0, 0],
                    [bad, 0, 0],
                ])
            ).ok
        ).toBe(false);
    });

    it("refuses times that do not ascend, including equal times", () => {
        const path = makePath(line(2));
        path.timesNs[1] = path.timesNs[0];
        expect(validateTrajectory(path).ok).toBe(false);
    });

    it("refuses mismatched lengths and breaks outside the path", () => {
        const path = makePath(line(2));
        expect(validateTrajectory({ ...path, xyz: new Float64Array(5) }).ok).toBe(false);
        expect(validateTrajectory({ ...path, quat: new Float64Array(3) }).ok).toBe(false);
        expect(validateTrajectory({ ...path, breaks: [0] }).ok).toBe(false);
        expect(validateTrajectory({ ...path, breaks: [2] }).ok).toBe(false);
        expect(validateTrajectory({ ...path, breaks: [1] }).ok).toBe(true);
    });
});

describe("the published path", () => {
    const path = makePath(line(2));

    it("is held, announced to subscribers and cleared", () => {
        const seen: number[] = [];
        const stop = subscribeTrajectory(() => seen.push(getTrajectoryVersion()));
        expect(setTrajectory(path)).toEqual({ ok: true });
        expect(getTrajectory()).toBe(path);
        setTrajectory(null);
        expect(getTrajectory()).toBeNull();
        expect(seen).toHaveLength(2);
        stop();
        setTrajectory(path);
        expect(seen).toHaveLength(2);
    });

    it("refuses an invalid path and keeps the old one", () => {
        setTrajectory(path);
        expect(setTrajectory(makePath([[NaN, 0, 0]])).ok).toBe(false);
        expect(getTrajectory()).toBe(path);
    });

    it("replaces the first path with the second: one path at a time", () => {
        setTrajectory(path);
        setTrajectory(makePath([[5, 5, 5]], { id: "other", frameId: "map" }));
        expect(getTrajectory()?.frameId).toBe("map");
    });

    it("keeps the visible switch separate from the path", () => {
        const listener = jest.fn();
        subscribeTrajectory(listener);
        setTrajectoryVisible(false);
        setTrajectoryVisible(false);
        expect(isTrajectoryVisible()).toBe(false);
        expect(listener).toHaveBeenCalledTimes(1);
    });
});

describe("indexAtOrBefore", () => {
    const times = BigInt64Array.from([ns(10), ns(20), ns(30)]);

    it("finds the last point at or before the time", () => {
        expect(indexAtOrBefore(times, ns(10))).toBe(0);
        expect(indexAtOrBefore(times, ns(19))).toBe(0);
        expect(indexAtOrBefore(times, ns(20))).toBe(1);
        expect(indexAtOrBefore(times, ns(29))).toBe(1);
        expect(indexAtOrBefore(times, ns(30))).toBe(2);
    });

    it("is -1 before the first point and the last index after the last", () => {
        expect(indexAtOrBefore(times, ns(9))).toBe(-1);
        expect(indexAtOrBefore(times, ns(10_000))).toBe(2);
        expect(indexAtOrBefore(new BigInt64Array(0), ns(1))).toBe(-1);
    });

    it("is exact above 2^53 nanoseconds", () => {
        const big = BigInt("1766000000000000001");
        const near = BigInt64Array.from([big, big + BigInt(1), big + BigInt(2)]);
        expect(indexAtOrBefore(near, big + BigInt(1))).toBe(1);
        expect(indexAtOrBefore(near, big - BigInt(1))).toBe(-1);
    });
});

describe("toYUp", () => {
    it("maps a Z-up frame to Y-up and keeps a Y-up frame", () => {
        expect(toYUp("z", 1, 2, 3)).toEqual([1, 3, -2]);
        expect(toYUp("y", 1, 2, 3)).toEqual([1, 2, 3]);
    });
});

describe("forwardFromQuaternion", () => {
    it("is +x for the identity", () => {
        expect(forwardFromQuaternion(0, 0, 0, 1)).toEqual([1, 0, 0]);
    });

    it("turns +x to +y for a quarter turn about z", () => {
        const forward = forwardFromQuaternion(0, 0, Math.SQRT1_2, Math.SQRT1_2);
        expect(forward?.[0]).toBeCloseTo(0, 9);
        expect(forward?.[1]).toBeCloseTo(1, 9);
        expect(forward?.[2]).toBeCloseTo(0, 9);
    });

    it("normalizes a quaternion that is off unit length", () => {
        const forward = forwardFromQuaternion(0, 0, 2 * Math.SQRT1_2, 2 * Math.SQRT1_2);
        expect(forward?.[1]).toBeCloseTo(1, 9);
    });

    it("is null for NaN, infinity and a zero quaternion", () => {
        expect(forwardFromQuaternion(NaN, 0, 0, 1)).toBeNull();
        expect(forwardFromQuaternion(0, 0, 0, Infinity)).toBeNull();
        expect(forwardFromQuaternion(0, 0, 0, 0)).toBeNull();
    });
});

describe("summary and length", () => {
    it("sums segments but not across a break", () => {
        const path = makePath(
            [
                [0, 0, 0],
                [3, 4, 0],
                [100, 100, 0],
                [100, 101, 0],
            ],
            { breaks: [2] }
        );
        expect(pathLengthMetres(path)).toBeCloseTo(6, 9);
        expect(trajectorySummary(path)).toBe(
            "odom: 4 points in frame odom, 3.0 s long, 6.0 m, 1 gap in the data."
        );
    });

    it("says when the frame was not recorded", () => {
        expect(trajectorySummary({ ...makePath(line(2)), frameId: "" })).toContain(
            "frame not recorded"
        );
    });
});
