/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Walking through a splat with the keyboard. The camera and the point it turns around move together,
 * level with the floor, so a scene of several rooms can be crossed without leaving the orbit controls.
 */

export type Vec3 = [number, number, number];

/** What each key adds to the step: right, up, ahead. */
const WALK_KEYS: Record<string, Vec3> = {
    KeyW: [0, 0, 1],
    ArrowUp: [0, 0, 1],
    KeyS: [0, 0, -1],
    ArrowDown: [0, 0, -1],
    KeyD: [1, 0, 0],
    ArrowRight: [1, 0, 0],
    KeyA: [-1, 0, 0],
    ArrowLeft: [-1, 0, 0],
    KeyE: [0, 1, 0],
    KeyQ: [0, -1, 0],
};

/** Walking pace: this many orbit distances per second. */
export const WALK_DISTANCES_PER_SECOND = 0.5;

/**
 * Slowest pace, in opening distances per second. Zooming in brings the orbit distance close to zero, and
 * the pace would vanish with it.
 */
export const WALK_MIN_OPENING_DISTANCES_PER_SECOND = 0.05;

/** How much faster Shift walks. */
export const WALK_FAST = 2.5;

/** Longest step of one frame, in seconds, so that a stalled tab does not jump through a wall. */
export const WALK_MAX_FRAME_SECONDS = 0.1;

/** True for a key (`KeyboardEvent.code`) that walks. Codes name positions, so WASD works on every layout. */
export function isWalkKey(code: string): boolean {
    return Object.prototype.hasOwnProperty.call(WALK_KEYS, code);
}

/**
 * The direction the pressed keys walk in, as a unit vector in the world, or `null` when they cancel out.
 * `yaw` is the orbit yaw: the camera stands at `target + distance * (sin(yaw), ·, cos(yaw))`, so ahead is
 * the opposite horizontal direction. The pitch plays no part: looking down does not walk into the floor.
 */
export function walkDirection(pressed: Iterable<string>, yaw: number): Vec3 | null {
    let right = 0;
    let up = 0;
    let ahead = 0;
    // Two keys of one direction (W and the up arrow) count once
    const steps = new Set(
        Array.from(pressed)
            .filter(isWalkKey)
            .map((code) => WALK_KEYS[code])
    );
    const seen = new Set<string>();
    steps.forEach((step) => {
        const id = step.join();
        if (seen.has(id)) return;
        seen.add(id);
        right += step[0];
        up += step[1];
        ahead += step[2];
    });
    const length = Math.hypot(right, up, ahead);
    if (length === 0) return null;
    const sin = Math.sin(yaw);
    const cos = Math.cos(yaw);
    return [
        (right * cos - ahead * sin) / length,
        up / length,
        (-right * sin - ahead * cos) / length,
    ];
}

/**
 * Walking speed in scene units per second. A splat file states no scale, so the speed follows the orbit
 * distance, as panning does. `openingDistance` is the distance the viewer framed the splat from.
 */
export function walkSpeed(distance: number, openingDistance: number, fast = false): number {
    const pace = Math.max(
        distance * WALK_DISTANCES_PER_SECOND,
        openingDistance * WALK_MIN_OPENING_DISTANCES_PER_SECOND
    );
    return fast ? pace * WALK_FAST : pace;
}
