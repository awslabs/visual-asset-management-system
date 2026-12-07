/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Databases page reads a database's metadata for its map thumbnail only once the row is on
 * screen, never more than four reads at a time, and each database once per visit (#1279).
 */

import React from "react";
import { act, render } from "@testing-library/react";
import DatabaseMapThumbnail from "./DatabaseMapThumbnail";
import {
    MAX_DATABASE_METADATA_IN_FLIGHT,
    clearDatabaseMetadataCache,
    fetchDatabaseMetadataOnce,
} from "./databaseMetadataRequests";
import { fetchMetadata } from "../../../services/MetadataService";

jest.mock("../../../services/MetadataService", () => ({ fetchMetadata: jest.fn() }));
jest.mock("./MapThumbnail", () => ({ __esModule: true, default: () => null }));

const mockFetch = fetchMetadata as jest.Mock;

type Observer = { callback: IntersectionObserverCallback; target?: Element };
let observers: Observer[] = [];

beforeEach(() => {
    jest.clearAllMocks();
    clearDatabaseMetadataCache();
    observers = [];
    (global as any).IntersectionObserver = class {
        entry: Observer;
        constructor(callback: IntersectionObserverCallback) {
            this.entry = { callback };
            observers.push(this.entry);
        }
        observe(target: Element) {
            this.entry.target = target;
        }
        disconnect() {}
        unobserve() {}
    };
});

afterEach(() => {
    delete (global as any).IntersectionObserver;
});

const show = async (index: number) => {
    await act(async () => {
        observers[index].callback(
            [{ isIntersecting: true, target: observers[index].target } as any],
            {} as any
        );
    });
    // The read starts a microtask later, once the request limiter lets it through.
    await act(async () => {
        await Promise.resolve();
        await Promise.resolve();
    });
};

describe("DatabaseMapThumbnail requests", () => {
    it("reads nothing until the row is on screen", async () => {
        mockFetch.mockResolvedValue({ metadata: [] });
        render(<DatabaseMapThumbnail databaseId="d1" mapStyleUrl="x" />);
        expect(mockFetch).not.toHaveBeenCalled();
        await show(0);
        expect(mockFetch).toHaveBeenCalledWith("database", "d1");
    });

    it("asks only for the rows that came into view", async () => {
        mockFetch.mockResolvedValue({ metadata: [] });
        for (let i = 0; i < 10; i++) {
            render(<DatabaseMapThumbnail databaseId={`d${i}`} mapStyleUrl="x" />);
        }
        await show(2);
        await show(7);
        expect(mockFetch.mock.calls.map((call) => call[1]).sort()).toEqual(["d2", "d7"]);
    });
});

describe("fetchDatabaseMetadataOnce", () => {
    it("runs at most four reads at once and starts the next as one finishes", async () => {
        const resolvers: Array<(value: unknown) => void> = [];
        mockFetch.mockImplementation(() => new Promise((resolve) => resolvers.push(resolve)));
        for (let i = 0; i < 7; i++) fetchDatabaseMetadataOnce(`d${i}`);
        await act(async () => {
            await Promise.resolve();
        });
        expect(mockFetch).toHaveBeenCalledTimes(MAX_DATABASE_METADATA_IN_FLIGHT);

        await act(async () => {
            resolvers[0]({ metadata: [] });
            await Promise.resolve();
            await Promise.resolve();
        });
        expect(mockFetch).toHaveBeenCalledTimes(MAX_DATABASE_METADATA_IN_FLIGHT + 1);

        // Let every read finish so the shared limiter is free for the next test.
        for (let round = 0; round < 10; round++) {
            await act(async () => {
                resolvers.forEach((resolve) => resolve({ metadata: [] }));
                await Promise.resolve();
                await Promise.resolve();
            });
        }
    });

    it("answers a database already read from the cache", async () => {
        mockFetch.mockResolvedValue({ metadata: [] });
        await fetchDatabaseMetadataOnce("d1");
        await fetchDatabaseMetadataOnce("d1");
        expect(mockFetch).toHaveBeenCalledTimes(1);
    });

    it("asks again after a failed read", async () => {
        mockFetch.mockRejectedValueOnce(new Error("boom")).mockResolvedValue({ metadata: [] });
        await expect(fetchDatabaseMetadataOnce("d1")).rejects.toThrow("boom");
        await fetchDatabaseMetadataOnce("d1");
        expect(mockFetch).toHaveBeenCalledTimes(2);
    });
});
