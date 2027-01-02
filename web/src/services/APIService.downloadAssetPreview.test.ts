/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * An asset preview download names no file: the API serves the preview the asset record stores, so
 * `downloadAsset` never sends a `key` with `downloadType: "assetPreview"`, whatever a caller passes.
 * The stored preview key of an asset whose id holds two dots in a row ("previews/..model/p.png") was
 * refused by the API's key validator, which left that asset's page with a raw error (#2210). A file
 * download still sends the key it is given.
 */

jest.mock("../utils/sessionManager", () => ({
    ensureValidSession: jest.fn(),
    logoutExpired: jest.fn(),
}));
jest.mock("../utils/authTokenUtils", () => ({
    getDualAuthorizationHeader: jest.fn(() => Promise.resolve("Bearer test")),
}));

import { downloadAsset } from "./APIService";

const okResponse = (body: any): Response => {
    const json = async () => ({ ...body });
    return {
        ok: true,
        status: 200,
        statusText: "OK",
        headers: { get: () => "application/json" },
        json,
        text: async () => JSON.stringify(body),
        clone: () => ({ json }),
        arrayBuffer: async () => new ArrayBuffer(0),
    } as unknown as Response;
};

const sentBody = () => {
    const init = (global.fetch as jest.Mock).mock.calls[0][1];
    return JSON.parse(init.body);
};

describe("downloadAsset request body", () => {
    const originalFetch = global.fetch;

    beforeEach(() => {
        localStorage.setItem("api_path", "https://api.example.test/");
        global.fetch = jest.fn(() =>
            Promise.resolve(okResponse({ downloadUrl: "https://signed.example/p.png" }))
        ) as any;
        jest.spyOn(console, "log").mockImplementation(() => undefined);
    });
    afterEach(() => {
        global.fetch = originalFetch;
        jest.restoreAllMocks();
    });

    it("sends no key for an asset preview, even when a caller passes the stored preview key", async () => {
        const result = await downloadAsset({
            downloadContext: "standard",
            databaseId: "db1",
            assetId: "..model",
            key: "previews/..model/preview.png",
            downloadType: "assetPreview",
        });

        expect(result).toEqual([true, "https://signed.example/p.png"]);
        expect(sentBody()).toStrictEqual({ downloadType: "assetPreview" });
    });

    it("sends the key it is given for a file", async () => {
        await downloadAsset({
            downloadContext: "standard",
            databaseId: "db1",
            assetId: "..model",
            key: "/scene.glb",
            versionId: "v1",
            downloadType: "assetFile",
        });

        expect(sentBody()).toStrictEqual({
            downloadType: "assetFile",
            key: "/scene.glb",
            versionId: "v1",
        });
    });
});
