/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Switching between the File Metadata and File Attributes tabs starts a new read each time. The rows
 * on screen are always the newest read's, whatever order the answers arrive in.
 */

import { act, renderHook, waitFor } from "@testing-library/react";
import { useMetadataFetch } from "./useMetadataFetch";
import { fetchMetadata } from "../../../services/MetadataService";

jest.mock("../../../services/MetadataService", () => ({ fetchMetadata: jest.fn() }));
jest.mock("../../../context/ArchivedAssetContext", () => ({ useAssetArchived: () => false }));

const mockFetch = fetchMetadata as jest.Mock;

const deferred = () => {
    let resolve!: (value: any) => void;
    const promise = new Promise<any>((r) => {
        resolve = r;
    });
    return { promise, resolve };
};

const answer = (key: string) => ({ metadata: [{ metadataKey: key }] });

describe("useMetadataFetch ordering", () => {
    beforeEach(() => jest.clearAllMocks());

    it("keeps the newest read's rows when an older read answers last", async () => {
        const slowAttributes = deferred();
        mockFetch.mockImplementation(
            (_entity: string, _id: string, _db: string, _path: string, type: string) =>
                type === "attribute" ? slowAttributes.promise : Promise.resolve(answer("m-row"))
        );

        const { result, rerender } = renderHook(
            ({ fileType }: { fileType: "metadata" | "attribute" }) =>
                useMetadataFetch("file", "a1", "db1", "/x.glb", fileType, "online"),
            { initialProps: { fileType: "attribute" as "metadata" | "attribute" } }
        );

        // The attribute read is still on its way when the user switches to the metadata tab.
        rerender({ fileType: "metadata" });
        await waitFor(() => expect(result.current.data).toEqual([{ metadataKey: "m-row" }]));

        // The older attribute answer now arrives; it must not replace the metadata rows.
        await act(async () => {
            slowAttributes.resolve(answer("attribute-row"));
            await Promise.resolve();
        });
        expect(result.current.data).toEqual([{ metadataKey: "m-row" }]);
        expect(result.current.loading).toBe(false);
    });

    it("clears the previous target's rows while the new one loads", async () => {
        const second = deferred();
        mockFetch
            .mockResolvedValueOnce(answer("first"))
            .mockResolvedValueOnce(answer("other-count"))
            .mockImplementationOnce(() => second.promise)
            .mockResolvedValue(answer("other-count"));
        const { result, rerender } = renderHook(
            ({ fileType }: { fileType: "metadata" | "attribute" }) =>
                useMetadataFetch("file", "a1", "db1", "/x.glb", fileType, "online"),
            { initialProps: { fileType: "metadata" as "metadata" | "attribute" } }
        );
        await waitFor(() => expect(result.current.data).toEqual([{ metadataKey: "first" }]));
        rerender({ fileType: "attribute" });
        expect(result.current.data).toEqual([]);
        await act(async () => {
            second.resolve(answer("second"));
            await Promise.resolve();
        });
        await waitFor(() => expect(result.current.data).toEqual([{ metadataKey: "second" }]));
    });
});
