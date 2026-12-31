/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { TRANSFERS_CHANNEL_NAME } from "../common/constants/transfers";
import { MAX_STREAMS } from "./scheduler";

export const CHANNEL_NAME = TRANSFERS_CHANNEL_NAME;
/** All tabs of the browser share this many PUT streams. */
export const GLOBAL_STREAM_CEILING = MAX_STREAMS;
const HEARTBEAT_MS = 2_000;
const PEER_TIMEOUT_MS = 6_000;

interface ChannelLike {
    postMessage(message: unknown): void;
    close(): void;
    onmessage: ((event: { data: any }) => void) | null;
}

interface LockManagerLike {
    request(
        name: string,
        options: { ifAvailable?: boolean; mode?: string },
        callback: (lock: unknown) => Promise<unknown> | unknown
    ): Promise<unknown>;
}

export interface CrossTabOptions {
    tabId?: string;
    channelFactory?: (name: string) => ChannelLike | null;
    locks?: LockManagerLike | null;
    now?: () => number;
    onChange?: () => void;
}

/**
 * Keeps the browser-wide stream ceiling. Every tab announces how many streams it wants over a
 * BroadcastChannel; a tab's share is the ceiling divided by the tabs that are transferring, at least
 * one. A Web Lock per item (held for as long as a tab runs it) keeps two tabs from running one item.
 * Without BroadcastChannel or Web Locks the tab behaves as the only one.
 */
export class CrossTabCoordinator {
    readonly tabId: string;
    private channel: ChannelLike | null;
    private locks: LockManagerLike | null;
    private peers = new Map<string, { wanted: number; seen: number }>();
    private wanted = 0;
    private timer: ReturnType<typeof setInterval> | null = null;
    private now: () => number;
    private releaseByItem = new Map<string, () => void>();
    private onChange?: () => void;

    constructor(options: CrossTabOptions = {}) {
        this.tabId = options.tabId ?? Math.random().toString(36).slice(2);
        this.now = options.now ?? (() => Date.now());
        this.onChange = options.onChange;
        const factory =
            options.channelFactory ??
            ((name: string) =>
                typeof BroadcastChannel !== "undefined"
                    ? (new BroadcastChannel(name) as unknown as ChannelLike)
                    : null);
        this.channel = factory(CHANNEL_NAME);
        this.locks =
            options.locks !== undefined
                ? options.locks
                : typeof navigator !== "undefined" && (navigator as any).locks
                ? ((navigator as any).locks as LockManagerLike)
                : null;
        if (this.channel) {
            this.channel.onmessage = (event) => this.receive(event.data);
        }
    }

    start(): void {
        if (!this.channel || this.timer) return;
        this.announce();
        this.timer = setInterval(() => this.announce(), HEARTBEAT_MS);
    }

    stop(): void {
        if (this.timer) clearInterval(this.timer);
        this.timer = null;
        this.channel?.postMessage({ type: "bye", tabId: this.tabId });
        this.channel?.close();
        this.channel = null;
        this.releaseByItem.forEach((release) => release());
        this.releaseByItem.clear();
    }

    /** Tell the other tabs how many streams this tab wants (0 when idle). */
    setWanted(count: number): void {
        const changed = count !== this.wanted;
        this.wanted = count;
        if (changed) this.announce();
    }

    /** Streams this tab may use now. */
    share(): number {
        const cutoff = this.now() - PEER_TIMEOUT_MS;
        let tabs = this.wanted > 0 ? 1 : 0;
        for (const [id, peer] of this.peers) {
            if (peer.seen < cutoff) this.peers.delete(id);
            else if (peer.wanted > 0) tabs += 1;
        }
        return Math.max(1, Math.floor(GLOBAL_STREAM_CEILING / Math.max(1, tabs)));
    }

    /** Tabs that are transferring, this one included, at least 1. */
    activeTabs(): number {
        const cutoff = this.now() - PEER_TIMEOUT_MS;
        let tabs = this.wanted > 0 ? 1 : 0;
        for (const peer of this.peers.values()) {
            if (peer.seen >= cutoff && peer.wanted > 0) tabs += 1;
        }
        return Math.max(1, tabs);
    }

    /**
     * Take the lock that says this tab runs the item. Resolves true when held, false when another tab
     * holds it. The lock is released with releaseItem or when the tab closes.
     */
    async claimItem(itemId: string): Promise<boolean> {
        if (!this.locks) return true;
        if (this.releaseByItem.has(itemId)) return true;
        return new Promise<boolean>((resolve) => {
            let settled = false;
            void this.locks!.request(
                `vams-transfer-item-${itemId}`,
                { ifAvailable: true },
                (lock) => {
                    if (!lock) {
                        settled = true;
                        resolve(false);
                        return undefined;
                    }
                    return new Promise<void>((release) => {
                        this.releaseByItem.set(itemId, release);
                        settled = true;
                        resolve(true);
                    });
                }
            ).catch(() => {
                if (!settled) resolve(true);
            });
        });
    }

    releaseItem(itemId: string): void {
        const release = this.releaseByItem.get(itemId);
        if (release) {
            this.releaseByItem.delete(itemId);
            release();
        }
    }

    private announce(): void {
        this.channel?.postMessage({ type: "wanted", tabId: this.tabId, wanted: this.wanted });
    }

    private receive(data: any): void {
        if (!data || data.tabId === this.tabId) return;
        if (data.type === "bye") {
            this.peers.delete(data.tabId);
        } else if (data.type === "wanted" && typeof data.wanted === "number") {
            const known = this.peers.has(data.tabId);
            this.peers.set(data.tabId, { wanted: data.wanted, seen: this.now() });
            if (!known && this.wanted > 0) this.announce();
        } else {
            return;
        }
        this.onChange?.();
    }
}
