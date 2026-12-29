/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The database form's bucket picker (#1735): with buckets added at run time a deployment can list up to
 * 250 more, so the picker lists them in the Bucket Management page's order (the VAMS default first, then by
 * bucket name and prefix) and can be searched. The rows are the API's answer; the order and the search only
 * change what the picker shows.
 */

import React from "react";
import { render, waitFor } from "@testing-library/react";
import createWrapper from "@cloudscape-design/components/test-utils/dom";
import CreateDatabase, { sortBucketOptions } from "./CreateDatabase";

jest.mock("../../services/APIService", () => ({
    createDatabase: jest.fn(),
    updateDatabase: jest.fn(),
    fetchBuckets: jest.fn(),
}));

jest.mock("../../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: () => ({
        loading: false,
        failed: false,
        retry: jest.fn(),
        can: (method: string, path: string) => method === "GET" && path === "/buckets",
    }),
}));

const { fetchBuckets } = jest.requireMock("../../services/APIService");

// In the order the API answered them (a table scan has no order).
const ROWS = [
    { bucketId: "b-dis", bucketName: "site-e2", baseAssetsPrefix: "dis/", source: "runtime" },
    { bucketId: "b-default", bucketName: "vams-assets", baseAssetsPrefix: "/", isDefault: true },
    { bucketId: "b-a1", bucketName: "site-e2", baseAssetsPrefix: "a1/", source: "runtime" },
    { bucketId: "b-root", bucketName: "site-e2", baseAssetsPrefix: "/", source: "static" },
    { bucketId: "b-arch", bucketName: "archive", baseAssetsPrefix: "x/", source: "static" },
];

const openPicker = async () => {
    fetchBuckets.mockResolvedValue({ Items: ROWS });
    render(<CreateDatabase open={true} setOpen={jest.fn()} setReload={jest.fn()} />);
    await waitFor(() => expect(fetchBuckets).toHaveBeenCalledTimes(1));
    const select = createWrapper(document.body).findSelect('[data-testid="database-bucket"]')!;
    select.openDropdown();
    await waitFor(() => expect(select.findDropdown().findOptions().length).toBe(ROWS.length));
    return select;
};

const texts = (select: ReturnType<ReturnType<typeof createWrapper>["findSelect"]>) =>
    select!
        .findDropdown()
        .findOptions()
        .map((option) => option.getElement().textContent ?? "");

beforeEach(() => jest.clearAllMocks());

describe("the database form's bucket picker", () => {
    it("lists the VAMS default first, then by bucket and prefix with the bucket root first", async () => {
        const select = await openPicker();
        const order = texts(select).map((text) => text.split(" (")[0]);
        expect(order).toEqual([
            "vams-assets - /",
            "archive - x/",
            "site-e2 - /",
            "site-e2 - a1/",
            "site-e2 - dis/",
        ]);
    });

    it("can be searched, and the search narrows only what the picker shows", async () => {
        const select = await openPicker();
        const filter = select.findFilteringInput();
        expect(filter).not.toBeNull();
        filter!.setInputValue("a1/");
        await waitFor(() => expect(select.findDropdown().findOptions().length).toBe(1));
        expect(texts(select)[0]).toContain("site-e2 - a1/");
        expect(fetchBuckets).toHaveBeenCalledTimes(1);
    });

    it("keeps the API's rows: the order is a copy", () => {
        const rows = [...ROWS];
        const sorted = sortBucketOptions(rows);
        expect(rows).toEqual(ROWS);
        expect(sorted).toHaveLength(ROWS.length);
        expect(new Set(sorted.map((row) => row.bucketId))).toEqual(
            new Set(ROWS.map((row) => row.bucketId))
        );
    });
});
