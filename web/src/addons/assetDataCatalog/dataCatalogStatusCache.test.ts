/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { fetchAllowedApiRoutes } from "../../services/APIService";
import { __resetCache } from "../../features/orchestration/permissions/useAllowedRoutes";
import { getAssetDataCatalogStatus } from "./api/assetDataCatalogAPIService";
import * as constants from "./constants";
import {
    clearDataCatalogStatusCache,
    getCachedAssetStatus,
    isDataCatalogApiRouteListed,
    isDataCatalogTabVisible,
} from "./dataCatalogStatusCache";

jest.mock("../../services/APIService", () => ({ fetchAllowedApiRoutes: jest.fn() }));
jest.mock("./api/assetDataCatalogAPIService", () => ({ getAssetDataCatalogStatus: jest.fn() }));

const mockListing = fetchAllowedApiRoutes as jest.Mock;
const mockStatus = getAssetDataCatalogStatus as jest.Mock;
const STATUS_PATH = constants.DATA_CATALOG_API_ROUTES.assetStatus;
const ctx = { databaseId: "db1", assetId: "a1" };
const body = (capabilityEnabled: boolean) => ({
    databaseId: "db1",
    assetId: "a1",
    capabilityEnabled,
    catalogStatus: "ready",
    tables: [],
});
const listing = (methods = ["GET"], path: string = STATUS_PATH) => [
    true,
    { routes: [{ path, methods }], userId: "u" },
];

beforeEach(() => {
    jest.clearAllMocks();
    jest.spyOn(console, "log").mockImplementation(() => undefined);
    clearDataCatalogStatusCache();
    __resetCache();
    jest.spyOn(constants, "isAssetDataCatalogFeatureEnabled").mockReturnValue(true);
    mockListing.mockResolvedValue(listing());
    mockStatus.mockResolvedValue([true, body(true)]);
});

describe("isDataCatalogTabVisible", () => {
    test("false without a request when the switch is off", async () => {
        jest.spyOn(constants, "isAssetDataCatalogFeatureEnabled").mockReturnValue(false);
        expect(await isDataCatalogTabVisible(ctx)).toBe(false);
        expect(mockListing).not.toHaveBeenCalled();
        expect(mockStatus).not.toHaveBeenCalled();
    });

    test("true for a 200 with the capability, and the body is cached", async () => {
        expect(await isDataCatalogTabVisible(ctx)).toBe(true);
        expect(mockStatus).toHaveBeenCalledTimes(1);
        expect(getCachedAssetStatus("db1", "a1")?.catalogStatus).toBe("ready");
    });

    test.each([
        ["capability off", [true, body(false)]],
        ["403", [false, { status: 403, message: "x", blocked: false }]],
        ["500", [false, { status: 500, message: "x", blocked: false }]],
        [
            "quarantine refusal",
            [false, { status: 400, message: "Asset is quarantined", blocked: false }],
        ],
    ])("false for %s", async (_name, answer) => {
        mockStatus.mockResolvedValue(answer);
        expect(await isDataCatalogTabVisible(ctx)).toBe(false);
    });

    test("false for a rejected call", async () => {
        mockStatus.mockRejectedValue(new Error("boom"));
        expect(await isDataCatalogTabVisible(ctx)).toBe(false);
    });

    test("a role without the status route sends no A1 request", async () => {
        mockListing.mockResolvedValue(listing(["GET"], "/database/{databaseId}"));
        expect(await isDataCatalogTabVisible(ctx)).toBe(false);
        expect(mockStatus).not.toHaveBeenCalled();
    });

    test("a listed route with another method does not count", async () => {
        mockListing.mockResolvedValue(listing(["POST"]));
        expect(await isDataCatalogTabVisible(ctx)).toBe(false);
        expect(mockStatus).not.toHaveBeenCalled();
    });

    test("a listing that cannot be read falls through to A1", async () => {
        mockListing.mockResolvedValue([false, "Service unavailable", 503]);
        expect(await isDataCatalogTabVisible(ctx)).toBe(true);
        expect(mockStatus).toHaveBeenCalledTimes(1);
    });

    test("the listing is read once per session", async () => {
        await isDataCatalogTabVisible(ctx);
        await isDataCatalogTabVisible({ databaseId: "db1", assetId: "a2" });
        expect(mockListing).toHaveBeenCalledTimes(1);
        __resetCache();
        await isDataCatalogTabVisible(ctx);
        expect(mockListing).toHaveBeenCalledTimes(2);
    });
});

describe("isDataCatalogApiRouteListed", () => {
    test("true, false and undefined", async () => {
        expect(await isDataCatalogApiRouteListed("GET", STATUS_PATH)).toBe(true);
        __resetCache();
        mockListing.mockResolvedValue(listing(["POST"]));
        expect(await isDataCatalogApiRouteListed("GET", STATUS_PATH)).toBe(false);
        __resetCache();
        mockListing.mockResolvedValue([false, "Service unavailable", 503]);
        expect(await isDataCatalogApiRouteListed("GET", STATUS_PATH)).toBeUndefined();
    });
});
