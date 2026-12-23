/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import DatabaseOverview, { NARROW_TABLE_BREAKPOINT_PX, tableFilesText } from "./DatabaseOverview";

const ASSETS = [
    { assetId: "a1", fileCount: 12, tableFileCount: 3, tableFormats: ["parquet"] },
    { assetId: "a2", fileCount: 4, tableFileCount: 0, tableFormats: [] },
];

const renderOverview = (over: Record<string, unknown> = {}) =>
    render(
        <DatabaseOverview
            databaseId="db1"
            count={2}
            truncated={false}
            phase="ready"
            assets={ASSETS}
            formatsMissing={false}
            onLoad={jest.fn()}
            onCancel={jest.fn()}
            names={{}}
            requestNames={jest.fn()}
            {...over}
        />
    );

const setWidth = (px: number) => {
    Object.defineProperty(window, "matchMedia", {
        configurable: true,
        writable: true,
        value: (query: string) => {
            const min = Number(/min-width: (\d+)px/.exec(query)?.[1] ?? 0);
            return {
                matches: px >= min,
                media: query,
                addEventListener: jest.fn(),
                removeEventListener: jest.fn(),
                addListener: jest.fn(),
                removeListener: jest.fn(),
            };
        },
    });
};

afterEach(() => {
    delete (window as any).matchMedia;
});

describe("tableFilesText", () => {
    it("states the count when the per-file read was complete", () => {
        expect(tableFilesText(ASSETS[0], false, false)).toBe("3 (parquet)");
        expect(tableFilesText(ASSETS[1], false, false)).toBe("None");
    });
    it("never says None when the read stopped at its limit", () => {
        expect(tableFilesText(ASSETS[0], false, true)).toBe("at least 3 (parquet)");
        expect(tableFilesText(ASSETS[1], false, true)).toBe("Not counted");
    });
    it("shows a dash when the read failed", () => {
        expect(tableFilesText(ASSETS[0], true, false)).toBe("-");
    });
});

test("a cut per-file read says at least in the header and Not counted in a zero row", () => {
    renderOverview({ tableFilesPartial: true });
    expect(screen.getByText("At least 1 with files that form data tables.")).toBeTruthy();
    expect(screen.getByText("Not counted")).toBeTruthy();
    expect(screen.queryByText("None")).toBeNull();
});

test("one asset reads in the singular", () => {
    renderOverview({ count: 1, assets: [ASSETS[0]] });
    expect(screen.getByTestId("data-catalog-search-scope")).toHaveTextContent(
        "This page searches the file index of 1 asset in db1 that has a Data Catalog"
    );
});

test("the cut alert says a summary query (and so this list) is refused over the limit", () => {
    renderOverview({ count: 5000, truncated: true });
    const alert = screen.getByTestId("data-catalog-cut");
    expect(alert).toHaveTextContent(
        "A rows or files query reads only the assets inside that limit"
    );
    expect(alert).toHaveTextContent(
        "a summary query, and so the Assets included list below, is refused"
    );
});

test("a wide viewport shows the asset id column, with the full id as a title", () => {
    setWidth(1440);
    renderOverview();
    expect(screen.getByRole("columnheader", { name: /Asset id/ })).toBeTruthy();
    const ids = screen.getAllByTestId("data-catalog-included-asset-id");
    expect(ids[0].getAttribute("title")).toBe("a1");
    expect(ids[0].style.textOverflow).toBe("ellipsis");
});

test("below the breakpoint the id column is left out and each name carries the id", () => {
    setWidth(NARROW_TABLE_BREAKPOINT_PX - 1);
    renderOverview();
    expect(screen.queryByRole("columnheader", { name: /Asset id/ })).toBeNull();
    for (const header of [
        /Asset name/,
        /^Files$/,
        /Files that form data tables/,
        /Last catalogued/,
    ]) {
        expect(screen.getByRole("columnheader", { name: header })).toBeTruthy();
    }
    expect(screen.getByRole("link", { name: "a1" }).closest("[title]")?.getAttribute("title")).toBe(
        "a1"
    );
});
