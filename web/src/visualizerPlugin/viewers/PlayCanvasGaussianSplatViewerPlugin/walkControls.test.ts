/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { WALK_FAST, isWalkKey, walkDirection, walkSpeed } from "./walkControls";

const HALF = Math.SQRT1_2;

const expectVector = (actual: number[] | null, expected: number[]) => {
    expect(actual).not.toBeNull();
    expected.forEach((value, axis) => expect(actual?.[axis]).toBeCloseTo(value, 6));
};

describe("walkDirection", () => {
    // With yaw 0 the camera stands on +Z of its target and looks along -Z; +X is on its right
    it.each([
        ["KeyW", [0, 0, -1]],
        ["ArrowUp", [0, 0, -1]],
        ["KeyS", [0, 0, 1]],
        ["ArrowDown", [0, 0, 1]],
        ["KeyD", [1, 0, 0]],
        ["ArrowRight", [1, 0, 0]],
        ["KeyA", [-1, 0, 0]],
        ["ArrowLeft", [-1, 0, 0]],
        ["KeyE", [0, 1, 0]],
        ["KeyQ", [0, -1, 0]],
    ])("walks %s along %j at yaw 0", (code, expected) => {
        expectVector(walkDirection([code], 0), expected);
    });

    it("turns with the camera", () => {
        // Yaw 90 degrees: the camera stands on +X, looks along -X and has -Z on its right
        expectVector(walkDirection(["KeyW"], Math.PI / 2), [-1, 0, 0]);
        expectVector(walkDirection(["KeyD"], Math.PI / 2), [0, 0, -1]);
    });

    it("walks diagonally at the same pace", () => {
        expectVector(walkDirection(["KeyW", "KeyD"], 0), [HALF, 0, -HALF]);
    });

    it("counts two keys of one direction once", () => {
        expectVector(walkDirection(["KeyW", "ArrowUp", "KeyD"], 0), [HALF, 0, -HALF]);
    });

    it("stands still for opposite keys, other keys and no key", () => {
        expect(walkDirection(["KeyW", "KeyS"], 1)).toBeNull();
        expect(walkDirection(["KeyF"], 1)).toBeNull();
        expect(walkDirection([], 1)).toBeNull();
    });
});

describe("walkSpeed", () => {
    it("follows the orbit distance", () => {
        expect(walkSpeed(4, 4)).toBeCloseTo(2);
        expect(walkSpeed(2, 4)).toBeCloseTo(1);
    });

    it("keeps a pace when zoomed in close", () => {
        expect(walkSpeed(0.1, 4)).toBeCloseTo(0.2);
        expect(walkSpeed(0, 4)).toBeCloseTo(0.2);
    });

    it("is faster with Shift", () => {
        expect(walkSpeed(4, 4, true)).toBeCloseTo(WALK_FAST * walkSpeed(4, 4));
    });
});

describe("isWalkKey", () => {
    it("knows only the walking keys", () => {
        expect(isWalkKey("KeyW")).toBe(true);
        expect(isWalkKey("KeyF")).toBe(false);
        expect(isWalkKey("toString")).toBe(false);
    });
});
