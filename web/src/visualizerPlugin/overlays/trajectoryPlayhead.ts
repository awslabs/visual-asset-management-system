/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The one file that connects the trajectory overlay to a time cursor.
 *
 * Two sources, in this order: the shared playhead of a page that hosts several panes (the playhead
 * contract of #3274, a clock keyed on epoch nanoseconds), and the overlay's own cursor, which the
 * Trajectory control's slider sets. While a shared playhead is registered and has a time, it wins.
 * Without one the overlay still follows its own cursor.
 *
 * The shared contract is coded against the shape its issue gives (current time in epoch
 * nanoseconds, subscribe); when the contract module lands, `SharedPlayhead` is the only thing to
 * map and `setSharedPlayhead` the only call to add, from the page that hosts the panes. Nothing
 * here touches the network or derives a permission.
 */

/** What the overlay needs from a shared playhead. */
export interface SharedPlayhead {
    /** The playhead in nanoseconds since the epoch (a decimal string is exact), or null when unset. */
    getTimeNs(): bigint | string | null;
    /** Calls `listener` after every change of time; returns the unsubscribe function. */
    subscribe(listener: () => void): () => void;
}

type Listener = () => void;

let shared: SharedPlayhead | null = null;
let unsubscribeShared: (() => void) | null = null;
let local: bigint | null = null;
const listeners = new Set<Listener>();

const notify = () => {
    for (const listener of Array.from(listeners)) listener();
};

const readShared = (): bigint | null => {
    if (!shared) return null;
    let value: bigint | string | null;
    try {
        value = shared.getTimeNs();
    } catch {
        return null;
    }
    if (typeof value === "bigint") return value;
    if (typeof value === "string" && /^-?\d{1,20}$/.test(value)) return BigInt(value);
    return null;
};

/** Registers (or with null removes) the page's shared playhead. */
export function setSharedPlayhead(playhead: SharedPlayhead | null): void {
    unsubscribeShared?.();
    unsubscribeShared = null;
    shared = playhead;
    if (playhead) unsubscribeShared = playhead.subscribe(notify);
    notify();
}

/** Sets the overlay's own cursor (nanoseconds since the epoch), or clears it with null. */
export function setLocalCursorNs(timeNs: bigint | null): void {
    if (local === timeNs) return;
    local = timeNs;
    notify();
}

/** The time the overlay follows now, or null when nothing sets one. */
export function getCursorNs(): bigint | null {
    return readShared() ?? local;
}

export function subscribeCursor(listener: Listener): () => void {
    listeners.add(listener);
    return () => {
        listeners.delete(listener);
    };
}

/** True while a shared playhead is registered and has a time (the local slider is then inert). */
export const followsSharedPlayhead = (): boolean => readShared() !== null;

/** For tests and sign-out. */
export function resetPlayhead(): void {
    unsubscribeShared?.();
    unsubscribeShared = null;
    shared = null;
    local = null;
    notify();
}
