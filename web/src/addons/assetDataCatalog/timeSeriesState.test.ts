/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { clearPresignedUrlCache } from "../../visualizerPlugin/core/presignedUrlCache";
import {
    MAX_LINK_CHARS,
    SAVED_VIEWS_LIMIT,
    SAVED_VIEWS_STORAGE_KEY,
    decodeState,
    deleteView,
    encodeState,
    linkWithState,
    readSavedViews,
    sanitizeState,
    saveView,
    stateFromHash,
    type TimeSeriesViewState,
} from "./timeSeriesState";

const state: TimeSeriesViewState = {
    v: 1,
    table: "imu",
    time: "log_time_ns",
    values: ["ax", "ay"],
    group: "asset_id",
    band: true,
    range: "24h",
    bucket: "auto",
    window: { from: 1_760_000_000_000, to: 1_760_086_400_000 },
};

beforeEach(() => window.localStorage.clear());

describe("sanitizeState", () => {
    test("a good state comes back as it was", () => {
        expect(sanitizeState(state)).toEqual(state);
    });

    test.each([
        ["not an object", "x"],
        ["wrong version", { ...state, v: 2 }],
        ["a table that is not a logical name", { ...state, table: "Imu; DROP" }],
        ["a time column with a quote", { ...state, time: 'a"b' }],
        ["no value columns", { ...state, values: [] }],
        ["value columns that are not names", { ...state, values: ["A b", 4, null] }],
        ["a group that is not a name", { ...state, group: "x y" }],
    ])("refuses %s", (_, input) => {
        expect(sanitizeState(input)).toBeUndefined();
    });

    test("trims values to four and repairs range and bucket to defaults", () => {
        const out = sanitizeState({
            ...state,
            values: ["a", "b", "c", "d", "e", "a"],
            range: "forever",
            bucket: "123",
        })!;
        expect(out.values).toEqual(["a", "b", "c", "d"]);
        expect(out.range).toBe("24h");
        expect(out.bucket).toBe("auto");
    });

    test("the All the data range survives a round trip", () => {
        expect(sanitizeState({ ...state, range: "data" })!.range).toBe("data");
    });

    test("keeps a known time unit and drops any other", () => {
        expect(sanitizeState({ ...state, timeUnit: "ms" })!.timeUnit).toBe("ms");
        expect(sanitizeState({ ...state, timeUnit: "fortnights" })!.timeUnit).toBeUndefined();
    });

    test("drops a window that is reversed, too wide, too small or not a number", () => {
        for (const window of [
            { from: 2_000_000_000_000, to: 1_900_000_000_000 },
            { from: 1_700_000_000_000, to: 1_700_000_000_000 + 500 * 86_400_000 },
            { from: 1_700_000_000_000, to: 1_700_000_000_100 },
            { from: "a", to: "b" },
            { from: Number.NaN, to: 5 },
            { from: 5, to: 10 },
        ]) {
            expect(sanitizeState({ ...state, window })!.window).toBeUndefined();
        }
    });
});

describe("deep link", () => {
    test("encodes to URL-safe text and decodes back", () => {
        const text = encodeState(state);
        expect(text).toMatch(/^[A-Za-z0-9_-]+$/);
        expect(decodeState(text)).toEqual(state);
    });

    test("anything hostile decodes to nothing", () => {
        expect(decodeState(undefined)).toBeUndefined();
        expect(decodeState("%%%not base64")).toBeUndefined();
        expect(decodeState(encodeState(state) + "A".repeat(MAX_LINK_CHARS))).toBeUndefined();
        expect(decodeState(btoa("<script>alert(1)</script>"))).toBeUndefined();
        expect(decodeState(btoa(JSON.stringify({ v: 1, table: "t" })))).toBeUndefined();
    });

    test("a link keeps the other address parameters and a read gets the state back", () => {
        const href = "https://app.example/#/databases/db1/assets/a1?tab=assetDataCatalog";
        const link = linkWithState(href, state);
        expect(link.startsWith("https://app.example/#/databases/db1/assets/a1?")).toBe(true);
        expect(link).toContain("tab=assetDataCatalog");
        const hash = link.slice(link.indexOf("#"));
        expect(stateFromHash(hash)).toEqual(state);
        expect(stateFromHash("#/databases/db1/data-catalog")).toBeUndefined();
        // A second link replaces the first one's parameter.
        const again = linkWithState(link, { ...state, table: "gps" });
        expect(again.match(/ts=/g)).toHaveLength(1);
        expect(stateFromHash(again.slice(again.indexOf("#")))!.table).toBe("gps");
    });

    test("the link holds names and numbers only, no permission or data", () => {
        const json = JSON.stringify(sanitizeState({ ...state, role: "admin", rows: [1, 2, 3] }));
        expect(json).not.toContain("admin");
        expect(json).not.toContain("rows");
    });
});

describe("saved views", () => {
    const base = { databaseId: "db1", assetId: undefined, state };

    test("save, read back after a reload, and the window is not kept", () => {
        const result = saveView("u1", { ...base, name: " Daily IMU " });
        expect(result.ok).toBe(true);
        const views = readSavedViews("u1");
        expect(views).toHaveLength(1);
        expect(views[0].name).toBe("Daily IMU");
        expect(views[0].state.window).toBeUndefined();
        expect(views[0].state.values).toEqual(["ax", "ay"]);
    });

    test("views belong to the signed-in user and need a name", () => {
        saveView("u1", { ...base, name: "mine" });
        expect(readSavedViews("u2")).toEqual([]);
        expect(readSavedViews(undefined)).toEqual([]);
        expect(saveView("u1", { ...base, name: "  " }).ok).toBe(false);
        expect(saveView(undefined, { ...base, name: "x" }).ok).toBe(false);
    });

    test("the same name in the same scope replaces the older view; the list is capped", () => {
        saveView("u1", { ...base, name: "one" });
        saveView("u1", { ...base, name: "one", state: { ...state, band: false } });
        expect(readSavedViews("u1")).toHaveLength(1);
        expect(readSavedViews("u1")[0].state.band).toBe(false);
        for (let i = 0; i < SAVED_VIEWS_LIMIT + 5; i++) saveView("u1", { ...base, name: `v${i}` });
        expect(readSavedViews("u1")).toHaveLength(SAVED_VIEWS_LIMIT);
    });

    test("delete removes one view", () => {
        saveView("u1", { ...base, name: "a" });
        saveView("u1", { ...base, name: "b" });
        const [first] = readSavedViews("u1");
        expect(deleteView("u1", first.id).map((v) => v.name)).toEqual(["a"]);
    });

    test("storage that anything could have written is read safely", () => {
        const key = `${SAVED_VIEWS_STORAGE_KEY}.u1`;
        window.localStorage.setItem(key, "{not json");
        expect(readSavedViews("u1")).toEqual([]);
        window.localStorage.setItem(
            key,
            JSON.stringify([
                null,
                { id: 1, name: "bad id", databaseId: "d", state },
                { id: "x", name: "bad state", databaseId: "d", state: { v: 9 } },
                { id: "ok", name: "n".repeat(500), databaseId: "d", state },
            ])
        );
        const views = readSavedViews("u1");
        expect(views).toHaveLength(1);
        expect(views[0].name).toHaveLength(60);
    });

    test("a full or disabled store reports it instead of throwing", () => {
        const spy = jest.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
            throw new Error("quota");
        });
        const result = saveView("u1", { ...base, name: "x" });
        spy.mockRestore();
        expect(result.ok).toBe(false);
        expect(result.reason).toMatch(/would not store/);
    });

    test("sign-out clears every user's saved views", () => {
        saveView("u1", { ...base, name: "a" });
        saveView("u2", { ...base, name: "b" });
        window.localStorage.setItem("unrelated", "keep");
        clearPresignedUrlCache();
        expect(readSavedViews("u1")).toEqual([]);
        expect(readSavedViews("u2")).toEqual([]);
        expect(window.localStorage.getItem("unrelated")).toBe("keep");
    });
});
