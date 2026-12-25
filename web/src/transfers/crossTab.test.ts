/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { CrossTabCoordinator, GLOBAL_STREAM_CEILING } from "./crossTab";

/** Channels that deliver to every other channel of the same name, as BroadcastChannel does. */
function hub() {
    const channels: any[] = [];
    return () => {
        const channel: any = {
            onmessage: null,
            postMessage: (data: any) =>
                channels.filter((c) => c !== channel).forEach((c) => c.onmessage?.({ data })),
            close: () => channels.splice(channels.indexOf(channel), 1),
        };
        channels.push(channel);
        return channel;
    };
}

function fakeLocks() {
    const held = new Set<string>();
    return {
        request: async (name: string, _o: any, cb: (lock: unknown) => any) => {
            if (held.has(name)) return cb(null);
            held.add(name);
            try {
                return await cb({ name });
            } finally {
                held.delete(name);
            }
        },
    };
}

describe("CrossTabCoordinator", () => {
    it("gives a lone tab the whole ceiling", () => {
        const tab = new CrossTabCoordinator({ channelFactory: hub(), locks: null });
        tab.setWanted(6);
        expect(tab.share()).toBe(GLOBAL_STREAM_CEILING);
        tab.stop();
    });

    it("splits the ceiling between tabs that are transferring", () => {
        const factory = hub();
        const a = new CrossTabCoordinator({ tabId: "a", channelFactory: factory, locks: null });
        const b = new CrossTabCoordinator({ tabId: "b", channelFactory: factory, locks: null });
        a.setWanted(6);
        b.setWanted(6);
        expect(a.share()).toBe(GLOBAL_STREAM_CEILING / 2);
        expect(b.share()).toBe(GLOBAL_STREAM_CEILING / 2);
        b.setWanted(0);
        expect(a.share()).toBe(GLOBAL_STREAM_CEILING);
    });

    it("forgets a tab that closed or went quiet", () => {
        let now = 0;
        const factory = hub();
        const a = new CrossTabCoordinator({
            tabId: "a",
            channelFactory: factory,
            locks: null,
            now: () => now,
        });
        const b = new CrossTabCoordinator({
            tabId: "b",
            channelFactory: factory,
            locks: null,
            now: () => now,
        });
        a.setWanted(4);
        b.setWanted(4);
        expect(a.share()).toBe(4);
        now = 10_000; // b stopped announcing
        expect(a.share()).toBe(GLOBAL_STREAM_CEILING);
        b.stop();
    });

    it("lets one tab run an item at a time", async () => {
        const locks = fakeLocks();
        const a = new CrossTabCoordinator({ channelFactory: () => null, locks });
        const b = new CrossTabCoordinator({ channelFactory: () => null, locks });
        expect(await a.claimItem("item")).toBe(true);
        expect(await b.claimItem("item")).toBe(false);
        a.releaseItem("item");
        await Promise.resolve();
        expect(await b.claimItem("item")).toBe(true);
    });

    it("runs as the only tab without BroadcastChannel or Web Locks", async () => {
        const tab = new CrossTabCoordinator({ channelFactory: () => null, locks: null });
        expect(await tab.claimItem("x")).toBe(true);
        expect(tab.share()).toBe(GLOBAL_STREAM_CEILING);
    });
});
